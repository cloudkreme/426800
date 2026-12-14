"""
Bridge OCR -> Web.

- Tekan HOTKEY_SCAN   : screenshot area, OCR, kirim hasilnya ke web (search bar terisi otomatis)
- Tekan HOTKEY_REGION : pilih ulang area layar yang dibaca
- Web dibuka di http://127.0.0.1:8000
"""
import asyncio
import collections
import base64
import os
import json
import re
import sys
import threading
import time
import webbrowser
import http.server
import socketserver
import functools
import hmac
from http import HTTPStatus
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")                   # sembunyikan peringatan teknis PyTorch/EasyOCR (tidak berbahaya)

import keyboard
import mss
import numpy as np
import cv2
import easyocr
import websockets

HERE = Path(__file__).parent
DESKTOP = os.environ.get("WH_DESKTOP") == "1"
DESKTOP_TOKEN = os.environ.get("WH_BRIDGE_TOKEN", "")
DATA_DIR = Path(os.environ.get("WH_BRIDGE_DATA", HERE)) if DESKTOP else HERE

# ---- tampilan konsol: banner dan log berwarna
if os.name == "nt":
    os.system("")                                   # aktifkan warna ANSI di konsol Windows
    try:                                            # matikan QuickEdit: mengeklik/menyorot teks di konsol tidak lagi membekukan Bridge
        import ctypes
        _k32 = ctypes.windll.kernel32
        _h = _k32.GetStdHandle(-10)
        _m = ctypes.c_uint32()
        if _k32.GetConsoleMode(_h, ctypes.byref(_m)):
            _k32.SetConsoleMode(_h, (_m.value | 0x80) & ~0x40)
    except Exception:
        pass
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
_C = lambda code: f"\033[{code}m"
_TAGS = {"i": ("*", "36"), "ok": ("+", "32"), "w": ("!", "33"), "e": ("-", "31"), "q": ("?", "35")}


def log(kind: str, msg: str = ""):
    tag, col = _TAGS[kind]
    print(f"{_C(col)}[{tag}]{_C(0)} {msg}", flush=True)


_FONT = {
    "4": ["X...X", "X...X", "XXXXX", "....X", "....X"],
    "2": ["XXXXX", "....X", "XXXXX", "X....", "XXXXX"],
    "6": ["XXXXX", "X....", "XXXXX", "X...X", "XXXXX"],
    "8": ["XXXXX", "X...X", "XXXXX", "X...X", "XXXXX"],
    "0": ["XXXXX", "X...X", "X...X", "X...X", "XXXXX"],
}


def banner(version):
    rows = ["  ".join("".join("\u2588\u2588" if c == "X" else "  " for c in _FONT[d][r]) for d in "426800") for r in range(5)]
    for color, row in zip((51, 45, 39, 33, 27), rows):
        print(f"\033[38;5;{color}m{row}{_C(0)}")
    print(f"\n      {_C(1)}426800 - Bridge OCR Engine{_C(0)}  {_C(90)}v{version}{_C(0)}\n", flush=True)

# ---- pembaruan otomatis (hanya paket teman; salinan kerja admin yang punya index.html tidak pernah menimpa dirinya)
BRIDGE_VERSION = 42
UPDATE_PUBKEY = "orxWU5h/Im+EqaesWss3YDTWfQmNkNj7T2s9rHdUn5c="   # kunci publik; kunci privatnya hanya ada di komputer admin
UPDATABLE = not DESKTOP and not (HERE / "index.html").exists()
_updated = False


def apply_update(msg) -> str:
    """Terima bridge.py baru dari situs. Diterima hanya bila tanda tangannya sah. Mengembalikan pesan hasil ('' = sukses)."""
    global _updated
    if not UPDATABLE or _updated:
        return "Pembaruan tidak berlaku di sini"
    try:
        import ed25519_pure
        ver = int(msg["version"])
        code = base64.b64decode(msg["code"])
        sig = base64.b64decode(msg["sig"])
    except Exception:
        return "Data pembaruan rusak"
    if ver <= BRIDGE_VERSION:
        return "Sudah versi terbaru"
    if not ed25519_pure.verify(base64.b64decode(UPDATE_PUBKEY), b"426800-bridge-update|%d|" % ver + code, sig):
        return "Tanda tangan pembaruan tidak sah, ditolak"
    if not re.search(rb"^BRIDGE_VERSION\s*=\s*%d\s*$" % ver, code, re.M):
        return "Versi di dalam kode tidak cocok, ditolak"
    try:
        compile(code, "bridge.py", "exec")
        new, cur, bak = HERE / "bridge.py.new", HERE / "bridge.py", HERE / "bridge.py.bak"
        new.write_bytes(code)
        if cur.exists():
            bak.write_bytes(cur.read_bytes())
        os.replace(new, cur)
    except Exception as e:
        return "Gagal memasang pembaruan: %s" % e
    _updated = True
    return ""
LEGACY_CONFIG = HERE / "config.json"


def _config_path() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    d = Path(base) / "426800"
    try:
        d.mkdir(parents=True, exist_ok=True)
        return d / "config.json"
    except Exception:
        return LEGACY_CONFIG


CONFIG = _config_path()
_loaded = {"region": False, "ban": False}
HTTP_PORT = 8000
WS_PORT = 6789


def _site_url() -> str:
    """Alamat situs web 426800 (mis. https://namamu.netlify.app). Dibaca dari site_url.txt atau variabel WH_SITE_URL."""
    import os
    v = os.environ.get("WH_SITE_URL", "").strip()
    f = HERE / "site_url.txt"
    if not v and f.exists():
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                v = line
                break
    return v.rstrip("/")


SITE_URL = _site_url()


def _allowed_origins() -> list:
    """Hanya halaman dari alamat ini yang boleh menyambung ke Bridge (situs lain di internet ditolak)."""
    import urllib.parse
    if DESKTOP:
        return ["app://desktop"]
    out = [f"http://127.0.0.1:{HTTP_PORT}", f"http://localhost:{HTTP_PORT}"]
    if SITE_URL:
        u = urllib.parse.urlsplit(SITE_URL)
        if u.scheme and u.netloc:
            out.append(f"{u.scheme}://{u.netloc}")
    return out
HOTKEYS = {"scan": "\\", "region": "'", "scan_ban": "]", "region_ban": "[", "cmd": "ctrl+k", "cmd_pin": "alt+t", "cmd_focus": "tab"}   # bisa diubah dari web (menu Shortcuts), disimpan di config.json
_hk_handles: dict = {}
hk_paused = False   # web sedang merekam shortcut baru: jangan picu scan / pilih area

loop: asyncio.AbstractEventLoop | None = None
clients: set = set()
reader = None
region = {"left": 0, "top": 0, "width": 300, "height": 80}
ban_region = None   # area panel "Banned Prefixes" (kolom YOU / OPPONENT)
strikes_region = None  # area 5 silang merah (X X X X X) untuk Always-On OCR
ONLY_ROBLOX = True  # pengaman 2 lapis: abaikan shortcut scan di luar Roblox & cek kotak putih awalan game
HIDE_CAPTURE = True  # sembunyikan Command Palette, Catatan, & Pilih Area dari share screen/OBS/screenshot (WDA_EXCLUDEFROMCAPTURE)
ALWAYS_ON = False  # Always-On OCR sekunder (lacak kata kamu & lawan di latar belakang)
ALWAYS_ON_PREFIX = False  # opsional: isi kolom pencarian otomatis saat Starts with berubah
_ao_ocr_lock = threading.Lock()
_ao_engine = None
CMD_GEOM: dict | None = None  # posisi & ukuran kustom Command Palette hasil drag/resize: {"x", "y", "w", "h"}
_ui_want_hide_sync = False


def _set_capture_hide(hwnd: int, hide: bool) -> bool:
    """Terapkan WDA_EXCLUDEFROMCAPTURE (0x11) pada HWND milik proses ini agar tak terlihat di share screen/screenshot."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        import ctypes
        u32 = ctypes.windll.user32
        if not hide:
            return bool(u32.SetWindowDisplayAffinity(hwnd, 0x00000000))
        if u32.SetWindowDisplayAffinity(hwnd, 0x00000011):  # WDA_EXCLUDEFROMCAPTURE (Win10 2004+ / Win11)
            return True
        return bool(u32.SetWindowDisplayAffinity(hwnd, 0x00000001))  # fallback WDA_MONITOR
    except Exception:
        return False

_NON_GAME_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "opera_gx.exe",
    "vivaldi.exe", "arc.exe", "discord.exe", "discordptb.exe", "discordcanary.exe",
    "telegram.exe", "whatsapp.exe", "slack.exe", "code.exe", "notepad.exe", "notepad++.exe",
    "explorer.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe",
    "python.exe", "pythonw.exe",
}


def _foreground_info():
    """Kembalikan nama exe, judul, dan PID jendela aktif Windows."""
    if os.name != "nt":
        return "", "", 0
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        from ctypes import wintypes
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return "", "", 0
        tlen = u32.GetWindowTextLengthW(hwnd)
        title = ""
        if tlen > 0:
            buf = ctypes.create_unicode_buffer(tlen + 1)
            u32.GetWindowTextW(hwnd, buf, tlen + 1)
            title = buf.value
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        if pid.value:
            h = k32.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if h:
                try:
                    sz = wintypes.DWORD(1024)
                    pbuf = ctypes.create_unicode_buffer(1024)
                    if k32.QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(sz)):
                        exe = Path(pbuf.value).name.lower()
                finally:
                    k32.CloseHandle(h)
        return exe, title, pid.value
    except Exception:
        return "", "", 0


_ROBLOX_PLAYER_EXES = {"robloxplayerbeta.exe", "robloxplayer.exe", "windows10universal.exe", "roblox.exe"}


def _is_roblox_window(exe, title):
    return exe in _ROBLOX_PLAYER_EXES or (
        exe == "applicationframehost.exe" and title.strip().casefold() == "roblox"
    )


def _is_game_active() -> bool:
    if not ONLY_ROBLOX or os.name != "nt":
        return True
    exe, title, pid = _foreground_info()
    if DESKTOP and pid and str(pid) in {str(os.getpid()), os.environ.get("WH_DESKTOP_PID", str(os.getppid()))}:
        return True
    return _is_roblox_window(exe, title)


def _scan_allowed(from_hotkey):
    if _is_game_active() or _pointer_on_desktop():
        return True
    if not from_hotkey or DESKTOP:
        broadcast({"type": "toast", "message": "Aktifkan jendela Roblox atau 426800 untuk scan."})
    return False


# ---------- config ----------
def load_config():
    global region, ban_region, strikes_region, ONLY_ROBLOX, HIDE_CAPTURE, ALWAYS_ON, ALWAYS_ON_PREFIX, CMD_GEOM
    src = CONFIG if CONFIG.exists() else (LEGACY_CONFIG if LEGACY_CONFIG.exists() else None)    # pindahkan config lama (di folder Bridge) ke folder pengguna
    if src is not None:
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
            region = data["region"]
            _loaded["region"] = True
        except Exception:
            data = {}
        if isinstance(data, dict) and isinstance(data.get("ban_region"), dict):
            ban_region = data["ban_region"]
            _loaded["ban"] = True
        if isinstance(data, dict) and isinstance(data.get("strikes_region"), dict):
            strikes_region = data["strikes_region"]
        if isinstance(data, dict) and isinstance(data.get("only_roblox"), bool):
            ONLY_ROBLOX = data["only_roblox"]
        if isinstance(data, dict) and isinstance(data.get("hide_capture"), bool):
            HIDE_CAPTURE = data["hide_capture"]
        if isinstance(data, dict) and isinstance(data.get("always_on"), bool):
            ALWAYS_ON = data["always_on"]
        if isinstance(data, dict) and isinstance(data.get("always_on_prefix"), bool):
            ALWAYS_ON_PREFIX = data["always_on_prefix"]
        if isinstance(data, dict) and isinstance(data.get("cmd_geom"), dict):
            cg = data["cmd_geom"]
            if all(isinstance(cg.get(k), (int, float)) for k in ("x", "y", "w", "h")):
                CMD_GEOM = {k: int(cg[k]) for k in ("x", "y", "w", "h")}
        hk = data.get("hotkeys") if isinstance(data, dict) else None
        if isinstance(hk, dict):
            for k in HOTKEYS:
                if isinstance(hk.get(k), str) and hk[k].strip():
                    HOTKEYS[k] = hk[k].strip().lower()
        if HOTKEYS.get("cmd_pin") == "ctrl+alt+t":
            HOTKEYS["cmd_pin"] = "alt+t"
            if CONFIG.exists():
                try:
                    save_config()
                except Exception:
                    pass


def save_config():
    tmp = CONFIG.with_suffix(".tmp")
    tmp.write_text(json.dumps({"region": region, "ban_region": ban_region, "strikes_region": strikes_region, "hotkeys": HOTKEYS, "only_roblox": ONLY_ROBLOX, "hide_capture": HIDE_CAPTURE, "always_on": ALWAYS_ON, "always_on_prefix": ALWAYS_ON_PREFIX, "cmd_geom": CMD_GEOM}, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG)                         # tulis atomik: config tidak rusak bila Bridge ditutup saat menyimpan


def _action_fn(name):
    return {
        "scan": lambda: do_scan(True),
        "region": lambda: do_reselect(True),
        "scan_ban": lambda: do_scan_ban(True),
        "region_ban": lambda: do_reselect_ban(True),
        "cmd": do_cmd_overlay,
        "cmd_pin": _cmd_toggle_pin,
        "cmd_focus": _cmd_focus_req,
    }[name]


_cmd_open = False
_cmd_pinned = False
_cmd_typing = False          # True saat Command Palette aktif menerima ketikan tanpa mencuri fokus dari Roblox (anti-AFK)
_cmd_root = None
_cmd_preview_fn = None
_cmd_seq = 0
_cmd_opened_at = 0.0
_cmd_closed_at = 0.0
_cmd_want_open = False
_cmd_want_close = False
_cmd_want_pin_sync = False
_cmd_want_focus = False
_cmd_open_prev_hwnd = 0
_cmd_own_hwnds: set[int] = set()
_cmd_inbox: list = []
_cmd_key_q: collections.deque = collections.deque()
_cmd_suppressed_scans: set[int] = set()
_cmd_key_hooked = False
_cmd_lock = threading.RLock()
_desktop_input_peer = None
_desktop_app_hwnd = int(os.environ.get("WH_APP_HWND", "0")) if DESKTOP else 0

_MOD_KEY_NAMES = {
    "ctrl", "left ctrl", "right ctrl",
    "shift", "left shift", "right shift",
    "alt", "left alt", "right alt", "alt gr", "left alt gr", "right alt gr",
    "windows", "left windows", "right windows",
    "caps lock", "num lock", "scroll lock",
}
_EDIT_NAV_NAMES = {
    "enter", "esc", "backspace", "delete", "left", "right",
    "home", "end", "space", "up", "down", "page up", "page down",
}

def _pointer_on_desktop():
    if not _desktop_app_hwnd or os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes
    u32 = ctypes.windll.user32
    u32.WindowFromPoint.argtypes = [wintypes.POINT]
    u32.WindowFromPoint.restype = wintypes.HWND
    u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    u32.GetAncestor.restype = wintypes.HWND
    cursor = wintypes.POINT()
    return bool(u32.GetCursorPos(ctypes.byref(cursor)) and
                u32.GetAncestor(u32.WindowFromPoint(cursor), 2) == _desktop_app_hwnd)

def _desktop_input_key(raw, nm, ctrl, alt, shift, win):
    """Relay input to a selected 426800 field while its window is under the pointer."""
    global _desktop_input_peer
    peer = _desktop_input_peer
    if not peer or not loop or alt or win:
        return False
    if ctrl and nm not in ("a", "backspace", "delete"):
        return False
    if not ctrl and not (nm in _EDIT_NAV_NAMES or len(raw) == 1):
        return False
    if not _pointer_on_desktop():
        return False
    exe, title, _ = _foreground_info()
    if not _is_roblox_window(exe, title):
        # Input native tetap berjalan jika Roblox belum mendapatkan fokus.
        return False
    if not (hk_paused or ctrl or shift):
        for action in ("scan", "scan_ban"):
            if nm and nm == HOTKEYS.get(action):
                _fire(_action_fn(action), action)
                return True
    if nm == "esc":
        _desktop_input_peer = None
    asyncio.run_coroutine_threadsafe(peer.send(json.dumps({
        "type": "desktop_input_key", "key": raw, "ctrl": ctrl, "shift": shift
    })), loop)
    return True


def _cmd_key_hook(event):
    """Relay keyboard input to the palette or a selected desktop field."""
    sc = getattr(event, "scan_code", 0) or 0
    raw = getattr(event, "name", None) or ""
    nm = raw.strip().lower()
    if nm in ("back space", "back-space", "bs") or sc == 14:
        raw = nm = "backspace"
    elif nm == "del" or (sc == 83 and not getattr(event, "is_keypad", False)):
        raw = nm = "delete"
    if nm in _MOD_KEY_NAMES:
        return True
    if event.event_type == "up":
        if sc in _cmd_suppressed_scans:
            _cmd_suppressed_scans.discard(sc)
            return False
        return True
    palette_typing = _cmd_open and _cmd_typing
    if event.event_type != "down" or not (_cmd_open or _desktop_input_peer):
        return True
    try:
        import ctypes
        u32 = ctypes.windll.user32
        ctrl = bool(u32.GetAsyncKeyState(0x11) & 0x8000)
        alt = bool(u32.GetAsyncKeyState(0x12) & 0x8000)
        shift = bool(u32.GetAsyncKeyState(0x10) & 0x8000)
        win = bool((u32.GetAsyncKeyState(0x5B) & 0x8000) or (u32.GetAsyncKeyState(0x5C) & 0x8000))
    except Exception:
        ctrl = alt = shift = win = False

    if not _cmd_typing and _desktop_input_peer:
        if _desktop_input_key(raw, nm, ctrl, alt, shift, win):
            _cmd_suppressed_scans.add(sc)
            return False
    if hk_paused and not palette_typing:
        return True
    if not _cmd_open:
        return True
    if not _cmd_typing:
        # Mode Pin tidak aktif mengetik: jika tekan shortcut fokus (default Tab), fokuskan tanpa bocor ke Roblox
        hk_f = HOTKEYS.get("cmd_focus", "tab")
        if hk_f and "+" not in hk_f and nm == hk_f and not (ctrl or alt or shift or win):
            _cmd_suppressed_scans.add(sc)
            _cmd_focus_req()
            return False
        return True

    if alt or win:
        return True
    if ctrl:
        cmd_hks = (HOTKEYS.get("cmd", ""), HOTKEYS.get("cmd_pin", ""))
        if f"ctrl+{nm}" in cmd_hks or (shift and f"ctrl+shift+{nm}" in cmd_hks):
            return True
        if nm in ("a", "c", "x", "v", "z", "backspace", "left", "right", "delete"):
            _cmd_suppressed_scans.add(sc)
            _cmd_key_q.append((raw, True, shift))
            return False
        return True

    # Tanpa Ctrl/Alt/Win
    if nm in (HOTKEYS.get("cmd", ""), HOTKEYS.get("cmd_pin", "")):
        return True
    if not hk_paused and raw and len(raw) == 1 and not raw.isalnum() and raw != " ":
        rl = raw.lower()
        for hk_name in ("scan", "scan_ban"):
            if HOTKEYS.get(hk_name, "") == rl:
                _cmd_suppressed_scans.add(sc)
                _fire(_action_fn(hk_name), hk_name)
                return False
    if nm == "tab":
        _cmd_suppressed_scans.add(sc)
        return False
    if nm in _EDIT_NAV_NAMES or (raw and len(raw) == 1):
        _cmd_suppressed_scans.add(sc)
        _cmd_key_q.append((raw, False, shift))
        return False
    return True


def _ensure_cmd_key_hook():
    global _cmd_key_hooked
    if _cmd_key_hooked or os.name != "nt":
        return
    try:
        keyboard.hook(_cmd_key_hook, suppress=True)
        _cmd_key_hooked = True
    except Exception:
        _cmd_key_hooked = False


_ui_started = False
_ui_ready = threading.Event()
_ui_lock = threading.Lock()


def _ensure_ui():
    """Pastikan satu thread Tk persisten (Command Palette + Catatan) sudah dipanaskan agar muncul instan (<15ms)."""
    global _ui_started
    _ensure_cmd_key_hook()
    if _ui_started:
        return
    with _ui_lock:
        if _ui_started:
            return
        _ui_started = True
        threading.Thread(target=_ui_loop, name="bridge-ui", daemon=True).start()


def _capture_fg_hwnd() -> int:
    if os.name != "nt":
        return 0
    try:
        import ctypes
        fg = int(ctypes.windll.user32.GetForegroundWindow() or 0)
        return 0 if fg in _cmd_own_hwnds else fg
    except Exception:
        return 0


def _cmd_close_req():
    global _cmd_want_close, _cmd_want_open
    with _cmd_lock:
        if _cmd_open or _cmd_want_open:
            _cmd_want_open = False
            _cmd_want_close = True


def _cmd_toggle_pin():
    """Toggle Always On Top (Pin) untuk Command Palette; jika belum terbuka, langsung buka instan dalam mode Pin."""
    global _cmd_pinned, _cmd_want_pin_sync, _cmd_want_open, _cmd_want_close, _cmd_open_prev_hwnd, _cmd_opened_at
    now = time.monotonic()
    fg = _capture_fg_hwnd()
    with _cmd_lock:
        if _cmd_open or _cmd_want_open:
            if now - _cmd_opened_at < 0.25:
                return
            _cmd_pinned = not _cmd_pinned
            _cmd_want_pin_sync = True
            return
        if now - _cmd_closed_at < 0.15:
            return
        _cmd_pinned = True
        _cmd_open_prev_hwnd = fg
        _cmd_want_close = False
        _cmd_want_open = True
        _cmd_opened_at = now
    _ensure_ui()


def _cmd_focus_req():
    """Fokuskan keyboard ke Command Palette (saat terbuka/Always On Top)."""
    global _cmd_want_focus
    with _cmd_lock:
        if _cmd_open or _cmd_want_open:
            _cmd_want_focus = True


def _cmd_trigger():
    """Buka atau tutup overlay Command Palette secara instan dengan debounce hotkey global + pemicu web."""
    global _cmd_pinned, _cmd_want_open, _cmd_want_close, _cmd_open_prev_hwnd, _cmd_opened_at
    now = time.monotonic()
    fg = _capture_fg_hwnd()
    with _cmd_lock:
        if _cmd_open or _cmd_want_open:
            if now - _cmd_opened_at > 0.35:
                _cmd_want_open = False
                _cmd_want_close = True
            return
        if now - _cmd_closed_at < 0.15:
            return
        _cmd_pinned = False
        _cmd_open_prev_hwnd = fg
        _cmd_want_close = False
        _cmd_want_open = True
        _cmd_opened_at = now
    _ensure_ui()


def _fire(fn, name=""):
    if hk_paused:
        return
    if name == "cmd":
        _cmd_trigger()
        return
    if name == "cmd_pin":
        _cmd_toggle_pin()
        return
    if name == "cmd_focus":
        if not _cmd_open:
            return
        hk_f = HOTKEYS.get("cmd_focus", "tab")
        for mod in ("alt", "ctrl", "shift", "windows"):
            if mod not in hk_f and keyboard.is_pressed(mod):
                return
        _cmd_focus_req()
        return
    if _cmd_open:
        if name not in ("scan", "scan_ban"):
            return
    if name == "scan":
        started = time.perf_counter()
        scan_id = _start_scan(True)
        if scan_id is not None:
            threading.Thread(target=do_scan, args=(True, scan_id, started), daemon=True).start()
        return
    threading.Thread(target=fn, daemon=True).start()


def _make_cb(name):
    return lambda: _fire(_action_fn(name), name)


SIDED = {f"{side} {mod}" for side in ("left", "right") for mod in ("ctrl", "shift", "alt", "windows")}
# library 'keyboard' melaporkan sisi kiri hanya sebagai 'alt'/'ctrl'/'shift', dan Alt kanan sebagai 'alt gr' di banyak layout
_SIDE_ALIAS = {"ctrl": "left ctrl", "shift": "left shift", "alt": "left alt", "windows": "left windows",
               "alt gr": "right alt", "right alt gr": "right alt", "left alt gr": "right alt"}
_sided_cbs: dict = {}      # nama tombol bersisi -> nama aksi
_sided_held: set = set()
_sided_hooked = False


def _sided_hook(e):
    """Tombol modifier kiri/kanan dicocokkan lewat nama event, bukan kode pindai (hotkey 'right ctrl' bawaan library ikut terpicu Ctrl kiri)."""
    name = _SIDE_ALIAS.get(e.name, e.name)
    if name not in _sided_cbs:
        return
    if e.event_type == "down":
        if name in _sided_held:            # tahan tombol = auto repeat, abaikan
            return
        _sided_held.add(name)
        act = _sided_cbs[name]
        _fire(_action_fn(act), act)
    else:
        _sided_held.discard(name)


def register_hotkeys(new_keys: dict):
    """Daftarkan ulang semua shortcut global. Kembalikan (berhasil, pesan_error). Kalau gagal, yang lama tetap dipakai."""
    global _sided_hooked
    keys = {k: str(new_keys.get(k, HOTKEYS[k])).strip().lower() for k in HOTKEYS}
    if any(not v for v in keys.values()):
        return False, "Shortcut tidak boleh kosong"
    if len(set(keys.values())) != len(keys):
        return False, "Dua shortcut OCR tidak boleh sama"
    new, sided = {}, {}
    try:
        for name, hk in keys.items():
            if hk in SIDED:
                sided[hk] = name
            else:
                new[name] = keyboard.add_hotkey(hk, _make_cb(name))
    except Exception as e:  # noqa: BLE001
        for h in new.values():
            try:
                keyboard.remove_hotkey(h)
            except Exception:  # noqa: BLE001
                pass
        return False, f"Shortcut tidak valid: {e}"
    for h in _hk_handles.values():
        try:
            keyboard.remove_hotkey(h)
        except Exception:  # noqa: BLE001
            pass
    _hk_handles.clear()
    _hk_handles.update(new)
    _sided_cbs.clear()
    _sided_cbs.update(sided)
    _sided_held.clear()
    if sided and not _sided_hooked:
        keyboard.hook(_sided_hook)
        _sided_hooked = True
    HOTKEYS.update(keys)
    return True, ""


# ---------- pilih area ----------
def select_region():
    """Overlay layar penuh, drag mouse untuk memilih area."""
    import tkinter as tk

    result = {}
    root = tk.Tk()
    root.attributes("-fullscreen", True)
    root.attributes("-alpha", 0.3)
    root.attributes("-topmost", True)
    root.configure(bg="black", cursor="crosshair")
    if os.name == "nt" and HIDE_CAPTURE:
        try:
            import ctypes
            root.update_idletasks()
            h = int(root.winfo_id())
            th = int(ctypes.windll.user32.GetParent(h) or 0) or h
            _set_capture_hide(th, True)
        except Exception:
            pass
    canvas = tk.Canvas(root, bg="black", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    state = {"x": 0, "y": 0, "rect": None}

    def down(e):
        state["x"], state["y"] = e.x_root, e.y_root
        state["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="lime", width=2)

    def move(e):
        if state["rect"]:
            canvas.coords(state["rect"], state["x"] - root.winfo_rootx(),
                          state["y"] - root.winfo_rooty(), e.x, e.y)

    def up(e):
        x1, y1, x2, y2 = state["x"], state["y"], e.x_root, e.y_root
        result.update(left=min(x1, x2), top=min(y1, y2),
                      width=abs(x2 - x1), height=abs(y2 - y1))
        root.destroy()

    root.bind("<ButtonPress-1>", down)
    root.bind("<B1-Motion>", move)
    root.bind("<ButtonRelease-1>", up)
    root.bind("<Escape>", lambda e: root.destroy())
    root.mainloop()
    return result if result.get("width", 0) > 5 and result.get("height", 0) > 5 else None


area_previews = {}
area_picker_lock = threading.Lock()
area_preview_lock = threading.Lock()

def load_area_preview(kind: str) -> dict | None:
    cached = area_previews.get(kind)
    if cached is not None:
        return cached
    path = DATA_DIR / f"area_preview_{kind}.json"
    try:
        if path.stat().st_size > 320000:
            return None
        preview = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(preview, dict) or not {"image", "screen", "region"} <= preview.keys():
            return None
    except (OSError, ValueError):
        return None
    area_previews[kind] = preview
    return preview


def save_area_preview(kind: str, preview: dict) -> None:
    path = DATA_DIR / f"area_preview_{kind}.json"
    tmp = path.with_suffix(".tmp")
    with area_preview_lock:
        try:
            tmp.write_text(json.dumps(preview, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, path)
            area_previews[kind] = preview
        except OSError as error:
            print(f"[Bridge] Preview area {kind} gagal disimpan: {error}")


def screen_preview(capture=None) -> dict | None:
    """Take a small, one-time preview for the requesting client's area map."""
    try:
        if capture is None:
            with mss.mss() as capture:
                return screen_preview(capture)
        monitor = capture.monitors[0]
        screen = {key: monitor[key] for key in ("left", "top", "width", "height")}
        frame = np.asarray(capture.grab(monitor))[:, :, :3]
        height, width = frame.shape[:2]
        scale = min(1, 640 / width, 360 / height)
        thumb = cv2.resize(frame, (max(1, round(width * scale)), max(1, round(height * scale))),
                           interpolation=cv2.INTER_AREA)
        ok, jpeg = cv2.imencode(".jpg", thumb, [cv2.IMWRITE_JPEG_QUALITY, 65])
        if ok:
            return {
                "image": "data:image/jpeg;base64," + base64.b64encode(jpeg.tobytes()).decode("ascii"),
                "screen": screen,
            }
    except Exception:
        return None
    return None


def save_scan_preview(kind, capture, selected):
    if DESKTOP and selected:
        preview = screen_preview(capture)
        if preview:
            save_area_preview(kind, {**preview, "region": dict(selected)})


def save_scan_crop(filename, frame):
    try:
        ok, png = cv2.imencode(".png", frame)
        if ok:
            data = png.tobytes()
            dst = DATA_DIR / filename
            with area_preview_lock:
                tmp = dst.with_suffix(".tmp")
                tmp.write_bytes(data)
                os.replace(tmp, dst)
            return data
    except Exception as error:
        print(f"[Bridge] Hasil scan {filename} gagal disimpan: {error}")
    return None


def areas_payload() -> dict:
    """Info area yang dipilih (awalan dan ban), ukuran layar, dan potongan awalan terakhir; ditampilkan di popup status Bridge."""
    scr = None
    try:
        with mss.mss() as _s:
            m = _s.monitors[0]
            scr = {"left": m["left"], "top": m["top"], "width": m["width"], "height": m["height"]}
    except Exception:
        pass
    img = None
    try:
        p = DATA_DIR / "last_ocr.png"
        if p.exists() and p.stat().st_size < 60000:
            img = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()
    except Exception:
        pass
    bimg = None
    try:
        p = DATA_DIR / "last_ban.png"
        if p.exists() and p.stat().st_size < 250000:
            bimg = "data:image/png;base64," + base64.b64encode(p.read_bytes()).decode()
    except Exception:
        pass
    return {"type": "areas", "scan": region, "ban": ban_region, "strikes": strikes_region, "screen": scr, "scan_img": img, "ban_img": bimg}


def do_set_region(msg: dict):
    """Atur area dari angka yang diketik di web (alternatif dari memilih lewat layar)."""
    global region, ban_region, strikes_region
    w_raw = msg.get("which")
    which = w_raw if w_raw in ("ban", "strikes") else "scan"
    try:
        r = {k: int(msg[k]) for k in ("left", "top", "width", "height")}
    except Exception:
        broadcast({"type": "toast", "message": "Dimensi tidak valid"})
        return
    if r["width"] < 6 or r["height"] < 6 or r["width"] > 10000 or r["height"] > 10000 or abs(r["left"]) > 20000 or abs(r["top"]) > 20000:
        broadcast({"type": "toast", "message": "Dimensi di luar batas"})
        return
    if which == "ban":
        ban_region = r
    elif which == "strikes":
        strikes_region = r
    else:
        region = r
    save_config()
    lbl = "ban" if which == "ban" else ("5-X" if which == "strikes" else "scan")
    broadcast({"type": "toast", "message": f"Area {lbl} disimpan {r['width']}x{r['height']}"})
    if which == "ban":
        broadcast({"type": "ban_area", "set": True})
    broadcast(areas_payload())


def select_area_with_preview(kind):
    if not area_picker_lock.acquire(blocking=False):
        return None
    try:
        preview = screen_preview() if DESKTOP else None
        selected = select_region()
        if selected and preview:
            save_area_preview(kind, {**preview, "region": dict(selected)})
        return selected
    finally:
        area_picker_lock.release()


def do_reselect(from_hotkey=False):
    global region
    if from_hotkey and not _scan_allowed(True):
        return
    r = select_area_with_preview("scan")
    if r:
        region = r
        save_config()
        broadcast({"type": "toast", "message": f"Area disimpan {r['width']}x{r['height']}"})
        broadcast(areas_payload())
    else:
        broadcast({"type": "toast", "message": "Pilih area dibatalkan"})


# ---------- OCR panel ban ----------
BAN_SKIP = {"banned", "prefixes", "bannedprefixes", "you", "opponent", "yourtier", "bans", "noban", "nobans"}


def _ban_tokens(img_bw, sat, shot_bw_for_ink, width):
    res = reader.readtext(img_bw, detail=1, paragraph=False, allowlist="ABCDEFGHIJKLMNOPQRSTUVWXYZ", width_ths=0.3, add_margin=0.05)
    out = []
    for box, txt, conf in res:
        s = re.sub(r"[^a-z]", "", txt.lower())
        if not s or s in BAN_SKIP or conf < 0.25:
            continue
        xs = [int(p[0]) for p in box]
        ys = [int(p[1]) for p in box]
        x0, x1, y0, y1 = max(min(xs), 0), max(xs), max(min(ys), 0), max(ys)
        ink = shot_bw_for_ink[y0:y1, x0:x1] < 128
        area = max(1, (x1 - x0) * (y1 - y0))
        if ink.sum() < 0.04 * area:
            continue                                   # hampir tanpa tinta terang: judul merah/ikon, bukan teks pill
        if ink.sum() > 20 and float(sat[y0:y1, x0:x1][ink].mean()) > 70:
            continue                                   # judul berwarna (oranye/merah), bukan awalan
        out.append(((x0 + x1) / 2, (y0 + y1) / 2, x1 - x0, y1 - y0, s, conf))
    return out


def _refine(tk, bw):
    cx, cy, w, h, s, c = tk
    x0, x1 = int(max(cx - w / 2 - 6, 0)), int(min(cx + w / 2 + 6, bw.shape[1]))
    y0, y1 = int(max(cy - h / 2 - 6, 0)), int(min(cy + h / 2 + 6, bw.shape[0]))
    crop = bw[y0:y1, x0:x1]
    if crop.size == 0 or min(crop.shape) < 4:
        return tk
    t2, c2 = _read(_prep(crop, 64))
    return (cx, cy, w, h, t2, c2) if t2 and c2 > c else tk


def _ocr_ban_detector(shot):
    """shot: BGR area daftar ban. Kolom kiri = YOU, kanan = OPPONENT. Judul berwarna (oranye/merah) disaring.
    Dua lintasan: (1) teks sangat putih, (2) piksel terang & netral (teks abu-abu di pill). Hasil digabung."""
    h, w = shot.shape[:2]
    sc = 2.0 if max(h, w) < 900 else 1.0
    big = cv2.resize(shot, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC) if sc != 1.0 else shot
    gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
    color = cv2.copyMakeBorder(big, 12, 12, 12, 12, cv2.BORDER_REPLICATE)
    hsv = cv2.cvtColor(color, cv2.COLOR_BGR2HSV)
    sat = hsv[:, :, 1]
    _, bw1 = cv2.threshold(gray, 205, 255, cv2.THRESH_BINARY)                    # teks putih tebal di latar gelap
    bw1 = cv2.copyMakeBorder(255 - bw1, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)
    m2 = ((hsv[:, :, 2] > 150) & (sat < 70)).astype(np.uint8) * 255               # terang & netral
    bw2 = 255 - m2
    width = bw1.shape[1]
    toks = _ban_tokens(bw1, sat, bw1, width)
    try:
        toks = [_refine(tk, bw1) if tk[5] < 0.9 else tk for tk in toks]
    except Exception:
        pass
    try:
        if not any(tk[5] < 0.6 for tk in toks):
            raise StopIteration                        # semua bacaan yakin: lintasan kedua (lambat) dilewati
        for tk in _ban_tokens(bw2, sat, bw2, width):
            if not any(abs(tk[0] - a[0]) < max(tk[2], a[2]) * 0.6 and abs(tk[1] - a[1]) < max(tk[3], a[3]) * 0.6 for a in toks):
                toks.append(tk)                        # token yang terlewat di lintasan pertama
            else:                                      # posisi sama: ambil yang keyakinannya lebih tinggi
                for i, a in enumerate(toks):
                    if abs(tk[0] - a[0]) < max(tk[2], a[2]) * 0.6 and abs(tk[1] - a[1]) < max(tk[3], a[3]) * 0.6 and tk[5] > a[5] + 0.15:
                        toks[i] = tk
    except Exception:
        pass
    you = sorted((cy, s) for cx, cy, _w, _h, s, _c in toks if cx < width / 2)
    opp = sorted((cy, s) for cx, cy, _w, _h, s, _c in toks if cx >= width / 2)
    return [s for _, s in you], [s for _, s in opp]


_HDR_FUZZY = ("banned", "prefixes", "bannedprefixes", "opponent", "yourtier")


def _is_header(s):
    import difflib
    return s in BAN_SKIP or any(difflib.SequenceMatcher(None, s, h).ratio() >= 0.75 for h in _HDR_FUZZY) or difflib.SequenceMatcher(None, s, "nobans").ratio() >= 0.88


def _read_crop(g):
    """Baca satu kata dari potongan abu-abu (teks putih di latar gelap): huruf gelap di latar terang dulu, polaritas lain bila ragu."""
    t1, c1 = _read(_prep(255 - g, 64))
    if c1 < 0.6:
        t2, c2 = _read(_prep(g, 64))
        if t2 and c2 > c1:
            return t2, c2
    return t1, c1


def _ban_fast_run(shot, vthr, sthr):
    """Panel ban: judul YOU/OPPONENT (jingga/merah) dipakai sebagai patokan: semua yang di atasnya (BANNED PREFIXES) dan judulnya dibuang,
    kolom ditentukan dari posisi judul. Kata dipisah lewat segmentasi, lalu tiap kata dibaca saja (tanpa detektor CRAFT)."""
    h, w = shot.shape[:2]
    sc = 3.0 if max(h, w) < 500 else (2.0 if max(h, w) < 1000 else 1.0)
    big = cv2.resize(shot, None, fx=sc, fy=sc, interpolation=cv2.INTER_CUBIC) if sc != 1.0 else shot.copy()
    H, W = big.shape[:2]
    hsv = cv2.cvtColor(big, cv2.COLOR_BGR2HSV)
    gray = cv2.cvtColor(big, cv2.COLOR_BGR2GRAY)
    hh, ss, vv = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    head = (((hh <= 22) | (hh >= 170)) & (ss > 140) & (vv > 110)).astype(np.uint8) * 255
    head = cv2.morphologyEx(head, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, W // 40), 3)))
    n, _, st, _ = cv2.connectedComponentsWithStats(head, connectivity=8)
    hs = [(int(st[i, 1]), int(st[i, 1] + st[i, 3]), int(st[i, 0] + st[i, 2] / 2), int(st[i, 3])) for i in range(1, n)
          if H * 0.02 <= st[i, 3] <= H * 0.14 and st[i, 2] >= 1.5 * st[i, 3] and st[i, 1] < H * 0.6]
    y_cut, xs = 0, []
    if hs:
        top = min(a[0] for a in hs)
        row = [a for a in hs if a[0] < top + 0.8 * max(b[3] for b in hs)]
        y_cut = max(a[1] for a in row) + 3
        xs = sorted(a[2] for a in row)
    white = ((vv > vthr) & (ss < sthr)).astype(np.uint8) * 255
    white[:y_cut, :] = 0
    m = max(2, int(0.01 * min(H, W)))
    white[:m, :] = 0
    white[-m:, :] = 0
    white[:, :m] = 0
    white[:, -m:] = 0
    white = cv2.morphologyEx(white, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(white, connectivity=8)
    hs2 = sorted(int(st[i, 3]) for i in range(1, n) if st[i, 4] > 30 and st[i, 3] < H * 0.5)
    if not hs2:
        return None
    mh = hs2[min(len(hs2) - 1, int(len(hs2) * 0.75))]          # tinggi huruf khas (persentil 75, tidak terseret serpihan kecil)
    merged = cv2.morphologyEx(white, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (max(5, int(mh * 1.1)), 3)))
    n, _, st, _ = cv2.connectedComponentsWithStats(merged, connectivity=8)
    you, opp = [], []
    items, hdr = [], []
    for i in range(1, n):
        x, y, bw, bh, a = (int(v) for v in st[i])
        if bh < mh * 0.55 or bh > mh * 1.9 or bw < mh * 0.4 or bw / max(bh, 1) > 14 or a < mh * mh * 0.3:
            continue
        pad = max(4, int(bh * 0.3))
        crop = gray[max(y - pad, 0):y + bh + pad, max(x - pad, 0):x + bw + pad]
        if crop.size == 0:
            continue
        txt, conf = _read_crop(crop)
        cx, cy = x + bw / 2, y + bh / 2
        if txt and _is_header(txt):
            hdr.append((cx, cy, bh, txt))
            continue
        if not txt or conf < 0.2:
            continue
        left = (abs(cx - xs[0]) <= abs(cx - xs[-1])) if len(xs) >= 2 else (cx < W / 2)
        items.append((cx, cy, bh, txt, conf, left))
    # "NO BANS" bisa terbaca terpisah ("no" + "bans"): buang kata pendek di sebelah kiri tulisan "bans" pada baris yang sama
    for hx, hy, hh_, ht in hdr:
        if ht in ("bans", "noban", "nobans"):
            items = [it for it in items if not (len(it[3]) <= 3 and abs(it[1] - hy) < 0.7 * hh_ and 0 < hx - it[0] < 6 * hh_)]
    for cx, cy, bh, txt, conf, left in items:
        (you if left else opp).append((cy, txt, conf))
    if not you and not opp:
        return None
    return you, opp


def ocr_ban_fast(shot):
    """Coba dua ambang terang (teks putih tebal, lalu teks abu-abu di pill). Ambil yang bacaannya paling meyakinkan; bila keduanya buruk -> None (pakai detektor)."""
    best = None
    for vthr, sthr in ((150, 70), (185, 90)):
        r = _ban_fast_run(shot, vthr, sthr)
        if r is None:
            continue
        toks = r[0] + r[1]
        short = sum(1 for _, s, _c in toks if len(s) < 2) / len(toks)
        avg = sum(c for _, _s, c in toks) / len(toks)
        score = avg - short
        if short <= 0.25 and avg >= 0.55:
            best = r
            break
        if best is None or score > best[2]:
            best = (r[0], r[1], score)
    if best is None or len(best) == 3:
        return None
    you = sorted(best[0])
    opp = sorted(best[1])
    return [s for _, s, _c in you], [s for _, s, _c in opp]


def ocr_ban(shot):
    try:
        r = ocr_ban_fast(shot)
        if r is not None:
            return r
    except Exception:
        pass
    return _ocr_ban_detector(shot)


def _grab_ban(sct):
    """Tangkap area ban. Kalau teks putih menyentuh tepi atas atau bawah (baris ban terpotong, mis. game 7 slot dengan area yang digambar di game 6 slot), lebarkan ke arah itu sampai dua kali."""
    r = dict(ban_region)
    mon = sct.monitors[0]
    shot = np.array(sct.grab(r))[:, :, :3]
    for _ in range(2):
        m = cv2.cvtColor(shot, cv2.COLOR_BGR2GRAY) > 200
        up, dn = int(m[0, :].sum()) >= 3, int(m[-1, :].sum()) >= 3
        if not (up or dn):
            break
        dy = max(int(r["height"] * 0.25), 12)
        top, bot = r["top"], r["top"] + r["height"]
        if up:
            top = max(top - dy, mon["top"])
        if dn:
            bot = min(bot + dy, mon["top"] + mon["height"])
        if top == r["top"] and bot == r["top"] + r["height"]:
            break
        r = {"left": r["left"], "top": top, "width": r["width"], "height": bot - top}
        shot = np.array(sct.grab(r))[:, :, :3]
    return shot


def do_scan_ban(from_hotkey=False):
    if not _scan_allowed(from_hotkey):
        return
    broadcast({"type": "scanning", "what": "ban"})
    if not ban_region:
        broadcast({"type": "toast", "message": "Pilih area ban dulu"})
        return
    try:
        with mss.mss() as sct:
            shot = _grab_ban(sct)
            save_scan_preview("ban", sct, ban_region)
        save_scan_crop("last_ban.png", shot)
        you, opp = ocr_ban(shot)
    except Exception as e:  # noqa: BLE001
        broadcast({"type": "toast", "message": f"OCR ban error: {e}"})
        return
    log("ok", f"BAN you: {you}  opp: {opp}")
    broadcast({"type": "ban_result", "you": you, "opp": opp})


def do_reselect_ban(from_hotkey=False):
    global ban_region
    if from_hotkey and not _scan_allowed(True):
        return
    r = select_area_with_preview("ban")
    if r:
        ban_region = r
        save_config()
        broadcast({"type": "toast", "message": f"Area ban disimpan {r['width']}x{r['height']}"})
        broadcast({"type": "ban_area", "set": True})
        broadcast(areas_payload())
    else:
        broadcast({"type": "toast", "message": "Pilih area ban dibatalkan"})


def do_reselect_strikes():
    global strikes_region
    r = select_area_with_preview("strikes")
    if r:
        strikes_region = r
        save_config()
        broadcast({"type": "toast", "message": f"Area 5-X disimpan {r['width']}x{r['height']}"})
        broadcast(areas_payload())
    else:
        broadcast({"type": "toast", "message": "Pilih area 5-X dibatalkan"})


def _ao_roblox_rect():
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        u32 = ctypes.windll.user32
        hwnd = u32.FindWindowW(None, "Roblox")
        if not hwnd or u32.IsIconic(hwnd):
            return None
        rc = wintypes.RECT()
        pt = wintypes.POINT(0, 0)
        if not u32.GetClientRect(hwnd, ctypes.byref(rc)) or not u32.ClientToScreen(hwnd, ctypes.byref(pt)):
            return None
        w, h = rc.right - rc.left, rc.bottom - rc.top
        if w < 200 or h < 200:
            return None
        return {"left": pt.x, "top": pt.y, "width": w, "height": h}
    except Exception:
        return None


def _ao_is_roblox_fg() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        u32 = ctypes.windll.user32
        hwnd = u32.GetForegroundWindow()
        if not hwnd:
            return False
        buf = ctypes.create_unicode_buffer(256)
        u32.GetWindowTextW(hwnd, buf, 256)
        return "roblox" in buf.value.lower()
    except Exception:
        return False


_AO_BUNDLE = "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"

def _ensure_ao_modules():
    if (HERE / "always_on.py").is_file():
        if str(HERE) not in sys.path:
            sys.path.insert(0, str(HERE))
        return
    import gzip as _gz
    mod_dir = DATA_DIR / "_ao_mods"
    mod_dir.mkdir(parents=True, exist_ok=True)
    ver_file = mod_dir / ".ver"
    if not (mod_dir / "always_on.py").is_file() or (ver_file.read_text(encoding="utf-8").strip() if ver_file.is_file() else "") != str(BRIDGE_VERSION):
        files = json.loads(_gz.decompress(base64.b64decode(_AO_BUNDLE)).decode("utf-8"))
        for fn, src in files.items():
            (mod_dir / fn).write_text(src, encoding="utf-8")
        ver_file.write_text(str(BRIDGE_VERSION), encoding="utf-8")
    if str(mod_dir) not in sys.path:
        sys.path.insert(0, str(mod_dir))

def _get_ao_engine():
    global _ao_engine
    if _ao_engine is None:
        try:
            _ensure_ao_modules()
            from always_on import AlwaysOnEngine
            _ao_engine = AlwaysOnEngine(
                get_reader=lambda: reader,
                ocr_lock=_ocr_lock,
                get_starts_with_region=lambda: dict(region) if region else None,
                get_strikes_region=lambda: dict(strikes_region) if strikes_region else None,
                is_roblox_foreground=_ao_is_roblox_fg,
                get_roblox_rect=_ao_roblox_rect,
                data_dir=DATA_DIR,
                on_word=lambda payload: broadcast({"type": "always_on_word", **payload}),
                on_prefix=lambda p: broadcast({"type": "always_on_prefix", "prefix": p}),
                on_state=lambda st: broadcast({"type": "always_on_state", **st}),
                on_unconfirmed=lambda payload: broadcast({"type": "always_on_unconfirmed", **payload}),
                on_scanning=lambda: broadcast({"type": "always_on_scanning"}),
                log_fn=log,
            )
        except Exception as e:
            log("w", f"Always-On OCR tidak tersedia: {e}")
            return None
    return _ao_engine


# ---------- OCR ----------
ALLOW = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"  # game selalu huruf besar -> I tidak tertukar dengan l

_torch = None
_fast_model = None
_fast_conv = None
_fast_inv_mask = None
_FAST_IMGH = 64
_ocr_lock = threading.Lock()
_scan_seq = 0
_scan_seq_lock = threading.Lock()
_mss_tls = threading.local()


def _get_sct():
    """Satu instansi mss per thread supaya tidak membuka/menutup handle layar di tiap scan."""
    sct = getattr(_mss_tls, "sct", None)
    if sct is None:
        sct = mss.mss()
        _mss_tls.sct = sct
    return sct


def _init_fast_ocr():
    """Siapkan jalur inferensi PyTorch langsung (tanpa DataLoader/PIL EasyOCR) ~3-4x lebih cepat."""
    global _torch, _fast_model, _fast_conv, _fast_inv_mask
    try:
        import torch as _t
        _torch = _t
        try:
            _t.set_num_threads(min(4, os.cpu_count() or 4))      # 4 thread lebih cepat daripada 6+ untuk gambar baris kecil
        except Exception:
            pass
        m = getattr(reader, "recognizer", None)
        c = getattr(reader, "converter", None)
        if m is not None and c is not None and hasattr(c, "character"):
            inv = _t.ones(len(c.character), dtype=_t.bool)
            inv[0] = False
            for idx, ch in enumerate(c.character):
                if ch in ALLOW:
                    inv[idx] = False
            _fast_model = m
            _fast_conv = c
            _fast_inv_mask = inv
    except Exception:
        _fast_model = None


def _fast_read_batch(imgs):
    """Baca satu atau beberapa potongan abu-abu sekaligus langsung lewat model PyTorch (tanpa overhead DataLoader)."""
    if not imgs:
        return []
    if _fast_model is None or _torch is None:
        return [_read_slow(im) for im in imgs]
    resized, max_w = [], 0
    for im in imgs:
        if im is None or im.size == 0 or im.shape[0] < 1 or im.shape[1] < 1:
            resized.append(np.full((_FAST_IMGH, 16), 255, np.uint8))
            if 16 > max_w:
                max_w = 16
            continue
        h, w = im.shape[:2]
        nw = max(1, int(round(w * (_FAST_IMGH / h))))
        r = cv2.resize(im, (nw, _FAST_IMGH), interpolation=cv2.INTER_LINEAR)
        resized.append(r)
        if nw > max_w:
            max_w = nw
    bs = len(resized)
    batch = np.zeros((bs, 1, _FAST_IMGH, max_w), dtype=np.float32)
    for bi, r in enumerate(resized):
        nw = r.shape[1]
        arr = (r.astype(np.float32) * (1.0 / 127.5)) - 1.0
        batch[bi, 0, :, :nw] = arr
        if nw < max_w:
            batch[bi, 0, :, nw:] = arr[:, -1:]
    with _ocr_lock, _torch.inference_mode():
        t = _torch.from_numpy(batch)
        preds = _fast_model(t, _torch.zeros((bs, 26), dtype=_torch.long)).softmax(dim=2)
        preds[:, :, _fast_inv_mask] = 0.0
        preds = preds / preds.sum(dim=2, keepdim=True).clamp_min(1e-9)
        probs, indices = preds.max(dim=2)
    chars_tbl = _fast_conv.character
    out = []
    for bi in range(bs):
        chars, c_probs, prev = [], [], 0
        for idx, pr in zip(indices[bi].tolist(), probs[bi].tolist()):
            if idx != 0 and idx != prev:
                ch = chars_tbl[idx].lower()
                if "a" <= ch <= "z":
                    chars.append(ch)
                    c_probs.append(pr)
            prev = idx
        txt = "".join(chars)
        if c_probs:
            conf = float(np.prod(c_probs) ** (2.0 / np.sqrt(len(c_probs))))
            if conf > 1.0:
                conf = 1.0
            min_c = float(min(c_probs))
        else:
            conf = 0.0
            min_c = 0.0
        out.append((txt, conf, min_c))
    return out


def _read_slow(img):
    h, w = img.shape
    with _ocr_lock:
        res = reader.recognize(img, horizontal_list=[[0, w, 0, h]], free_list=[], allowlist=ALLOW, detail=1)
    txt = "".join(r[1] for r in res)
    conf = min((r[2] for r in res), default=0.0)
    return re.sub(r"[^a-z]", "", txt.lower()), conf, conf


def _read(img):
    """Baca satu baris teks tanpa detektor (jalur langsung PyTorch). Kembalikan (teks, keyakinan)."""
    r = _fast_read_batch([img])[0]
    return r[0], r[1]


def crop_box(gray):
    """Potong ke bagian dalam kotak putih (tanpa garis tepi & latar). Jika tidak ketemu, pakai apa adanya."""
    _, m = cv2.threshold(gray, 200, 255, cv2.THRESH_BINARY)
    n, _, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n < 2:
        return gray
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    x, y, w, h = st[i, :4]
    if w < 12 or h < 12 or w * h < 0.15 * gray.shape[0] * gray.shape[1]:
        return gray
    pad = max(1, h // 40)
    return gray[y + pad:y + h - pad, x + pad:x + w - pad]


def _prep(gray, height):
    s = max(1.0, height / gray.shape[0])
    g = cv2.resize(gray, None, fx=s, fy=s, interpolation=cv2.INTER_LINEAR) if s > 1.0 else gray
    return cv2.copyMakeBorder(g, 4, 4, 4, 4, cv2.BORDER_REPLICATE)


_last_gray = None


def _vote(reads):
    """Pilih teks dengan jumlah keyakinan terbesar di antara semua variasi (suara terbanyak), sisanya jadi alternatif."""
    score = {}
    for txt, c, *_ in reads:
        if txt:
            score[txt] = score.get(txt, 0.0) + c
    order = sorted(score, key=lambda k: -score[k])
    return (order[0] if order else ""), order[1:6]


def _rank(reads):
    """Gabungkan pembacaan: jumlah keyakinan per teks; bacaan yang hanya potongan dari bacaan lain yang yakin dibuang (huruf hilang, mis. 'jo' terbaca 'j')."""
    score, best, best_m, cnt = {}, {}, {}, {}
    total = 0
    for txt, c, mc in reads:
        if txt:
            total += 1
            score[txt] = score.get(txt, 0.0) + c
            best[txt] = max(best.get(txt, 0.0), c)
            best_m[txt] = max(best_m.get(txt, 0.0), mc)
            cnt[txt] = cnt.get(txt, 0) + 1
    for s in list(score):
        if any(o != s and s in o and best[o] >= 0.5 for o in score):
            score.pop(s)
    order = sorted(score, key=lambda k: -score[k])
    top = order[0] if order else ""
    agree = (cnt[top] / total) if (top and total) else 0.0
    return top, order[1:6], (best[top] if top else 0.0), (best_m[top] if top else 0.0), agree


def _is_prompt_box(g) -> bool:
    """Lapis 2: pastikan potongan gambar benar-benar kotak putih awalan game (latar putih bersih + huruf gelap tajam, bukan latar 3D/menu/app lain)."""
    if g is None or getattr(g, "ndim", 0) != 2:
        return False
    h, w = g.shape
    if h < 16 or w < 16:
        return False
    w230 = float((g >= 230).mean())
    d100 = float((g <= 100).mean())
    mid = float(((g > 110) & (g < 220)).mean())
    bh = max(1, h // 8)
    tb = float((np.vstack([g[:bh, :], g[-bh:, :]]) >= 225).mean())
    return w230 >= 0.45 and 0.03 <= d100 <= 0.60 and mid <= 0.30 and tb >= 0.65


def _crop_thresh(gray, thr, minfrac, want_prompt=False):
    _, m = cv2.threshold(gray, thr, 255, cv2.THRESH_BINARY)
    n, _, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
    if n < 2:
        return None, False
    order = np.argsort(-st[1:, cv2.CC_STAT_AREA]) + 1
    area_min = minfrac * gray.shape[0] * gray.shape[1]
    for i in order:
        x, y, w, h = (int(v) for v in st[i, :4])
        if w < 12 or h < 12 or w * h < area_min:
            continue
        # terpotong = menyentuh tepi kiri/kanan, atau tepi atas/bawah dengan sisi datar selebar kotak (kotak utuh punya sudut membulat, jadi baris terluarnya lebih sempit)
        cut_v = (y <= 1 and int((m[y, x:x + w] > 0).sum()) >= 0.9 * w) or (y + h >= gray.shape[0] - 1 and int((m[y + h - 1, x:x + w] > 0).sum()) >= 0.9 * w)
        touch = x <= 1 or x + w >= gray.shape[1] - 1 or cut_v
        pad = max(1, h // 40)
        crop = gray[y + pad:y + h - pad, x + pad:x + w - pad]
        if not want_prompt or _is_prompt_box(crop):
            return crop, touch
    return None, False


def _crop_outlined_prompt(gray, minfrac):
    """Deteksi kotak dari garis tepinya saat latar di luar kotak juga putih."""
    height, width = gray.shape
    ink = cv2.inRange(gray, 0, 110)
    ink = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
    contours, _ = cv2.findContours(ink, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    candidates = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if h < 20 or not 0.65 <= w / h <= 5 or w * h < minfrac * width * height:
            continue
        if x <= 0 or y <= 0 or x + w >= width or y + h >= height:
            continue
        if cv2.contourArea(contour) < 0.85 * w * h:
            continue
        pad = max(2, round(h * 0.08))
        crop = gray[y + pad:y + h - pad, x + pad:x + w - pad]
        if _is_prompt_box(crop):
            distance = ((x + w / 2) / width - 0.5) ** 2 + ((y + h / 2) / height - 0.5) ** 2
            candidates.append((distance, crop))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def crop_box2(gray, minfrac=0.15):
    """Seperti crop_box, tapi juga melapor apakah kotak putih menyentuh tepi tangkapan (artinya terpotong)."""
    outlined = _crop_outlined_prompt(gray, min(minfrac, 0.04))
    if outlined is not None:
        return outlined, False
    crop, touch = _crop_thresh(gray, 200, minfrac, want_prompt=False)
    if crop is not None and _is_prompt_box(crop):
        return crop, touch
    # fallback ambang putih murni (240): pisahkan kotak awalan bila lantai terang menyatu di ambang 200
    crop2, touch2 = _crop_thresh(gray, 240, min(minfrac, 0.04), want_prompt=True)
    if crop2 is not None:
        return crop2, touch2
    return (crop, touch) if crop is not None else (gray, False)


def _prompt_ink_at_edge(gray):
    h, w = gray.shape
    middle = gray[h // 4:3 * h // 4, :]
    return w >= 16 and middle.size > 0 and bool(np.any(middle[:, [0, -1]] <= 100))


def find_prompt(sct):
    """Baca area terpilih; bila kotak putih terpotong di tepi (huruf awal/akhir hilang), lebarkan area dan ambil kotak utuh."""
    shot = np.array(sct.grab(region))[:, :, :3]
    gray, touch = crop_box2(cv2.cvtColor(shot, cv2.COLOR_BGR2GRAY))
    valid = _is_prompt_box(gray) and not _prompt_ink_at_edge(gray)
    if not touch and valid:
        return gray
    for ex in (0.6, 1.5):
        g2, t2 = crop_box2(cv2.cvtColor(_grab_expanded(sct, ex), cv2.COLOR_BGR2GRAY), 0.03)
        if t2 or not _is_prompt_box(g2) or _prompt_ink_at_edge(g2):
            continue
        if not valid or (
            (g2.shape[1] > gray.shape[1] or g2.shape[0] > gray.shape[0])
            and g2.shape[0] < gray.shape[0] * 1.6
        ):
            return g2
    return gray


def _grab_expanded(sct, ex):
    mon = sct.monitors[0]
    l = max(int(region["left"] - region["width"] * ex), mon["left"])
    r = min(int(region["left"] + region["width"] * (1 + ex)), mon["left"] + mon["width"])
    vm = 0.15 if ex < 1 else 0.4      # margin atas/bawah ikut melebar di langkah kedua
    tp = max(int(region["top"] - region["height"] * vm), mon["top"])
    b = min(int(region["top"] + region["height"] * (1 + vm)), mon["top"] + mon["height"])
    return np.array(sct.grab({"left": l, "top": tp, "width": max(r - l, 1), "height": max(b - tp, 1)}))[:, :, :3]


def _detect_pure_i(gray) -> str:
    """Deteksi geometris murni untuk awalan yang seluruh hurufnya 'I' (I, II, III, ...).
    EasyOCR CTC sering menggabungkan batang vertikal 'II'/'III' menjadi 'I'; secara geometris hanya huruf kapital 'I' yang berupa batang vertikal penuh (fill >= 0,85, h/w >= 2,2).
    """
    if not _is_prompt_box(gray):
        return ""
    h, w = gray.shape
    ink = (gray <= 130).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    comps = []
    for i in range(1, n):
        x, y, cw, ch, area = (int(v) for v in st[i])
        if area < 15:
            continue
        # Huruf lebar bisa hampir menyentuh tepi crop. Jangan abaikan huruf itu
        # lalu membaca batang di sebelahnya sebagai seluruh awalan (IA -> I).
        if x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1:
            return ""
        comps.append((x, y, cw, ch, area))
    if not (1 <= len(comps) <= 7):
        return ""
    ws, hs, ys = [c[2] for c in comps], [c[3] for c in comps], [c[1] for c in comps]
    if max(hs) - min(hs) > max(3, int(0.12 * h)) or max(ys) - min(ys) > max(3, int(0.12 * h)) or max(ws) - min(ws) > max(2, int(0.08 * h)):
        return ""
    for x, y, cw, ch, area in comps:
        if ch < 0.42 * h or ch / max(cw, 1) < 2.2 or area / max(cw * ch, 1) < 0.85:
            return ""
    return "i" * len(comps)


def _ocr_gray(gray):
    """Jalur super cepat: 1 lintasan polaritas utama (~45 ms); hanya tambah polaritas kedua / ukuran lain bila ragu (< 0,85)."""
    pure_i = _detect_pure_i(gray)
    if pure_i:
        return pure_i, [], 1.0, 1.0, 1.0
    g = cv2.copyMakeBorder(gray, 4, 4, 4, 4, cv2.BORDER_REPLICATE)
    bright = float(gray.mean()) >= 128.0
    p1 = (255 - g) if bright else g
    r1 = _fast_read_batch([p1])[0]
    if r1[0] and r1[1] >= 0.85 and r1[2] >= 0.82:
        return r1[0], [], r1[1], r1[2], 1.0
    p2 = g if bright else (255 - g)
    r2 = _fast_read_batch([p2])[0]
    reads = [r1, r2]
    if r1[0] != r2[0] or max(r1[1], r2[1]) < 0.8 or max(r1[2], r2[2]) < 0.82:
        g2 = _prep(gray, 80)
        reads += _fast_read_batch([g2, 255 - g2])
    return _rank(reads)


def grab_and_ocr():
    """Tangkap area dan baca secepat mungkin."""
    global _last_gray
    gray = find_prompt(_get_sct())
    _last_gray = gray
    return _ocr_gray(gray)


def deep_ocr(gray):
    """Baca ulang potongan terakhir dengan variasi ukuran dan binarisasi dalam satu batch PyTorch."""
    if gray is None:
        return "", [], 0.0, 0.0, 0.0
    g64 = _prep(gray, 64)
    g80 = _prep(gray, 80)
    otsu = cv2.threshold(g80, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    imgs = [g64, 255 - g64, g80, 255 - g80, otsu, 255 - otsu]
    reads = _fast_read_batch(imgs)
    text, alts = _vote(reads)
    conf = max((r[1] for r in reads if r[0] == text), default=0.0)
    min_c = max((r[2] for r in reads if r[0] == text), default=0.0)
    valid_n = sum(1 for r in reads if r[0])
    agree = (sum(1 for r in reads if r[0] == text) / valid_n) if (text and valid_n) else 0.0
    return text, alts, conf, min_c, agree


def do_deep(silent=False, requested_scan=None):
    if not _scan_allowed(silent):
        return
    my_seq = _scan_seq
    if requested_scan is not None and requested_scan != my_seq:
        return
    gray = _last_gray
    if gray is None or my_seq != _scan_seq:
        return
    if not silent:
        broadcast({"type": "scanning", "what": "ocr"})
    try:
        text, alts, conf, min_c, agree = deep_ocr(gray)
    except Exception as e:  # noqa: BLE001
        if my_seq == _scan_seq:
            broadcast({"type": "toast", "message": f"OCR error: {e}"})
        return
    if my_seq != _scan_seq:
        return                                          # sudah ada scan baru: abaikan hasil teliti lama
    log("ok", f"OCR (teliti): {text or '(kosong)'}" + (f"  {_C(90)}alternatif: {', '.join(alts)}{_C(0)}" if alts else ""))
    broadcast({"type": "ocr_result", "prefix": text, "alts": alts, "conf": round(conf, 2), "min_conf": round(min_c, 2), "agree": round(agree, 2), "deep": True, "scan_id": my_seq})


_ocr_n = 0


def _save_log_async(data, text):
    """Arsipkan potongan OCR yang sudah ditulis ke disk."""
    global _ocr_n
    try:
        d = DATA_DIR / "ocr_log"
        d.mkdir(exist_ok=True)
        _ocr_n += 1
        idx = _ocr_n % 40
        out = d / f"{idx:02d}_{text or 'kosong'}.png"
        out.write_bytes(data)
        for old in d.glob(f"{idx:02d}_*.png"):
            if old.name != out.name:
                old.unlink()
    except Exception:
        pass


def _gray_diff(a, b):
    if a is None or b is None:
        return 999.0
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_AREA)
    return float(np.abs(a.astype(np.int16) - b.astype(np.int16)).mean())


_last_scan = {"text": "", "gray": None, "reading": None}


def _readable_prompt(gray):
    return not _prompt_ink_at_edge(gray) and (not ONLY_ROBLOX or _is_prompt_box(gray))


def _publish_prompt(scan_id, gray, reading, *, replace=None, repeat_pending=False):
    global _last_gray
    text, alts, conf, minimum, agreement = reading
    if scan_id != _scan_seq or not text:
        return
    _last_gray = gray
    _last_scan.update(text=text, gray=gray, reading=reading)
    result = {"type": "ocr_result", "prefix": text, "alts": alts, "conf": round(conf, 2),
              "min_conf": round(minimum, 2), "agree": round(agreement, 2), "scan_id": scan_id}
    if replace:
        result["replace"] = replace
    if repeat_pending:
        result["repeat_pending"] = True
    broadcast(result)


def _verify_i_count(gray, previous, reading):
    text = reading[0]
    if text == previous or not re.fullmatch(r"i{2,7}", previous or "") or not re.fullmatch(r"i{2,7}", text):
        return reading
    verified = deep_ocr(gray)
    if verified[0] in (previous, text) and verified[2] >= .65 and verified[3] >= .78 and verified[4] >= .83:
        return verified
    return reading


def _watch_repeat(sct, scan_id, prefix, anchor):
    """Look for a different prompt without delaying the initial search result."""
    deadline = time.monotonic() + 2.5
    while scan_id == _scan_seq:
        time.sleep(max(0, min(.12, deadline - time.monotonic())))
        if scan_id != _scan_seq:
            return None
        gray = find_prompt(sct)
        final = time.monotonic() >= deadline
        if _readable_prompt(gray) and (final or _gray_diff(gray, anchor) >= 3.5):
            reading = _verify_i_count(gray, prefix, _ocr_gray(gray))
            if scan_id != _scan_seq:
                return None
            word, _, conf, minimum, _ = reading
            if word and conf >= .85 and minimum >= .75:
                if word != prefix:
                    _publish_prompt(scan_id, gray, reading)
                    return gray, word
                anchor = gray
                if final:
                    broadcast({"type": "ocr_repeat_verified", "scan_id": scan_id, "prefix": word,
                               "conf": conf, "min_conf": minimum})
                    return gray, word
        if final:
            return None


def _start_scan(from_hotkey):
    global _scan_seq
    if not _scan_allowed(from_hotkey):
        return
    with _scan_seq_lock:
        _scan_seq += 1
        my_id = _scan_seq
    broadcast({"type": "scanning", "what": "ocr", "scan_id": my_id})
    return my_id


def do_scan(from_hotkey=False, scan_id=None, started=None):
    global _last_gray
    started = time.perf_counter() if started is None else started
    my_id = _start_scan(from_hotkey) if scan_id is None else scan_id
    if my_id is None or my_id != _scan_seq:
        return
    capture_start = time.perf_counter()
    try:
        with mss.mss() as sct:
            previous, previous_gray, previous_reading = (
                _last_scan["text"], _last_scan["gray"], _last_scan["reading"]
            )
            gray = find_prompt(sct)
            for _ in range(3):
                if my_id != _scan_seq or _readable_prompt(gray):
                    break
                time.sleep(.025)
                gray = find_prompt(sct)
            if my_id != _scan_seq:
                return
            if not _readable_prompt(gray):
                broadcast({"type": "toast", "message": "Kotak awalan game tidak terdeteksi. Periksa area OCR."})
                return
            _last_gray = gray
            captured = time.perf_counter()
            # An identical crop can reuse a confident reading; a changed crop must go through OCR.
            if (previous_reading and previous_reading[2] >= .85 and
                    previous_reading[3] >= .82 and np.array_equal(gray, previous_gray)):
                reading = previous_reading
            else:
                reading = _verify_i_count(gray, previous, _ocr_gray(gray))
            text = reading[0]
            if my_id != _scan_seq:
                return
            if not text:
                broadcast({"type": "toast", "message": "Tidak ada teks terbaca"})
                return
            repeated = text == previous
            _publish_prompt(my_id, gray, reading, repeat_pending=repeated)
            finished = time.perf_counter()
            log("ok", f"OCR #{my_id}: {text} | start={(capture_start-started)*1000:.0f} ms, "
                f"capture={(captured-capture_start)*1000:.0f} ms, read={(finished-captured)*1000:.0f} ms, "
                f"publish={(finished-started)*1000:.0f} ms")
            if repeated:
                change = _watch_repeat(sct, my_id, text, gray)
                if change:
                    gray, text = change
            else:
                time.sleep(.14)
                if my_id != _scan_seq:
                    return
                fresh = find_prompt(sct)
                if _readable_prompt(fresh) and _gray_diff(fresh, gray) >= 4.0:
                    correction = _verify_i_count(fresh, text, _ocr_gray(fresh))
                    if correction[0] and correction[0] != text and my_id == _scan_seq:
                        _publish_prompt(my_id, fresh, correction, replace=text)
                        gray, text = fresh, correction[0]
            if my_id == _scan_seq:
                save_scan_preview("scan", sct, region)
                if my_id == _scan_seq:
                    image = save_scan_crop("last_ocr.png", gray)
                    if image:
                        threading.Thread(target=_save_log_async, args=(image, text), daemon=True).start()
    except Exception as e:  # noqa: BLE001
        if my_id == _scan_seq:
            broadcast({"type": "toast", "message": f"OCR error: {e}"})


def _focus_hwnd(hwnd: int):
    """Pindahkan fokus keyboard Windows secara andal ke hwnd (baik overlay maupun kembali ke Roblox)."""
    if os.name != "nt" or not hwnd:
        return
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        from ctypes import wintypes
        u32.GetForegroundWindow.restype = wintypes.HWND
        u32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        u32.BringWindowToTop.argtypes = [wintypes.HWND]
        u32.SetForegroundWindow.argtypes = [wintypes.HWND]
        fg = u32.GetForegroundWindow()
        cur_tid = k32.GetCurrentThreadId()
        fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
        tgt_tid = u32.GetWindowThreadProcessId(hwnd, None)
        attached = []
        for tid in (fg_tid, tgt_tid):
            if tid and tid != cur_tid and tid not in attached:
                if u32.AttachThreadInput(cur_tid, tid, True):
                    attached.append(tid)
        try:
            u32.BringWindowToTop(hwnd)
            u32.SetForegroundWindow(hwnd)
        finally:
            for tid in attached:
                u32.AttachThreadInput(cur_tid, tid, False)
    except Exception:
        pass


def _hwnd_info(hwnd: int):
    """Kembalikan (nama_exe_lowercase, judul_jendela) untuk hwnd tertentu."""
    if os.name != "nt" or not hwnd:
        return "", ""
    try:
        import ctypes
        u32 = ctypes.windll.user32
        k32 = ctypes.windll.kernel32
        tlen = u32.GetWindowTextLengthW(hwnd)
        title = ""
        if tlen > 0:
            buf = ctypes.create_unicode_buffer(tlen + 1)
            u32.GetWindowTextW(hwnd, buf, tlen + 1)
            title = buf.value
        pid = ctypes.c_uint32()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        if pid.value:
            h = k32.OpenProcess(0x1000, False, pid.value)
            if h:
                try:
                    sz = ctypes.c_uint32(1024)
                    pbuf = ctypes.create_unicode_buffer(1024)
                    if k32.QueryFullProcessImageNameW(h, 0, pbuf, ctypes.byref(sz)):
                        exe = Path(pbuf.value).name.lower()
                finally:
                    k32.CloseHandle(h)
        return exe, title
    except Exception:
        return "", ""


_BROWSER_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
    "opera.exe", "opera_gx.exe", "vivaldi.exe", "arc.exe",
}


_rbx_hwnd_cache = 0
_rbx_miss_at = 0.0


def _find_roblox_hwnd() -> int:
    """Cari jendela Roblox yang sedang terbuka dengan cache cepat (~0.05ms) agar overlay muncul instan."""
    global _rbx_hwnd_cache, _rbx_miss_at
    if os.name != "nt":
        return 0
    try:
        import ctypes
        u32 = ctypes.windll.user32
        ch = _rbx_hwnd_cache
        if ch:
            if u32.IsWindow(ch) and u32.IsWindowVisible(ch) and not u32.IsIconic(ch):
                exe, title = _hwnd_info(ch)
                if ("roblox" in exe or (exe not in _NON_GAME_EXES and "roblox" in title.lower())) and _hwnd_rect(ch):
                    return ch
            _rbx_hwnd_cache = 0
        now = time.monotonic()
        if now - _rbx_miss_at < 1.5:
            return 0
        found = [0]

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _cb(hwnd, _lp):
            h = int(hwnd or 0)
            if not h or not u32.IsWindowVisible(h) or u32.IsIconic(h):
                return True
            exe, title = _hwnd_info(h)
            if "roblox" in exe or (exe not in _NON_GAME_EXES and "roblox" in title.lower()):
                if _hwnd_rect(h):
                    found[0] = h
                    return False
            return True

        u32.EnumWindows(_cb, 0)
        if found[0]:
            _rbx_hwnd_cache = found[0]
            _rbx_miss_at = 0.0
        else:
            _rbx_miss_at = now
        return found[0]
    except Exception:
        return 0


def _hwnd_rect(hwnd: int):
    """Kembalikan (left, top, width, height) jendela hwnd, atau None bila tidak tersedia."""
    if os.name != "nt" or not hwnd:
        return None
    try:
        import ctypes

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

        rc = RECT()
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            w, h = rc.r - rc.l, rc.b - rc.t
            if w >= 240 and h >= 180:
                return rc.l, rc.t, w, h
    except Exception:
        pass
    return None


def _cmd_handle_preview(msg: dict):
    with _cmd_lock:
        if not _cmd_open or msg.get("id") != _cmd_seq:
            return
        _cmd_inbox.append(msg)


def _mix_hex(c1: str, c2: str, t: float) -> str:
    """Campur dua warna hex (sama dengan CSS color-mix(in srgb, c1 t, c2))."""
    try:
        r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
        r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
        r = max(0, min(255, round(r1 * t + r2 * (1.0 - t))))
        g = max(0, min(255, round(g1 * t + g2 * (1.0 - t))))
        b = max(0, min(255, round(b1 * t + b2 * (1.0 - t))))
        return f"#{r:02x}{g:02x}{b:02x}"
    except Exception:
        return c2


def do_cmd_overlay():
    """Kompatibilitas: buka/tutup overlay Command Palette melalui thread Tk persisten."""
    _cmd_trigger()


# ---------- overlay catatan match (Always On Top sampai reset / tutup) ----------
_note_open = False
_note_items: list[str] = []
_note_dirty = False
_note_want_open = False
_note_want_close = False
_note_pos = None
_note_lock = threading.RLock()


def _note_sync(notes, show: bool = True):
    """Perbarui atau tampilkan kartu Catatan Always On Top secara instan tanpa mencuri fokus dari Roblox."""
    global _note_items, _note_dirty, _note_want_open, _note_want_close
    clean_items = [str(x).strip() for x in (notes or []) if str(x).strip()]
    with _note_lock:
        _note_items = clean_items
        if not show or not clean_items:
            _note_want_open = False
            if _note_open:
                _note_want_close = True
            return
        if _note_open:
            _note_dirty = True
            return
        _note_want_close = False
        _note_dirty = False
        _note_want_open = True
    _ensure_ui()


def do_note_overlay():
    """Kompatibilitas: pastikan thread UI persisten aktif untuk menampilkan Catatan."""
    _ensure_ui()


def _ui_loop():
    """Satu thread Tk persisten (dipanaskan sekali saat Bridge mulai) untuk Command Palette (<15ms) & kartu Catatan."""
    global _cmd_open, _cmd_pinned, _cmd_typing, _cmd_root, _cmd_preview_fn, _cmd_seq, _cmd_opened_at, _cmd_closed_at
    global _cmd_want_open, _cmd_want_close, _cmd_want_pin_sync, _cmd_want_focus, _cmd_open_prev_hwnd
    global _note_open, _note_dirty, _note_want_open, _note_want_close, _note_pos
    global _ui_started, CMD_GEOM
    try:
        import tkinter as tk
        from tkinter import font as tkfont

        root = tk.Tk()
        root.withdraw()
        _cmd_root = root
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        try:
            root.attributes("-alpha", 1.0)
        except Exception:
            pass

        fams = set(tkfont.families(root))
        f_reg = "Inter" if "Inter" in fams else "Segoe UI"
        f_med = "Inter Medium" if "Inter Medium" in fams else ("Inter SemiBold" if "Inter SemiBold" in fams else "Segoe UI Semibold")
        f_semi = "Inter SemiBold" if "Inter SemiBold" in fams else f_med

        C_BG = "#000000"
        C_CARD = "#0d0e13"
        C_LINE = "#22242e"
        C_TEXT = "#eceef5"
        C_MUTE = "#7b8094"
        C_OK = "#3dffb0"
        C_NOTE = "#38bdf8"

        root.configure(bg=C_LINE)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        top_h, bot_h = 60, 50
        bh = top_h + bot_h + 3
        bar_rect = [0, 0, min(680, sw - 40), bh]

        box = tk.Frame(root, bg=C_BG, bd=0, highlightthickness=0)
        box.pack(fill="both", expand=True, padx=1, pady=1)

        top = tk.Frame(box, bg=C_CARD, height=top_h)
        top.pack(fill="x")
        top.pack_propagate(False)

        pin_icon = tk.Canvas(top, width=40, height=32, bg=C_CARD, bd=0, highlightthickness=0, cursor="hand2")
        pin_icon.pack(side="right", padx=(0, 12))
        pin_head = pin_icon.create_polygon(16, 8, 24, 8, 23, 10, 23, 15, 26, 18, 26, 20, 14, 20, 14, 18, 17, 15, 17, 10,
                                           fill="", outline=C_MUTE)
        pin_tip = pin_icon.create_line(20, 20, 20, 25, fill=C_MUTE)

        top_in = tk.Frame(top, bg=C_CARD)
        top_in.pack(side="left", fill="x", expand=True, padx=(16, 12))

        drag_grip = tk.Label(top_in, text="⠿", bg=C_CARD, fg=_mix_hex(C_MUTE, C_CARD, 0.55), font=(f_reg, 12), pady=0, cursor="fleur")
        drag_grip.pack(side="left", padx=(0, 8), pady=(0, 1))
        drag_grip.bind("<Enter>", lambda _e: drag_grip.configure(fg=C_TEXT))
        drag_grip.bind("<Leave>", lambda _e: drag_grip.configure(fg=_mix_hex(C_MUTE, C_CARD, 0.55)))

        prompt = tk.Label(top_in, text="›", bg=C_CARD, fg=C_OK, font=(f_med, 19), pady=0, cursor="fleur")
        prompt.pack(side="left", padx=(0, 10), pady=(0, 4))

        noact_mode = (os.name == "nt" and _cmd_key_hooked)
        cur_f_ent = [13]
        ent = tk.Text(
            top_in, width=1, height=1, bg=C_CARD, fg=C_TEXT, insertbackground=C_TEXT,
            insertwidth=0 if noact_mode else 2,
            selectbackground=_mix_hex(C_OK, C_CARD, 0.30), selectforeground=C_TEXT,
            inactiveselectbackground=_mix_hex(C_OK, C_CARD, 0.30),
            relief="flat", bd=0, highlightthickness=0, pady=0, wrap="none", undo=True,
            font=(f_reg, 13),
        )
        ent.pack(side="left", fill="x", expand=True)

        caret = tk.Frame(ent, bg=C_TEXT, width=2, bd=0, highlightthickness=0)
        caret_on = [True]
        caret_last = [0.0]
        ent_sel_anchor = ["1.0"]

        ph = tk.Label(ent, text="Perintah atau catatan…", bg=C_CARD, fg=C_MUTE, font=(f_reg, 13), bd=0, padx=0, pady=0)
        ph.place(x=3, rely=0.5, anchor="w")
        ph.bind("<Button-1>", lambda _e: set_typing(True))

        tk.Frame(box, bg=C_LINE, height=1).pack(fill="x")

        bot = tk.Frame(box, bg=C_BG, height=bot_h)
        bot.pack(fill="x")
        bot.pack_propagate(False)

        hints = tk.Frame(bot, bg=C_BG)
        hints.pack(fill="both", expand=True)
        HINT_ITEMS = [
            ("v", "Tambah Trap Valid", "#3dffb0", "v "),
            ("t", "Tambah Trap ke Grup", "#ffcc44", "t "),
            ("b", "Blacklist Trap", "#ff5f7e", "b "),
            ("unb", "Whitelist Trap", "#60a5fa", "unb "),
            ("k", "Tambah Kata", "#a78bfa", "k "),
            ("n", "Note", "#38bdf8", "n "),
            ("ban", "Ban", "#ff9f43", "ban "),
        ]
        HELP_ITEMS = [
            ("v / valid", "Tambah Trap Valid", "v zv, qx", "#3dffb0", "v "),
            ("t / trap", "Tambah Trap ke Grup", "t zv #1 · t zv grup tiga", "#ffcc44", "t "),
            ("b / blacklist", "Blacklist Trap", "b zv, qx", "#ff5f7e", "b "),
            ("unb / white", "Whitelist Trap", "unb zv · white zv", "#60a5fa", "unb "),
            ("k / tambah", "Tambah Kata", "k abcd, efgh", "#a78bfa", "k "),
            ("n / note", "Note", "n lawan suka akhiran e", "#38bdf8", "n "),
            ("ban / aku / lawan", "Ban", "ban inae · aku ii · lawan ng", "#ff9f43", "ban "),
            ("hapus ...", "Hapus Ban / Kata / Trap", "hapus ban inae · hapus kata x", "#ff5f7e", "hapus "),
            ("l / limit", "Limit Akhiran (Brutal)", "l ii · ii limit · lepas l ii", "#ff9f43", "l "),
            ("inbox", "Inbox", "inbox trap · t zv inbox · solve zv inbox", "#60a5fa", "inbox "),
            ("normal / brutal / ranked", "Ganti Mode", "brutal · normal · ranked", "#a78bfa", "brutal"),
            ("p / player", "Nama Lawan", "p nama_player", "#60a5fa", "p "),
            ("aku / lawan pertama", "Giliran Pertama", "aku pertama · lawan pertama", "#3dffb0", "aku pertama"),
            ("reset / preset / \\", "Lainnya", "reset · preset Utama · \\v teks", "#7b8094", "reset"),
        ]

        help_open = [False]
        help_cols = [0]
        help_h = [0]
        base_h = [bh]
        cur_f_sm = [9]
        font_k_meas = tkfont.Font(root=root, family=f_semi, size=9)
        font_t_meas = tkfont.Font(root=root, family=f_reg, size=9)

        def fill_sh(prefix: str):
            if help_open[0]:
                set_help_open(False)
            ent.delete("1.0", "end")
            ent.insert("1.0", prefix)
            ent.mark_set("insert", "end-1c")
            set_typing(True)
            on_change()

        help_wrap = tk.Frame(hints, bg=C_LINE, cursor="hand2")
        help_wrap.pack(side="right", fill="y")
        help_btn = tk.Label(help_wrap, text="?", bg=C_BG, fg=C_MUTE, font=(f_semi, 9), width=4, cursor="hand2")
        help_btn.pack(fill="both", expand=True, padx=(1, 0))

        hints_row = tk.Frame(hints, bg=C_BG)
        hints_row.pack(side="left", fill="x", expand=True, padx=(16, 8))

        hint_kbs = []
        hint_txs = []
        hint_entries = []
        for sh_k, lbl, col, pf in HINT_ITEMS:
            item = tk.Frame(hints_row, bg=C_BG, cursor="hand2")
            kb = tk.Label(item, text=sh_k, bg=C_BG, fg=col, font=(f_semi, 9), padx=0, pady=2, bd=0, highlightthickness=0, cursor="hand2")
            kb.pack(side="left", padx=(0, 6))
            tx = tk.Label(item, text=lbl, bg=C_BG, fg=C_MUTE, font=(f_reg, 9), padx=0, pady=2, bd=0, highlightthickness=0, cursor="hand2")
            tx.pack(side="left")
            hint_kbs.append(kb)
            hint_txs.append(tx)
            hint_entries.append((item, sh_k, lbl))
            for w in (item, kb, tx):
                w.bind("<Button-1>", lambda _e, v=pf: fill_sh(v))
                w.bind("<Enter>", lambda _e, t=tx: t.configure(fg=C_TEXT))
                w.bind("<Leave>", lambda _e, t=tx: t.configure(fg=C_MUTE))

        last_hint_n = [0]

        def relayout_hints(bw_cur: int, force: bool = False):
            # Root border, row padding, help button (including its border) and its left margin.
            avail = bw_cur - 2 - 32 - (font_k_meas.measure("?") + 18) - 14
            gap = 22
            used_w = 0
            n_fit = 0
            for _item, sh_k, lbl in hint_entries:
                width = font_k_meas.measure(sh_k) + 6 + font_t_meas.measure(lbl)
                used_w += width + (gap if n_fit else 0)
                if used_w > avail:
                    break
                n_fit += 1
            old_n = last_hint_n[0]
            if force:
                for item, _, _ in hint_entries:
                    item.pack_forget()
                old_n = 0
            for idx in range(n_fit, old_n):
                hint_entries[idx][0].pack_forget()
            for idx in range(old_n, n_fit):
                hint_entries[idx][0].pack(side="left", padx=(gap if idx else 0, 0))
            last_hint_n[0] = n_fit

        relayout_hints(bar_rect[2], force=True)

        help_div = tk.Frame(box, bg=C_LINE, height=1)
        help_box = tk.Frame(box, bg="#07080b", bd=0, highlightthickness=0)
        help_grid = tk.Frame(help_box, bg=C_LINE, padx=0, pady=0, bd=0, highlightthickness=0)
        help_grid.pack(fill="both", expand=True)
        help_built_font = [9]
        help_cells = []
        _hbg = "#07080b"
        for _sh_k, _lbl, _ex, _col, _pf in HELP_ITEMS:
            _cell = tk.Frame(help_grid, bg=_hbg, padx=12, pady=6, cursor="hand2")
            _row1 = tk.Frame(_cell, bg=_hbg, cursor="hand2")
            _row1.pack(fill="x")
            _kl = tk.Label(_row1, text=_sh_k, bg=_hbg, fg=_col, font=(f_semi, 9), padx=0, pady=0, cursor="hand2")
            _kl.pack(side="left", padx=(0, 6))
            _tl = tk.Label(_row1, text=_lbl, bg=_hbg, fg=C_TEXT, font=(f_reg, 9), padx=0, pady=0, cursor="hand2")
            _tl.pack(side="left")
            _xl = tk.Label(_cell, text=_ex, bg=_hbg, fg=C_MUTE, font=(f_reg, 8), anchor="w", padx=0, pady=0, cursor="hand2")
            _xl.pack(fill="x", pady=(1, 0))
            _hov = _mix_hex(_col, _hbg, 0.10)
            _ws = (_cell, _row1, _kl, _tl, _xl)
            for _w in _ws:
                _w.bind("<Button-1>", lambda _e, v=_pf: fill_sh(v))
                _w.bind("<Enter>", lambda _e, ws=_ws, bg=_hov: [x.configure(bg=bg) for x in ws])
                _w.bind("<Leave>", lambda _e, ws=_ws, bg=_hbg: [x.configure(bg=bg) for x in ws])
            help_cells.append((_cell, _kl, _tl, _xl))

        def calc_help_cols(bw_cur: int) -> int:
            return 3 if bw_cur >= 920 else (2 if bw_cur >= 600 else 1)

        def sync_help_btn():
            if help_open[0]:
                help_btn.configure(bg=_mix_hex(C_OK, C_CARD, 0.16), fg=C_OK)
            else:
                help_btn.configure(bg=C_BG, fg=C_MUTE)

        def calc_help_height(cols: int, f_sm_c: int) -> int:
            rows = (len(HELP_ITEMS) + cols - 1) // cols
            row_h = max(48, round(f_sm_c * 4.8 + 12))
            est = rows * row_h + max(0, rows - 1) + 2
            return min(est, max(160, sh - base_h[0] - 24))

        def rebuild_help(bw_cur: int, force: bool = False) -> bool:
            cols = calc_help_cols(bw_cur)
            f_sm_c = cur_f_sm[0]
            f_xs_c = max(8, f_sm_c - 1)
            changed_layout = force or cols != help_cols[0]
            changed_font = f_sm_c != help_built_font[0]
            if not changed_layout and not changed_font:
                return False
            if changed_font:
                help_built_font[0] = f_sm_c
                for _cell, kl, tl, xl in help_cells:
                    kl.configure(font=(f_semi, f_sm_c))
                    tl.configure(font=(f_reg, f_sm_c))
                    xl.configure(font=(f_reg, f_xs_c))
            if changed_layout:
                help_cols[0] = cols
                for c in range(3):
                    help_grid.grid_columnconfigure(c, weight=0, uniform="")
                for c in range(cols):
                    help_grid.grid_columnconfigure(c, weight=1, uniform="hc")
                for i, (cell, _kl, _tl, _xl) in enumerate(help_cells):
                    r, c = divmod(i, cols)
                    px = (0, 0) if c == cols - 1 else (0, 1)
                    cell.grid(row=r, column=c, columnspan=1, sticky="nsew", padx=px, pady=(0, 1))
            help_h[0] = calc_help_height(cols, f_sm_c)
            return True

        def apply_bar_geometry():
            bx_c, by_c, bw_c = bar_rect[0], bar_rect[1], bar_rect[2]
            tot_h = base_h[0] + (help_h[0] if help_open[0] else 0)
            if by_c + tot_h > sh - 8:
                by_c = max(8, sh - tot_h - 8)
                bar_rect[1] = by_c
            bar_rect[3] = tot_h
            root.geometry(f"{bw_c}x{tot_h}+{bx_c}+{by_c}")

        def set_help_open(on: bool, refocus: bool = False):
            on = bool(on)
            if on == help_open[0]:
                if on and rebuild_help(bar_rect[2]):
                    apply_bar_geometry()
                    avoid_note_overlap()
                return
            help_open[0] = on
            sync_help_btn()
            if on:
                rebuild_help(bar_rect[2], force=True)
                box.configure(bg="#07080b")
                help_div.pack(fill="x")
                help_box.pack(fill="both", expand=True)
                for rw in (rsz_b, rsz_br):
                    rw.configure(bg="#07080b")
                    rw.lift()
                help_box.update_idletasks()
                req_h = help_grid.winfo_reqheight() + 8
                help_h[0] = min(max(req_h, calc_help_height(help_cols[0], cur_f_sm[0])), max(160, sh - base_h[0] - 24))
                apply_bar_geometry()
            else:
                help_h[0] = 0
                help_box.pack_forget()
                help_div.pack_forget()
                box.configure(bg=C_BG)
                for rw in (rsz_b, rsz_br):
                    rw.configure(bg=C_BG)
                    rw.lift()
                apply_bar_geometry()
            avoid_note_overlap()
            if refocus:
                set_typing(True)

        def toggle_help(_e=None):
            set_help_open(not help_open[0], refocus=True)
            return "break"

        for w in (help_wrap, help_btn):
            w.bind("<Button-1>", toggle_help)
            w.bind("<Enter>", lambda _e: help_btn.configure(fg=C_OK) if not help_open[0] else None)
            w.bind("<Leave>", lambda _e: help_btn.configure(fg=C_MUTE) if not help_open[0] else None)

        prev = tk.Frame(bot, bg=C_BG)
        badge = tk.Label(prev, text="", bg=C_BG, fg=C_OK, font=(f_semi, 9), padx=0, pady=2, bd=0, highlightthickness=0)
        badge.pack(side="left", padx=(0, 12))

        lbl_t = tk.Label(prev, text="", bg=C_BG, fg=C_TEXT, font=(f_med, 10), padx=0, bd=0, highlightthickness=0, anchor="w")
        lbl_t.pack(side="left")
        lbl_s = tk.Label(prev, text="", bg=C_BG, fg=C_MUTE, font=(f_reg, 9), padx=0, bd=0, highlightthickness=0, anchor="w")
        lbl_s.pack(side="left", padx=(8, 0))

        go_lbl = tk.Label(prev, text="Enter", bg=C_BG, fg=C_OK, font=(f_med, 9), padx=9, pady=3, bd=0, highlightthickness=0, cursor="hand2")
        font_enter_meas = tkfont.Font(root=root, family=f_med, size=9)
        font_title_meas = tkfont.Font(root=root, family=f_med, size=10)
        preview = [None]

        def fit_preview_text(value, font, width):
            if font.measure(value) <= width:
                return value
            if font.measure("…") > width:
                return ""
            while value and font.measure(value.rstrip() + "…") > width:
                value = value[:-1]
            return value.rstrip() + "…"

        def relayout_preview():
            m = preview[0]
            if m is None:
                return
            available = bar_rect[2] - 2 - 32
            badge_text = str(m.get("badge") or "")
            if badge_text:
                available -= font_k_meas.measure(badge_text) + 12
                badge.pack(side="left", before=lbl_t, padx=(0, 12))
            else:
                badge.pack_forget()
            if m.get("ok"):
                available -= font_enter_meas.measure("Enter") + 18
                go_lbl.pack(side="right", before=lbl_t)
            else:
                go_lbl.pack_forget()
            title = fit_preview_text(str(m.get("title") or ""), font_title_meas, available)
            lbl_t.configure(text=title)
            sub = str(m.get("sub") or "")
            if sub and font_t_meas.measure(sub) + 8 <= available - font_title_meas.measure(title):
                lbl_s.configure(text=sub)
                lbl_s.pack(side="left", padx=(8, 0))
            else:
                lbl_s.pack_forget()

        def get_text() -> str:
            return ent.get("1.0", "end-1c").replace("\r", "").replace("\n", "")

        bar_vis = [False]
        focused_now = [True]
        prev_hwnd = [0]
        t0 = [0.0]
        was_fg = [False]
        btn_was_down = [False]
        bar_styled = [False]
        bar_top_hwnd = [0]
        deb = [None]
        last_q = [""]
        scan_chars: set[str] = set()

        def is_pinned() -> bool:
            with _cmd_lock:
                return _cmd_pinned

        pin_hov = [False]

        def sync_pin_ui():
            p = is_pinned()
            color = C_OK if p else (C_TEXT if pin_hov[0] else C_MUTE)
            pin_icon.itemconfigure(pin_head, outline=color, fill=color if p else "")
            pin_icon.itemconfigure(pin_tip, fill=color)
            try:
                root.attributes("-alpha", 1.0 if (focused_now[0] or not p) else 0.98)
            except Exception:
                pass

        def toggle_pin_click(_e=None):
            global _cmd_pinned
            with _cmd_lock:
                _cmd_pinned = not _cmd_pinned
            sync_pin_ui()
            set_typing(True)

        def on_pin_enter(_e=None):
            pin_hov[0] = True
            sync_pin_ui()

        def on_pin_leave(_e=None):
            pin_hov[0] = False
            sync_pin_ui()

        pin_icon.bind("<Button-1>", toggle_pin_click)
        pin_icon.bind("<Enter>", on_pin_enter)
        pin_icon.bind("<Leave>", on_pin_leave)

        def show_hints():
            preview[0] = None
            prev.pack_forget()
            if not hints.winfo_ismapped():
                hints.pack(fill="both", expand=True)
            prompt.configure(fg=C_OK)
            bot.configure(bg=C_BG)
            box.configure(bg="#07080b" if help_open[0] else C_BG)
            for rw in (rsz_rb, rsz_lb):
                rw.configure(bg=C_BG)
            for rw in (rsz_b, rsz_br):
                rw.configure(bg="#07080b" if help_open[0] else C_BG)

        def apply_prev(m: dict):
            if m.get("empty") or not get_text().strip():
                for tg in list(ent.tag_names()):
                    if tg.startswith("hi_"):
                        ent.tag_delete(tg)
                show_hints()
                return
            col = str(m.get("color") or C_OK)
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", col):
                col = C_OK
            pbg = _mix_hex(col, C_BG, 0.07)
            prompt.configure(fg=col)
            bot.configure(bg=pbg)
            box.configure(bg=pbg)
            for rw in (rsz_rb, rsz_lb, rsz_b, rsz_br):
                rw.configure(bg=pbg)
            hints.pack_forget()
            prev.configure(bg=pbg)
            if not prev.winfo_ismapped():
                prev.pack(fill="x", expand=True, padx=16)

            preview[0] = m
            badge.configure(text=str(m.get("badge") or ""), fg=col, bg=pbg)
            lbl_t.configure(bg=pbg)
            lbl_s.configure(bg=pbg)
            go_lbl.configure(fg=col, bg=pbg)
            relayout_preview()

            for tg in list(ent.tag_names()):
                if tg.startswith("hi_"):
                    ent.tag_delete(tg)
            raw_len = len(get_text())
            for idx, sp in enumerate(m.get("spans") or []):
                try:
                    s0, e0 = int(sp.get("s", 0)), int(sp.get("e", 0))
                    sc = str(sp.get("c") or col)
                    if not re.fullmatch(r"#[0-9a-fA-F]{6}", sc):
                        sc = col
                    if 0 <= s0 < e0 <= raw_len:
                        tg = f"hi_{idx}"
                        ent.tag_configure(tg, background=_mix_hex(sc, C_CARD, 0.24), underline=True)
                        ent.tag_add(tg, f"1.{s0}", f"1.{e0}")
                except Exception:
                    pass

        _cmd_preview_fn = apply_prev

        def on_change(_e=None):
            raw_all = ent.get("1.0", "end-1c")
            if "\n" in raw_all or "\r" in raw_all:
                clean = raw_all.replace("\r", " ").replace("\n", " ")
                ent.delete("1.0", "end")
                ent.insert("1.0", clean)
                raw_all = clean
            if raw_all:
                ph.place_forget()
            else:
                ph.place(x=3, rely=0.5, anchor="w")
            if raw_all == last_q[0]:
                return
            last_q[0] = raw_all
            if deb[0] is not None:
                try:
                    root.after_cancel(deb[0])
                except Exception:
                    pass
                deb[0] = None
            if not raw_all.strip():
                apply_prev({"empty": True})
                return
            if help_open[0]:
                set_help_open(False)
            if not clients:
                apply_prev({"empty": False, "badge": "Offline", "color": "#ff5f7e", "title": "Web 426800 belum terbuka", "sub": "", "ok": False})
                return

            def send_it():
                global _cmd_seq
                deb[0] = None
                if not bar_vis[0]:
                    return
                _cmd_seq += 1
                broadcast({"type": "cmd_preview", "id": _cmd_seq, "q": get_text()})

            deb[0] = root.after(8, send_it)

        def update_caret(reset_blink: bool = False):
            if not noact_mode:
                return
            if reset_blink:
                caret_on[0] = True
                caret_last[0] = time.monotonic()
            if not bar_vis[0] or not focused_now[0] or not caret_on[0]:
                caret.place_forget()
                return
            try:
                ent.see("insert")
                bb = ent.bbox("insert")
                if bb:
                    cx, cy, _cw, ch = bb
                    caret.place(x=max(1, cx), y=max(0, cy + 1), width=2, height=max(14, ch - 2))
                    caret.lift()
                    return
            except Exception:
                pass
            ch_fb = max(16, round(cur_f_ent[0] * 1.35))
            caret.place(x=1, rely=0.5, anchor="w", width=2, height=ch_fb)
            caret.lift()

        def set_typing(on: bool):
            global _cmd_typing
            on = bool(on)
            focused_now[0] = on
            _cmd_typing = on if noact_mode else False
            if not on:
                _cmd_key_q.clear()
                caret.place_forget()
            else:
                if not noact_mode:
                    try:
                        ent.focus_set()
                    except Exception:
                        pass
                else:
                    root.after_idle(lambda: update_caret(True))
            sync_pin_ui()

        def _del_sel() -> bool:
            try:
                s0, s1 = ent.index("sel.first"), ent.index("sel.last")
                ent.delete(s0, s1)
                return True
            except Exception:
                return False

        def handle_hook_key(raw_name: str, ctrl: bool, shift: bool):
            if not bar_vis[0] or not focused_now[0]:
                return
            nm = (raw_name or "").lower()
            if ctrl:
                if nm == "a":
                    ent.tag_remove("sel", "1.0", "end")
                    ent.tag_add("sel", "1.0", "end-1c")
                    ent.mark_set("insert", "end-1c")
                elif nm in ("c", "x"):
                    try:
                        txt = ent.get("sel.first", "sel.last")
                        root.clipboard_clear()
                        root.clipboard_append(txt)
                        if nm == "x":
                            ent.delete("sel.first", "sel.last")
                            on_change()
                    except Exception:
                        pass
                elif nm == "v":
                    try:
                        raw_clip = str(root.clipboard_get() or "")
                        if paste_bot_reply(raw_clip):
                            return
                        clip = raw_clip.replace("\r", " ").replace("\n", " ")
                        if clip:
                            _del_sel()
                            ent.insert("insert", clip)
                            on_change()
                    except Exception:
                        pass
                elif nm == "z":
                    try:
                        ent.edit_undo()
                        on_change()
                    except Exception:
                        pass
                elif nm == "backspace":
                    if not _del_sel():
                        cur = ent.get("1.0", "insert")
                        m = re.search(r"(?:\S+\s*|\s+)$", cur)
                        if m:
                            ent.delete(f"1.{m.start()}", "insert")
                    on_change()
                elif nm == "delete":
                    if not _del_sel():
                        cur = ent.get("insert", "end-1c")
                        m = re.match(r"(?:\s*\S+|\s+)", cur)
                        if m:
                            ent.delete("insert", f"insert+{m.end()}c")
                    on_change()
                elif nm in ("left", "right"):
                    ent.tag_remove("sel", "1.0", "end")
                    if nm == "left":
                        cur = ent.get("1.0", "insert")
                        m = re.search(r"(?:\S+\s*|\s+)$", cur)
                        ent.mark_set("insert", f"1.{m.start()}" if m else "1.0")
                    else:
                        cur = ent.get("insert", "end-1c")
                        m = re.match(r"(?:\s*\S+|\s+)", cur)
                        if m:
                            ent.mark_set("insert", f"insert+{m.end()}c")
                update_caret(True)
                return

            if nm == "esc":
                on_escape()
                return
            if nm == "enter":
                on_enter()
                return
            if nm == "backspace":
                if not _del_sel() and ent.compare("insert", ">", "1.0"):
                    ent.delete("insert-1c", "insert")
                on_change()
                update_caret(True)
                return
            if nm == "delete":
                if not _del_sel() and ent.compare("insert", "<", "end-1c"):
                    ent.delete("insert", "insert+1c")
                on_change()
                update_caret(True)
                return
            if nm in ("left", "right", "home", "end"):
                old_ins = ent.index("insert")
                if shift:
                    try:
                        s0, s1 = ent.index("sel.first"), ent.index("sel.last")
                        anc = s1 if ent.compare(old_ins, "==", s0) else s0
                    except Exception:
                        anc = old_ins
                else:
                    ent.tag_remove("sel", "1.0", "end")
                    anc = None
                if nm == "left" and ent.compare("insert", ">", "1.0"):
                    ent.mark_set("insert", "insert-1c")
                elif nm == "right" and ent.compare("insert", "<", "end-1c"):
                    ent.mark_set("insert", "insert+1c")
                elif nm == "home":
                    ent.mark_set("insert", "1.0")
                elif nm == "end":
                    ent.mark_set("insert", "end-1c")
                if shift and anc is not None:
                    new_ins = ent.index("insert")
                    ent.tag_remove("sel", "1.0", "end")
                    if ent.compare(anc, "<", new_ins):
                        ent.tag_add("sel", anc, new_ins)
                    elif ent.compare(new_ins, "<", anc):
                        ent.tag_add("sel", new_ins, anc)
                update_caret(True)
                return
            if nm in ("up", "down", "page up", "page down"):
                return
            ch = " " if nm == "space" else (raw_name if len(raw_name) == 1 else "")
            if ch:
                _del_sel()
                ent.insert("insert", ch)
                on_change()
                update_caret(True)

        def apply_bar_hide():
            if os.name != "nt":
                return
            try:
                import ctypes
                u32 = ctypes.windll.user32
                hwnd = int(root.winfo_id())
                par = int(u32.GetParent(hwnd) or 0)
                th = par or hwnd
                bar_top_hwnd[0] = th
                _cmd_own_hwnds.add(hwnd)
                if par:
                    _cmd_own_hwnds.add(par)
                if noact_mode:
                    ex = u32.GetWindowLongW(th, -20)
                    u32.SetWindowLongW(th, -20, ex | 0x08000000 | 0x00000080)
                if not bar_styled[0]:
                    try:
                        val = ctypes.c_int(3)
                        ctypes.windll.dwmapi.DwmSetWindowAttribute(th, 33, ctypes.byref(val), ctypes.sizeof(val))
                    except Exception:
                        pass
                    bar_styled[0] = True
                _set_capture_hide(th, HIDE_CAPTURE)
            except Exception:
                pass

        def grab_focus():
            try:
                root.attributes("-topmost", True)
                apply_bar_hide()
                if noact_mode:
                    if bar_top_hwnd[0]:
                        import ctypes
                        ctypes.windll.user32.SetWindowPos(bar_top_hwnd[0], -1, 0, 0, 0, 0, 0x0010 | 0x0002 | 0x0001)
                    ent.mark_set("insert", "end-1c")
                    set_typing(True)
                    return
                if os.name == "nt" and bar_top_hwnd[0]:
                    _focus_hwnd(bar_top_hwnd[0])
                root.lift()
                root.focus_force()
                ent.focus_force()
                ent.mark_set("insert", "end")
                focused_now[0] = True
                sync_pin_ui()
            except Exception:
                pass

        def hide_bar(back=True):
            global _cmd_open, _cmd_pinned, _cmd_typing, _cmd_want_open, _cmd_want_close, _cmd_want_pin_sync, _cmd_want_focus, _cmd_closed_at
            if deb[0] is not None:
                try:
                    root.after_cancel(deb[0])
                except Exception:
                    pass
                deb[0] = None
            if rsz_st["mode"]:
                finish_resize_preview()
            if help_open[0]:
                help_open[0] = False
                help_h[0] = 0
                help_box.pack_forget()
                help_div.pack_forget()
                sync_help_btn()
                bar_rect[3] = base_h[0]
            _cmd_typing = False
            _cmd_key_q.clear()
            caret.place_forget()
            bar_vis[0] = False
            try:
                root.withdraw()
            except Exception:
                pass
            avoid_note_overlap()
            with _cmd_lock:
                _cmd_open = False
                _cmd_pinned = False
                _cmd_want_open = False
                _cmd_want_close = False
                _cmd_want_pin_sync = False
                _cmd_want_focus = False
                _cmd_inbox.clear()
                _cmd_closed_at = time.monotonic()
            if back and prev_hwnd[0] and prev_hwnd[0] not in _cmd_own_hwnds:
                if not noact_mode:
                    _focus_hwnd(prev_hwnd[0])
                elif os.name == "nt":
                    try:
                        import ctypes
                        if int(ctypes.windll.user32.GetForegroundWindow() or 0) in _cmd_own_hwnds:
                            _focus_hwnd(prev_hwnd[0])
                    except Exception:
                        pass

        def show_bar(open_prev: int):
            global _cmd_open, _cmd_opened_at
            prev_hwnd[0] = open_prev or _find_roblox_hwnd()
            scan_chars.clear()
            scan_chars.update(
                HOTKEYS[k] for k in ("scan", "scan_ban")
                if len(HOTKEYS.get(k, "")) == 1 and not HOTKEYS[k].isalnum() and HOTKEYS[k] != " "
            )
            if CMD_GEOM:
                bw = max(MIN_W, min(MAX_W, int(CMD_GEOM.get("w", 680))))
                bh_cur = max(MIN_H, min(MAX_H, int(CMD_GEOM.get("h", bh))))
                bx = max(8, min(sw - bw - 8, int(CMD_GEOM.get("x", (sw - bw) // 2))))
                by = max(8, min(sh - bh_cur - 8, int(CMD_GEOM.get("y", 42))))
            else:
                bh_cur = bh
                rbx_hwnd = _find_roblox_hwnd()
                rc = _hwnd_rect(rbx_hwnd) if rbx_hwnd else None
                if not rc and prev_hwnd[0]:
                    pexe, ptitle = _hwnd_info(prev_hwnd[0])
                    if pexe not in _BROWSER_EXES and "426800" not in ptitle.lower():
                        cand = _hwnd_rect(prev_hwnd[0])
                        if cand and cand[2] >= 800:
                            rc = cand
                if rc:
                    wl, wt, ww, _wh = rc
                    bw = min(680, max(540, ww - 40))
                    bx = max(12, min(sw - bw - 12, wl + (ww - bw) // 2))
                    by = max(14, min(sh - bh_cur - 16, wt + 42))
                else:
                    bw = min(680, sw - 40)
                    bx, by = (sw - bw) // 2, max(36, int(sh * 0.05))
            if help_open[0]:
                help_open[0] = False
                help_h[0] = 0
                help_box.pack_forget()
                help_div.pack_forget()
                sync_help_btn()
            base_h[0] = bh_cur
            bar_rect[:] = [bx, by, bw, bh_cur]
            apply_bar_scale(bw, bh_cur)
            relayout_hints(bw)

            if deb[0] is not None:
                try:
                    root.after_cancel(deb[0])
                except Exception:
                    pass
                deb[0] = None
            _cmd_key_q.clear()
            ent.delete("1.0", "end")
            for tg in list(ent.tag_names()):
                if tg.startswith("hi_"):
                    ent.tag_delete(tg)
            last_q[0] = ""
            ph.place(x=3, rely=0.5, anchor="w")
            show_hints()

            root.geometry(f"{bw}x{bh_cur}+{bx}+{by}")
            apply_bar_hide()
            root.deiconify()
            if noact_mode and bar_top_hwnd[0]:
                try:
                    import ctypes
                    ctypes.windll.user32.SetWindowPos(bar_top_hwnd[0], -1, bx, by, bw, bh_cur, 0x0010 | 0x0040)
                except Exception:
                    pass

            now = time.monotonic()
            bar_vis[0] = True
            with _cmd_lock:
                _cmd_open = True
                _cmd_opened_at = now
                _cmd_inbox.clear()
            grab_focus()
            avoid_note_overlap()
            t0[0] = now
            was_fg[0] = False
            if os.name == "nt":
                try:
                    import ctypes
                    u32 = ctypes.windll.user32
                    btn_was_down[0] = bool((u32.GetAsyncKeyState(0x01) & 0x8000) or (u32.GetAsyncKeyState(0x02) & 0x8000))
                except Exception:
                    btn_was_down[0] = False
        def return_focus_prev():
            if noact_mode:
                set_typing(False)
                return
            tgt = prev_hwnd[0] or _find_roblox_hwnd()
            if tgt and tgt not in _cmd_own_hwnds:
                _focus_hwnd(tgt)
            focused_now[0] = False
            sync_pin_ui()

        def paste_bot_reply(text):
            if not clients or not re.match(
                r"^\s*\**(?:426800[_ -]DISCORD|CEK\s+(?:KATA|TRAP)\b|CARI\s+(?:SOLVE|TRIGGER)\b|DAFTAR\s+(?:SOLVE|TRIGGER)\b)",
                text, re.I,
            ):
                return False
            if len(text.encode("utf-8")) > 2_000_000:
                broadcast({"type": "toast", "message": "Hasil Discord terlalu besar."})
                return True
            broadcast({"type": "cmd_bot_paste", "text": text})
            hide_bar(False)
            return True

        def on_native_paste(_e):
            try:
                if paste_bot_reply(str(root.clipboard_get() or "")):
                    return "break"
            except tk.TclError:
                pass
            root.after_idle(on_change)

        def on_enter(_e=None):
            q = get_text().strip()
            if q:
                if clients:
                    broadcast({"type": "cmd_exec", "q": q})
                    log("ok", f"Cmd: {q}")
                else:
                    log("w", "Cmd diabaikan: web belum terhubung")
            if is_pinned():
                ent.delete("1.0", "end")
                last_q[0] = ""
                on_change()
                return_focus_prev()
                return "break"
            hide_bar(True)
            return "break"

        def on_escape(_e=None):
            if help_open[0]:
                set_help_open(False, refocus=True)
                return "break"
            if is_pinned():
                if get_text():
                    ent.delete("1.0", "end")
                    on_change()
                    update_caret(True)
                else:
                    return_focus_prev()
                return "break"
            hide_bar(True)
            return "break"

        go_lbl.bind("<Button-1>", on_enter)

        # ---- Drag untuk memposisikan & Resize (tepi kiri/kanan/bawah + sudut kanan-bawah) ----
        MIN_W, MAX_W = 480, max(680, min(sw - 24, 1440))
        MIN_H, MAX_H = 104, max(180, min(sh - 40, 260))
        bar_busy = [False]
        last_scale_h = [0]
        last_font_sig = [None]

        def apply_bar_scale(bw_cur: int, bh_cur: int):
            if bh_cur == last_scale_h[0]:
                return
            last_scale_h[0] = bh_cur
            th_new = max(54, round(bh_cur * 0.54))
            bh_new = max(44, bh_cur - th_new - 3)
            top.configure(height=th_new)
            bot.configure(height=bh_new)
            s = max(0.92, min(1.85, bh_cur / 113.0))
            step = max(0, min(6, round((s - 1.0) * 7.5)))
            f_ent = 13 + step
            f_pr = 19 + round(step * 1.2)
            f_gr = 12 + round(step * 0.65)
            f_sm = 9 + round(step * 0.55)
            f_md = 10 + round(step * 0.6)
            sig = (f_ent, f_pr, f_gr, f_sm, f_md)
            if sig == last_font_sig[0]:
                return
            last_font_sig[0] = sig
            cur_f_sm[0] = f_sm
            cur_f_ent[0] = f_ent
            font_k_meas.configure(size=f_sm)
            font_t_meas.configure(size=f_sm)
            font_enter_meas.configure(size=f_sm)
            font_title_meas.configure(size=f_md)
            ent.configure(font=(f_reg, f_ent))
            ph.configure(font=(f_reg, f_ent))
            prompt.configure(font=(f_med, f_pr))
            prompt.pack_configure(pady=(0, max(2, round(4 * (f_pr / 19.0)))))
            drag_grip.configure(font=(f_reg, f_gr))
            help_btn.configure(font=(f_semi, f_sm))
            badge.configure(font=(f_semi, f_sm))
            go_lbl.configure(font=(f_med, f_sm))
            lbl_t.configure(font=(f_med, f_md))
            lbl_s.configure(font=(f_reg, f_sm))
            for w in hint_kbs:
                w.configure(font=(f_semi, f_sm))
            for w in hint_txs:
                w.configure(font=(f_reg, f_sm))
            relayout_hints(bw_cur)
            if noact_mode and bar_vis[0] and focused_now[0]:
                root.after_idle(lambda: update_caret(False))

        def persist_cmd_geom():
            global CMD_GEOM
            CMD_GEOM = {"x": int(bar_rect[0]), "y": int(bar_rect[1]), "w": int(bar_rect[2]), "h": int(base_h[0])}
            try:
                save_config()
            except Exception:
                pass

        drag_st = {"x": 0, "y": 0, "moved": False}
        drag_pend = [None]
        drag_job = [None]

        def flush_drag():
            drag_job[0] = None
            pt = drag_pend[0]
            drag_pend[0] = None
            if pt is None:
                return
            nx, ny = pt
            bw_c, bh_c = bar_rect[2], bar_rect[3]
            if nx != bar_rect[0] or ny != bar_rect[1]:
                bar_rect[0], bar_rect[1] = nx, ny
                drag_st["moved"] = True
                root.geometry(f"{bw_c}x{bh_c}+{nx}+{ny}")
                avoid_note_overlap()

        def start_bar_drag(e):
            bar_busy[0] = True
            drag_st["x"] = e.x_root - bar_rect[0]
            drag_st["y"] = e.y_root - bar_rect[1]
            drag_st["moved"] = False

        def do_bar_drag(e):
            if not bar_busy[0]:
                return
            bw_c, bh_c = bar_rect[2], bar_rect[3]
            nx = max(8, min(sw - bw_c - 8, e.x_root - drag_st["x"]))
            ny = max(8, min(sh - bh_c - 8, e.y_root - drag_st["y"]))
            drag_pend[0] = (nx, ny)
            if drag_job[0] is None:
                drag_job[0] = root.after_idle(flush_drag)

        def end_bar_drag(_e=None):
            if drag_job[0] is not None:
                try:
                    root.after_cancel(drag_job[0])
                except Exception:
                    pass
                drag_job[0] = None
            if drag_pend[0] is not None:
                flush_drag()
            bar_busy[0] = False
            btn_was_down[0] = False
            if drag_st["moved"]:
                persist_cmd_geom()
            set_typing(True)

        def reset_bar_geom(_e=None):
            global CMD_GEOM
            CMD_GEOM = None
            try:
                save_config()
            except Exception:
                pass
            if help_open[0]:
                set_help_open(False)
            bw_d = min(680, sw - 40)
            bh_d = 113
            rbx_h = _find_roblox_hwnd()
            rc_d = _hwnd_rect(rbx_h) if rbx_h else None
            if rc_d:
                wl, wt, ww, _wh = rc_d
                bw_d = min(680, max(540, ww - 40))
                bx_d = max(12, min(sw - bw_d - 12, wl + (ww - bw_d) // 2))
                by_d = max(14, min(sh - bh_d - 16, wt + 42))
            else:
                bx_d, by_d = (sw - bw_d) // 2, max(36, int(sh * 0.05))
            base_h[0] = bh_d
            bar_rect[:] = [bx_d, by_d, bw_d, bh_d]
            apply_bar_scale(bw_d, bh_d)
            relayout_hints(bw_d)
            root.geometry(f"{bw_d}x{bh_d}+{bx_d}+{by_d}")
            avoid_note_overlap()
            set_typing(True)

        drag_grip.bind("<Double-Button-1>", reset_bar_geom)
        for w in (top, top_in, drag_grip, prompt, bot, hints, hints_row, prev, lbl_t, lbl_s, badge):
            w.bind("<ButtonPress-1>", start_bar_drag)
            w.bind("<B1-Motion>", do_bar_drag)
            w.bind("<ButtonRelease-1>", end_bar_drag)

        rsz_st = {"mode": "", "rx": 0, "ry": 0, "x": 0, "y": 0, "w": 0, "h": 0}
        rsz_pend = [None]
        rsz_job = [None]
        rsz_outline = []
        for _ in range(4):
            edge = tk.Toplevel(root, bg=C_MUTE, bd=0, highlightthickness=0, takefocus=False)
            edge.withdraw()
            edge.overrideredirect(True)
            edge.attributes("-topmost", True)
            rsz_outline.append(edge)

        def render_resize_preview():
            rsz_job[0] = None
            if rsz_pend[0] is None:
                return
            nx, ny, nw_c, nh_c = rsz_pend[0]
            height = nh_c + bar_rect[3] - base_h[0]
            edges = ((nx, ny, nw_c, 1), (nx, ny + height - 1, nw_c, 1),
                     (nx, ny + 1, 1, height - 2), (nx + nw_c - 1, ny + 1, 1, height - 2))
            for edge, (x, y, width, edge_height) in zip(rsz_outline, edges):
                edge.geometry(f"{width}x{edge_height}+{x}+{y}")
                if edge.state() == "withdrawn":
                    if os.name == "nt":
                        import ctypes
                        u32 = ctypes.windll.user32
                        hwnd = int(edge.winfo_id())
                        wrapper = int(edge.wm_frame(), 0) or hwnd
                        style = u32.GetWindowLongW(wrapper, -20)
                        # Keep the outline out of focus, click handling, and the taskbar.
                        u32.SetWindowLongW(wrapper, -20, style | 0x08000000 | 0x00000020 | 0x00000080)
                        _set_capture_hide(wrapper, HIDE_CAPTURE)
                    edge.deiconify()

        def finish_resize_preview():
            if rsz_job[0] is not None:
                root.after_cancel(rsz_job[0])
                rsz_job[0] = None
            target = rsz_pend[0]
            rsz_pend[0] = None
            rsz_st["mode"] = ""
            bar_busy[0] = False
            btn_was_down[0] = False
            for edge in rsz_outline:
                edge.withdraw()
            return target

        def start_resize(mode: str, e):
            bar_busy[0] = True
            rsz_st.update(mode=mode, rx=e.x_root, ry=e.y_root, x=bar_rect[0], y=bar_rect[1], w=bar_rect[2], h=base_h[0])

        def do_resize(e):
            if not bar_busy[0] or not rsz_st["mode"]:
                return
            dx = e.x_root - rsz_st["rx"]
            dy = e.y_root - rsz_st["ry"]
            nx, ny, nw_c, nh_c = rsz_st["x"], rsz_st["y"], rsz_st["w"], rsz_st["h"]
            m = rsz_st["mode"]
            if "r" in m:
                nw_c = max(MIN_W, min(MAX_W, min(sw - nx - 8, rsz_st["w"] + dx)))
            if "l" in m:
                right = rsz_st["x"] + rsz_st["w"]
                nw_c = max(MIN_W, min(MAX_W, min(right - 8, rsz_st["w"] - dx)))
                nx = right - nw_c
            if "b" in m:
                max_bh = MAX_H
                if help_open[0]:
                    max_bh = min(MAX_H, max(MIN_H, sh - ny - help_h[0] - 12))
                nh_c = max(MIN_H, min(max_bh, min(sh - ny - 8, rsz_st["h"] + dy)))
            rsz_pend[0] = (nx, ny, nw_c, nh_c)
            if rsz_job[0] is None:
                rsz_job[0] = root.after(16, render_resize_preview)

        def end_resize(e=None):
            if not rsz_st["mode"]:
                return
            if e is not None:
                do_resize(e)
            target = finish_resize_preview()
            if target is not None and target != (*bar_rect[:3], base_h[0]):
                nx, ny, nw_c, nh_c = target
                base_h[0] = nh_c
                bar_rect[:3] = [nx, ny, nw_c]
                apply_bar_scale(nw_c, nh_c)
                relayout_hints(nw_c)
                relayout_preview()
                if help_open[0]:
                    rebuild_help(nw_c)
                    help_box.update_idletasks()
                    req_h = help_grid.winfo_reqheight() + 8
                    help_h[0] = min(max(req_h, calc_help_height(help_cols[0], cur_f_sm[0])), max(160, sh - base_h[0] - 24))
                apply_bar_geometry()
                avoid_note_overlap()
                persist_cmd_geom()
            else:
                apply_bar_geometry()
            set_typing(True)

        rsz_rt = tk.Frame(top, bg=C_CARD, cursor="size_we", bd=0, highlightthickness=0)
        rsz_rt.place(relx=1.0, rely=0.0, anchor="ne", width=6, relheight=1.0)
        rsz_rt.lift()
        rsz_lt = tk.Frame(top, bg=C_CARD, cursor="size_we", bd=0, highlightthickness=0)
        rsz_lt.place(relx=0.0, rely=0.0, anchor="nw", width=6, relheight=1.0)
        rsz_rb = tk.Frame(bot, bg=C_BG, cursor="size_we", bd=0, highlightthickness=0)
        rsz_rb.place(relx=1.0, rely=0.0, anchor="ne", width=6, relheight=1.0)
        rsz_lb = tk.Frame(bot, bg=C_BG, cursor="size_we", bd=0, highlightthickness=0)
        rsz_lb.place(relx=0.0, rely=0.0, anchor="nw", width=6, relheight=1.0)
        rsz_rh = tk.Frame(help_box, bg="#07080b", cursor="size_we", bd=0, highlightthickness=0)
        rsz_rh.place(relx=1.0, rely=0.0, anchor="ne", width=3, relheight=1.0)
        rsz_lh = tk.Frame(help_box, bg="#07080b", cursor="size_we", bd=0, highlightthickness=0)
        rsz_lh.place(relx=0.0, rely=0.0, anchor="nw", width=3, relheight=1.0)
        rsz_b = tk.Frame(box, bg=C_BG, cursor="size_ns", bd=0, highlightthickness=0)
        rsz_b.place(relx=0.0, rely=1.0, anchor="sw", relwidth=1.0, height=5)
        rsz_br = tk.Label(box, text="◢", bg=C_BG, fg=_mix_hex(C_MUTE, C_BG, 0.55), font=(f_reg, 8), cursor="size_nw_se", bd=0, padx=0, pady=0)
        rsz_br.place(relx=1.0, rely=1.0, anchor="se", width=14, height=14)
        rsz_br.bind("<Enter>", lambda _e: rsz_br.configure(fg=C_OK))
        rsz_br.bind("<Leave>", lambda _e: rsz_br.configure(fg=_mix_hex(C_MUTE, C_BG, 0.55)))

        for w, mode in ((rsz_rt, "r"), (rsz_rb, "r"), (rsz_rh, "r"), (rsz_lt, "l"), (rsz_lb, "l"), (rsz_lh, "l"), (rsz_b, "b"), (rsz_br, "rb")):
            w.bind("<ButtonPress-1>", lambda e, m=mode: start_resize(m, e))
            w.bind("<B1-Motion>", do_resize)
            w.bind("<ButtonRelease-1>", end_resize)

        if noact_mode:
            def on_ent_click(e):
                try:
                    idx = ent.index(f"@{e.x},{e.y}")
                    ent.tag_remove("sel", "1.0", "end")
                    ent.mark_set("insert", idx)
                    ent_sel_anchor[0] = idx
                except Exception:
                    pass
                set_typing(True)
                update_caret(True)
                return "break"

            def on_ent_drag(e):
                try:
                    idx = ent.index(f"@{e.x},{e.y}")
                    ent.mark_set("insert", idx)
                    ent.tag_remove("sel", "1.0", "end")
                    anc = ent_sel_anchor[0]
                    if ent.compare(anc, "<", idx):
                        ent.tag_add("sel", anc, idx)
                    elif ent.compare(idx, "<", anc):
                        ent.tag_add("sel", idx, anc)
                except Exception:
                    pass
                update_caret(True)
                return "break"

            def on_ent_dbl(_e):
                try:
                    ent.tag_remove("sel", "1.0", "end")
                    ent.tag_add("sel", "1.0", "end-1c")
                    ent.mark_set("insert", "end-1c")
                except Exception:
                    pass
                set_typing(True)
                update_caret(True)
                return "break"

            ent.bind("<Button-1>", on_ent_click)
            ent.bind("<B1-Motion>", on_ent_drag)
            ent.bind("<Double-Button-1>", on_ent_dbl)

        def on_key(e):
            if e.char and e.char.lower() in scan_chars and not (e.state & 0x4):
                return "break"
            root.after_idle(on_change)

        ent.bind("<KeyPress>", on_key)
        ent.bind("<KeyRelease>", on_change)
        ent.bind("<<Paste>>", on_native_paste)
        ent.bind("<Return>", on_enter)
        ent.bind("<KP_Enter>", on_enter)
        ent.bind("<Tab>", lambda _e: "break")
        ent.bind("<Escape>", on_escape)
        root.bind("<Escape>", on_escape)

        if os.name != "nt":
            def on_blur(_e=None):
                if not bar_vis[0] or time.monotonic() - t0[0] < 0.25 or is_pinned():
                    return
                try:
                    if root.focus_get() is None:
                        hide_bar(False)
                except Exception:
                    pass
            root.bind("<FocusOut>", on_blur)

        # ---- Kartu Catatan Match Persisten (Toplevel di thread Tk yang sama) ----
        note_win = tk.Toplevel(root)
        note_win.withdraw()
        note_win.overrideredirect(True)
        note_win.attributes("-topmost", True)
        try:
            note_win.attributes("-alpha", 0.94)
        except Exception:
            pass
        note_win.configure(bg=_mix_hex(C_NOTE, C_LINE, 0.48))

        nw = 296
        note_vis = [False]
        note_xy = [max(12, sw - nw - 24), 56]
        note_anchor_xy = [note_xy[0], note_xy[1]]
        note_cur_h = [96]
        note_styled = [False]

        nbox = tk.Frame(note_win, bg=C_CARD, bd=0, highlightthickness=0)
        nbox.pack(fill="both", expand=True, padx=1, pady=1)

        nhdr = tk.Frame(nbox, bg=C_BG, height=30, cursor="fleur")
        nhdr.pack(fill="x")
        nhdr.pack_propagate(False)

        nttl = tk.Label(nhdr, text="Note", bg=C_BG, fg=C_NOTE, font=(f_semi, 9), padx=10, cursor="fleur")
        nttl.pack(side="left")
        ncnt = tk.Label(nhdr, text="", bg=C_BG, fg=C_MUTE, font=(f_reg, 8), cursor="fleur")
        ncnt.pack(side="left")

        def hide_note(by_user=False):
            global _note_open, _note_dirty, _note_want_open, _note_want_close
            note_vis[0] = False
            try:
                note_win.withdraw()
            except Exception:
                pass
            with _note_lock:
                _note_open = False
                _note_dirty = False
                _note_want_open = False
                _note_want_close = False
            if by_user and clients:
                broadcast({"type": "match_notes_closed"})

        nxbtn = tk.Label(nhdr, text="×", bg=C_BG, fg=C_MUTE, font=(f_semi, 12), padx=10, pady=0, cursor="hand2")
        nxbtn.pack(side="right")
        nxbtn.bind("<Button-1>", lambda _e: hide_note(True))
        nxbtn.bind("<Enter>", lambda _e: nxbtn.configure(fg="#ff5f7e"))
        nxbtn.bind("<Leave>", lambda _e: nxbtn.configure(fg=C_MUTE))

        tk.Frame(nbox, bg=C_LINE, height=1).pack(fill="x")
        nbody = tk.Frame(nbox, bg=C_CARD, padx=10, pady=8)
        nbody.pack(fill="both", expand=True)

        ndrag = {"x": 0, "y": 0}

        def start_ndrag(e):
            ndrag["x"] = e.x_root - note_win.winfo_x()
            ndrag["y"] = e.y_root - note_win.winfo_y()

        def _rects_hit(ax, ay, aw, ah, bx, by, bw_r, bh_r, pad=10):
            return not (ax + aw + pad <= bx or bx + bw_r + pad <= ax or ay + ah + pad <= by or by + bh_r + pad <= ay)

        def _rect_area(ax, ay, aw, ah, bx, by, bw_r, bh_r):
            ox = max(0, min(ax + aw, bx + bw_r) - max(ax, bx))
            oy = max(0, min(ay + ah, by + bh_r) - max(ay, by))
            return ox * oy

        def avoid_note_overlap():
            if not note_vis[0]:
                return
            nh = max(60, int(note_cur_h[0]))
            ax = max(8, min(sw - nw - 8, int(note_anchor_xy[0])))
            ay = max(8, min(sh - nh - 8, int(note_anchor_xy[1])))
            if not bar_vis[0]:
                if note_xy[0] != ax or note_xy[1] != ay:
                    note_xy[0], note_xy[1] = ax, ay
                    note_win.geometry(f"{nw}x{nh}+{ax}+{ay}")
                return
            bx, by, bw_r, bh_r = bar_rect
            if not _rects_hit(ax, ay, nw, nh, bx, by, bw_r, bh_r, pad=10):
                if note_xy[0] != ax or note_xy[1] != ay:
                    note_xy[0], note_xy[1] = ax, ay
                    note_win.geometry(f"{nw}x{nh}+{ax}+{ay}")
                return
            gap = 12
            raw_cands = [
                (max(8, min(sw - nw - 8, ax)), by + bh_r + gap),                      # bawah
                (bx - nw - gap, max(8, min(sh - nh - 8, ay))),                        # kiri
                (bx + bw_r + gap, max(8, min(sh - nh - 8, ay))),                      # kanan
                (max(8, min(sw - nw - 8, ax)), by - nh - gap),                        # atas
                (bx - nw - gap, by + bh_r + gap),                                     # kiri-bawah
                (bx + bw_r + gap, by + bh_r + gap),                                   # kanan-bawah
                (8, sh - nh - 8),
                (sw - nw - 8, sh - nh - 8),
                (8, 8),
                (sw - nw - 8, 8),
            ]
            valid = []
            for cx, cy in raw_cands:
                cx, cy = int(cx), int(cy)
                if 8 <= cx <= sw - nw - 8 and 8 <= cy <= sh - nh - 8:
                    if not _rects_hit(cx, cy, nw, nh, bx, by, bw_r, bh_r, pad=6):
                        dist = (cx - ax) ** 2 + (cy - ay) ** 2
                        valid.append((dist, cx, cy))
            if valid:
                valid.sort(key=lambda t: t[0])
                tx, ty = valid[0][1], valid[0][2]
            else:
                corners = [(8, sh - nh - 8), (sw - nw - 8, sh - nh - 8), (8, 8), (sw - nw - 8, 8)]
                corners.sort(key=lambda pt: (_rect_area(pt[0], pt[1], nw, nh, bx, by, bw_r, bh_r), (pt[0] - ax) ** 2 + (pt[1] - ay) ** 2))
                tx, ty = corners[0]
            if note_xy[0] != tx or note_xy[1] != ty:
                note_xy[0], note_xy[1] = tx, ty
                note_win.geometry(f"{nw}x{nh}+{tx}+{ty}")

        def do_ndrag(e):
            global _note_pos
            nh = max(60, int(note_cur_h[0]))
            px = max(8, min(sw - nw - 8, e.x_root - ndrag["x"]))
            py = max(8, min(sh - nh - 8, e.y_root - ndrag["y"]))
            note_win.geometry(f"+{px}+{py}")
            note_xy[0], note_xy[1] = px, py
            note_anchor_xy[0], note_anchor_xy[1] = px, py
            with _note_lock:
                _note_pos = (px, py)

        for w in (nhdr, nttl, ncnt):
            w.bind("<ButtonPress-1>", start_ndrag)
            w.bind("<B1-Motion>", do_ndrag)

        def apply_note_styles():
            if os.name != "nt":
                return
            try:
                import ctypes
                u32 = ctypes.windll.user32
                note_win.update_idletasks()
                hwnd = int(note_win.winfo_id())
                th = int(u32.GetParent(hwnd) or 0) or hwnd
                GWL_EXSTYLE = -20
                ex = u32.GetWindowLongW(th, GWL_EXSTYLE)
                u32.SetWindowLongW(th, GWL_EXSTYLE, ex | 0x08000000 | 0x00000080)
                if not note_styled[0]:
                    try:
                        val = ctypes.c_int(3)
                        ctypes.windll.dwmapi.DwmSetWindowAttribute(th, 33, ctypes.byref(val), ctypes.sizeof(val))
                    except Exception:
                        pass
                    note_styled[0] = True
                _set_capture_hide(th, HIDE_CAPTURE)
                u32.SetWindowPos(th, -1, 0, 0, 0, 0, 0x0010 | 0x0002 | 0x0001)
            except Exception:
                pass

        def render_notes():
            with _note_lock:
                items = list(_note_items)
                sp = _note_pos
            for child in nbody.winfo_children():
                child.destroy()
            shown = items[-8:]
            ncnt.configure(text=f"({len(items)})" if len(items) > 1 else "")
            for idx, txt in enumerate(shown):
                if idx > 0:
                    tk.Frame(nbody, bg=_mix_hex(C_LINE, C_CARD, 0.7), height=1).pack(fill="x", pady=5)
                row = tk.Frame(nbody, bg=C_CARD)
                row.pack(fill="x")
                if len(shown) > 1:
                    tk.Label(row, text="•", bg=C_CARD, fg=C_NOTE, font=(f_semi, 9), anchor="nw", padx=0).pack(side="left", padx=(0, 6), anchor="n")
                tk.Label(
                    row, text=txt, bg=C_CARD, fg=C_TEXT, font=(f_reg, 9),
                    justify="left", anchor="w", wraplength=nw - (36 if len(shown) > 1 else 24),
                ).pack(side="left", fill="x", expand=True)
            note_win.update_idletasks()
            nh = min(max(66, nbox.winfo_reqheight() + 2), max(220, int(sh * 0.45)))
            note_cur_h[0] = nh
            if sp:
                note_anchor_xy[0] = max(8, min(sw - nw - 8, int(sp[0])))
                note_anchor_xy[1] = max(8, min(sh - nh - 8, int(sp[1])))
            note_xy[0] = max(8, min(sw - nw - 8, note_anchor_xy[0]))
            note_xy[1] = max(8, min(sh - nh - 8, note_anchor_xy[1]))
            note_win.geometry(f"{nw}x{nh}+{note_xy[0]}+{note_xy[1]}")
            if note_vis[0]:
                avoid_note_overlap()

        def show_note():
            global _note_open, _note_dirty, _note_want_open, _note_want_close
            with _note_lock:
                if not _note_items:
                    _note_want_open = False
                    return
                sp = _note_pos
            if sp:
                note_anchor_xy[0] = max(8, min(sw - nw - 8, int(sp[0])))
                note_anchor_xy[1] = max(8, min(sh - 80, int(sp[1])))
            else:
                rbx = _find_roblox_hwnd()
                rc = _hwnd_rect(rbx) if rbx else None
                if rc:
                    wl, wt, ww, _wh = rc
                    note_anchor_xy[0] = max(12, min(sw - nw - 12, wl + ww - nw - 16))
                    note_anchor_xy[1] = max(14, min(sh - 120, wt + 42))
                else:
                    note_anchor_xy[0] = max(12, sw - nw - 24)
                    note_anchor_xy[1] = 56
            note_xy[0], note_xy[1] = note_anchor_xy[0], note_anchor_xy[1]
            render_notes()
            apply_note_styles()
            note_win.deiconify()
            apply_note_styles()
            note_vis[0] = True
            avoid_note_overlap()
            with _note_lock:
                _note_open = True
                _note_want_open = False
                _note_want_close = False
                _note_dirty = False

        # Panaskan jendela & style sekali di awal agar show pertama juga instan
        root.update_idletasks()
        apply_bar_hide()
        apply_note_styles()
        root._ui_ctl = {
            "bar_rect": bar_rect, "base_h": base_h, "help_open": help_open, "help_cols": help_cols,
            "note_xy": note_xy, "note_anchor_xy": note_anchor_xy, "note_cur_h": note_cur_h, "note_vis": note_vis,
            "bar_vis": bar_vis, "nw": nw, "set_help_open": set_help_open, "avoid_note_overlap": avoid_note_overlap,
            "relayout_hints": relayout_hints, "rebuild_help": rebuild_help, "apply_bar_geometry": apply_bar_geometry,
            "hint_entries": hint_entries, "top": top, "nttl": nttl,
            "get_text": get_text, "noact_mode": noact_mode, "focused_now": focused_now,
            "bar_top_hwnd": bar_top_hwnd,
        }
        _ui_ready.set()

        u32_ref = None
        POINT_cls = None
        if os.name == "nt":
            import ctypes
            u32_ref = ctypes.windll.user32

            class _POINT(ctypes.Structure):
                _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

            POINT_cls = _POINT

        last_outside = [0.0]

        def tick():
            global _cmd_want_open, _cmd_want_close, _cmd_want_pin_sync, _cmd_want_focus, _cmd_open_prev_hwnd
            global _note_want_open, _note_want_close, _note_dirty, _ui_want_hide_sync
            if _ui_want_hide_sync:
                _ui_want_hide_sync = False
                apply_bar_hide()
                apply_note_styles()
            # 1) Command Palette events
            if _cmd_want_open or _cmd_want_close or _cmd_want_pin_sync or _cmd_want_focus or _cmd_inbox:
                want_o = want_c = want_p = want_f = False
                open_prev = 0
                msgs = []
                with _cmd_lock:
                    if _cmd_want_close:
                        want_c = True
                        _cmd_want_close = False
                        _cmd_want_open = False
                    elif _cmd_want_open:
                        want_o = True
                        open_prev = _cmd_open_prev_hwnd
                        _cmd_want_open = False
                    if _cmd_want_pin_sync:
                        want_p = True
                        _cmd_want_pin_sync = False
                    if _cmd_want_focus:
                        want_f = True
                        _cmd_want_focus = False
                    if _cmd_inbox:
                        msgs = _cmd_inbox[:]
                        _cmd_inbox.clear()
                if want_c and bar_vis[0]:
                    hide_bar(True)
                elif want_o and not bar_vis[0]:
                    show_bar(open_prev)
                if bar_vis[0]:
                    if want_p:
                        sync_pin_ui()
                    if want_f:
                        if u32_ref is not None:
                            try:
                                fg = int(u32_ref.GetForegroundWindow() or 0)
                                if fg and fg not in _cmd_own_hwnds:
                                    prev_hwnd[0] = fg
                            except Exception:
                                pass
                        grab_focus()
                    for m in msgs:
                        if m.get("id") == _cmd_seq:
                            apply_prev(m)

            # 1b) Proses antrean ketikan dari hook keyboard global + kedip kursor (mode anti-AFK)
            if noact_mode and bar_vis[0]:
                while _cmd_key_q:
                    k_raw, k_ctrl, k_shift = _cmd_key_q.popleft()
                    handle_hook_key(k_raw, k_ctrl, k_shift)
                    if not bar_vis[0]:
                        break
                if bar_vis[0] and focused_now[0]:
                    now_c = time.monotonic()
                    if now_c - caret_last[0] >= 0.52:
                        caret_last[0] = now_c
                        caret_on[0] = not caret_on[0]
                        update_caret(False)

            # 2) Click-outside / focus tracking saat Command Palette terlihat
            if bar_vis[0] and not bar_busy[0] and u32_ref is not None:
                now = time.monotonic()
                if now - t0[0] >= 0.22 and now - last_outside[0] >= 0.035:
                    last_outside[0] = now
                    try:
                        import ctypes
                        pinned = is_pinned()
                        fg = int(u32_ref.GetForegroundWindow() or 0)
                        down = bool((u32_ref.GetAsyncKeyState(0x01) & 0x8000) or (u32_ref.GetAsyncKeyState(0x02) & 0x8000))
                        bx, by, bw, bht = bar_rect
                        if noact_mode:
                            if pinned:
                                if fg and fg not in _cmd_own_hwnds:
                                    prev_hwnd[0] = fg
                                if down and not btn_was_down[0]:
                                    pt = POINT_cls()
                                    if u32_ref.GetCursorPos(ctypes.byref(pt)):
                                        inside = (bx <= pt.x <= bx + bw and by <= pt.y <= by + bht)
                                        if inside and not focused_now[0]:
                                            grab_focus()
                                        elif not inside and focused_now[0]:
                                            set_typing(False)
                                btn_was_down[0] = down
                            else:
                                if prev_hwnd[0] and fg and fg != prev_hwnd[0] and fg not in _cmd_own_hwnds:
                                    hide_bar(False)
                                elif bar_vis[0] and down and not btn_was_down[0]:
                                    pt = POINT_cls()
                                    if u32_ref.GetCursorPos(ctypes.byref(pt)):
                                        if not (bx <= pt.x <= bx + bw and by <= pt.y <= by + bht):
                                            hide_bar(False)
                                btn_was_down[0] = down
                        elif pinned:
                            if _cmd_own_hwnds and fg:
                                if fg in _cmd_own_hwnds:
                                    was_fg[0] = True
                                    if not focused_now[0]:
                                        focused_now[0] = True
                                        sync_pin_ui()
                                else:
                                    prev_hwnd[0] = fg
                                    if focused_now[0]:
                                        focused_now[0] = False
                                        sync_pin_ui()
                            if down and not btn_was_down[0] and not focused_now[0]:
                                pt = POINT_cls()
                                if u32_ref.GetCursorPos(ctypes.byref(pt)):
                                    if bx <= pt.x <= bx + bw and by <= pt.y <= by + bht:
                                        grab_focus()
                            btn_was_down[0] = down
                        else:
                            if _cmd_own_hwnds and fg:
                                if fg in _cmd_own_hwnds:
                                    was_fg[0] = True
                                elif was_fg[0]:
                                    hide_bar(False)
                            if bar_vis[0] and down and not btn_was_down[0]:
                                pt = POINT_cls()
                                if u32_ref.GetCursorPos(ctypes.byref(pt)):
                                    if not (bx <= pt.x <= bx + bw and by <= pt.y <= by + bht):
                                        hide_bar(False)
                            btn_was_down[0] = down
                    except Exception:
                        pass

            # 3) Kartu Catatan Always On Top events
            if _note_want_open or _note_want_close or _note_dirty:
                nw_o = nw_c = nw_d = False
                with _note_lock:
                    if _note_want_close:
                        nw_c = True
                        _note_want_close = False
                        _note_want_open = False
                    elif _note_want_open:
                        nw_o = True
                        _note_want_open = False
                    if _note_dirty:
                        nw_d = True
                        _note_dirty = False
                if nw_c and note_vis[0]:
                    hide_note(False)
                elif nw_o and not note_vis[0]:
                    show_note()
                elif nw_d and note_vis[0]:
                    render_notes()

            root.after(5, tick)

        root.after(5, tick)
        root.mainloop()
    except Exception as e:  # noqa: BLE001
        log("e", f"Overlay UI error: {e}")
    finally:
        _cmd_typing = False
        _cmd_key_q.clear()
        _cmd_preview_fn = None
        _cmd_root = None
        _ui_ready.clear()
        with _ui_lock:
            _ui_started = False
        with _cmd_lock:
            _cmd_open = False
            _cmd_pinned = False
            _cmd_want_open = False
            _cmd_want_close = False
            _cmd_want_pin_sync = False
            _cmd_want_focus = False
            _cmd_closed_at = time.monotonic()
        with _note_lock:
            _note_open = False
            _note_dirty = False
            _note_want_open = False
            _note_want_close = False


# ---------- websocket ----------
def broadcast(msg: dict):
    if loop is None:
        return
    data = json.dumps(msg)
    for ws in list(clients):
        asyncio.run_coroutine_threadsafe(ws.send(data), loop)


CUSTOM = DATA_DIR / "custom_words.txt"
WORDS_FILE = DATA_DIR / "words.txt"
WORDS_BACKUP = DATA_DIR / "words_backup.txt"


def load_custom() -> list[str]:
    """Kata tambahan sesuai urutan ditambahkan (paling baru di akhir file)."""
    if not CUSTOM.exists():
        return []
    seen, out = set(), []
    for w in CUSTOM.read_text(encoding="utf-8").splitlines():
        w = w.strip()
        if w and w not in seen:
            seen.add(w)
            out.append(w)
    return out


def save_custom(words) -> None:
    CUSTOM.write_text("".join(w + "\n" for w in words), encoding="utf-8")


def clean_words(raw: str) -> list[str]:
    """Pisahkan input (spasi/koma/baris baru), simpan hanya a-z minimal 2 huruf."""
    return [w for w in re.split(r"[\s,;]+", raw.lower()) if re.fullmatch(r"[a-z]{2,}", w)]


async def ws_handler(ws):
    global hk_paused, ONLY_ROBLOX, HIDE_CAPTURE, ALWAYS_ON, ALWAYS_ON_PREFIX, _ui_want_hide_sync, _desktop_input_peer
    clients.add(ws)
    log("ok", f"Web Client Terhubung! {_C(90)}(Total client: {len(clients)}){_C(0)}")
    await ws.send(json.dumps({"type": "status", "message": "connected"}))
    await ws.send(json.dumps({"type": "custom_words", "words": load_custom()}))
    await ws.send(json.dumps({"type": "hotkeys", "ok": True, **HOTKEYS}))
    await ws.send(json.dumps({"type": "ban_area", "set": bool(ban_region)}))
    await ws.send(json.dumps(areas_payload()))
    await ws.send(json.dumps({"type": "version", "version": BRIDGE_VERSION, "updatable": UPDATABLE and not _updated}))
    await ws.send(json.dumps({"type": "bridge_opts", "only_roblox": ONLY_ROBLOX, "hide_capture": HIDE_CAPTURE, "always_on": ALWAYS_ON, "always_on_prefix": ALWAYS_ON_PREFIX}))
    if _ao_engine is not None:
        await ws.send(json.dumps({"type": "always_on_state", "enabled": _ao_engine.enabled, "auto_prefix": _ao_engine.auto_prefix, "owner": _ao_engine._cur_owner, "last_word": _ao_engine._cur_last_word, "need_dict": len(_ao_engine.dictionary.words) == 0}))
    try:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("type") == "ocr_display_timing":
                scan_id, elapsed = msg.get("scan_id"), msg.get("elapsed_ms")
                if type(scan_id) is int and type(elapsed) is int and 0 <= elapsed <= 30000:
                    log("i", f"OCR #{scan_id}: browser result to paint={elapsed} ms")
            elif msg.get("type") == "set_dictionary":
                incoming = {w for w in msg.get("words", []) if isinstance(w, str) and re.fullmatch(r"[a-z]{2,}", w)}
                if not incoming:
                    await ws.send(json.dumps({"type": "toast", "message": "Tidak ada kata valid di file"}))
                    continue
                if WORDS_FILE.exists():
                    WORDS_BACKUP.write_bytes(WORDS_FILE.read_bytes())
                if msg.get("mode") == "merge" and WORDS_FILE.exists():
                    incoming |= {w.strip() for w in WORDS_FILE.read_text(encoding="utf-8").splitlines() if w.strip()}
                WORDS_FILE.write_text("\n".join(sorted(incoming)) + "\n", encoding="utf-8")
                out = json.dumps({"type": "dict_reload", "count": len(incoming)})
                for c in list(clients):
                    await c.send(out)
            elif msg.get("type") == "restore_dictionary":
                if WORDS_BACKUP.exists():
                    WORDS_FILE.write_bytes(WORDS_BACKUP.read_bytes())
                    n = len(WORDS_FILE.read_text(encoding="utf-8").split())
                    out = json.dumps({"type": "dict_reload", "count": n})
                    for c in list(clients):
                        await c.send(out)
                else:
                    await ws.send(json.dumps({"type": "toast", "message": "Belum ada cadangan kamus"}))
            elif msg.get("type") in ("add_words", "remove_word", "edit_custom"):
                # kata tambahan (custom_words.txt): hapus lalu tambah di akhir, urutan penambahan dipertahankan
                words = load_custom()
                if msg["type"] == "add_words":
                    rm, add = [], clean_words(str(msg.get("words", "")))
                elif msg["type"] == "remove_word":
                    rm, add = [str(msg.get("word", ""))], []
                else:
                    rm = [str(w) for w in msg.get("remove", [])]
                    add = clean_words(" ".join(str(w) for w in msg.get("add", [])))
                rms = set(rm)
                words = [w for w in words if w not in rms]
                have = set(words)
                for w in add:
                    if w not in have:
                        words.append(w)
                        have.add(w)
                save_custom(words)
                out = json.dumps({"type": "custom_words", "words": words})
                for c in list(clients):
                    await c.send(out)
            elif msg.get("type") == "edit_base":
                # kamus dasar (words.txt): hapus / tambah / ganti kata. Cadangan satu langkah di words_backup.txt
                if not WORDS_FILE.exists():
                    continue
                base = {w.strip() for w in WORDS_FILE.read_text(encoding="utf-8").splitlines() if w.strip()}
                rm = {str(w) for w in msg.get("remove", [])}
                add = set(clean_words(" ".join(str(w) for w in msg.get("add", []))))
                new = sorted((base - rm) | add)
                if not new:
                    await ws.send(json.dumps({"type": "toast", "message": "Kamus tidak boleh kosong"}))
                    continue
                WORDS_BACKUP.write_bytes(WORDS_FILE.read_bytes())
                WORDS_FILE.write_text("\n".join(new) + "\n", encoding="utf-8")
                out = json.dumps({"type": "dict_reload", "count": len(new), "silent": True})
                for c in list(clients):
                    await c.send(out)
            elif msg.get("type") == "set_hotkeys":
                hk_paused = False
                ok, err = register_hotkeys({k: msg[k] for k in HOTKEYS if isinstance(msg.get(k), str)})
                if ok:
                    save_config()
                    log("ok", f"Shortcut diperbarui: {HOTKEYS}")
                out = json.dumps({"type": "hotkeys", "ok": ok, "error": err, **HOTKEYS})
                for c in list(clients):
                    await c.send(out)
            elif msg.get("type") == "update":
                err = await asyncio.get_running_loop().run_in_executor(None, apply_update, msg)
                if err:
                    await ws.send(json.dumps({"type": "toast", "message": "Pembaruan Bridge: " + err}))
                else:
                    await ws.send(json.dumps({"type": "toast", "message": "Bridge diperbarui, memulai ulang…"}))
                    threading.Timer(1.0, lambda: os._exit(75)).start()      # start.bat menjalankan ulang saat kode keluar 75
            elif msg.get("type") == "pause_hotkeys":
                hk_paused = bool(msg.get("on"))
            elif msg.get("type") == "ocr_deep":
                threading.Thread(target=do_deep, args=(bool(msg.get("silent")), msg.get("scan_id")), daemon=True).start()
            elif msg.get("type") == "scan_ban":
                threading.Thread(target=do_scan_ban, daemon=True).start()
            elif msg.get("type") == "set_region":
                do_set_region(msg)
            elif msg.get("type") == "area_preview" and DESKTOP:
                kind = msg.get("kind")
                if kind in ("scan", "ban", "strikes"):
                    await ws.send(json.dumps({"type": "area_preview", "kind": kind,
                                              "preview": load_area_preview(kind)}))
            elif msg.get("type") == "get_areas":
                await ws.send(json.dumps(areas_payload()))
            elif msg.get("type") == "reselect_ban_region":
                threading.Thread(target=do_reselect_ban, daemon=True).start()
            elif msg.get("type") == "reselect_strikes_region":
                threading.Thread(target=do_reselect_strikes, daemon=True).start()
            elif msg.get("type") == "always_on_reset":
                if _ao_engine is not None:
                    _ao_engine.reset_match()
            elif msg.get("type") == "ao_dict":
                txt = msg.get("text")
                if isinstance(txt, str) and txt:
                    eng = _get_ao_engine()
                    if eng is not None:
                        threading.Thread(target=eng.load_words_text, args=(txt,), daemon=True).start()
            elif msg.get("type") == "desktop_input" and DESKTOP and _desktop_app_hwnd:
                if msg.get("active") is True:
                    _ensure_cmd_key_hook()
                    _desktop_input_peer = ws if _cmd_key_hooked else None
                    if _desktop_input_peer and msg.get("return_focus") is True and _pointer_on_desktop():
                        _, _, pid = _foreground_info()
                        if str(pid) == os.environ.get("WH_DESKTOP_PID", ""):
                            _focus_hwnd(_find_roblox_hwnd())
                elif _desktop_input_peer is ws:
                    _desktop_input_peer = None
            elif msg.get("type") == "set_bridge_opts":
                changed = False
                if "only_roblox" in msg:
                    ONLY_ROBLOX = bool(msg.get("only_roblox"))
                    changed = True
                    log("ok", f"Hanya di Roblox: {'aktif' if ONLY_ROBLOX else 'mati'}")
                if "hide_capture" in msg:
                    HIDE_CAPTURE = bool(msg.get("hide_capture"))
                    changed = True
                    _ui_want_hide_sync = True
                    log("ok", f"Sembunyikan Overlay dari Share Screen: {'aktif' if HIDE_CAPTURE else 'mati'}")
                if "always_on" in msg:
                    ALWAYS_ON = bool(msg.get("always_on"))
                    changed = True
                    log("ok", f"Always-On OCR (Sekunder): {'aktif' if ALWAYS_ON else 'mati'}")
                if "always_on_prefix" in msg:
                    ALWAYS_ON_PREFIX = bool(msg.get("always_on_prefix"))
                    changed = True
                if "always_on" in msg or "always_on_prefix" in msg:
                    eng = _get_ao_engine()
                    if eng is not None:
                        eng.set_options(enabled=ALWAYS_ON, auto_prefix=ALWAYS_ON_PREFIX)
                if changed:
                    save_config()
                out = json.dumps({"type": "bridge_opts", "only_roblox": ONLY_ROBLOX, "hide_capture": HIDE_CAPTURE, "always_on": ALWAYS_ON, "always_on_prefix": ALWAYS_ON_PREFIX})
                for c in list(clients):
                    await c.send(out)
            elif msg.get("type") == "trigger_ocr":
                threading.Thread(target=do_scan, args=(False,), daemon=True).start()
            elif msg.get("type") == "reselect_region":
                threading.Thread(target=do_reselect, daemon=True).start()
            elif msg.get("type") == "cmd_preview_res":
                _cmd_handle_preview(msg)
            elif msg.get("type") == "trigger_cmd":
                _cmd_trigger()
            elif msg.get("type") == "match_notes":
                _note_sync(msg.get("notes") or [], bool(msg.get("show", True)))
    finally:
        if _desktop_input_peer is ws:
            _desktop_input_peer = None
        clients.discard(ws)
        log("w", f"Web Client Terputus {_C(90)}(Total client: {len(clients)}){_C(0)}")
        if not clients:
            hk_paused = False


def start_http():
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(HERE))
    handler.log_message = lambda *a, **k: None  # diam
    socketserver.TCPServer.allow_reuse_address = True
    with socketserver.TCPServer(("127.0.0.1", HTTP_PORT), handler) as httpd:
        httpd.serve_forever()


def authorize_desktop_socket(connection, request):
    offered = [
        token.strip()
        for header in request.headers.get_all("Sec-WebSocket-Protocol")
        for token in header.split(",")
    ]
    if any(re.fullmatch(r"[0-9a-f]{64}", token) and hmac.compare_digest(token, DESKTOP_TOKEN) for token in offered):
        return None
    return connection.respond(HTTPStatus.FORBIDDEN, "Unauthorized desktop Bridge connection")


async def main():
    global loop
    loop = asyncio.get_running_loop()
    if DESKTOP and not re.fullmatch(r"[0-9a-f]{64}", DESKTOP_TOKEN):
        raise RuntimeError("Desktop Bridge token missing")
    options = {"origins": _allowed_origins(), "max_size": None}
    if DESKTOP:
        options.update(process_request=authorize_desktop_socket, subprotocols=["426800"], max_size=4 * 1024 * 1024)
    async with websockets.serve(ws_handler, "127.0.0.1", WS_PORT, **options):
        log("ok", f"Web Bridge Server berjalan di ws://127.0.0.1:{WS_PORT}")
        if SITE_URL:
            log("i", f"Situs     : {SITE_URL}  {_C(90)}(buka di Chrome/Edge){_C(0)}")
        if (HERE / "index.html").exists():
            log("i", f"Web lokal : http://127.0.0.1:{HTTP_PORT}")
        log("i", f"Shortcut  : Scan [{HOTKEYS['scan']}]   Pilih area [{HOTKEYS['region']}]   Scan ban [{HOTKEYS['scan_ban']}]   Area ban [{HOTKEYS['region_ban']}]   Cmd [{HOTKEYS['cmd']}]   Pin [{HOTKEYS['cmd_pin']}]   Fokus [{HOTKEYS['cmd_focus']}]")
        log("i", f"{_C(90)}Biarkan jendela ini terbuka saat bermain. Tutup untuk berhenti.{_C(0)}\n")
        await asyncio.Future()


if __name__ == "__main__":
    banner(BRIDGE_VERSION)
    load_config()
    _ensure_ui()
    log("i", "Memuat model OCR (pertama kali bisa mengunduh, tunggu sebentar)...")
    MODELS = Path(os.environ.get("WH_BRIDGE_MODELS", str(HERE / "models"))) if DESKTOP else DATA_DIR / "models"
    kw = {"model_storage_directory": str(MODELS)} if MODELS.exists() and any(MODELS.glob("*.pth")) else {}
    reader = easyocr.Reader(["en"], gpu=False, verbose=False, **kw)
    if ALWAYS_ON:
        eng = _get_ao_engine()
        if eng is not None:
            eng.set_options(enabled=True, auto_prefix=ALWAYS_ON_PREFIX)
    _init_fast_ocr()
    try:
        _read(np.full((64, 160), 255, np.uint8))  # pemanasan model supaya scan pertama tidak lambat
    except Exception:
        pass
    if (HERE / "index.html").exists():               # versi lokal (folder kerja admin); paket teman hanya berisi Bridge
        threading.Thread(target=start_http, daemon=True).start()
    if "--open" in sys.argv:                         # start.bat: buka web otomatis
        if SITE_URL:
            webbrowser.open(SITE_URL)
        elif (HERE / "index.html").exists():
            webbrowser.open(f"http://127.0.0.1:{HTTP_PORT}")
        else:
            log("w", "Alamat situs belum diisi. Tulis alamatnya di site_url.txt (atau tanya admin).")
    ok, err = register_hotkeys(dict(HOTKEYS))
    if not ok:
        log("w", f"Shortcut dari config tidak valid, pakai bawaan: {err}")
        ok, err = register_hotkeys({"scan": "\\", "region": "'", "scan_ban": "]", "region_ban": "[", "cmd": "ctrl+k", "cmd_pin": "alt+t", "cmd_focus": "tab"})
    if _loaded["region"]:
        log("ok", f"Area scan tersimpan dimuat ({region['width']}x{region['height']})" + (f", area ban ({ban_region['width']}x{ban_region['height']})" if _loaded["ban"] and ban_region else ""))
        save_config()                               # salin ke folder pengguna bila sebelumnya masih di folder Bridge
    else:
        log("q", f"Belum ada area scan. Tekan [{HOTKEYS['region']}] untuk memilih.")
    asyncio.run(main())

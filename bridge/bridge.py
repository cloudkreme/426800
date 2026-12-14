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
BRIDGE_VERSION = 32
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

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
BRIDGE_VERSION = 45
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
            elif msg.get("type") == "discord_dict_sync":
                words_txt = msg.get("words")
                valid_list = msg.get("valid")
                bl_list = msg.get("bl")
                if isinstance(words_txt, str):
                    _save_discord_dict(
                        words_txt,
                        valid_list if isinstance(valid_list, list) else [],
                        bl_list if isinstance(bl_list, list) else [],
                        int(msg.get("ts") or 0),
                    )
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


_discord_dict_bytes = b""


def _discord_dict_path():
    return DATA_DIR / "discord_dict_cache.json"


def _load_discord_dict_bytes():
    global _discord_dict_bytes
    if _discord_dict_bytes:
        return _discord_dict_bytes
    try:
        p = _discord_dict_path()
        if p.is_file():
            _discord_dict_bytes = p.read_bytes()
            return _discord_dict_bytes
    except Exception:
        pass
    return b'{"ts":0,"words":"","valid":[],"bl":[]}'


def _save_discord_dict(words_txt, valid_list, bl_list, ts):
    global _discord_dict_bytes
    payload = json.dumps(
        {
            "ts": ts or int(time.time() * 1000),
            "words": words_txt,
            "valid": [str(x) for x in valid_list if isinstance(x, str)],
            "bl": [str(x) for x in bl_list if isinstance(x, str)],
        },
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    _discord_dict_bytes = payload
    try:
        p = _discord_dict_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_bytes(payload)
        tmp.replace(p)
    except Exception:
        pass


def _maybe_discord_dict_response(request):
    path = (getattr(request, "path", "") or "").split("?", 1)[0]
    if path != "/discord-dict":
        return None
    from websockets.http11 import Response
    from websockets.datastructures import Headers
    body = _load_discord_dict_bytes()
    return Response(
        200,
        "OK",
        Headers([
            ("Content-Type", "application/json; charset=utf-8"),
            ("Cache-Control", "no-store"),
            ("Access-Control-Allow-Origin", "*"),
            ("Content-Length", str(len(body))),
        ]),
        body,
    )


def authorize_desktop_socket(connection, request):
    resp = _maybe_discord_dict_response(request)
    if resp is not None:
        return resp
    offered = [
        token.strip()
        for header in request.headers.get_all("Sec-WebSocket-Protocol")
        for token in header.split(",")
    ]
    if any(re.fullmatch(r"[0-9a-f]{64}", token) and hmac.compare_digest(token, DESKTOP_TOKEN) for token in offered):
        return None
    return connection.respond(HTTPStatus.FORBIDDEN, "Unauthorized desktop Bridge connection")


def _process_public_request(connection, request):
    return _maybe_discord_dict_response(request)


async def main():
    global loop
    loop = asyncio.get_running_loop()
    if DESKTOP and not re.fullmatch(r"[0-9a-f]{64}", DESKTOP_TOKEN):
        raise RuntimeError("Desktop Bridge token missing")
    options = {"origins": _allowed_origins(), "max_size": 16 * 1024 * 1024, "process_request": _process_public_request}
    if DESKTOP:
        options.update(process_request=authorize_desktop_socket, subprotocols=["426800"], max_size=16 * 1024 * 1024)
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

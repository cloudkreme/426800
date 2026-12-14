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
BRIDGE_VERSION = 35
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

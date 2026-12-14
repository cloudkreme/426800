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
BRIDGE_VERSION = 48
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


_cmd_applied_seq = 0


def _cmd_handle_preview(msg: dict):
    with _cmd_lock:
        mid = int(msg.get("id") or 0)
        if not _cmd_open or mid <= _cmd_applied_seq or mid > _cmd_seq:
            return
        _cmd_inbox.clear()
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
        last_send_t = [0.0]
        last_col = [""]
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
            last_col[0] = ""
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
            if last_col[0] != col:
                last_col[0] = col
                prompt.configure(fg=col)
                bot.configure(bg=pbg)
                box.configure(bg=pbg)
                for rw in (rsz_rb, rsz_lb, rsz_b, rsz_br):
                    rw.configure(bg=pbg)
                prev.configure(bg=pbg)
                lbl_t.configure(bg=pbg)
                lbl_s.configure(bg=pbg)
                go_lbl.configure(fg=col, bg=pbg)
            if hints.winfo_ismapped():
                hints.pack_forget()
            if not prev.winfo_ismapped():
                prev.pack(fill="x", expand=True, padx=16)

            preview[0] = m
            badge.configure(text=str(m.get("badge") or ""), fg=col, bg=pbg)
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
                last_send_t[0] = time.monotonic()
                broadcast({"type": "cmd_preview", "id": _cmd_seq, "q": get_text()})

            now_s = time.monotonic()
            if now_s - last_send_t[0] >= 0.016:
                send_it()
            else:
                deb[0] = root.after(16, send_it)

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
                    global _cmd_applied_seq
                    for m in msgs:
                        mid = int(m.get("id") or 0)
                        if mid > _cmd_applied_seq and mid <= _cmd_seq:
                            _cmd_applied_seq = mid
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
                ts_val = int(msg.get("ts") or 0)
                threading.Thread(
                    target=_save_discord_dict,
                    args=(
                        words_txt if isinstance(words_txt, str) else None,
                        valid_list if isinstance(valid_list, list) else [],
                        bl_list if isinstance(bl_list, list) else [],
                        ts_val,
                    ),
                    daemon=True,
                ).start()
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


_discord_dict_words_cache = ""
_discord_dict_lock = threading.Lock()


def _save_discord_dict(words_txt, valid_list, bl_list, ts):
    global _discord_dict_bytes, _discord_dict_words_cache
    with _discord_dict_lock:
        if isinstance(words_txt, str):
            _discord_dict_words_cache = words_txt
        elif not _discord_dict_words_cache:
            try:
                old = json.loads(_load_discord_dict_bytes().decode("utf-8"))
                _discord_dict_words_cache = str(old.get("words") or "")
            except Exception:
                _discord_dict_words_cache = ""
        payload = json.dumps(
            {
                "ts": ts or int(time.time() * 1000),
                "words": _discord_dict_words_cache,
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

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
BRIDGE_VERSION = 50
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


_AO_BUNDLE = "H4sIAAAAAAAC/+R9CXcbR5LmXynLb1oFC4QIiJRprOAdWtbYGrttjSS3pofiQjiKBISzUQCP9np/+34RkZmVVxWKtNzTb9czLaKq8s7IyLjj1weD+fXgNu+vlq317YNu8mDz/gH/3/KUPxz8vEx+fv46Sd9ks91ynG0ayW653c2So87Tk8PD5JvNdHyZtd4v3y+/yTYfB/PBMsmz4eByME0Wq/FujiepmKzW+XS1HMyT8TQZo+AiWW9WeZYnQ2ljfZvcDpaXST5YDJrvl8Nsg2amSTuZLvPtYDnKkheD/JYGg9Y3yXY6HsySRbYYzNDn69M/J+PVMEPreNLflpeXaPFy936Zj/B6MVju0H/6/n2DRqwmerFZLZJ+/2K33W2yfj+ZLtarzTYZLJer7WCLIec0Oy41Wi1Hu80mW25bUjzXpd9ONtlg/Gq1mr+4yUa77WqjqowH28FoPsjzoqx51Uwuptl83Ew22Xo+GGXvl6rEcJBnT4/M42h7u85yPQZ+0G1dT5fqY9F4tp0uMlV6PdhO5tOhLv4Kj6bo33bZruhzU/zc8mSmy8viDbeo+xxslvjIy6JHeNUxv2fZ7XA12IzNi0VeDG+5W2CfB3myXJtVXa/yLUBhlOVmWm+22fo1xtBM3u42y9dZvptvm8m71Wb87XREezLY3DaT/jy7ypb5ZJtNl/S0Ws3y/nw6y/oXmyzLt7fzrH85HQKSpvmEVjlfza+yPjZumffH2XYwnWdjNQh62d9uBqMZpmZ2FS/f0rtMb+fVlIC4GOYGvT1f4Uhkm2aS3VAD2z7AdbPN+9fT7aQ/XN3QNi/HeFyOV9f94W44nGfN5HIzGPYXg+1o0h/NV6OZehPUnS5n/Xx6uRwQvDUT8xMzmF5c0MDeL/WOtC6mc4xEP6bvH6D0Cjv7oEHFvn/x+kXSYyBIAfCYfb/faKllSRut9YBA+/3y9YtXP/df//zzWxSmOubD6Y8//vzux5dv6MP7B6ffPP/2xb999/3Lf//hxz//9POr/3j95u0vf3n3n3/9r8FwNM4uLifTj7P5Yrla/22Tb3dX1ze3f6cD13/+44vTn/o8lk3WGq0WawwlBeY5+1+Dg7+fHvzX+SMecf+XNy9eP+mgmAB9i5ZwPm/t8myD19OLZDLIB9vtJpXvTQxKiqB6ks3zLPlptcxo6u+Bgi6S/tVgPh33AWyL9TbdYr+6Sb7FzuFgX0zHGZBMN7mYrwbbRnLwdTLEce6+Xyb4b5MRgFjlkq97yWHr5BB4Ygwc9ayXzLMlN9mghy/5PT22pvkgH02nacN5NV9PBmnDGtpoBcQC4NnStkxTAMNtF6ektRwPNvhN4MtnsgtQXc+zMx43j1X9Oecxl31U86Du7ek2k+tsMMNZ4b1Qh54KjgioqdPFYMrouwe8fQWUziNr5ZPBOjtrnycHSfuwmTzpNKQa9sT6fniefNZLjp4mq43VEh6KtcJ37orevn+wff8gAdoF0PNI1aCtDXDGOM+2gPYcQ5tPc9lPNYwLtDYd4/SMJtRWBrSTbYAZU1WlYbWMIaPUZz3p3vogy7DcTpeEJvUb2h/0SLM86zaT4+QRZp98Qd0l3eIxpedHSbtxXlS9BYTe0HCxrdeTbJOl3NizpP3ksOEM6CZv5dO/ZwwxKLzertPbvEEw1z62X97kDG2LwU36pGmX/ALA2Xna8GYDXILeqdOz27y1mC4BlN2EfqKBBg2XBmg+3Fgfzr2WLjBDtCZjby2yAVVRZ8Lr1dqqM6zKOSOPKWECa2PpLm59XKFnvUVRMJUD86/mCn2/5D/Jm+VgnU9WGmKA9BZ9/wip/gbAwZcb+0PyvxWe4P3NFQqQx/Fuw0RAf6HfJzTJQ/mar3Ybwhk4bzyrYlJ7zqrqEpU8DIXZrsZZf7ccTTLcO+P+drJbDNMc8+uaWTZpx/vXXWwoDefoBEfwbyBtpttb/e6kw+gAPaslEXLndDGczoGvLlbbVSJXEU7aZjCbTDdJOpvs8l2ezLC6Qouts818h4M/ymYNQ9fR4ie/vH6Z/PurF98lG8xzNshbmpxi6FhcYgg05pZabgYY90XOJ51XgSDa/ijA/3VyqLA4fzN7ajANdYNmuAk68ItLqdjDDoWooxjednNrfQZlcI3Rcm3GWt3OuXMYJ4DyDnVwTT884A4aV5WuMXzZJLf8cpLIee3Q1b5NN0B+43RCGIOLJ48FQtLrBv3nnTpeVxBbdGljpileNFVFHP9Jg9vMNuvVnIG2R0Vf/vT2xev+6esXp1ZrK9Abw92Fag3UHYNdSmdwffn+QTPhls9ohNzGn9+9fvn2RZ92vP8fv5z++PLtX6WzVMFd49zFYLS3q1mdxTIvCa6608XgMnv8cZ1d/g+hgpu4Eh4pirg1fHqkRorBt7ar4e02y9NGozXO1Pj5rmXqgdrObkbZepu84D9YkDKoiCMVIv9eEfWn0cqaH/rTMZ8yhQLUmQR6oFvoTJ9RBUNMz4HiyC6mN/0JaoXIYol7q7oE0EmOwQfvMUqiNokI7dM4MLIbjQAO2noA/JkvWf1NYa/VOlsylnIHjgLMl6RASAMQ3v0LELWrzW2PijWsMf+O+hMc+dXFRX+w1VjVQ4g8vdVoMO8TaTdWfWAye5un/1OXwgR06xgc4+l4sMaxcDDhN4q/BEkDrlGzlosp+AeLI8XtAxYyAWO72yQAIgz01e3b1WY0MQhP3ROEvPvT5XTb76d5Nr8Qgo3YgtVo0ycKv1swVq0f8WzfzlSj1ZcaihQj0t79TI3go27P/7zbXIJK72dXdMebnl6ARdqmDb/wlubgrHbx7aLk/XR5BY4ln+353N+t1zyLaKHFZZ/6JfbWkFQOPhZEJ2wnDbL8S2u5BB++FIZwTlzlv+ntsNG34hH0drx/ADp7dbkE/twQn0CXT1gGtMdVttlykQg94y5iZJzuav5b2Ue9HJfgRt0B4Mv3hIifHjXo7rHXyxCngO882wbVW2bwPBOUwgmhmTR5SxphS0wDS2PWvRyZt1CRV3rOLZTKU6LmVXVcCmM6sD35TBxUo7QVAMqnaYgYDSzyALRCVWd7i5WyDXpQJStSsBGoZZjkisJ63IocrhiSahqUG+5BkPro4xldAf8VsColc97fRXC48bNOSXPOpaeiSsWtK7donttok4AWAshMoc2Q8x3M5xCc5MBmc9DaBAro9O1mB7aAh4DK81vzgWeKL4wN3bd1OGSLi7WJS+FqI9SlR0s0iTloFhyCak6Nxq3moe0WICz1gDxEjVZ/xaVBy8d3Qib8ubtm9jJ57UMyhZK3pRiuGNxong02qUvk+WWmeZ/n4DU3xgjnU77cSZDYwlguhCDJNsxdHrbaHbfK9YQ447L2RZISaeqZ6SsyI66Qz7NsnWJ7Do8aATF4zwW1KAC/7icE6brAS6JDi2DoBheifXcFXJhNh1RfBST97tlLdgFqVC1WMYdeKeip0bAQfe+ds9ViK5EEMImUl+D6CyrNs0ntZTZyJxI7QVLRqcLmCiC8bkuWsliu0qWqxA/lB30w3yNpxaVA2MWssfDL5goKW1ztts6ugVqgPyQ7U3sngvFeWwEpUdW9wbwJtL0ZoMR60hNwdNveg/NrroJmHHfb+9Vfk/Ac8zs7D8R4F7H3fOFvswXd2/FOSTRgBNatfDdMpX8cwZRqQgYK9hPrlG3SOIBfl4AZj7U1wNZBAHBdQtzwwHUhEQxwr51zXzZAMN+zxGjcfCO6vFQUE0/pt3NC6MyYI/IsfkJq7IJ9eNJ8t0h5Fg2INpjA4wfQdyRmlAcHhQorTwzxOFf4k3/3t9D1rDaMBpkZLMOFNjKEwB9CV9BAtPt2MyzZHE8XvY61RgVB7RwQQ063ClraujpIOeUDFwHWcEpgtYEcLUudrrVw3F9e7v4O0ItGrwpuPiBiMXcawN+naxJG52fD6TlEJiwqb/BX91Vss0nIBjk2hOOi6FAP3LF+fpbYZHsJsDObpMowSVqKu0HsuxoTeSH6kgqMzY3rk4I66kg2KmqEZwuLEquhFhrjjp4n7jp+QxJo6C5S98z4HRHmrtmInHDutqGgPgV1wVJ4c7yK1+acOQJFo1Hh9vUR/NeclN6jRbadrMbOqdySdmpNOvJQO+XJmgspy7eoNsunYFBXaBJ62GSBTqfKiGBwzQYDovbPIGLZTZIJ/r1Y3g6Shy8fJunLZvKS/4d/Wq0W6e11B1pk8/ztc1QmMbTS+A93JJFeQma4pYbp6E5nOAsPX758+Bj/oF0U/AjxCPXxP1B5hFNtDRHCKfTPA4EsfD3dcuWHCRTJu/UgaBf7sps48u9aPAS9kT3i96JCIbTbPgJ01JGcKsm1pXCLia7bRnbdrtWqKIl4UMRqsn4HlB14cQKmHSSIJxYUkeKdbkP8UcJkgNoSoJKNn0PLipkvt/k7kKRvAFc56YyYoKIS0yvIjXt2Y6QKjmFSC5GCLFn6aAC4DnTL6Jr4dlAtwNo0ARJOXzW4/hXVx40xPQ8vRC6OtTmOnL1Q+6f1c7wytK635hep+0bXRFlek1ZUPj4izIdXE3pVfZv6OB9LYQ59OMNGKG5PjRqaK4seulFny69xR07wv1te/BGoC162ES0bt3XepNdP4q/bwWtnaHTRTjCaA77w6dfXWmFJW0S8H7QfkwaLuejDrSl8u7/wtSl8bQp3dOHDEylcZw1oChFA0nMK2SiSxACPPzmiPmg4ePGY+6cG2kxAtfjscUP6E0pT4/y9RFlarSaBdgNtFNu8D3OTWmG82g1LzAqMFUQpDn+1m08nhFAfTqcPC+sthbxHgwUuBfxIF9O8lbx5+ZLbmRLSPqWf00EDpNB8wIjaxdDjncGmhF9Jc4WrPopLmW7NbpSdwNS1E3BNCr4m84t7IFeqXR+5/v+FJQWLEQSfyOGasInBk6OGEGncHJsnRNHonXCZhcE+s81qHgUYNLpx0hvo7G0KU7QeQHU4HiSjbjIiktvqKe8PBxtBeMBs6nwC9/HhJAEBTi8ToGdH9mc6wKigS7ERUBX+IwZI+uL5sAEQS6xShuPa8/o8eT7YTGEeud2RyRwM0XAgH6rDyKeA6Sicz5kCKaJiFtCPsBWm6O47+ry9JGoGb7P5AOSOpRhm+YANWqOpy2NkN2usSjYOhcq8ChPm3CIWPBqSprRqxR6X4z93+gYQpf2eMiIRaxigAjMs3rIprapmTQSWmF/hfTgbTc/dR7Zw6UalJRpu0VuhV3agG7UBLOEHa6FIsleL2rc6VDMt7bEd1WULa4BmGmxy4a9Kz156ZV0h67yH/AdehunI5Q7akP7o8l73yDfZmG11XcL6u+QqT56HRPh6gFM7gwmuYRPWu+10kqTf4QdB9ppeXqKd5WB5sCU9LdDJc7pEhrvZoLHvEsGGjrxbhNbo/YNL922jztlE27/vtmErz2xdXClJu31cdaNQhSsWD5oKR8d1riDcL/VvIRpTxU006YtFimPy9w+7qDDGmncVD5Pvq+Pfd1+V31Q966bqxkj5/RdSBCWEFoN638k4KmRL8lIVVSVevYFE4qbNmrxtqg0AlX2PNgLke8obHard6mq3brXb8mrb1bZPpBV6PEDXvgwMX27py20oG5aazyya4IvkqSK9I+xt5ZzzbSba5y0bXZkmI3tHIJwWxlo3h5jTFF1TEzRfWgea7FPbpEs+NhhqfKg3ndnWoXLz+pasjkRP3wn45UKlq60miR9aayYKzXdLb1GF5wQXNgX5MWs1omXes7Rx7hgicoYIBtOz267wwICvrjDInuTv8+QVrgEHi3cLLJ6kxCQdnmAZPbQ/WW2mf8cAcBQeofZsKk0kKZNkHf9wLGD2TbQeRidGbUK/Hh01utbj0xMFvcymHbaOn6rP8vjV00ZoBsstVx67+DrBsigHPiVrJr45pB11dVSTPSNF9ugm1JTj5ERhcnvpyxiyud/ypdfyM7Z1PdnX8ijKqNrESKgkZW1hmXr0XjpQZULWrTIs0hY7lg7ULbCH7bPkakdarHZ0b12XNc2I0JlFrWasoQA2rm6SAiWCcjUsKQMOhgbW9ge2LBaIzZO8r9eJc7kKtqMDki5JADIJzVbFWHXsmq6KsjFd7jNc/fHlTy9OX3stwkDvcrI1Z8ehuuhW75wEmsENLEs3dNzSzvExrhc1KCGTLQUqgb80r8hjVdBtDnBKTalWLbKLBwR3CFoPrCwWpN35skVkx0G40ltj/kTORX12jkrRdKO1W+Zwz8qwTofug4fWxGAnapcT0Qu75TyLCzIbkMFMl/ArIrP7PhlHRrUurM8KFcnari7FoZS28LDKU6Lz4I7g2nTNV8tL6E7z1cU2poxzRIiY5n4jAR4UOWV0m1zl3DbVL5uB/H0sf1vErPNAmvBjy9b0k3i3BsxfIOfqE4XTzg6+CnWvnnWCPrOWKpP/bTgEcoAGxLDlZhtXxXHbLDU8Zg6GeuTnr0Q7p1ia6VJreAWhy3OjTHk2gAmtkPH6nKIrdcAYarwDU9LKZkOOWqlq7b4nwqxop+RodGqfjfsBtgMenSoI73w6EL87qLvDrAvzweTUDwX9nXuCv3UMOnIOOnIQOhUnoRMeBdeCR4RvDOQdsDsM7GQqdsgXb6rsFDoF60X8gDo/dMuwS23KR6ApNAoXxdeSjwX7LydGSf+kf1rVLzuNKpAJsUC4IBGrtJvC3iAQ1Tf18kXEL0051eWmFzG7pT1mOqq69klyLDTZS7WEYmO6zLbj795REVrDkMoZWz1jt7hRVW0TqEPbBOr9g8N258nR8dMvT75qdQlsPpVBlDsjuEA5djxEPVsA2xWAbTmiyIV40uaw0BxNyJH2/fvxo/R/dt+/b9Gvxv+kSmg41Bku6ixyuIyqmOJcWpcgAmFUaQOjmv5f4DiRvdhsVptqSNMuGxJ14Ofli+VlYcQpkrw/4/5ZJm5YAhNcgEXfW7IC2GbYE8jGZ1nhxlHlq+E6KDSLR9jUK/CwXpb5cnj1bC/uTXaJ7Q8KkFdOHn6ESHqzGs5XN31w/dklU9f+oOQ7eQtbX8h7CXgCjo3k320Pedm/huN8j5bafS0+R5EPJFvLIu+hSyCXzM0iizVHMRbIH8j/NF9d9i+W9tvQ86VYbPFm6Mc9YPTyV3jB8Opeq4VVjYXbEa3l7Impar8MvFmK3SICKrZ50ZkWO6inW7zxK+iN1Z77+jlw6VEbTWsjvyIFZMuliPyOFOLtlzL8M1LEggQpaL2ItahAQzWqnkL/Jiog4CJ3vIhKv+gPutpzxauTLQe4LSO6KP46QCCOYsqxEpjgal3HXwrUb1bXt0rijGhAdRFFaWkJShDzGCYByHnMP85aOXIEVA2tYJgExBfxSi7KZ4spnKzH2uuw5ki5F7dqVSeR4v2t70UdOeHdwHGvcvJjExEE390QIcEUOEJH/y41uDCiiqwGjsozcKej8CEcUKUrcVVa/0H/nhUupESYW1/CjtYzYJvsb66yVT6Zo9UXD1QsIttRLrlVz21EOU0s71MpR+mawMBlCcuodpVrZrRdhoTBiCgCVakKZExBtqp1mBmrFKwfp8vYqSGAFHgxgsFeomwv5S0ZXwZwt7rC6mfL/ZOhkqVrZKvrf8hu0c4KhMh8RXaC6SFC4YCkhDT4AKPfqp/vTt98G3RCgWxqHkpxkiX4G5COLivDdGiSemWv3YoyEMHNd9tSlEpF4Hvt+uPaCj5TCqJ2Ofs1yk4QuseKhVCs4Ru+ilSMAWU1OhE64ZeXSXo2neGmFjoPm3462z3+EdriJX5zEAMd2uA8WDbEceqvrpdZGfKi7wxnFdAqW5MLeRFiBxXPISdhKxW8ZebJCz1isF4p16OIIp9OSkMlQS23naLDXoBnjfupS22FbEOIGqOubR7uDK0gPATeoqJ95dedmjBETY8Sins1+G0JboqoYwYIrVEIJjR19RhbPFgJRutzmRa4aF9lotUx/B3kHgVR0nbq/I4IJoRSIr98FcOiW+FLaQ2Xl4nby9Mzbuv8982zuOmFiksDBpXuQu5QnVAiL88jfgaQCsFYSNGgRXAoWjH5dECHzV8qMX1SFWmt8CcqcrMGQhc0Kd3XrPNcs55/RWcrtZq6nK/IC+cL2Z8GS/DXkYUvn29FNw5Q6K7mu8GmPxssdnn/rr2ilL3QJdvk0yUONFj1fbnzajwgGkYHfWvRjxa/5UFtLugtJvAvfz34l8XBv4wDAya6zChGXOw8XDgT/5Wb/S12KDBH3U5xJmIOmFFxjNZws4co+WHppljqxFIZjvlBnOX7B7vtxcEJXeUZCRXynhXirJWvEYmEmskrRbvXrGZf0lndQFNe4b1Vw4srTkW0BuO4T1cNqVDMRbovxijUvpLA0akvzK2sSGV6hlSgfIYKl1zHpTLexW8J2TTxE5oUXPMpcmmpUpFXxBu9xgL+k4B7iVRRg60Ey2stZoTv5CHviWtvdgM021/NRKgecTakhTYNEaFGEW0Y2oMT0KB4Fxdl56l1vYGfINSyj4hyoWCXjdLNiBgn1pZdBgQPcckrrqSd9xSLrhT5DicHCrjg0GMFPGJJc/vlFI4nFKAWU/XoQr8tGtjTnCtF4CatVxGPeD3jGIBLPCBFOabV1l+qBlY0IPLTmMh5H2VbRhVYeMYdXim96lG+3f19hLCzn5p2AbOQ14SxCMIj6bMWOippSwRfeZ4a4RQ+ySvQmVDF0q9Aor/nRMQZGTM6w8JJmNgUMwQh35NaQNSIL0rRS2FqOR5kC5g/CLpYDhZZj6jSAynDdxytjjP1ysZHoOuJ/6hsXRW6R/NKqnPNYUwr+1DCxlgX1SBJGx4AYg3Zn0BKlIOvd6IMsOttLUcT8RvBgNxuSfVTp7W7a4uEJtgPdbbajmbKMWbjK2ikmv46WTe+kQnFg5cYKVB4KEtkV2UFIxKrsqJ/tDypjsCoWkBgLWBE1hpdyoi4tAKDx4Wr8flhXcE+ZQrmZ1osldc/hID76cWtljCT/L7wzNdSYBu61mIcxXNgOxQ5+NXE6JqKGg43fon6V8dydR2PKhPdCkswH90CRxTPU2hSD80kQq+VC97JruIPgIT1ncAAw3YudrWDFuHyT7KDv3N7IlvfTDQqt+VwBNmlE4/wUPdbgFr81N2Adj/UkCSCLCnKoUecpMgvuRJsYMvaOrwH1/bJANYRsc3nBD+pp7ts1Lp7vUrp+vfetw6vVMAVi2lEZsiSCgEt1xdq6gT+styQ4sBioe97iyrDRZFi9+RNpTKzlDJNCSMeYUo9W2E99jvJOe8iOyadMa7q1Ywua3DwZ8Y+5Dz5gRh5+EPCbGS2WS3J9Sz9ddlt/sa6gUYw2npsS7K8qzXVYYiIpP0IexVCPRe9I9BL87/GZQPvHyjEDGMiB1E3y8pbl4apY70rrcdcqKlRMKalFQw95VYyr0srLjNgE4IYqkjGgFEhOdv/HUYa+e2+2EHef54c4L9A30cvbdY6ynUIwpAHkYA04rHclEYwRP1K66f9YEu0gqXgIvq8kNIu1+fVKFuhaLyDwrFaySk/nLMF0JeSYrUTHLC9y7l/SSqGbQ2klOLmEZkIVqQSvcvwLBexcFsaJdHpZDYefDh7FHzSc9vnEa1tFO2OGo17L+keCKsLXTUhS2FnTMiHISMQ0hJMMvNpdONa0DtTuaUH+W6n1+/BacC2S0sbe8YWCb98UQgv0BSvRUYbPtpu5spDMF4A5v/xgMl+p7VixBo6AmIk9nRWYY55Q8gMlj6YsMYFmV5GnlPx//aN0o3wnIjBfxwN5RuF9pAKugcirz4WtYac5aP6g953AfzjRr3kKNhx55pw6FWK+5pzrD/PO861bL61MH8Fei/Bx3fC+P/Iza21a3sBYwhxY76mDGz7gINMn2ps8xoy67grm7MRNVr7BGBfPrNYL3EUU9IJkdrUEVPWbYE0PHoRHPWr0hiO/rqY4eiApA64cUy7wzrboMCWR+h5IEsquCh9BtHQDOx7YboJf+SIsSOTcUV6uqjjS4qWWpK9QzJMIX8cibBU+gu4GimBGZWz0l1E6K6iXJBSxP7oJxOJtsSt6LwlZwft85YkMpIx8jjCWzzqGsJjIUkAgU50cM09w5IcJhiMbsAel5t2q790jWMJAHXtIj1QENM6UqbIT9aj/GQ+d73kxGdFyrPyFsIMaI493kIcnGgUT8iZfrvkYGGdaHRyNcGtYwD5irxi2ogVshpBx0OhD/IdRXmSvCT+slJM380CvKcCMC+IBPkWURAK0E8botc8qDs7eNI9b8TpHaqqwAw/rQPuviw94vEgCEp3wuPCaaFGxFeDyLCUfzYMEiAHJlhYMT7gL8pBW55g6eB6OFkoirohtPFEB4pTL3pWY3oibDcDeJYh4Ad/4YFi6SxEcIdwkWpv9UT0cOR1/YaWLOJQtj3G3KaQcgTF2XJM2yzEDeBpTE5zfokYW7mVvXgmFtJIujjIx9qDUkKKyEitZ272LmsmyKTIXUQumEd7e3CBBTteu0st4DUInbcJAS4ViqOn86aF8Jp6EE0VuF8lnnj/YOYKghxBozrRna7ERLxEviEKnjhnq2XEbpMQKFjXBeUaAr06z6Bdx7n2T7pkKuqYFmbZYjeeDpaNpt3ZTFSq5BD3/elPfz1NPiJkLcpS5Npl8oII4iL/G5QRCCvHCXg1ggFlNBiIr91uONUxuP6UUHAuijRHItbHJJgGILQczBzs3zO1fY7F8z5EXaF0J+tk9nOlH+Lr2ncTEpirJD0zTZ9HPfBVWzwK3VxFNsNauLQT4tJPjFOrAfofhWPviWtrYdR6MyTrQ2rts57eyPs3dTcc+8fiWjsKuxoXRYIqR6b3w2Vi6bAfmT1iNBCitIjTuJKIU/k/Ja+yBSf6Bh75TiErTzTunVYhwoGG1oVtuskud7f4/2E4Szq7TG7SJqguwiuOk1GK4VNFXo8a/huGULZbNOYlJhZ8xFI4HiCSF9ygOfTbKtInOZjTzTFTZnFqz1fxAD2LB6iCMUqM4SUt9kewadRajE0g5dacm10whDhfdPu33XSEsGPCYqm9jXN0njD3LlxakK2xBpdkrkOfcdNo12F8CAG3/aBSUpfyLUj0Jb5uIukfJYlvpE2wKT6LQkEO9DoF3JfpsHsepantyhx0KUZqcSE26yy7mZ1mIhKK381f+uceMacEGRbhMZBXuOHc5axhoSh69uia1mwajbODo8r73cTmOenUZTrCW7mUJflH32/Ij4gjvbpmy3lkR0g3DLobOi7ckL7a7ElsLLKioYP+ysyqfSlcOgs7RZQdxWQpoIlWWAi0p8e1bs1U5zlXlXTaRzWtylBAZUetSLJalULKAqHKO7Ms9C4NMruBeoGdI7IryYitgNjAJi9L084IGzNqYltQPuyH4Y2Ik1GaHr6hM8moDs+sjjjUcvdcjSHyJSJS4Hi7GngoyqTpUg6NBNdTW/aMd6w2J6cn6cZINvGV5CPF9w7h4qRT5KK2Mn9LTLnDiljVrtS0zDmC4juQlaC+owbLnBRVJUJHf2+jQsjup5TFEaxqBbO12WoEQHpVt05iXxSgTz9mnJaXyC/ebQKzvoEx/Oo39KHWEGHHDsY+TMm/h4D119+i0ApepBxYqd2zg6fd80j0UxfYvjQYWks1QgRNXNM+DLxPxFUmVwsRf0zvPkSOm6tMNXXWtcYYiaKFVAzFUT9LBwgiIUFo6Zc5ygIvumX2aBzQoRxGWqTodP3pRwIP0JXpr9TQb4UECF9IAGR3UYwh6nq0Hkw57GhicZZn1sJ3I4MAPsflo28w00Z4i9G27WHEgto1mLEc+Jl8NSBSycVIPIr9aRbW7Fk3UhI1jwaCeePw2BvKxpz086zdPS+vmZZfPqm9VC5z74A3zm3FZcxh0iuv6tJmj6rr7Rl+UQykRpW4Iuy4I1QDowCDhGoQHDqgokIMch0cBWv3VMKHY1z1aBgmkUj24g75iayAd/o3jG80ZLpfGrF57R9DY8/UKz6XfIq8rjgqWixScVSi8HO858B0z0OwqDgpqs49UYVXOcAU9ZZkNJ+CqzX+KnLAoYJ6FF4O9gqqatVrqNbt62giCmvhgkWjiVUsXOn+PLkXWnKWoC7zoU7nnk2KNl1TwFZ6/juFBtos8JO7NnJ/JHIP5GEvw+9CII3fdfyVkECtGjJhdUvzm5ZwqySVsnFId590O35Xcoxz7yhVN2WvYEl7hhgiWtSmCfYMUiH2Own7ShVkoQDdEzTcQfl1R7EAwl6vNkau8+smBlmsAPfhV8NDT0Pzs+JclMN0BJZ/8yRZt2tICAsRBeMKa5SBffdgVMQAvRODXcYB+baqEJnbA7JP/4lZDnvl7DVVp6egbrjqQfLktxiKh/5uQWncubLS9FCgW7MVZElhYtk6qEmGEshGCI25M2D5jl3qOMhfSgH9eQWHFPZQxVovkegRXGTLyEEI0W2nvBAr58uLRNchXjRcmHg5d6FK+iW2jpyhyX6UQORik6HOLSTkl9MhgthM84kcUbe673MDo7mls5b2ykmgY2fj+Y19DvjsBLsS4BFLSCbngm8Ru/MIGsEcM0lNLrmZxgjEtaFMr5KQXKvjaAtYf/j+wdtsUyijY2GVCo7/jPVTZIvmK7CKvazUxFvdN3moXmS2UzivUG6UOXIq4DadIxVVnqSiIJcYY0ofP6A8QyzJgvb6s9Cg2JJSsNzI36FSJXipBRZrX1ZrScYUKGB2yyliCAKiBpe5FtTQxDlIOmnqCFMYSYuRj9iyFhZcGwyjUNITcwoUaJ/4p5t66UsmzIoIeVpAQ8nH+W6yxhvXn1HJCgZvLWjAwgkl1+R8SvZaJ3pia40+SFdy1PRYRKXUPioPRnQduQNbF1OE4FFwwwFO1gUEoh+hU3oYSZU0mUPlqLw7tXTf7upHA+OoSRelROZQks7eaqzETtU+iv45LD+Ecvbsf5H/GYpBit23ppTPsFcZUwpDthoJ3O+YsvKn8XVV1lw/XGDFwSxlG4x1aRCCS7mMxSO4Sela5+GOZ+ITn4tPfDbC8xGs2yc5JeUnRe5h/d47ot39AhFr50qjdKmFsoqWHih9qOxmS07V/U+WMsaocbSUKVY03JM5YM68vi6d1p1PmUOTlYTIUkLRuoeGrjGBn/Aee9I9r6F//fLEaO/jR0oxTWvFqdKhcE9EMzm+v8KVJjErMr9RBg3TW9OsGKvnYQnShEZxz+XBs7BVEWfd2bkgBpP/mzfhAP0+65Vy3vo/cudg6dJaxPDU4qxM6myNQ9WLn0/3oy9xq0skSyuNGofagiw+1KpmdcXhxkmN4R1+q8m9h9/u/h9x+GGS8jPUiKBbk4e/otBvD/nA+5n1fmS69qgrsXAZSczEJ55QBVzsBmzjqRgLaIsZbvIB7E2F/qVs3WQqmnBJnPeMjFKRk++EQhk36uIEi5kL8URxP9eIaUryE+gsOWDEWdl+lNJv3Gq18aJFDetnDyNYh7ZcBFpmYukpEd27rDhDYcPnpXBqlmQvlJqSpYl3Ph3d94u5kSR57yO2MCYzZUP7hZlUTe/RqejwCxR/YkrhUoryrStKM4J4Ro1qs8QiAIMJNaWU7xu6korpYoJrYvU3HMWDpT4Q8nQplEcYRCsMW0UoSKrUC12F3luxhA2R8FWVUWPikanC1u8T3ovmpFuyuiTUh0+Fg5o4vuQtxZIrlG+ln7NCmUbaqwrCEY2PwfXvFh6DqpRHx9DxJ/TgSoNOKBDhWBXys7SoWgzdrLM25eEz9NJSNfNQPhw6kroH2/SjImrGjalgGYWUl4ckxZTH708ZSSOpG9XlV7XWv3WTL37Ve/Qbcsv9+pBxy8MKAHz44y+nr5MfTv/8y5uHvzUsLMSIAXGlRvBjV6e4luGoccnTohztXSdtAAEUUXHDfAzVnuh283fx+Kvv4F529vm9csnLMx1rosAFPvL2XB9qCLji5sUzSrNjW4qWOGmi7WYxyJAMUe3UiYPvXQZSk83eAUuc5MvezEa5Y6xloMTaAWNVK/1ETZPRto35TBWnBd9d077gKuxqQ5NayPr6lJSaaac3+PGaw3kWmeLAm/Rhaukbv4neMCjYaBozejImUuoR3e25vSIbvlNV2nm9q7RseV8yrVHoCBdo9Vg9FBO3agvL+GeiWZl2wG8AdsCSMqvsym5GzgufjJ6BSq9ITGXUK9MlWXUbtqMsi9zP8pYxp8uFsVRrVd86z9axSmtMhLcsAfBxQb23JNX614VVub8DjfOzgxO7A7XjIZVuKbxUmdBrlmhkxU4JLtm0fA1gfBSFmlyoCqblvby9ivVMy90LJcvnEh93ozCsjmgpvcvFJDAsUSXKeO6gTIx0StYCW8Ke0hjr6Pxx6PkLs3WkB+uvngg9+nMKo5JPthlkEjjbetHIQVkZCzBbQnBnjec8uKHURgb3zsjCTTGzV0bjUSPXOFqnFqtxugV2KHwecBjqe4NUNO3ufpdTW1tT3Oi2VCOaZ6nssolFuFWsQuUdoyge1rfJvWRGu++G1do35udjWjc2T6cDnv8u3FKgkpiGdV6ni8omCCdPMw6baQbMam2yHC6mIL6Kpj9dohgAF4hjjwh6RPbz3YZSsPc51GFGOzjJsFFgxiZISJIGe9AoSRfjcy0WKJTJt7aV4uxYS2U8TUHBq2UkIl79bO6rYtiKOndvOY9R41b+HRyWxWktLqm42rqK4r+ViG9qZuiIR+T2OZjrCAPzCoK7HURpM7AsmpdpdJNfNYjjYDz8nw9/w9foiv9GgrpfY8v5WxjS0if+hbxWaNARAymmSUQGvVJhxR7m4o/AVFFCnal0DRMBkW4xdVZ0/TAc4ASkpxV5hiPGI5wZ6yNqiRTQsbnkihSALQhNUxLUwEGxd9jqHMeZYin7ArGMb2sbasWHUZ14wltIOyFZZSAqjx92uZV7B62/IIuVebl8xlpGqLJmyIe99JNUBFkHgp2VfL9wPEaGvcFOya1nqy2ycj98w4QQ88EPk/T/HB0mF6QHG1wONpwVRKUqoGzqMASRnMrDAVF40gxFP08kFLXJK+yQ+Xw1BEkg7MDHQVx3koiR4Q6JNIOPXJMd24P47szML/K8hf+lnBEmH/kCgLtAeUlwQyest52ypcQWo3wVgmJlK+IAUdXquDF0IBzN58hcnx622mWOgdU2p25ehIp1+m+bqZ3dOJLzuCrwmKlpOBbLc93ZZT9PcekSuGt+eOc13x7uk2rvJ4joYqEQ4usWZ6NPcQiQk3wwTM2E4bvWbSb0/09KdB9w15mTd9PoqgMGkLK5pfRzdLV9vpqv4KSHPpr89fnPP/78uv/Nd687370+/SvkIGnnpIkgUA2yQ8PYEb2MZSc9Kvzyp7cvXvdPX784LVuZCSmGabctYLJ2RHKsY2oLmOTR38EQ0h0abAvlIW+jd1wIIaig9C1aiXzHf8wZto7LFedqPMRfOuDI9oWHugeFj1hYcBh3jYweEh75nrIG120Py0v2ybJvs9CmFyM3y/dwdcM7Vp3UjRuoZik9JoTE44kfbMaJwkBtRmIvgLOF3gMBsGE6rl8gkc5yWxWZwRpqHyqu6VjlPkjtkdTRjxMRJrfaZz0XG7GIoJD7fNVmgaMK4d9zEFKdjiLYzk8zXrnCdTF9nHaIJLkIknTtb0VI92mEdBdjV6HV0epvUTObCtLLykFRe1xstRPfvO69FrXuflT4JPzubavZ9p3ardFmrfbulKIxMNTcxm8zoM0YMsPWjsW//bB9XOeCRTE0Nd66BLGd5SughQk5Ck9Gaqy38uRojVmiQ/j2Df96Hl7B0saY0GqY3Ux9K3K6+1/y6WVpLXXdRGqDt9zcKuYjqC4fWcHvfxIUqZ0hot+i9UakCYtXk0/RWpI7ir+LKJP0N3xlv39wMF1eOChCbjcnN1/xkXaS+R4ddyYguZa4PIhZdpamaa2FF0dnDpHzUoRmsustljGsdnnTvNFR9F1Cyy0dpW3JDWo+DmK44V3LSjrjbGLxgpcSVVE6bt5rKgVSDjK3Mn3UYCIRsS61G2xU9xedq63c7O1NqsVh1mht9HpEpB3KyjbItFyRn4520l9tvIu2XrZVmqjkUXnaj2P9gRAOaJmd0TJzaS2/qRlfWYkQYASTZ3+LhOIQyUmhWE9jsgMl0ek5jUVkemZwPWeozRLvIxucegUwRYr7wNejBddZQy/4cCmxFaiF2MJQTKleGFAqUjaqIaTBWR+iEyp2sedva6Q8hcimlD1UVP0um7cuyl4mNHH1ouFM/ew8Ul9NFFi9p5FJ8So2+eKA9azfzUoPKe/YwrtyjkDXLKfiI0hD1Pq+Yt/UyQsPuXOloHwMnj28IiKxPeIYGMVx5sxX8El8cZONQJxuUjKEF9Fk3murkvC4Wrvhej6R+KYOYdG5u7SknjyxSOdai8m/swjGK10ZYH8vKRSerEqyKGw7TiJVQm0pIRNgh7pkRshQl5Ac+j/SO6xXm60jUHKEP59ECqVQU6yarHVF3dGGkstKWEEsMYT/6tpLUsnR6f8bhy0903vp3MrHwD4v1/gHTP9wNyRV35508YQX9GAoMKdet6a7Sud7FF421LGjuxy2A5sqf0aE9dFxgfead475cWelWPxg13FxNCvETANStxH7sBwQf5PS0jNuD+K8l+B0u/PpZUA+mZZhiDS9uMDhtliWJn2uknm47A3+3V/U4XbUZpWO2Nlbf+TBRltNi4P2cY2h70NW+7i4O/DfVpdNl2eUo1RrMTS/YtOy7pdYJoO9avT6KdaLkBK1g6XWXeu661w1ZCVLDCt+nryRLIgUZHoqUcBharMhF4+MQoGDXgYPYyu34Lz/HpQJ6c8stVjEpbROAlf932Jt8L6TzbVqqn7a1/jSUGy/dQ1h7mKtzZzpJ1kl4g9oDDVpeEWu9wIhJ0C2GhJgMA3CtmWUmXTAPbv9hkAMTPQ3VcjPaOQ97jk8BRb9YBcwvhHmpLhYw2GxC9Kc7oone4Ro+7hzsy57bsB7MOp7mfa49U0h2PHRaPGpJXrme9rijHIOHGMaEwuLtFr7wNXiI9LykZqKiaIS2y5uxkIqptTDH2XmskdkZifBMeRlHITdi83g1SheLx9l7Fa0uU6OvFK3ekhu853a6XhQ456uWGKDSs2xR9BX3oHVIAh7JzRAOk+xnNUAYJOZ1dBILdwH4pJepSyxEmQMz9uSVGOpp0/jwk0a2h9KlwbyTh8oA6xK3vsLHUW2FO9Wt2EJ7uRXyeA9mXAZbe3wVtRhzVN3P4wHsRxDXETlbg9kv9qdYYIj05LV/WgphDFzg63desxpkrmzRtVoqPwmuTPOoMuBhJ9F56wOtTZGtUwhcZZsfX28TwtqaARJQctzU83s1/KamdiGcXUwGzF4NRRqxmrUSZP7hx4uWx3jnwnr2++5f21tuA4F3GdNZ9F89Y18l6kGnSnBStNVXznyFdLdG9VrtTpf2mwUcuW91CiED/CWF603U6aWlqspfRckqgIkp69qIrQKO+4BuQB1/b9G6/Li/jfQuZVUpWujJ3cBjbNbZ6C2jQLXKhleTMtaKXGTTbm2bygPNUSo8v30VRnCcCmTITpdWifEnAI5FuUZBO5AiG/3hp8pTJaYUAvslYhYKyzW9l4W2nqpxkHUS6LZA9tChlMmfxpzDUe7Hk9OWw1H+whClu6KhZUfdaBiCnfA7lWXmfKI1ZmIUhEEi1DYA6iegqu7yiqHGWQHWQ2SWn9Xwdt9gBbfzEYlteuSgtJz95OoQmqh/UInUTgKpN7YwmugQpeeGt+ByCzNbVp+1GVA2sSKn/YZNeo58N99QkYKy3CnCvEgCGUjr4Xdy03bVGYu2LZxa79FAspUwk+pZHojCmxowKdD4aOftg4rRaWm6Uop6N1A8j5yXjvFrAEOgqG6YFFtrxZCRZ3yLlDcyQCtVLxgWaE9qWWE9kTboAGOHqxX+Va5irTWt/C9eqC9Il7hy4H6RJm+PmYf4YChk09Scji4MnFsInYKSdLhwAkRCEH0br3jtJjzHTww+GWjRdP+tyl2MNltkaoSIz5I/ozsl+TiwdU+SMQSeKx/SG6hFZGMliq7pUpseZ0Nc0SRSY46T08OD4F5QEHOSBo+gjQGTY8HF1vuUmhLHgB1zV0NJoMFIttgCANOIjeklLw0ERVqCe4iO9hAbCjU0pQC4KCwin+Ttg+OksluQ3ms1UxRIc+G2Xy3WN4OaPnTGawEqBKS5u3GyAaqfIkes2iHW5ehvMVAlhQGdoJ8nGvMcDGAR+UXJpYWomIg+fdC+kuQynOGy235kZYEIbaQx296QP/QNiCbMUZLGYNo7LxHNBQe3SDnsWABt9Pkw4BK4dVsls/G4wt+4n/Gs+XFcpYvF7Pi3e1g8UH4iy+St2qJF9kIc7JyndIQzZhbUvgvMOWlRYWVFVkY5FRvt8Xf0WBI4+fxPja1MDyQ5JeXAzVizmeafpD+6eggQBDtLqqqDv6dVCBF/Uv4/8wfq4WGS+lyPUg+YuuGHNwWSzxdILGJhl1eSgGZMRAbcrWSP/AQbWCBiiAjH3iXvkWUWUTGRSZE2M/AN4Aa0E0juydW4DFWfUsH4EPOe5DnG/nzoZl8mK7p93S9kz/y7+yDQMApjDMQLwII7ADncMpoc03JWQc6Li/Wtn1AeaNn6Cj9sOU2ZzP6F8dBNfNKbcqadmRBYLoAtzw9YFIuX8/J3BjRqDllbZFyNi8S1WJpb3EeaMkXdGQxSPwZTKibS6pFo57TZtDxVfiBgtYm/f7Fjo1XkeJroRgFXCjsQcFkGJcaTiHL3uoS8gQH9gsojtS7TaaKUgjEEfBwTiFA5Jt5pYpgxJP5dKg/v8Ij9dR//vNPb37+6fSnt/3Xv/zUf/2C7TNaFCgRNjgp/FDP/tcgAw98e/7rcVNfke+X3HTyDkjnWz8SpUxVYSeDUwChoL0zqIAAFgWGUqhJkJhGUKlBZg3jbmaZ/vbB/G/7/cDql28LL1lUGGqRS+WrzbbILMWpNVVp2zxRrp/hrWIbnnQ5jqyk3zR1zr1kTVwJZipj0msy5aZ7oDWPdgFVGeB5jsTDsy7HcdeBpexpw2texqui9ARj/9/RDFlW3t5YhLlrCZ7OojsE8cPAr0OKApdlR8dZlGxRTzoqtpvJ1Vs8S0LfMmfHIrLWdRACa5MNd9P5GPs7zm48B0j3W3Tr7U2lfefHtOjVDquFHI91NtONq+dATTzremlaSPTYwv5gLgOOLXcG8TCMYM4bOu9nuBwF4JFVyPjGWQ+CMCRgsNJ9ArocSONkeG5wpDzLllJJToiGyNgRcUE4klGWOuQo/txxHZ/dzZpD8m0nLRURJ727d21pboiNpLc1MzRpzNh0kF6l9TOYFc1IEDifr4zPj80C0B8ZjYLn2BDPwVEUyKT0/YPd9uLghN9tNisYQYIruQRjn3Ea+Ty56JaHU50jtidN76KCDr/m6OjLrPos/wHnuuYZr4AufQaCdb4XQJQgEy9IoomC7cb3osPFZ0ufVB0scb2CeeAKkdHo0DSTCa4y/VuCCwcHEBiZWUTh6SLH0Xelfi7hjGGNQlenTdKnckEy8e/R8UTqjQZIOAWCazbf5RT7g/y6iWHaWUrsD9zEh+Qqd8g1OHEe/otzF6vmW+XjtDY5sD3djzv8K8+/7BRk2ovqAwWWWNIon60FFdHZsCqwEqY49mE2X91EeaB1LTwwWFZXcVjQ8ZRzQRdhOf2r3m2fgAaUrwRc5K0N7OINoHE52ggId+5S5S7lJtl8TbFGKio6Uc0mK3h/IGhyxpoAmmSLXgHXyMsYXge3L5bq0nesCEe9LgJGB/pG0yPaUj2FgYxUGS6USOx59cIadWS/IyGRg13V+Em16a1W4+614/vqp0PhldPz9S5fWq4Q+sJlKU6B6B8ougou+xY5WMDhuyTWv9ygdL4iOuzRDgb5JNJft6wpydu+NZ24ZRIX80alXtYamhmeXlap3Kh/kvlf5xjDq2mYOWAqu8SvD4h5sWdDGif+QrPAHgSXYrF6xV5palQqXs5XQ1AIX6h9b8hWhfMPMZdQbyW3qotV3QS9d18VVfLQZb7ovoXIJVcMmDAiHDM4ln1ZteGk2FLxnotGg/QJ0jBCZC1UMGIKj5fvLij+hrwwWRU4QHFCKeqod0PIB7fscyN4kquUWVAtqfpAXYFvxzNJUfCi6JBek8QJIi8SPYHnT9qtlulfBE1BVBSTDC5bcFoyJ9BEjIFQC2VflMOdUoD67AAH26GmhYlIG2GWHqm7vw+Ka4mBJj1ruI9sxzWaaFjATN+KirzbhhfedZgnh9kpGV6YqVqNxqFJ1QjC8IBexPFsEYtbSItRbCanVnMCkqsPjXi4P0yKuT6IJ297kOUMIWa67iapjA6wH4m+jToBcC9BJelw+f6xaToeenGAvyNwK0pOCz6ZuvsT5J8Y/ZYD+rSVfDSV1E8QNIIOIFH0FJ9EQAckMiCBdaMMtk3KvfvANmZMTjAFZHkxsathnwr/ftine7NC+uMBaynD/1nPms1dOFZ7243XXhhGX5Vo3KVpC+KLhmNgf6fx7hZpO0ipfS2gbKXSLo3Kzwsek3eozeHvwdkZwqL8MrOonNTlJZpeOnjnIBXf/Cuk+BJLMu/ybk0XH+ron+rq6Ryr73tOafH8ZziVQuUA1SRJ5D/Ame31jmyYsisYLzU+AA8iQYhmxB5/wwug2L2uDb8b0lGAWQwuNlatkJZkDdH7tGlfdMUKqZsteum1nMFeZrj85qwGUCqHD9Y60IXxoVAbpRIz7GoKpdCUY7RKQLHkgyXDZqF42fJof077fCgc46Jyg3UqJHORgw8MXX7sKfalNdA0aN/F1xYUm0vSr9Hw4+9NgTaXEUlsUPNseh7NOHInLBHhcCxxZZGuRDehUnR81gsxVG0kosbpJmqtnwSO7t0InojlrNltVcKSfjwo776V8Bz13Uv8/fJfLUWKKD10HHHVDwVZZYwij2Rj2BU/VXnBkcP9l1ascec969IpPCwLqAW9HLTLRlIk71BjMTSFGprJXmKBu3wKMKW8tuz9rLdOxGXRUMgHK2q1/doJJm1/oAwK3K7lmPt+yXwF1MtYqct0oAigYUH3FEIzzbuYiwgGpLf6IqJLiW8hDhp027Aat8M+V3bAdxhur2E3xgZZgD3oRgWKw4ZTahgvNVClCOHrlJYi+pA2CKFquoZmCQQOWoxEXEuE39iQIQQm62TNElmBgy6o5kfUHLo1h15NVVsfN8rWReM6+0hZ2pGgC9/OPlKuLvUsH/WL9FCC/bLgZSg2R20nJ42aJJpx9pCb4eS0xS7tzx8b5TPt60Mrnm2t9WMQ74hsObFU35hm3oJe36j0SWlrafP5cZ7jeTz7mI8vZh+Xww9qUixdNYpw1jJbNgOF1YaojpWBwiybDIZUOrkezKA05oxTrgFAkpwubNMGbpNUzAO2XMCJwvkjGRlH5DSmCeh/DlsMVnEzCz1jdTcdP3S0od/AA8t8BqVAPtUXu71mHj1/FAKtks+yXTeUCnNWr5lDOJpo7aIE06On9w9Ea2yEWmQWq6r2HLmO6qIQVjjD4SAtdPMEiuqWUBWpnwxnb3uSiT5Vo3lcfGywPVC7U9WYuyAGdHFycKMtYN5eQC6OW05WitlaMxn65jiPsnyGwN0P5FPYbixIITRl8wU2DAFovH357ekPRLwAYnZzBFtWRiAAny1kF2QtsxHGr0uwrwxZ8rH84X8NXfaNBby4rYmoXOiuXJsQ2yCFFRGmO+7cg3x9aRIQwx4mp8ES4kFsaKZcZzAL2u7IjoNMOsbaLCo4sDTaVqulDXPUX/mjTypRt7uPOBwktNEntsjIjCA/GahS684jithYrmzJbsU97QOifdXJhCVI+VniXTfMsZPpK05yPUo6lccun2woLoBELurpy4iCQXNE+p7d64GmZ6Yl7zUR6gpYySxPXJEo+P30nOPS23j8yv7MF4BXRKdno5J6mtyqkj3Te5twlW9+Fi57ppEgSsWUp8WMCmruwKkRseK2aEDiae3enu3ZBO772qyBHoq9DNYtL6VNPnsLAB6pdHv7bjzVgoVncIeDFTb5AxQnbJ4DPKPOgUW8uSY7zRJqsBknB5tRkpaj2LU7+FgwwGYIakF54GN/fBbrpexU+lPCjS7FYqbnZKIa35BDEW9GyyabRbLiviJvMaFN+I0lhroRkOYd1ApzrUAPGFIqTVGEty2VatUshEdOBRIUdTK2N1vrCtq3/Vya7cHRr+KcSvP+wscB0WtWtGDjJMK5WVup2yzlIU0Bw+xZtUtSYFrd15IpkbSXYYI7k58cJ59TZZAv9I0vcrMKWfwT4QjsiPWmtJYDE5ILuuRrU8NXIyK1UzmD7JYjQOD1zXV6unZlUQ1VUlw/VSI1qa1peDfTleqyaTfW9Jas6XCePT35hoPUpBMbGxHrR8FF2ZdUhAGU40snk1KEjUu4+/IxuT2/FTtBbTL8wbTxgZIhixj7qNVC3LBbRYp8HIx1pk2iR9jWkIRYXKnl3cmcOE43qSVHXnIHT1BEEgXSohFDpDKGmxZURlQhKXEJFTSu1HrmiD+9hkulT37eZGoqkiAZ6yx+lTKWswMndTFlEPdyH6GCf8la8hX66myzEX3wHk91didrj4MdNjKQONVK5LNwQx+o5AcQirgLKVHqmFUNhaF4q+VaijtwwGbasuNNJeEEOUekaKPWfjNmUeSYzu8V3d1GJRVgMbBcvMCS3Ki9dssLysMBKaI4vqXqZ+Sm5oXDAjrr9rxIJqtMfySL8Wq7EqtZWkMl792I/TfOxIeiF0In7lm4bjNNaBewqBcQxhSiYYIy122TK4XzFklerGL8rjpcXaAW0OmmlDSx7V42Kr9akS1ZvXgm5yoQUGjBzzYktTDQriNGYNttoZTGknIv1VTO7yCRXJDX/s82ybPdgfk+Cxk9WJVGeLhX2uxcDMwfWRbmhW+Fb2pOx2WBEvgJwT70Yzrup7SpmSTLHD1qlc6s3lQbqBs7dZSYIK+UPMu/041hCL8fEBcFTeFUbODFTcNXPNC3sWFFwW+ia6rEIFuwimq893Cs0A4yZOMALwr4xbGIpA4rFkHJ8rUpbnLG1MlDxO2m1ZANmXQcDDeAlPRW+9PLSfHJQdDmBHpnzxZVtA3riNL7KT9NW7kjE5xDmbyieKjhlYbT0qUj1imOfMkRLxr0lLBFey5HVTbaz0XaANzF3DqpkjgkVz4FgInqqcjLzhBnpdm2nAlAzeXQYM+z4XSihQpcktxt7O5skYX2QqIcn55MkKBO+dM0Wdjy59M3L783J9V0/Jm38ZxEiqyJ6CG+zUW5khWtsWxEIGC+a0WkdARMuWWbKpGiLKQX3NhNBFVNVZwOT9npm5pxFw5Vwm8ehWJkei/xomXmXXoRKrAorWM1OIUXg2Ki7TKUha+AU9V3hf7Lu1GQknE0WW3MYHms3kZJQUq25xTrnvutkSNv2HFbG7LozsSepSA56KC7G+XYt7QL0sK0EC/Khu6qSMmalld0L+c9PclyGKCuUbNCPXgvSAgAoQACNbh297zMTt05CBRJlfazmVRMuhSC6BRrIHLwc5GT1Ww7OYXU3aiYcd/ugkTuZQzXdbtyBhJ3RbVxVuIsXGSn5IJaBV+1LSHsxCKvxXPwWmPaA1VFSU422S3VBv/3AFQFUFkjPzxv7NVKu7IRp8nyaBzSkxHPsFTDqulT0XwtxShkG7k1LVhuWqmhr9uNuGkFL541igZpBqkzPalyckvR7ORGsOwX+urUlhqCfimh2oPQ9iXCy+Db7yP3Syl9uU4dkaeTeVxyvTZV2mn6awlkXHlM7sijGsXxNGty7nC7SsAakTo0w2VqBoujd0oF+QlqxGWjtlCxF7QZryMra0swwnJmZhPXYYZshLFEw7lkBceyqrOarYulEWo1WwdYQNJ2B1JdwhmavndQgiTYtjso+vfRwefs20+RZEdzEEcAZ3L6guKIDNUTGGlsKcgJZcICM7NbThEvxL4xaBn8Bh2J7vAWYhV4l6ngJ2MVVyvLVaLshIU0iQ45QVirFQpqLXF+PC0y4Q9XFBuT5RpDbdoFWiVQejBYp1PPjfCSkQW7z0LJihLlGLkVlHkstclSG7a/VHbjdp9alo6eJLNbpUcaE1KeQKzInO7Kb8ql3CWNuvf+eSwG8Te0a+hhvUKnarcQH2d1TeBBMEMBQDKGHAAJchdA8p9sJ4NtrLHtJBMZTXI5v11PoFHN2eCI7KlgMwwjFzHPlMFBkJcj3BnXKkbZKqXG9AboG1KWiWw5iyzretFFg8FgFl2+8mtarmgcNZ2BrfX02LqUizMIzf/eTeABuFbg60C2ZF71etYkAt1hxO3SRSxn3QoCxINgxqNyHIh6iBNBNBhVp9RmVluFOSezLG2Fxk6BIkD1AjpEJP3q/uGfxRXEj4FWwL2IbKZSX3BFxxp1i4aZ58eFeDttUUDFlJTBkP7UcTG2x2ZpwW0BNE9CJwCm7waFkDFaiE6AKWTDlGk+pOLYkMR8L06C1RnllGRgEA24LhrFRqVD4CL20je6US1cNYJ3b2vTUVSTtF45CtByPXptIiSgO4y0jQLhMEUQvXpAEywoOROiWNimD3EIU+Gz7Bqu4E+wp+nq0PFLxSkYF9/aLuBxTQ0HZGGoxo2nbukSHgZ+4/bQQuuGqJ409VOibXXfgcC9pVQQPpBGyst0yyqw3wzDrVKeFM2HsKt0KtYItI2L1UcF9H7SBXPgcg9sOVryXmITwhEb9G4gqNWgF8HdcYmQ0LxxyYosIY83hsi8rXRJj+qin/Xcc1cmCKpS9jV1azWkO3vEFdUNGmeTi7w0NJ+za4rBjiLEku0raUkNqBLtSWZSjP8fP29jMoHZipmEktZURq12ZujWv1dSk7LVv8exMRjbCErd8fFVfVSGwPyy4RmKNenLT+qtD+c/uefQvT3rBbjoEw0pgoRqNxXseCEC07Tv0XlcjmsWwKavjlRcxFaRZvnJcelNtI1uTRnAbStgN+7qcm9MoDXL/1CS1h5KnJa1Cd7QljSsEyU799QppUX31AtpbTKzetKM2ry2/7lJWm+zbTqSBZZxg0ZzyjxfjGkgDtFtH4SqNO01Id2EPJ/4e6iufCex5Y0FiFNa57A2zA6hX+8jJrKUxr/BVpNbiOFi9INdQFdqhIOv074Fx5KB/apuD3Hqig0RvanFqZ1ghPFiNGfb1BDQ3D46jJfl1dJ2oQMhmxSbTZPgtPXMDUbdfmOr65yWRg26K+65q2CoCJdh64i8jwXyivL5Urjw0B3v1ntMeu07xCUEuDbPn385tp/qGHtTLMrdwfyzqKRMKmlv3JfGRLJRVtWyyHSrO/aU+qG0mYj9afxj07dgrsZb3Iix5yvysyrumz+7WoCAEdd6GB17tK9uQMgRa7uwRG3Y5HcQ2pQ8USh6JzwtJBIBR/AEdoTELFlSTNytNmlLta1RYfLzWMVuLew4dGltrQSnZY5fyqE91gh79eOLn7774fSV+HOogKoYxGg1HFgxSWOGITBTKolHqnRF5CnGBkrifnKrjJUsmyVYP4EngBaPPLI5pCuHFGGvkulsR4KTxZVaIhMbOG7SJLSMa4Gn9rkop5NvQEVim0hQtTLn6n03vatt8pMr6A65Cw1+DMCFd4qkVijkrsjeiAOjjZR0YZvYskvEfVW4zTOrXJnXSlBwv/+KImujTiqfJ/8+YBNMaGPIDI+8mEqi9M4yDdYKnJWZURRmFh/udNF5tykNu+QicybeYYq8XAoRW6zOuUNxVnVWUX3feGu6r6+ulM1TMZSmtVnhGhr3Yi581l1dnTdlBfk3b3Y0YoU9iV5MY7BHAMUNROGvW5yPgkCTQCJ01VJJT1qlwJM/yYiNNTNXKzFylI96QBjH5TILkYMM1NhMFuS73T57reilVIWaqoOzrlNVrem5M3TVebDc0ZFiRJtcu0erERSEBS6Pgp62xmhDEFAqReQr4ryyu1IsxqusgRpeROKDzp4504vCSsGdnqFGREtzXXiAIBw3zN0PKZbSlJt19C5PDhFyvoEL6Sn/iNj00NQATzQZ/s1xcUYTzshErNW1g9ZkJTy6kNaXB6poEWkHEUcWyOROgb9NyKPZFaK8X0Ei3rBEPVR8rCwjWh+h3ky5xcIXIkrocq060Ss8mLBecRMW0aIiCvYp4D4cqPLsEsaiW9eERL38p7EjuVPcGUYUKskcWXy70SFcq5QiJoRqyrFJEWLihyKcy4c0UmGTkRkOJaiBy3nDdSBQFjylxCTJP0usecLtKAndIzYqVmAVbweadgBOveC9sb/2zvr3zC8drKcOSSXrgbwhytaYFfZMto1Wo9UsefhrMO7fHko2luCDTsgCk/7tbRHSvFgmwcnCBHlUmzl029s1LR9Tco4xX5zSS+9D6pXayEVEPy5ZaI2ubC3fP1iu+iiHs1qswefJqSSWOE3Sf1dpAt4okvwbShPQ6BYuLtoinDkGN6CRGUwaB6zirW0dkIsor+SjuYQbhaAzKgETiaddQ1jZsu6t5m1+lowrjnExKPODvOBdVY5z1WWjAlr1EoH2VIDrAupvD5PUScfwmJMxNOwd4WQRtMSIwYWfANDkPzFm3hWuKzkmwGJpe3hYyEPNy24iOvnCmxdvfvn29HvU1Ayabl7cltgDXzvziWW/SjyBGHuqjWe9KAKknFUIgIHy7KdPARE082fycdLBAkBmrNa1XLh0ihu/ya/d0BSU5kWVKWemAl/jaNPnXqt8UkJzXKcLq/uQKfijD7ZnuitEkBq3H4/54iLjtEIGL5WOXC1NttaFuD1XvBkRcMQ3NIxvGo6EiUc55OUjsdBWMRRvGDWbrmw2hp5o+b22y9CRV4z0CM4uBt814nKbKmvGBpv7NqVR1TPGVPsLe8LVp4f7h1qgwi9PQkwYbpPfRtcBNnu/IgM0vIgRXPVKhGRe5SBInGrH5O3sFW0WV2hU11EgK23TGrW4K0TJut1alnn2iNxuPFXjnmYdpdG+sVaMwVuVQtNZdwnuNv2g5YgrR7H5+1zx6iyoh1c+7QCqOo+BWd+YpkWZtRjeNWBmknrvW2dQdxgMxrRcTfNbzh7J9q7zVU4KVcqzlLPJKyJewkh6MKe8l7cJ5zCG6fRodWUnDvy8sHbeKCtrNqu+nsD6Fb4Sg0sSvUkujqEyvkX0wQs2g2UpR8vziyNLDWqKDvevIQHunewqo1E7PAQMW788vOOFGzdy3XetO4Wim/FbaILhTDxqPGDDkltcq1KDIIAUOhPO/6kfbGQPrDScMIOEBIr0xqGVkxNd0KXrKL6gFVrQYS3eJOlLi5LlIFUU0pvcToWx0HSsZELTMa5EtK10EKBtG11LwFF+POzQiOWEuqZeHRr74a9m/iDUbYo7Mq1vkvQbBHqDbyqKi5LB4aDAOSkWQE+PosuQzmGLoBnrKAP1OfNWE8immSRXodJ5QRT3q5kxkiDY8bNiFE7U9MxHOe4XR55QxUPVQEQe0xWaIbApj7JyVCBYg8Vys9m5W5aqFZcV9lmv2C5+m6Q/eBECTYg0lTJQNF4mtppRMFjw6MGdiGvLQ9NVkixWPLqqZcB4gHeZD3MHWihAvLXRsdSEzXMW47VJEIflSyTs8eN3OimcGyaZtriBPIsSBdkKQ+CGPnbYzXgUZC8IcgjOVgBqL+Ga4zVdKvX0kCFBoEO1gPA97tr6g6I7NG55buwNh+3LOxzJXNMSOPaKn007dm6vYxHtDfvSbbeSH3SEZ/gvzdT2wLidGf62vQUiG3NWmQSU9sq69AH++w5BKji+NDfHQTFI2Daj43GJ7ZvhJnis4gPQ5kpAiccqqP10DbyXfhSd3JaSU8p4fv75L0jBCkros0ZwBdrrbLm5FHcPxTK3ypDZtzGN1neVFZZanTqfwhyS0N9rx08YI26ZdpRaMwpEuvEtRcXdgvxMQ8ohjeGAdOjY21mR6FYb6V2ZaakQAugxefyYUmqQfsmQkYazOzluRIgWsm3xex4M81S3eOCFwVMqLLYAUWNo12y2GJOxzHjGDKHTWsdXLgakv6zkHiJ+GLHXLkiVeJIVlyYqS8Ti0jHxUoak4UNFJ0QfvJlzHAkrHnzNWNEOpf550rEOrqpKUWVAKaedVqtzzAcFeJRyBct7GCMQ6gQFRMEtROrtcWMmbZx7iGjRj+9zSFhYCr8/K+mCjQUpqFUJBGuMel0o7J1Ai+fRwOfaHay9Z+/F2+Ofc/9LdjzCMTuH5OQ4akeJ/CTDPVtQhqCuZSnLfdyk9UoXN3vRpXh03eusfd31r78He84hPHspYqzKqWJRNJi+s4YaVssOTQx3h2okj6boez7SxG0Loz3cDckXeHUBwozSx+YJbk9EtMXzhrlhMHNzzYC3kueEDDfsLurEymGPKZFXZ1fwJ12OsOc0CGa7N8KfG69mvBoRY5/bhLnnf2Wk37aENLBKx8U/k1iWkjordeDPakglINF5SGy/YWelba0hlpXnocfaU905UEdWiqok71LBQUhhRTVw5FKu3D4nIuFrU6tATz4VZ2e7cqYS6DqLXEu9o0bUUMURn8l8PKRnTox7LvZDv4F6DeREk6nsQjrdNv1UvOCWfNM30wvwsvnUpuyfIxITJrji+jr5EBN5wg44sZ7HKvizlJKo0BYZ6LA7emp6ne0wy9oNoQ4iJJwTIbadvE0WyitXf6vkO3qRlc7Xye1nYcW9ghcqFDo3VWDATyaNKQUBvX1EFTjM20yAaWZsOo0JJ+8hnubZNaiQGSUNVAIWfkthwiVpjLK6TF4st1rm5wosS/FkjKuyI9kXCdsILKL6+RhiLQGsY9nYtEMt6e3gV08abriKvI+EfBHIshGABVgOv1acfPOr4ecedaRlj+LCFm04podjczv6HSGuXk81WgGQUuC+8Bh+r42DIGzAJKARXk8Nvnn4qzVfCBfGIgsAErEpoohCka6sOTSzF4j7PTYSQ98Byo0BqO0NC0hoBlDXiIVF08xG5bGj+IFlHlBkXCUG+PGddgMMRggwaSBOIRcHg+BBdbVPyVG2jlL9bgl4LtxW9lDkTtl/AsK8DlimatCNEgCt8Lrk8/mHoI8YcqhNonPpf1YKfWPfRMwcly+740mp1uDr0iVYc/KlaP20dFB6OeIFCq3toky3FL3eXBOBWHH3xiLxTswFD555TxvVQ9sXp77oKGynDKV9DqEE5HNWthymEdoe5cCJO4y0z6EOzKmi2Rnea1kWysUOrF0LkR9QsqMg+Pb98Hp8Cw8wqGe9IEJq5bm76wVw1+N292NXAx+SFNbDibFzWOqKadQkz5NUJ3j6N6NfeJz8oFR1p5SOhuHoO7j5zBNA2C55O11klCSuq9viWLOSsEmHzC7AsMkE6XRipVjS2aM42U1akTOq0dRdfHv6k594RmTiLuvka+TIiNdPOkNxbwH9wF8T8FTzz6J6Bot+dRRiJRpjLt74ZNau1YYF9ZWhBlyCbv2GpddSRjCqB6uNxCpGaCo+djIguRouV8Fls0gMeYdFpkzD8UoW3kqFCXPFHGOO10QUIRRsn5W/sx2a+/GX09fJD6d//uXNZ6VL4y+Lq2wi302zgpysz+KQ9fW65WRkOodS0SnlgjNT43lZojC1ktYtWdide1cnW2sXNI0fD0ZbS/eKn81yDVjP4dQ9xqJY3p5NOEWZG2Vkrp6apUxOz/rdrGB1es5TM2R5evSP9b7RdBOmFmbs2hFC+0FwRM8+Elkh+BjkZvVyBP0/5ALB8yvAi0KeaZ1tEJszyKhkfrlRUGuE0GzUDoV1ZpwAzq0rDnh7jSLIlEGsjRXzkXO9IZw6quSWdRS6hlUYXtFiUdst3RShiYvNgF0syEuKowBO+WJg1GjiDA7wOCHh7QjiF7roOR7iviumXPas3DrYNUH5khfBXiNcjlU+FpRWtxAPR1vk69AoRmVl9vffckkXU52SpN/kD6jiLuyNTcoBHchRG97Jl8Z+Aj95dSQslpPESk/VyWFFFqQSj4zdZB2nTHxUEUXUNwmopVpxwxfm/bK4rSyf0t0YYaSF1XXN4O6WijwErudMzo5WjHUnlyHyFaJ9rPTGsjZeLVo56uaOernv8RPDR71lrNQ+3yDXP0jvvlcgbjMRtSV3kFMv6mDgLyqjroh+esrYvCLuswJ27fSPx0YY4kMBMz623ACzzLHKlgXt8gEp2mUXMO8WV51rR7G85Ar6/+nm8XFO18FJzaQv+1B+Pzsr9Sn94mo5w9WB9NpQ7jrYuTATB5V/WkjhvQ08JLsmkZe/qzb5UINkqH+16cxcJKYnielOIRAxPXvQTB5QCfK5HEFFdtla3z7oJuBXVsiRpdOGE0JZrKFMLV5RMLpszs60XJbiRwONq2KUGTOHS/SAyBJMSP8E8E5hO7ihaqe/vP25/+b56U/9b1/8ePpXLEjrsGO/fvnT2xev/3L6I385sr+8e/nTtz+/w/t2q3Nofzh9+/bFn1+9fYNPX5blPv9ZBcKmzVH7ka92m1Fm5S3X2ZEUPHFcL8wWQVcuBtjN/sVAOAn6qFZ6BbSH9atfASmcdvABscKgOOqEwQ7xhSo/uml/K74HKTcPrVIDKPGJPtSYyf4mZxTtFJX5b/r+wQFsKo1uEsh+9Lcd9DtjNKfLRowcrTNv56i3HLU4nao3FAM9Kv1MrGVor0cAOY4amleMABZ+GCQn0iMNZ2EELp//FcQyyW5udZyiCxUunRIiX0QYfHrdcnaS3enorbWBRdyjC+blNlin4iu33UyM9SyxyGws0YObvzrcitlkitjLoEZ9RcOchQnoijCURqNrOmO/g6+OiiBXVin187Oe/cX3tPPmLLRwEIkuyIsdjqloyRJg6tY+Ya/RfoLqkVI6opO1eMUMGLmaIxbL/O1BAoOuggEFwPYW04ojHzonTqehOJDuDdP5xhW8Ugwv8hXy41b72Gw3d2FRjWonTFlThsxIWsexbTBny0h9i7nCiEhPUaFWH4zVaxpDlGqlNbSmq3ECcTn2ZZPqhlrL1WbRv9wMbsN0vMF9xGNrxW6sRmym5noIXBEphYseALjTg1h5YsK+SNqHh4fVc4TYT+ywyO8J/Dsmu8uBaGAodTXNrok/365gPnWxg53A69Vwvroh5n2RtZKfr5diZOWZZK0RThbhg67JggtEJLJhik3XxXROQkfyiNqRWSi8nZYk5uDm8lZ0p1pEsQwvNwHU8Ap7hVoX88Fl3lpdL+k+9tfUb7EX1h+t1rd2EEZ3w6iG/h1YL3BRdT1TpJv2UWxPVQETDE2Dabw5s6OsIvuyE8RVm/s7fxTak3IJ605kw6NYiFG/nBtQyO0oMgH6P6F9iOZ5S5RetvHiemRrI0XiSOgS/m3EVB1B2jjjtHgU1lsw1+USeTrGnBrVhPkoznsfaWYglOkH96agU3YecS7mAodZuLjqc19gM3FEH/oy1Bgz0gAge7y6uOi7pJC7zECjnCA8Suy4RXXelFqFzR3lilK4AFP4RGt5yfRoNVXuFoVBlyuEghaStRyd8me6NqFVo9m8fxADeme2aLe0jdV6jTFBfPNAHfFrjdusJp4lrU5wtlQj3lYUzcfx/R5QqAkOMax6OVjLXJ0JqG2s3uFggSxYDq9O861VLKRiNAJMcCnKaJ3QxK5cHnjYKuQQ4P5IYxUc0j+JxnQLitvbEZo9fbodczoeR1FxbGP1hlguoAJahiK31JuyI5+V7EgwF5tnTKVK485zixd5FOLyYpwl0w+mqhv7OjQKIAuTKkDl2zqAt3K7jgqwqP7cN97NXx01ujXgrQjcXdpm/EqtcSSrT5WLrPetjn/pWOVLAdtQ89UzKS6FcoGuYhKYd6SiS40E3BZKkzfZ03M5WQvTF+0+E6lLWcj10sbijFnF9Xcf5OJc7owEi0uUGvdYbYXa+/oy5ZsVCppR1icTIWi4sx6zbTa8CrHz/WpO+bg0oSxKNlLHI4sZeUjQfISKGoJYorOp75EU6Ei3DiJdyYFIGogBuvnoS9FaCNcBbsNt406vEsfV2iwTLRYqgg0TA1XXoYN63ZvwszpjsyEiNQbzq+tGyaCovDcidyu75ddMndlHMMPvW6TIaSv/+lmVAOT3LtVdliI2v+KQDbNLGDowkrbOG58rd8ftE8UNluBNHeWX1dQumYPV5JqaX/E/W8dE6SEdDOFmUuCWLKhN3eEGh447LAPnuDNq+TGO+65yFxZwxOdI9dndlj+7dB0u21A2Hu2MRuIL5J8ZMpn34JndmEjgS5qiOsVojBAZ/EEo3G/EhZbuqkSm5pJNsd48KlhHBWWasQBY2ETDniGAWCq2555w5bQOj7sXZn8XqEZoHFHy7Ida7/NnPRuOPwnU2hDzdQAwjboi6upF8lPO0J7DtE15LdURbyuUah2xRjSJiG7aeCYXQn6vFZcwjRG4kWIVVFGk9B3lztWL7Mrd3bWIDB7kDqtp2ULHyvkt8KOFT3zDkeDzmYDAebwhhfAdripOT1rg2SyhOHXfPTPEkpJKwteTsNDUsBYKNstSvltXYY9rOK9KqlnMS6/YxcoqlnCvR0bmXM16KWbmZoKS+KVsQSxNmvRvvympZGT3UsM8RopH0ASsW/OJv6H21jlrUhq8ioHK6AF82CrPbWZL3L9WpkwVpvE82irJQgm1Z9/HGjFaJUrasBhDA/qkhzfnydLGV3BTJGCkcZcUchgfXoBSPBAa5EeQbYzDiuMRxruqhUCzGeo0m8G6uXKN1ay7l+y2NiK431czh+djyFd3usD/PelQTWxW0YEBy6XuIHSbfJ0ER7Eb2QX7O2P63XIbKWYrA1SgfeesKCs/su4Qwwxl1qGZS+0L8aeEtGSIbJSTRfZstR3MHivnf22nLuF2syESRl8PNvC+/ZN6yimwTkr/HgwulwjJOh1RGN33y28yqBc+DsQ2HZM8SH6ghhPkL5lSLpZrigyS/sQdN4rPkynCqsEn4zIj1xxJdvHDbkT4uSgEm3sZBUxnEFxNSr3Ikx9gMd9Mvp/umghidgkL9yaCmCGo/AB/KUjwFj9Ol5eXO8Ty/wEeJkP+dLrO5lSQnMTdTqA3HNOSXJEjxwzsORLHwJXi78jZwA+I+nQJ45s5VkO5pKMOfMUoUQv8V3iqtG8ywJ8GywEsZt7AyOYaBclk55v5LlM/X2WrJf68IT41gxYL49ptVjS+f9tgWZvJu+mW4vP/5eUrmP3M5y0e6htafkxjlwwQs2i9Uzu1wNxn7IS5gY9ITp4CsLaHjzy8pJdU7y2Whf3tJ5jhGicEMLR5PIVhPsrAU5tmjUrr1Uec7BlaOcDi5SokBDXwCn4l2CvyIji2ws/BxYT7h9HqJEn/M1H/11AuCmMFcVZQOqwdXFrgg6C9WY4fI4aUBlG2Kur3L3akk+r3tWURGyKzupUtwtTb0VXH/Ibh7BrRL3FO1+bdIlf2Y5/jkH7C/6hBxLf6PptTWqK/UMA/Wj8Bo1cM7whLPkfKtefspS5rwVtn4P+TD4kQH2xFkQkHJKMIpvrD1U0K26TlugUF7IaU4uwCAnLZ0QO+osjYdOrFb448jSjU4QbgDUuzA/5X0IQ+zYAjhn85tdvBx8Gi5SUeurT5aqRkAA+3SS85oPt4uoC1XIK8E5+5kuvwrsEBoHhYl60cYeKKoGkTVugmHHkGv6rbuO4gXorW1KWXLC7vHDdaC2QdSHX4gnG77RQigWfbL7TgpEWqDLWErjGLPyVUIemgvFdhOFG5MuAbOKEYWSfqw3ZYNITtucLlDXOQs8uz7hBT7sLo//LsYDjp0u9z8d5ET27jaqY8PQ5wfCQRR8AO4A0mwHN6Rl+eyhcaPz8/UZmvh1KR4iib9BjwG+sDWmZECCLlXZaSNYUNRM1EDFqbya36e63+TvivD2TfA5fRHqKqt43X1P07mEUcaiZtQm++V28qd5XtFky2SCKfT8waqwVCOCoYjuWWyT76vKUeqLLNuktBrUSnkZ4hxZL00U1oxpQihRp/imd5OFAvzmGtcJXNzbZwH48wlEdSHwv+/d6+qHzXqXfXPm9qz+uRLNNT0+GBekFdmknfRPugQRTzevf7+qLGuk6jkT5ZWSFth/BQULVDEKEZTNiJUlxy7LkReOclu1JI7aJJUxamJH9nAu6wqmn1Qp3WoiNCEU8KFCFHqX1iHSXcwTM40o/mO4qpuYGUlPzviVZzzxMWa0ifJfdQM1FVtF0zvdTG5g0Hc7/FPbkmGyFKoUCEGRMegqofvmFvTo5s/LChoufgluTYKnSDT7R76SnVl9tLuca2IlnkzKD8pXJOOXNkfMrPujpv7SXIrcutoACe5xk5/V5AiHzetN9tV2t2cdJcYXbDPjFhv2ZE3X3Z3W8OFY44pFUt+gUcXs4tHuTWLydjoWI2n3jTVonE3nnNPZLH6+l4O4k1r+t97zavqk1AAE62kf7ozLVxzdxIZOhb+n3ra+Foyc/w9haXzM1h96Z9LhroP4jyQYDAnyz24S0IvOQb5g3eMY2ePn8JQfI3SMQyml1uONDHtzoq1qPke472+obpzz+KDOrDYw2utKCDNiuyI4N4eJiSOR3ZlAXkkDgB2sdR0n5F0lK+4HYxaeFGEKQchBHRgENmAv6EkzdnC3q4X7MDmPAFY1C/Cx1eDVT2Zkdn8JvvVJRETlg50K+lac2J/PJS2fhRzAGKewSKHQxDzrla1EKz97eqoFJtKf6labEvFN9jRwyDYWJAxS2BFDC+F8n/gZ8xRgYmGHTdRGYWSSipDrleS/+g41X/wv4OwhJhyojC4TV9okNs5teJiSBKx6J91CTKIWVwSYUiaLcbJosthBxk90/n4R0TQ0dK8mk8jegA9WXNezKOsy4N9oD6OuAGuvyIX0RUKdN0HN+wlhSmfx+htpTWE+xv5IKBpGwKtG/1C3HXzTTvtRtkckkHXYd2IgB0KhW9WnWsSgbtWq2rpcbZ9jJLT9iY1VCT6IWCqOIPvXbHt+x1TIceLSkeXrHuei6JfofuynpyXDpNe0aIfVXZA+2APZPDon1ase8ljJsrFgdUXU6WWc6GuqrDR5RxBHAmvTUY4o710iOU+UVBuH9PBIuGXCrdn28YXLCtBwwSap8RJFs+FVutip9Ri10h7NWwtbjqSgPHnJKDXLIBs65GzUujZjUt6DDro/uitqSncyJHks5Jy74raMCSa01G75rXevviF54Htrjr1Xy+k2gfMgvp0L2lsXnL21QXDWIdm07OdJFzNTbrxSO9CNbceZ9te/SZLCJj8PTsEIFqKbUh/9M5xqqPCRH1AkSkSQ0kYzTxXp5EhrkhvCDpE4W6vCInLlp8hL5PrQJNCgOzWMGEBE7bCJUAm1CkRjSvODuAYyfqrcOebtxitTuT7m4I0gStpYwV2wbu+TOBbqpwpHw9iBbkWNJ8MGXB3kWWF5Vu5pSRkg7RzYYfMVyoTBtnEh8DU6Af5upQNuA07zlcpznbJTTK1LM7cVWdAGMrHzf2a47C00HeM+v22eFyObHQ8YDYb4iPWqOr7XPc2ZtU+m/yy+c///jz6z7u5w6u10bpJab4AmmvWWAZOz82ZzYccAAuSIH6l/Pb9STHSa1BhWDIMRqEBE9MQ4G4h5vZTMnyAtEdB7OBYmY9nbBAx0gpRWCYLW9hxoGrnjLrXSKsDd3Z6sYHhfe9iPoobwPkjEMKso7GIVQie2A70ibFmyFhkRTOp5wfQwieKYVdmq4q6IhxZgsE1l8d21ifsm1TqoB5hvVqJl8dW0whFYXc57gVYdyosMJC28lGo/Gn7FT11THDsdnCCxIhoHnCJihcBjJLIr4QS4q9NMU5l4FnBfM4CsfxXC3MNofQdgK+a4sorZesAFlyyoTp9rZ3YvG0JC0qHbntLYoVsvEuw4/RExw60QWc4INLG4dBFQN4GpH1AoRLzC1i1kRvXUn42yvJUHc2PbcQ03a1G034chJW1/9CI7iNfmE8Qmz96LohEp4DO/iYFKITmJJMYDRpiNCHC7m6FzUEsnNRfZqfm+Ln0Dd+zftbuMv2hVUvCXyfBi0OVUKoiQ5v/0SIUhFHtY8aZVHs02CcG9XUtdeUomwPg6Ya4QxWa0UnTslxo2QWumeW5smESgZpl5Rlp7EV83t6LGOWfdPfZMBHpQH89SJW1Czt8fh4zyqMbhnEuCYoMN/KgTSfhCEgjaHLj1YINZ4p8WGHk7Tgxdfqxclhsb/q1dFxYBnhwQ4drHAvyJbT7TxmOwHva8EaRENPz33HE1dg4Rr7uKX4xH6tEVkBlDKJw3awjmy3opbhkMN4ytqrdycnkfKja92FA/aHX0Ybt3elUchsO8d7yz7TZXU6vljYPxvPic2X79jetMsUN65SbP496wu7jbifm/5qtLkL+8/itsjN+wtlfzIqEsXOg0oQdahWyDVMflKlRBkMdwf4n7oeFcuPXd/qiNWWEoWDy4lUQStaUAeZU6coQWF6EH81IwWwpJkCw393Jj1C/OiidyJ/QPewt3vT4a8qZS+GElUcHg3lwDSkOSIhAvO/bbbMBxFth/9HIIMvvkBMdQTMbT2lbOjWt7Z8a0Q/dtRHw3E1vWu0nEoz470F8SAyPGEJrWsBDYsM43sJAVl8Ojmx9EZ9ntc404K6LsdlUAI94VfHBg2UU0LSkk0Nrb/6al/ZrxrWlsEPsFA9jTlQfRtsm8elk3dtQT11Dol6okk+6dh01FHHLu82reb8dU+3ZfUQKsesBT00o712v8uNcmhWFcGuDIdq5mO0ZhwqsxNMTCQUYTXUORhel1bDDdAvrUoqu3csJIj1a4RWJ7LN7Zah2+YrNcOvaFXLKN+jQ44TfdTSQoPJVFVDfUD8kd4cgAJH8U1lf9rw9IZA6WmrIDcIPdo8FjYIaXZWmk9Dw/QofBqxzofy06+85iBX9NyU9D5FAfa9pqsYHBgYOBxF4ePoWyNGX+sAa8BqI86oaPtcFDwV7FjMgxPZDnMFnNF3/HK+KGinT+qn81mDLH3Xv936Gr64Bf3gFLFAgkdYPDrFPOihot4rp7h9s6Go9aiK/ebchmbZm3oZbRWUvOFwlhLNUi6udCHKprhFwF9MVgayCBpsRcYsN9OTb6GPk5CN4A7ZBAaB5dgyjgTUOkUhojtekLaW8jZPyarKdXIJAzwuzryZs6iz7ebjo0IWUPBpe9o6DgtpsOBGXLmULmLg41xUd0+O3DIA/ydMv5/ZwHKuNOonkQYLgFFNPo2MzAEEVe7LyPACoDkvlPVeJEeJhacoHnV7+Vr7IuxU8U5TOaJ/gh6f1FcRVT3pMelM89kmvvuwjFNW1nZ9DmekA1nt5ZWp/RJuWed7LdK6CDcLZnYizGvxrHhb5mXR7Fm7y8MpC3UMvGxT1mQ+wOsApGV+tA5x3/CWtDpfFh8AAkxQt06KlyW9CPfzdXJo+CDiP1Q7wjbpj6IJfybbUNEcycOVah1XzoFujITUEuCjGJSrR3+iI/qrVZVkQkexqJNFnCsyYxVALBxb3XWnFVctukpaCA68JuKeAGfnYeQT0yWvig2nbNAx4TH0m+r/7TEUth50Kao6FAKi9WUHC8MXnXpZPnP9qESvYs7Q5VUn+xceFESNxwy2pN2EyzjQX0YpEY8b5Qt0/ofpZZ+0EjbwJLM8UeY/1qFE/oxgVNMDNkBLxT7tEVS2yqbyUfIdMyD4KzrEP0wtOyJmg9nlPI2xYsWjcxlps1WWXi54KjBRgALTqFKVIjQVHoqS0SobD9GmHsyyA2U/qmJ0i/HnYzEadS+mqGw4yhkpvcmhKv4cRoq3KaobhgWkG+Cj/UQTUFm7pGgbRZ8cMlWvSnZKSnb8kgpOqexwur2eQlGCEWeHzeAVqOis07BuDSXj6Oe7NZlLprwxdzb0Ev6ZaVdFwrp/zl0rMO7EvluGA84EYimDHV3wxBD9BeNAgycq4Sq9HakBwe5B/WgXQ+P+rSN+C+Pa22Fh6HE7YgXbcqw5OH71SIb0yMkueYOqN1bVm0NV5x116VpsoAugVURyJxzAv28GcbwXCxil+Apep7PbQfcWqgXUvxmet6hvpT2kOyNgqGhdrnhdbvS63Op1ua1Yl2By3rq841fRdQmW9NBay3/4urTj67K9wci2bLtDeJuA61qJqxpN75WRjQ2p0jBSCYLgoJJOiTEnQcGcJQW3qoQA8BNaF/eVqbShSptIpfbTsNJRozxEujoTTTNh21lIfVRGeO2mmaBdSEFP00wk8lEZIrabZuCNMLZ4n/w0lhlZIPfJplth/d+DYvit848rpHsNAdyWrJjzKWWEhg7sMWnDxPANZjNYLUncwLkTiHeBzfxurvVnofV7KyJUC9DXDQM9IQFLQkTPjaY5E/oYyarxAroyI94VI/VoimQEoHcgzdOP28PCfJFtnp/SMRqyIfTTkIwpaA8NLvluSHJsPQfIocgm81BB11DA64jA9Ma8FOiGjSOZadIoFJa2PpL8qyC4VCdiV/m1a1YJcSDgh2OlqaEUZ9UYN1jubBCzkgwxF5HDNeKOZ6luRMydjxt++kWrmhmDSotpPkjKRT9gChsAmuVwi1sSK7qXg/3AW+JUbTqapkgqA3u59Up3rFW99VdVfRWx4g3tkb8d2CNv0qqv2KoLTza3V56H5S39oR/XRuaPms7y65aiy+9uAVWNbgF9iG+Bsde88bZBVfExnz56SkSozkvDvFD7ZGMlTmo12iovCXKPMIZrDlbS/bBrnDaEl+Chbu6Aoo6yz20mkVdcrxyNqXIuOhMHEtBmwE0jy43E9sMgvgNdKQWEWGWyFWJo/xtDZhHlgJLe7SN/v3t9+ldtyremBAPK6AkLz6UZqDq2kADzxHVGgkBOq1ldzEgFoYjTQuLOiS0l7jwVwaq3RUrCelJUN4aGR071TlX1o6I6QiTOWXH39GlpedJkGgwhyWELN0piBC9J/A2JCEvUiQdLO23A7dEJYDXtPCEhLcT5TvJJkbeIwAWnjVtgRxO13CCeuLmISBUT7BxbcqelEsf8fllMifVC3PJa697ZTOiShDfpAYRP7a6Cpef9N29P3/ZPX784PWfFjWuQxeYM3MZZt3147nUXyHxq2DNYrkMCV8p7iKEkmkrPn5LoYtHXtZaXN4MU9ErSkgIoTmiXUF5rWGr3oYCOJyYdEeaPd8ZlnxlYrd1HBJhN/raoB1DTWvTqqXgZEwZjzwfKMb5ztWtADEQLoU6TDULaCptrspU/qBIeJ6KJMWOif6Mbemc1pKlX/nBT2hArLC+VJNS1rY9ud8zxTtqov+taSSqIuapTZcqhzGxIhMehYNTktMGNPyVyyL7V8jTRxivKM2ZcQSmplYEDgSIkjiNyDnqn1fgCl+8IJtEEfyePqe/d79+HMJvDXZxtNSzwJs0eF2Xk1aLrn+H6wBkG8z/B8jPGtQNPcftf8/uzAHFYODrlks3EUn7zjjXN+gI7WzDvIkHdbUlwEicfnTfKsoRh8i+7uDWtG6RfPcQhYI1AxmTx1hKhPXUiVBGs/PpESdyPMFLxn5vF5UnMn7Bx0UwZlGUUwXegspjo2O9PT/5R5JX8NgJTpP0ktwr2iihzehf6S9l9sN96M7Hc0pvaB6OpWErltl1uoRGhv9i0GdcrGy+94193ABdFkY0UBmwXWmVrrelsfq+N5e1NIDzYsXTU3NZC0lHTlY1AFKDnhXJTKe6QL22EP7f8h+09YbbNfto9qsHhnviK5/4wsGfUtPSBdlQfWI6cfceoM3tFlDCUGCi207Dkx1y2YdIA5JLvGH0uVpv1BAUvb1/ciLxBCI4///z61ff95z/+/OYFAxEmkKdk6/Skwc9CPNn29QaES84537nGhkGRp6aSjS+4pLFmeGrLN1UjbBDVaZQ4STg9Pek4lOxJDUI4GEPnqdPGUU1q2Ez2MDqFfNQoLF4K0vskKHxdFP6/zV0JcxpXtv4rPZmaCh2DBC3QwtipmTieF1fFiUt2ZlzlURGQQGAB0gCy4NXLf3/nO+fctW8DsuPUZBHQfff1rN9xkkua3SmRnA74SMRF5ER5F0qMYN3uhEOs0qzc+/75fzn3FZIIi/ycLmKC7HAVSeFKof7w95eEn/b69fnP73pvXr56/eMLb0rFPNdXXLEbwZwhbFBTJcWq9XPUNrK9Pqc+1y7nq30pVb7p+ZZfquf0sfOcXqrr9HH+X0XQKomuvAeGHC6n6V6nqF7qO4yN9q6PJsf4IVfc4M6Q0AoVADl/u+aTJrEU5YyRlXH+4u1578eXb94G63cI/V9fxApQcOFvd9fyzMterZJxD3w8TnjAnBXFnKXQSrMBFF/drFEbvIfVWzZ4f3Th95p4xx5TPVfR2l0Oh/PEcl4CXBbRDAE9zlrMVOMwaaSkAg24BI3YX7Ne+cjqqpegDKHjC5+CDu8/8NOOewoyvz/Wp2hEnxqBbd+nRvS5EWjt/osPqe1qCHsUm7Yu1pBn0//0djGW6HQpMbZZDFFpZQ4r2MKLT+Q2F2Z3Lr7Q9lxBqEdklHxM5WOhMsNYS2j6Ho5VWn6IQJJsunE/q7XkgGT5R3WFfA9dqoDxtNxXzsLHQafJY2p/txkOJKj4aeAouX0MtJf9j+wRwg2Exks/p/qpbUyZOru9ZRebVybZwS1wnNFI1b26SsOYR5bgCj6oJW87FVK7vHQ4EItKdl8NfIhANeKJIrj++cceE5Og2Q7pxvZrYfMLxC2r7g3m2jXmffc05sZGa6cwcSTCYk0DJXWX/CRGm2SOzZYcD8Zlnw6W0TrI9rAl29h47CPbJsg2rs4GiYzZ9CPe9SOz60cPj5Oa9DZZYI8vlY+MQrxTqht51qk86IbLV89GokhonuWlMgJRzEglLb1NKI3h5yOVx+ClS7hLKDNSmUtvHcpl+PlIJTN46RImioSLhJHuW11YzSgAUsFeto31hESdi/0kL2VTSwacrfA5sAWnz+wttpny4jFiNl8mNGKh0JEIhczIqljoqEosZNKpYMjM8R8pGgLpZ6zIa7xIR+M8FhGV5c4LwOINbueMtohFpsMXWIESLJA1Z/Z9WWOxVHBmtw7a6IFtFp504M0S1loWU52V1tjvIKiyy6nur0NPWIXTDUfVCHj2KXJXhESBpiKiWi0VnO8WXt1QtUw2ppi8mnInLeJWi8Lwe16Tbj56uU9KuY0/UR27u5ybqia6bJni+X1KXZj+n1+/+El+Ew7ZGw6hfg+0oRfTIccadinPXzx/SwMpPWOBZO7bP3zJOunEkSEJ+/lRq7siKwbCMoqMunQY6qZt+XbRhit1G6sz/uixOS/ekQjnJ0LsLtEK0coxZea/m9Rz13qvknzuk89JP43wk5RoND2fK/r8A2WXz4EykwTvjPzRrEO2OqSRAldlkq/IeXtIz6aSzYmM7biZu8yOH9wg6dFCDMYxlMRhb+oPdTpvEpJOLAIJFmeOPRZ6VsNu7ZBt7iEJTyj5OUM0c8+i385SWpU/aaHfI6TrXvK0iH3PZlk5PURWEnTLrFYyUKn5ccBk6P8xgTcwhSORG4m4fR4KNUHO4Fi0BGoUhQu84kOJE0s0L0aU9Wcw9g1IAXyJXZEabFrT+eOTPDDxZJwqStqNE56cGYsWaaeceJP5OXuzIzfryemKMX9Ycd7pMM6DgD1Y/wOR6FXI+bj8xOm2S+InQ+YEJMzKSqEs79PySz73lfI+yRCqlGrkb9JO+BgQze6esivCCbP6oNXGGpmnKFMP7NQbS9y0XsbFPzmjYlnGFhOa3N0tEjR5z8ylPjEIyLIFQ/MHQv4a3/I4qQsHZ6frzhNa3ZIZIChF+gLjoCd4AhmWODjI2oN/g9/SfjDGUov3dkqguiLoQn3cEv4CiHGeTsitqEr8ANARcRO5DDotyVYz6X9hpFScp0AekV89cJ52+P4I78demX4wSNq5aJq0OhK7mWaSJwTppGjAyj0wvQNIAuqiMXtKA3KRd5OsBlG9BU/2U2zTB0qOHA2XF4uozUlSdKgoMwPRw+0DbVBy+1qBE0cxeboPezX9WzR9d8tN8gb3gYKqfnLTdWlH7bacqh2iul/TE/ujCA3wMOM1Nloja9rSkqXe8fJod3bazMjuqbH17i08MjZ1ZwY6Dk8Lf8eloymGe5IvpcC/fpmQ+NKWWoFYok21Ekik23hYnUFHUdczfyXru4ilCUlrMtoj71cqMOjyl9U4sshg95qVSgMuthifWZaUrFXUWoO5/2ZyLVE8ecHFpdRqI84H7HFnv5Ujo2YWj6cStQaSKLkaf4guLSjvjo7zvBxgVgrPQRbhJ417CRRBRlM9kuhjLKjBmrPSGSkpNAzmRChkN8oY4YKGOmed9qbuFk+CSvOWmaNVmFR5oD8AARChxvKSqQg8cginz6SMFUenvUIZz8oop0zpOvjEwVBhie5IB0/i/ZsJAybcit33Rzip1pXivbkldp5w1VbZB8SxnfYD0oYjTniwYdTCA8CR1qSVhFQlTjfdI90lWwBdy13LHcXqDSMI1C10nIdRu66gQINbL9jVHm1qatSuBEila9NWH4fU3PB1Fzp2f/oPZdcz47AnZ4KkhwclFn707KzIt1GOLSOlWg77i8vxNtqxfQJkTKq/y9V7puicdV9Ww/2ttHuQAj3TB6DLkekDPraaPlSTtlwLSFlYp5o/lbStHnKpApp86DT5hKFS5H+Tb7z8GB/Cmi88V39480+DKUHuzlFNVAiEFDi/0Kw2PGdqrZOzcjPvYEyypQSkhiDuVIugtrZaYRF/zt4SQ0Ir+G4otje0E4hBvb3r/+eeHMrvF8QtMzWAkcduAw9DJzAlZHnD8j/k5zFUdlSTpxuDhrTFnw6/O23THwdDcY2Yj8ncbXbuqyOoO0+aHYym1xP2ulyxt8nhHd0IFCNcUZoXw9nhzT1CEVEbCa2asWSK5nG9aJ/WuaAZywEGEwr3MLu/6ts4EDLMXFaqYdykOuPRm0k6S7NJEUvDdsdQ0CmfJNcZBqDuprWuI1rXJvjXVLUljpoVP8YQx9El9+AAkwxdUi2/j/2GGYED4syZy9EHdR2EZaZjYH7KWJhfbpHbYVualeY/4RGqR7/zmH/kHpqpsYI4b3Lk7DHYGiF7ZRtujFD5mzSXvsiU4YssmN+HXZ1Tg0IdAChwY11rzl6DIWs80+357xsm0RYZczQPnEy0eOSiX2Ig6Ko3ezk7HwJW9nIFWcWM7g2WWchtzxL6g9DUaYGjOIOHfsHkn9detXDzFbhGi+75/UvoBOavvadnTQ2kYGp4GhnPMD9SinRcJvWphMnsfmYcDMixj0UAbp5QzYNwN0fM/+fS8Bq82DUp3wgCUYZpFqACv6teIZCij6UIQKEFfa8UEzwN26nigp2dm7hQJKYJPOCJzPamlsWd5mTKWyC8zfRm3skmGMVbycDdK5zOSaxk+dBfD/Ix3s+kQmvx5mHngCmSHKjDBMHGHltPMrvDSvk2fj5L0gkLyd2Albe/434h49X+jUMxm5KZ6+KQQD6JoAZ6ObvQExtCe7DPYBo0LzfDy4m5uygO7OjfXx3++6sP+Mz9ohkV9IZI9NU9hQZCyRxo4AaIMUOLQ0oQamNvxxrt214HSYOVfA+iMrJHChsxfsO7JZiKB4e28Q1zgN2U4g8gc6fNCL3Y40q2mHqvQp75mZ+trDhlGHzVmppJJ5TdlXK8LOMyWlMzuXivfPJhViRMDmzBijZZMLT1alz3T9xk9HXufINMrTp+390d5AynRAfpO97Et4xpmAJzbEvqCQNdXcRuHftSICdoODIMxFi5A99TlEx9egmZhPAeJ2LZaqplQ8pvo+OQMntdXzBHIgvvvdk8kEnguzii5EZcYZaqaYOkEQdfrF59HEqLGGgXHEWCvd/LrAAF5CngSr4OvCNfDlzn1/Mp9gZCiss9+/WSBnDeh/6Sb+dLxC7je5hsw+gbn1O0TuaAyCSxWKq0Jd/13FKp/EADaNFVgZJWiKAOitlXX0RIwqHxxnLomE5zEqTSzZlUiSaWs0dTy8/q1ZEk9R8z+V4Rdub5WQJ36HGmI4lu6PLk16klwKv8Myf8HEM5vHIE2e1qdTsTgqx/NSMWq6/RLWiSMU+kVyQ6jWZrmJggSjibCU9AbX/fbZR3KXitzxksraJ6uDRBacA+aYD2lLL4l3Z9++0cERkQwdzeiWOmkcJgXkW/XsEICZn/aMVWxIjomezXBi1NRB/WjWbiGbTedGy3Lz5P82VBr/jMJnKXWjUO7+1WIYf3ocR+OzjeSVMp620iqcyGYKEXIELEeRqSRApIOP6rcGfiyTMG0jkQXAEOQaBIg/71BMue4SA8OT12hFobBTQKVAbmbOGFLibssdSqeXIayIATt05XKnGXTDs6Y9p/yLXy37ZFdOgb8ji5V/7s3LoGQ/bZct5d5LrS/Ivv43UI+VLexZSbYJU3JhwoA04xppQpmEPkiLxZWU9xClvS4uqb2KiRMxjD+9ZVBGSj8CxNIE9jNWGZ6RLNe2jA06E6iaLZ7SZR9yNPF8MpcxErpjaTU1ERLUtyNqyPvqcRAgUSLHNrWVraM1IKk7hP9ipKwHNhAWrw+yA+XZVYNB4zS8UqYoTuMwvFayWlEvfFmaHJpHhkNHQ3is9P8uYJ7Nd04hqc25soW6mkZAmtVowYQ/ywq5mfcOYLL8KBFh+ieZQ6Y4v0ae8BzfiAtQ1XG/bZQK5ueNiYbQkY2DsI0CLbmYQrqDv8rjb1WKcU2rCI4U6YxjrGPePJUic2eyRy0Mo8jm7ueSc+a5FM00MMD5aCLztgI6NKpWgiRFylPgWnqowPk1SDdRJcJS6PWLdbRK7Zwc0PcJCvE9m2MfMD7JFNJIbTk0iYSinWuHjTqpQVForfiqbPP9FVwOG8veupOE0Iv1qnYn1y3AmtTyI5mtckhn2R8stin/2468dx2Aku25sONygrMN3Kbiu37Y2/Q9bk41DZ7gRP4XHe3yrjfRoz3kXSEafaESV1d7o+1L114mns4itwh4bLaGk59mLJ8JHUoF3ETj6YWahl0XRqeEp1Ua2OUencvB9tDvkphpBvlVZjz0G1gfxrRjj9M5ZbsWwLsi4G9gJy5FwwwVT2RYRhnwD7SWqFQKH9iRcbBwRA0lTyV9j4/VpSMk/7Gwb85xmC3faCfM8wafrNTFnCULJSFy1D/0hdtPxK6qJ3G9QmLGJNqeExz9S/lEx97ml277rQxgfH30BMvEwb/TOOXwELcyDWX/rl6CKCXohODPeSxTnukQ9+a5DJvUsC+U3nt1l4emNlumkBim5BAWCu6BsBXy+WFhLLBTCtcRwyomCIiD0o/NNgqmQU277HQ9VwI2TDin5DRcJjxk/om/kreZUs70myPPLLQxDSPC4VZFiQNpwD0DtTtiaLy0wDYdgZWt9hqTLOu1ZFB0g901XQjVcF3mjJXakUT0y8VC+5DaH6m3e10aotkptKm1HeVTt2VlE3PSjtLd5fA0owvy50UxWygIvqPVVs3VRm8V4X/nIX8c51EUSEtGvUPu2m0WXqAUq/aXDZWYXbvf1a9ve8jkpppxe81d3bYK8XdrMXdrcX4Xb39CkypNsttfbdu6Hp/5KB0noASvOvwThM86OvswifErhdt/PpJjPoxNYwW1CDMngYw86hPwXG16Zx2b+j7lAqGAaQA9JsGJgvJVVhfFBXKsJ2Ab0njVS4SMEpM39+L/vrfbT1SYX4FzHAZhWwAfMgnEWHoi7UsNheR9RvUfa0TqoEt+hYYc+9r2pV5fHkTQRjfZjUjhHsL0PQKpOc0NMzPU4Osn+REiLrNE6M9b+staVfIgS71CQytGI/ANrAh2LLxWG1VMhLZY8m17wcDXWxvKW4TsPLmwzSwI1fIjQflAsk0QSW1nN9MJRlTGAL9B2qA675A5DmiP5CdQ3e5vgl8Aau1Cua0auNwxJ7gGSk7eAex/I71AzFNq4QG3BEiFgLiLRR7HqSMXU3YpN6pYjvcPVbR1eh8AuQU1luaY/CKU/X5txdyXrfRlMxClOPYrj56Ee5PFSkjebT4NPKplK6tqyLCPLGTEBhbFz5gQQdEFrtqGQGa5JkLO8FcAA/MlEn1GoX7gsEAMAYFXgL0bXJaGverXVXqSvHT4ebcdeDR2a/YzshviOwmLbZMdk31yiJEge9adzQsvZ1zCeZ8ISeplXPLJdhm5Gj9avreSXpdnIlBG4ZAhdQU7gAeL3jGy5tgyDgwj9ZfJe7zav+zfA7vuFqrJVoe/8hzXc/n39PxpHnL17/+PL539++yEuXN7ct4lMrbumdzOoXvrS9s610RB58Foen41FFpai9cDBGxPESO0NGcWQW7tlbV7iHLftUQR8hnClkG0NgX08IMJYcKk2PlkSvPaBMo5L94Zfvg07p/WrlVYYL8MT5ljL3ZydkABJSMjUYhgSlQ0jpJXWsZRjKojJPs3gGO9VyVsdRuFqap6084i08OwI6e35zPPSjpjFhfitLvMr6VtFfy3adbDbLISVOmAI7a5YJMM78fxVWoUUTfwq2VgUM2f6ZW8dnUfaU6a9G/3Gxch8XAij3NSExtRfGt+WayjFueWLrlsxV3CmJBjQJD+OWd18HjKxdr+yaKMhEHSc+pS9tMQI0wYOOSjJh6YA9vSf1VPO8QxwXn2bK06GB3QHudI8GF1W64MLhbCQijjwGVagl6/4Tx7NLMwdKSptfLr3xbLLv4PD2xCV934aMQprDd3r7IriVChNsCK4s/H5bt0IXAhZiyF0jk0/f1RtJCT7z9olcRUfldL6DgS2vqErn3M04UKo0pMHNMhAULU/7CH0YQ1Rt65PvahNei1jt7M5glLyeBwP78dj/vPvy+c8/EWTyT8QwsXPPM4Ns/gViCbUPstck8BxLFPBO9pLIA7Lgo5F7Q5JTevSKtJnjrPYu03+BTf16uLinEKlE0v9zsgR78hZBTr9A+y6nfYo1+gZxUIfPcRBYC0v/anoFuS6CoA/Y5rBDrAjkxAuOEDGV2OVxJ4xNQPb1K7713tK9+LXyII2sedghPH7R9Xay5ZTWC93193eHdEHPl3co2qZtHRy0u5KGo1BAqEzSYq1TlMF8AWewnOIvKwR5vaNW08J8wWrBG9hjktra2ko2sk65DaZoInOuJ9PJgsO9XzMSPLq51EDuJHi6oqph/yB10DOEwqDMkTzaYdr1emT+u+r1SGE7HfnHLX4feHHIg+cMJtHb/pb5wKUfxPxvbGd6SWYF49srrwmAJOGyqmP40jrrlowhehHwgIuHm3AJ8oPPeDgZkbikKqSuAWzUy4S8L9hYRe4LAnffWRGF74tufCfCUj1vIU4mx3QmHIe3rpL1n3LrUr1bsN6pDcvlMOUmSktpuA7gkanCHCfqcH6PJU5QJSYG3wU3abGi+B5pF98aWeylQuvFXu+x3jGG8PnciHuPgOq21yVdFTLu5eBwHPUb41QVK9HZuUIwMw+9zWwVifjLIL9a8JrK9/I8c62GZSZPp1ZJlltEqLYv6pn/oNHuek/oV5SGnyDRRQzfNAsLJ7PddvfEz3nUjR/RL6aVoyeU8qIMtV4L0qCgQCCgKJLTaU266r+kJSaEDlunsqyMRyOvXkMoiPrkewqrzIGesic7dThPrhrZOA5BwaiePcD1vCx71Gw7TwtTvA/AIHEDFgRDBRAo/rKREwtJ4zg5mhKu6c5+fne9eqJHoRpqNmTjGqeAHgt8GvwvBRnWJtRtW+hISJwEEtSyYdoOt/mD4sgdAaqwqx20WhCWGloc4i1XP08SnyaVOzrh1+3HmY96z0ZAwtV0ArTX5bx/Bw5crybcbA6nfccFJffsLx/YmIw0ykRzXPazD/czuuiJDjH3OYUznN+xMeI16Co+2BElHILsyyicrtdkuWTLt2bQ/Pu7Kz6jtzc71MZflLrgfhPtB2O2CWgL9IZokE7jHfuSqMh3JSk8gW6kUpdx7mFIxFLO/Kbj9X5GQ5L/elDdAKwBNp4zdIk3Lv0H8yY9LL5eE2n9YmKxaJm+oSyVaXwqJ7G3XDV17kAE/qmNkWPNo7ieZu3ul6iSdAsgZOFG38b0dxz9eDVBUHIyb8haOp8cEfoGqGQ0ee+IrGwQOSpzRXXBKH9FEsUbzPt0SDIk32hpeMUG4S0+031SkphE7qzpufq8FZVz5E3FziEJN3gEsf45k9uK5q2cBhpa7nWqxk9dSFtmVESCsOJeEtgKxHzDmlWFhmjqRJoRQp0LwUCA8imBaSLg3msysaGlASgG9u1agd3LxveL+5EYvWYcEFwMjrHFoeS5nhC8HlnkTMmtGK5i9LjVKMi+/Yb6YWKKH30fnm4iXnaKa7Y6U+pvQzfLOohSBgG5Zeo3GoXsaXbqsy9l935PUyympDou+9NYZj7Et14nygGqOtBaahPulTznMC0SCTBW4ENtbtJSTnYKM6gIDlHVlbneo8zWhUsbl7lSyYvNk4JBhfBqhcOUU8dc0NwA/h9rHNciAOldQcxaM8OqMpXVWFAWrW0vrddwXlbCgtXmD4+dE1fU//Tvl0uy4/+OQqqROukaMAnib94MdQ/8bv7gRVY324e8qyaj0ZCz9/rdiv1h1QpINahKxRsMwH9dh1aBUquhEmEUomlnlBBxR3ClIZN7TAFRHwb6eGBLBl1FqQmRaMCU8NHW0kdSgUxt9qdnUrD89FlsJArnSRtW8zLIgvN+k8Jor5mbsTufRC5BvDgQ4BC4U1ekeWWeCE5XXFP5Ve5JWlEy/P+ODjrbxmGAzkknn7qjZjDQpwP/aRCflqolwIMJoF3WDHYEqxYbkFZwzZvI+dVv/w8PbGW9WUwCAA=="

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

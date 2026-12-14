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
BRIDGE_VERSION = 44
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

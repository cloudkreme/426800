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
BRIDGE_VERSION = 49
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

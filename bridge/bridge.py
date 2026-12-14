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
BRIDGE_VERSION = 29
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
                ocr_lock=_ao_ocr_lock,
                get_starts_with_region=lambda: dict(region) if region else None,
                get_strikes_region=lambda: dict(strikes_region) if strikes_region else None,
                is_roblox_foreground=_ao_is_roblox_fg,
                get_roblox_rect=_ao_roblox_rect,
                data_dir=DATA_DIR,
                on_word=lambda payload: broadcast({"type": "always_on_word", **payload}),
                on_prefix=lambda p: broadcast({"type": "always_on_prefix", "prefix": p}),
                on_state=lambda st: broadcast({"type": "always_on_state", **st}),
                on_unconfirmed=lambda payload: broadcast({"type": "always_on_unconfirmed", **payload}),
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
        await ws.send(json.dumps({"type": "always_on_state", "enabled": _ao_engine.enabled, "auto_prefix": _ao_engine.auto_prefix, "owner": _ao_engine._cur_owner, "last_word": _ao_engine._cur_last_word}))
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
                if kind in ("scan", "ban"):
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

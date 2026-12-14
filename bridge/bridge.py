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
BRIDGE_VERSION = 39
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

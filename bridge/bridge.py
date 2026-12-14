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
BRIDGE_VERSION = 34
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

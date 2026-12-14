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
BRIDGE_VERSION = 46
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

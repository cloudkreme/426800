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
BRIDGE_VERSION = 40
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

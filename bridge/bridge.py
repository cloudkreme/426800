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
BRIDGE_VERSION = 41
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

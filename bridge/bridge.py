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
BRIDGE_VERSION = 27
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
        "region": do_reselect,
        "scan_ban": lambda: do_scan_ban(True),
        "region_ban": do_reselect_ban,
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


def do_reselect():
    global region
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


def do_reselect_ban():
    global ban_region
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

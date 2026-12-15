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
BRIDGE_VERSION = "1.0"
UPDATE_PUBKEY = "orxWU5h/Im+EqaesWss3YDTWfQmNkNj7T2s9rHdUn5c="   # kunci publik; kunci privatnya hanya ada di komputer admin
UPDATABLE = not DESKTOP and not (HERE / "index.html").exists()
_updated = False


def apply_update(msg) -> str:
    """Terima bridge.py baru dari situs. Diterima hanya bila tanda tangannya sah. Mengembalikan pesan hasil ('' = sukses)."""
    global _updated
    if not UPDATABLE or _updated:
        return "Pembaruan tidak berlaku di sini"
    def _vkey(v):
        return tuple(int(x) for x in re.findall(r"\d+", str(v))) or (0,)
    try:
        import ed25519_pure
        ver_raw = str(msg["version"]).strip()
        code = base64.b64decode(msg["code"])
        sig = base64.b64decode(msg["sig"])
    except Exception:
        return "Data pembaruan rusak"
    if _vkey(ver_raw) <= _vkey(BRIDGE_VERSION):
        return "Sudah versi terbaru"
    if not ed25519_pure.verify(base64.b64decode(UPDATE_PUBKEY), b"426800-bridge-update|" + ver_raw.encode("ascii") + b"|" + code, sig):
        return "Tanda tangan pembaruan tidak sah, ditolak"
    if not re.search(rb'^BRIDGE_VERSION\s*=\s*["\']?' + re.escape(ver_raw.encode("ascii")) + rb'["\']?\s*$', code, re.M):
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
            elif msg.get("type") == "refocus_roblox" and DESKTOP:
                rbx = _find_roblox_hwnd()
                if rbx:
                    _focus_hwnd(rbx)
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

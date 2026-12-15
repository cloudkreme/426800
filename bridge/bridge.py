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
BRIDGE_VERSION = "1.1"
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
    import gzip as _gz, hashlib as _hl
    mod_dir = DATA_DIR / "_ao_mods"
    mod_dir.mkdir(parents=True, exist_ok=True)
    ver_file = mod_dir / ".ver"
    bundle_sig = f"{BRIDGE_VERSION}:{_hl.sha256(_AO_BUNDLE.encode('ascii')).hexdigest()[:16]}"
    if not (mod_dir / "always_on.py").is_file() or (ver_file.read_text(encoding="utf-8").strip() if ver_file.is_file() else "") != bundle_sig:
        files = json.loads(_gz.decompress(base64.b64decode(_AO_BUNDLE)).decode("utf-8"))
        for fn, src in files.items():
            (mod_dir / fn).write_text(src, encoding="utf-8")
        ver_file.write_text(bundle_sig, encoding="utf-8")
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
    Tahan lintas resolusi, scaling DPI (125%/150%), anti-aliasing, dan artefak sudut kotak putih.
    """
    if not _is_prompt_box(gray):
        return ""
    h, w = gray.shape[:2]
    if h < 12 or w < 10:
        return ""
    p05 = float(np.percentile(gray, 5))
    p90 = float(np.percentile(gray, 90))
    if p90 - p05 < 55.0:
        return ""
    base_thr = int(np.clip((p05 + p90) * 0.50, 105.0, 180.0))
    for thr in (base_thr, max(80, base_thr - 30)):
        ink = (gray <= thr).astype(np.uint8)
        n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        comps = []
        aborted = False
        min_area = max(8, int(h * 0.25))
        for i in range(1, n):
            x, y, cw, ch, area = (int(v) for v in st[i])
            if area < min_area:
                continue
            # Abaikan sudut/garis tepi kecil yang bukan setinggi huruf
            if ch < 0.22 * h and (x <= 2 or y <= 2 or x + cw >= w - 2 or y + ch >= h - 2):
                continue
            # Huruf lebar menyentuh tepi crop -> batalkan agar IA tidak terbaca I
            if x <= 1 or y <= 1 or x + cw >= w - 1 or y + ch >= h - 1:
                aborted = True
                break
            comps.append((x, y, cw, ch, area))
        if aborted or not (1 <= len(comps) <= 7):
            continue
        comps.sort(key=lambda c: c[0])
        ws, hs, ys = [c[2] for c in comps], [c[3] for c in comps], [c[1] for c in comps]
        if (max(hs) - min(hs) > max(4, int(0.16 * h))
                or max(ys) - min(ys) > max(4, int(0.16 * h))
                or max(ws) - min(ws) > max(3, int(0.14 * h))):
            continue
        ok = True
        for x, y, cw, ch, area in comps:
            if ch < 0.32 * h or ch / max(cw, 1) < 2.0 or area / max(cw * ch, 1) < 0.72:
                ok = False
                break
        if ok:
            return "i" * len(comps)
    return ""


def _fix_missing_i(gray, text: str) -> str:
    """Pulihkan huruf 'i' yang hilang/tergabung (mis. SIK -> sk, SII -> si) secara geometris."""
    if not text or len(text) >= 7 or float(gray.mean()) < 140.0:
        return text
    h, w = gray.shape[:2]
    ink = (gray <= 130).astype(np.uint8)
    n, _, st, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    comps = []
    for i in range(1, n):
        x, y, cw, ch, area = (int(v) for v in st[i])
        if ch >= max(8, int(h * 0.34)) and area >= 15 and x > 1 and x + cw < w - 1:
            comps.append((x, y, cw, ch, area))
    if len(comps) != len(text) + 1:
        return text
    comps.sort(key=lambda c: c[0])
    hs = sorted(c[3] for c in comps)
    ys = sorted(c[1] for c in comps)
    med_h, med_y = hs[len(hs) // 2], ys[len(ys) // 2]
    is_bar = [
        c[3] / max(c[2], 1) >= 2.2
        and c[4] / max(c[2] * c[3], 1) >= 0.78
        and abs(c[3] - med_h) <= max(3, int(0.16 * h))
        and abs(c[1] - med_y) <= max(3, int(0.16 * h))
        for c in comps
    ]
    if sum(is_bar) != text.count("i") + 1:
        return text
    out, ci, inserted = [], 0, False
    for ch_pred in text:
        if ci >= len(comps):
            return text
        if ch_pred == "i":
            if not inserted and ci + 1 < len(comps) and is_bar[ci] and is_bar[ci + 1]:
                out.append("ii"); ci += 2; inserted = True
            elif is_bar[ci]:
                out.append("i"); ci += 1
            else:
                return text
        else:
            if not inserted and is_bar[ci]:
                out.append("i"); ci += 1; inserted = True
                if ci >= len(comps):
                    return text
            if is_bar[ci]:
                return text
            out.append(ch_pred); ci += 1
    if not inserted and ci == len(comps) - 1 and is_bar[ci]:
        out.append("i"); ci += 1; inserted = True
    return "".join(out) if (inserted and ci == len(comps)) else text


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
        return _fix_missing_i(gray, r1[0]), [], r1[1], r1[2], 1.0
    p2 = g if bright else (255 - g)
    r2 = _fast_read_batch([p2])[0]
    reads = [r1, r2]
    if r1[0] != r2[0] or max(r1[1], r2[1]) < 0.8 or max(r1[2], r2[2]) < 0.82:
        g2 = _prep(gray, 80)
        reads += _fast_read_batch([g2, 255 - g2])
    txt, alts, c1, c2, c3 = _rank(reads)
    return _fix_missing_i(gray, txt), alts, c1, c2, c3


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

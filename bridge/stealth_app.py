"""
Jendela aplikasi native Edge WebView2 untuk 426800 dengan WDA_EXCLUDEFROMCAPTURE.
Tanpa dependensi pip tambahan — memakai runtime WebView2 bawaan Windows 10/11.
Seluruh tampilan web 426800 di jendela ini tidak terlihat pada share screen
(Discord, OBS, Zoom, Google Meet, Teams, Snipping Tool, PrintScreen).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import re
import struct
import sys
from pathlib import Path

WND_CLASS = "426800_StealthWebView2_Wnd"
WM_APP_SET_HIDE = 0x8000 + 42  # wParam: 1 = sembunyikan dari capture, 0 = tampilkan
WDA_NONE = 0x00000000
WDA_MONITOR = 0x00000001
WDA_EXCLUDEFROMCAPTURE = 0x00000011


def _app_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    d = Path(base) / "426800"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _ver_key(path: str) -> tuple[int, ...]:
    m = re.search(r"Application[\\/](\d+(?:\.\d+)+)[\\/]", path)
    return tuple(int(x) for x in m.group(1).split(".")) if m else (0,)


def find_webview2_dll() -> str | None:
    arch = "x64" if struct.calcsize("P") == 8 else "x86"
    roots = [
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
        os.environ.get("ProgramFiles", r"C:\Program Files"),
        os.environ.get("LOCALAPPDATA", ""),
    ]
    cands: list[str] = []
    for r in roots:
        if not r:
            continue
        for prod in ("EdgeWebView", "Edge"):
            pat = os.path.join(r, "Microsoft", prod, "Application", "*", "EBWebView", arch, "EmbeddedBrowserWebView.dll")
            cands.extend(glob.glob(pat))
    if not cands:
        return None
    # Utamakan EdgeWebView dibanding Edge biasa, lalu versi tertinggi
    cands.sort(key=lambda p: (1 if "EdgeWebView" in p else 0, _ver_key(p)))
    return cands[-1]


def set_capture_hide(hwnd: int, hide: bool) -> bool:
    if os.name != "nt" or not hwnd:
        return False
    u32 = ctypes.windll.user32
    if not hide:
        return bool(u32.SetWindowDisplayAffinity(hwnd, WDA_NONE))
    if u32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
        return True
    return bool(u32.SetWindowDisplayAffinity(hwnd, WDA_MONITOR))


def _load_win_state(sw: int, sh: int) -> tuple[int, int, int, int, bool]:
    dw, dh = min(1160, max(760, sw - 80)), min(800, max(560, sh - 100))
    dx, dy = max(20, (sw - dw) // 2), max(20, (sh - dh) // 2)
    f = _app_dir() / "app_window.json"
    try:
        if f.exists():
            d = json.loads(f.read_text(encoding="utf-8"))
            w = max(520, min(sw, int(d.get("w", dw))))
            h = max(420, min(sh, int(d.get("h", dh))))
            x = max(-w + 120, min(sw - 120, int(d.get("x", dx))))
            y = max(0, min(sh - 80, int(d.get("y", dy))))
            return x, y, w, h, bool(d.get("max", False))
    except Exception:
        pass
    return dx, dy, dw, dh, False


def _save_win_state(hwnd: int) -> None:
    try:
        u32 = ctypes.windll.user32

        class RECT(ctypes.Structure):
            _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class WINDOWPLACEMENT(ctypes.Structure):
            _fields_ = [
                ("length", wt.UINT), ("flags", wt.UINT), ("showCmd", wt.UINT),
                ("ptMinPosition", POINT), ("ptMaxPosition", POINT), ("rcNormalPosition", RECT),
            ]

        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if u32.GetWindowPlacement(hwnd, ctypes.byref(wp)):
            rc = wp.rcNormalPosition
            data = {
                "x": rc.l, "y": rc.t, "w": rc.r - rc.l, "h": rc.b - rc.t,
                "max": wp.showCmd == 3,
            }
            (_app_dir() / "app_window.json").write_text(json.dumps(data), encoding="utf-8")
    except Exception:
        pass


def run_app(url: str, hide_capture: bool = True, test_ms: int = 0) -> int:
    if os.name != "nt":
        return 2

    u32 = ctypes.windll.user32
    k32 = ctypes.windll.kernel32
    gdi32 = ctypes.windll.gdi32
    dwm = ctypes.windll.dwmapi
    ole32 = ctypes.windll.ole32

    # Jika jendela sudah terbuka, cukup sinkronkan status hide dan fokuskan
    if not test_ms:
        existing = int(u32.FindWindowW(WND_CLASS, None) or 0)
        if existing:
            u32.PostMessageW(existing, WM_APP_SET_HIDE, 1 if hide_capture else 0, 0)
            if u32.IsIconic(existing):
                u32.ShowWindow(existing, 9)  # SW_RESTORE
            else:
                u32.ShowWindow(existing, 5)  # SW_SHOW
            u32.SetForegroundWindow(existing)
            return 0

    dll_path = find_webview2_dll()
    if not dll_path:
        return 2

    # DPI awareness agar teks & UI tajam di layar 125%/150%/200%
    try:
        u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
    except Exception:
        try:
            u32.SetProcessDPIAware()
        except Exception:
            pass

    ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED

    class RECT(ctypes.Structure):
        _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]

    WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)

    class WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
            ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON), ("hCursor", wt.HANDLE),
            ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
            ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HICON),
        ]

    u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u32.DefWindowProcW.restype = ctypes.c_ssize_t
    u32.CreateWindowExW.argtypes = [
        wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID,
    ]
    u32.CreateWindowExW.restype = wt.HWND

    state: dict = {"env": None, "ctrl": None, "wv": None, "hwnd": 0, "ready": False}
    refs: list = []

    def vcall(ptr: int, idx: int, restype, argtypes: list, *args):
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[idx])
        return fn(ptr, *args)

    def sync_bounds():
        ctrl = state["ctrl"]
        h = state["hwnd"]
        if not ctrl or not h:
            return
        rc = RECT()
        if u32.GetClientRect(h, ctypes.byref(rc)):
            try:
                vcall(ctrl, 6, ctypes.c_long, [RECT], rc)  # put_Bounds
            except Exception:
                pass

    @WNDPROC
    def wndproc(h, msg, wp, lp):
        if msg == 0x0005:  # WM_SIZE
            sync_bounds()
            return 0
        if msg in (0x0003, 0x0216):  # WM_MOVE, WM_MOVING
            if state["ctrl"]:
                try:
                    vcall(state["ctrl"], 23, ctypes.c_long, [])  # NotifyParentWindowPositionChanged
                except Exception:
                    pass
        if msg == 0x0007:  # WM_SETFOCUS
            if state["ctrl"]:
                try:
                    vcall(state["ctrl"], 12, ctypes.c_long, [ctypes.c_int], 0)  # MoveFocus(PROGRAMMATIC)
                except Exception:
                    pass
            return 0
        if msg == WM_APP_SET_HIDE:
            set_capture_hide(int(h), bool(wp))
            return 0
        if msg == 0x0010:  # WM_CLOSE
            if not test_ms:
                _save_win_state(int(h))
            u32.DestroyWindow(h)
            return 0
        if msg == 0x0002:  # WM_DESTROY
            if state["ctrl"]:
                try:
                    vcall(state["ctrl"], 24, ctypes.c_long, [])  # Close
                except Exception:
                    pass
                state["ctrl"] = None
            u32.PostQuitMessage(0)
            return 0
        return u32.DefWindowProcW(h, msg, wp, lp)

    sw = u32.GetSystemMetrics(0)
    sh = u32.GetSystemMetrics(1)
    wx, wy, ww, wh, is_max = _load_win_state(sw, sh)

    hinst = k32.GetModuleHandleW(None)
    bg_brush = gdi32.CreateSolidBrush(0x00000000)
    cls_name = f"{WND_CLASS}_Test" if test_ms else WND_CLASS
    wc = WNDCLASSEXW(
        cbSize=ctypes.sizeof(WNDCLASSEXW),
        style=0x0003,  # CS_HREDRAW | CS_VREDRAW
        lpfnWndProc=wndproc,
        hInstance=hinst,
        hCursor=u32.LoadCursorW(None, ctypes.c_void_p(32512)),  # IDC_ARROW
        hbrBackground=bg_brush,
        lpszClassName=cls_name,
    )
    u32.RegisterClassExW(ctypes.byref(wc))

    WS_OVERLAPPEDWINDOW = 0x00CF0000
    hwnd = u32.CreateWindowExW(
        0, cls_name, "426800", WS_OVERLAPPEDWINDOW,
        wx, wy, ww, wh, None, None, hinst, None,
    )
    if not hwnd:
        return 1
    state["hwnd"] = int(hwnd)

    # Terapkan dark title bar (#0d0e13) + WDA_EXCLUDEFROMCAPTURE SEBELUM jendela ditampilkan!
    try:
        dark = ctypes.c_int(1)
        if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark), ctypes.sizeof(dark)) != 0:
            dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(dark), ctypes.sizeof(dark))
        cap_col = ctypes.c_uint(0x00130E0D)  # #0d0e13 dalam BGR
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(cap_col), ctypes.sizeof(cap_col))
    except Exception:
        pass
    set_capture_hide(int(hwnd), hide_capture)

    if not test_ms:
        u32.ShowWindow(hwnd, 3 if is_max else 5)  # SW_MAXIMIZE / SW_SHOW
        u32.UpdateWindow(hwnd)

    # Minimal COM handler factory untuk WebView2 callbacks
    QI = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    ADDREF = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    RELEASE = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    INVOKE = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_long, ctypes.c_void_p)

    class HandlerVTable(ctypes.Structure):
        _fields_ = [("QueryInterface", QI), ("AddRef", ADDREF), ("Release", RELEASE), ("Invoke", INVOKE)]

    class HandlerObj(ctypes.Structure):
        _fields_ = [("lpVtbl", ctypes.POINTER(HandlerVTable))]

    def make_handler(fn):
        @QI
        def qi(this, _riid, ppv):
            ppv[0] = this
            return 0

        @ADDREF
        def ar(_this):
            return 1

        @RELEASE
        def rl(_this):
            return 1

        @INVOKE
        def inv(_this, hr, ptr):
            fn(hr, ptr)
            return 0

        vt = HandlerVTable(qi, ar, rl, inv)
        obj = HandlerObj(ctypes.pointer(vt))
        refs.extend([qi, ar, rl, inv, vt, obj])
        return ctypes.byref(obj)

    def on_ctrl(hr, ctrl_ptr):
        if hr != 0 or not ctrl_ptr:
            u32.PostQuitMessage(2)
            return
        state["ctrl"] = ctrl_ptr
        vcall(ctrl_ptr, 1, ctypes.c_ulong, [])  # AddRef
        sync_bounds()
        vcall(ctrl_ptr, 4, ctypes.c_long, [wt.BOOL], True)  # put_IsVisible
        wv_ptr = ctypes.c_void_p()
        if vcall(ctrl_ptr, 25, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(wv_ptr)) == 0 and wv_ptr.value:
            state["wv"] = wv_ptr.value
            vcall(wv_ptr.value, 1, ctypes.c_ulong, [])  # AddRef
            # Tandai halaman web bahwa ia berjalan di jendela anti-rekam 426800
            try:
                vcall(
                    wv_ptr.value, 27, ctypes.c_long, [wt.LPCWSTR, ctypes.c_void_p],
                    "window.__426800_STEALTH=true;", None,
                )
            except Exception:
                pass
            vcall(wv_ptr.value, 5, ctypes.c_long, [wt.LPCWSTR], url)  # Navigate
            state["ready"] = True
            if not test_ms:
                try:
                    vcall(ctrl_ptr, 12, ctypes.c_long, [ctypes.c_int], 0)  # MoveFocus
                except Exception:
                    pass
        if test_ms:
            u32.SetTimer(hwnd, 99, test_ms, None)

    def on_env(hr, env_ptr):
        if hr != 0 or not env_ptr:
            u32.PostQuitMessage(2)
            return
        state["env"] = env_ptr
        vcall(env_ptr, 1, ctypes.c_ulong, [])  # AddRef
        h_ctrl = make_handler(on_ctrl)
        hr2 = vcall(env_ptr, 3, ctypes.c_long, [wt.HWND, ctypes.c_void_p], hwnd, h_ctrl)
        if hr2 != 0:
            u32.PostQuitMessage(2)

    eb = ctypes.WinDLL(dll_path)
    create_env = eb.CreateWebViewEnvironmentWithOptionsInternal
    create_env.argtypes = [ctypes.c_bool, ctypes.c_int, wt.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
    create_env.restype = ctypes.c_long

    user_data = str(_app_dir() / "webview")
    hr = create_env(True, 0, user_data, None, make_handler(on_env))
    if hr != 0:
        u32.DestroyWindow(hwnd)
        return 2

    if test_ms:
        u32.SetTimer(hwnd, 98, max(3000, test_ms + 2500), None)

    msg = wt.MSG()
    while u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if test_ms and msg.message == 0x0113:  # WM_TIMER
            u32.DestroyWindow(hwnd)
            break
        u32.TranslateMessage(ctypes.byref(msg))
        u32.DispatchMessageW(ctypes.byref(msg))

    try:
        gdi32.DeleteObject(bg_brush)
    except Exception:
        pass
    return 0 if (not test_ms or state["ready"]) else 2


if __name__ == "__main__":
    args = sys.argv[1:]
    hide = "--show" not in args
    test_ms = 0
    url = "https://426800.vercel.app"
    for a in args:
        if a.startswith("--test-ms="):
            test_ms = int(a.split("=", 1)[1])
        elif a.startswith("http://") or a.startswith("https://") or a.startswith("data:"):
            url = a
    raise SystemExit(run_app(url, hide_capture=hide, test_ms=test_ms))

"""Minimal Win32 notification-area icons (no third-party tray library)."""

import ctypes
import logging
import threading
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
WM_CLOSE, WM_DESTROY, WM_NULL, WM_APP = 0x0010, 0x0002, 0x0000, 0x8000
WM_LBUTTONUP, WM_RBUTTONUP = 0x0202, 0x0205
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO, NIF_SHOWTIP = 1, 2, 4, 0x10, 0x80
MF_STRING, MF_CHECKED, MF_SEPARATOR = 0, 8, 0x800
TPM_RIGHTBUTTON, TPM_RETURNCMD = 2, 0x100


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", w.HINSTANCE), ("hIcon", w.HICON),
                ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH), ("lpszMenuName", w.LPCWSTR),
                ("lpszClassName", w.LPCWSTR)]


class GUID(ctypes.Structure):
    _fields_ = [("a", w.DWORD), ("b", w.WORD), ("c", w.WORD), ("d", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", w.DWORD), ("hWnd", w.HWND), ("uID", w.UINT), ("uFlags", w.UINT),
                ("uCallbackMessage", w.UINT), ("hIcon", w.HICON), ("szTip", w.WCHAR * 128),
                ("dwState", w.DWORD), ("dwStateMask", w.DWORD), ("szInfo", w.WCHAR * 256),
                ("uVersion", w.UINT), ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
                ("guidItem", GUID), ("hBalloonIcon", w.HICON)]


def _proto(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype = result
    function.argtypes = args


_proto(user32, "DefWindowProcW", LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_proto(user32, "RegisterClassW", w.ATOM, ctypes.POINTER(WNDCLASSW))
_proto(user32, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_int,
       ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
_proto(user32, "DestroyWindow", w.BOOL, w.HWND)
_proto(user32, "PostMessageW", w.BOOL, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
_proto(user32, "PostQuitMessage", None, ctypes.c_int)
_proto(user32, "GetMessageW", w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
_proto(user32, "TranslateMessage", w.BOOL, ctypes.POINTER(w.MSG))
_proto(user32, "DispatchMessageW", LRESULT, ctypes.POINTER(w.MSG))
_proto(user32, "RegisterWindowMessageW", w.UINT, w.LPCWSTR)
_proto(user32, "CreateIconFromResourceEx", w.HICON, ctypes.c_char_p, w.DWORD, w.BOOL, w.DWORD,
       ctypes.c_int, ctypes.c_int, w.UINT)
_proto(user32, "DestroyIcon", w.BOOL, w.HICON)
_proto(user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
_proto(user32, "CreatePopupMenu", w.HMENU)
_proto(user32, "AppendMenuW", w.BOOL, w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
_proto(user32, "TrackPopupMenu", ctypes.c_int, w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, w.HWND, w.LPVOID)
_proto(user32, "DestroyMenu", w.BOOL, w.HMENU)
_proto(user32, "GetCursorPos", w.BOOL, ctypes.POINTER(w.POINT))
_proto(user32, "SetForegroundWindow", w.BOOL, w.HWND)
_proto(shell32, "Shell_NotifyIconW", w.BOOL, w.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
_proto(kernel32, "GetModuleHandleW", w.HMODULE, w.LPCWSTR)


def icon_size():
    return user32.GetSystemMetrics(49) or 16  # SM_CXSMICON


class Tray:
    """Owns a hidden window on its own thread and any number of tray icons.

    on_click() runs on a left click. menu() returns a list of
    (label, callback, checked) tuples, with None as a separator.
    """

    def __init__(self, icon_ids, on_click, menu):
        self.icon_ids = list(icon_ids)
        self.on_click = on_click
        self.menu = menu
        self.state = {}          # id -> (png bytes, tooltip)
        self.handles = {}        # id -> HICON
        self.added = set()
        self.lock = threading.RLock()
        self.hwnd = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()
        if not self.ready.wait(10) or not self.hwnd:
            raise RuntimeError("could not create the tray window")

    def _data(self, icon_id):
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(data)
        data.hWnd = self.hwnd
        data.uID = icon_id
        return data

    def update(self, icon_id, image_png, tooltip):
        with self.lock:
            if self.state.get(icon_id) == (image_png, tooltip) and icon_id in self.added:
                return
            changed_image = self.state.get(icon_id, (None,))[0] != image_png
            self.state[icon_id] = (image_png, tooltip)
            self._push(icon_id, changed_image)

    def _push(self, icon_id, changed_image=True):
        image_png, tooltip = self.state[icon_id]
        old = None
        if changed_image or icon_id not in self.handles:
            size = icon_size()
            handle = user32.CreateIconFromResourceEx(image_png, len(image_png), True, 0x00030000,
                                                     size, size, 0)
            if not handle:
                logging.warning("could not create icon (%s)", ctypes.get_last_error())
                return
            old = self.handles.get(icon_id)
            self.handles[icon_id] = handle
        data = self._data(icon_id)
        data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP
        data.uCallbackMessage = WM_APP + 1
        data.hIcon = self.handles[icon_id]
        data.szTip = tooltip[:127]
        action = NIM_MODIFY if icon_id in self.added else NIM_ADD
        if shell32.Shell_NotifyIconW(action, ctypes.byref(data)):
            self.added.add(icon_id)
        else:
            # Explorer may not be ready (or restarted); add again next time.
            self.added.discard(icon_id)
        if old:
            user32.DestroyIcon(old)

    def notify(self, title, text):
        with self.lock:
            if not self.added:
                return
            data = self._data(min(self.added))
            data.uFlags = NIF_INFO
            data.szInfoTitle = title[:63]
            data.szInfo = text[:255]
            data.dwInfoFlags = 2  # warning
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(data))

    def _show_menu(self):
        items = self.menu()
        menu = user32.CreatePopupMenu()
        for index, item in enumerate(items, start=1):
            if item is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                flags = MF_STRING | (MF_CHECKED if item[2] else 0)
                user32.AppendMenuW(menu, flags, index, item[0])
        point = w.POINT()
        user32.GetCursorPos(ctypes.byref(point))
        user32.SetForegroundWindow(self.hwnd)  # so the menu closes on outside clicks
        chosen = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, point.x, point.y,
                                       0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)
        if chosen:
            items[chosen - 1][1]()

    def _wndproc(self, hwnd, message, wparam, lparam):
        try:
            if message == WM_APP + 1:
                if lparam == WM_LBUTTONUP:
                    self.on_click()
                elif lparam == WM_RBUTTONUP:
                    self._show_menu()
                return 0
            if message == self.taskbar_created:
                with self.lock:
                    self.added.clear()
                    for icon_id in self.icon_ids:
                        if icon_id in self.state:
                            self._push(icon_id)
                return 0
            if message == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if message == WM_DESTROY:
                with self.lock:
                    for icon_id in list(self.added):
                        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(icon_id)))
                    self.added.clear()
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            logging.exception("tray message failed")
        return user32.DefWindowProcW(hwnd, message, wparam, lparam)

    def _run(self):
        try:
            self.taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            instance = kernel32.GetModuleHandleW(None)
            self.proc = WNDPROC(self._wndproc)  # keep a reference alive
            cls = WNDCLASSW()
            cls.lpfnWndProc = self.proc
            cls.hInstance = instance
            cls.lpszClassName = "ClaudeUsageTrayWindow"
            user32.RegisterClassW(ctypes.byref(cls))
            self.hwnd = user32.CreateWindowExW(0, cls.lpszClassName, "Claude Usage", 0, 0, 0, 0, 0,
                                               None, None, instance, None)
        finally:
            self.ready.set()
        message = w.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def stop(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            self.thread.join(3)

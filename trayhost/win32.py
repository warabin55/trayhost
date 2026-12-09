"""Small, explicitly typed Windows handle wrappers."""
import ctypes
import msvcrt
from ctypes import wintypes as w
import subprocess
import threading
from .config import validate_id

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
for name, args, result in (
    ("CreateMutexW", [w.LPVOID, w.BOOL, w.LPCWSTR], w.HANDLE),
    ("CreateEventW", [w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR], w.HANDLE),
    ("OpenEventW", [w.DWORD, w.BOOL, w.LPCWSTR], w.HANDLE),
    ("SetEvent", [w.HANDLE], w.BOOL),
    ("ResetEvent", [w.HANDLE], w.BOOL),
    ("WaitForSingleObject", [w.HANDLE, w.DWORD], w.DWORD),
    ("CloseHandle", [w.HANDLE], w.BOOL),
    ("CreateJobObjectW", [w.LPVOID, w.LPCWSTR], w.HANDLE),
    ("SetInformationJobObject", [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD], w.BOOL),
    ("AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL),
    ("GetCurrentProcess", [], w.HANDLE),
    ("GetFileType", [w.HANDLE], w.DWORD),
    ("GetConsoleMode", [w.HANDLE, ctypes.POINTER(w.DWORD)], w.BOOL),
):
    fn = getattr(kernel32, name)
    fn.argtypes, fn.restype = args, result
ntdll = ctypes.WinDLL("ntdll")
ntdll.NtResumeProcess.argtypes = [w.HANDLE]
ntdll.NtResumeProcess.restype = w.LONG


def checked(value):
    if not value:
        raise ctypes.WinError(ctypes.get_last_error())
    return value


def is_null_device(fd):
    """NUL のようなコンソール以外の文字デバイスを判定する。"""
    handle = msvcrt.get_osfhandle(fd)
    ctypes.set_last_error(0)
    kind = kernel32.GetFileType(handle)
    if kind == 0 and ctypes.get_last_error():
        raise ctypes.WinError(ctypes.get_last_error())
    mode = w.DWORD()
    return kind == 2 and not kernel32.GetConsoleMode(handle, ctypes.byref(mode))


def name(app_id, suffix):
    return f"Local\\trayhost.{validate_id(app_id)}.{suffix}"


class Handle:
    handle = None

    def close(self):
        if self.handle:
            checked(kernel32.CloseHandle(self.handle))
            self.handle = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class AlreadyRunning(RuntimeError):
    pass


class SingleInstance(Handle):
    def __init__(self, app_id):
        self.handle = checked(kernel32.CreateMutexW(None, False, name(app_id, "singleton")))
        if ctypes.get_last_error() == 183:
            self.close()
            raise AlreadyRunning(app_id)


class StopEvent(Handle):
    def __init__(self, app_id):
        self.handle = checked(kernel32.CreateEventW(None, True, False, name(app_id, "stop")))
        checked(kernel32.ResetEvent(self.handle))
        self._closed = threading.Event()
        self._thread = None

    def wait_thread(self, callback):
        if self._thread is not None:
            raise RuntimeError("待機スレッドは既に起動済みです")
        def wait():
            while not self._closed.is_set():
                result = kernel32.WaitForSingleObject(self.handle, 200)
                if result == 0:
                    if not self._closed.is_set():
                        callback()
                    return
                if result != 258:
                    raise ctypes.WinError(ctypes.get_last_error())
        self._thread = threading.Thread(target=wait, name="trayhost-stop", daemon=True)
        self._thread.start()
        return self._thread

    def close(self):
        self._closed.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join()
        super().close()


def signal_stop(app_id) -> bool:
    handle = kernel32.OpenEventW(2, False, name(app_id, "stop"))
    if not handle:
        if ctypes.get_last_error() == 2:
            return False
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        checked(kernel32.SetEvent(handle))
        return True
    finally:
        kernel32.CloseHandle(handle)


class BasicLimits(ctypes.Structure):
    _fields_ = [("ProcessTime", ctypes.c_int64), ("JobTime", ctypes.c_int64),
                ("LimitFlags", w.DWORD), ("Minimum", ctypes.c_size_t),
                ("Maximum", ctypes.c_size_t), ("Active", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("Priority", w.DWORD), ("Scheduling", w.DWORD)]


class ExtendedLimits(ctypes.Structure):
    _fields_ = [("Basic", BasicLimits), ("Io", ctypes.c_uint64 * 6),
                ("ProcessMemory", ctypes.c_size_t), ("JobMemory", ctypes.c_size_t),
                ("PeakProcess", ctypes.c_size_t), ("PeakJob", ctypes.c_size_t)]


class JobObject(Handle):
    def __init__(self):
        self.handle = checked(kernel32.CreateJobObjectW(None, None))
        info = ExtendedLimits()
        info.Basic.LimitFlags = 0x2000
        try:
            checked(kernel32.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)))
        except BaseException:
            self.close()
            raise

    def assign_current_process(self):
        checked(kernel32.AssignProcessToJobObject(self.handle, kernel32.GetCurrentProcess()))

    def spawn(self, args, **kwargs):
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | 0x4 | subprocess.CREATE_NO_WINDOW
        child = subprocess.Popen(args, **kwargs)
        try:
            checked(kernel32.AssignProcessToJobObject(self.handle, int(child._handle)))
            if ntdll.NtResumeProcess(int(child._handle)) != 0:
                raise OSError("子プロセスを再開できません")
        except BaseException:
            child.terminate()  # Popen's original handle, never a PID lookup.
            child.wait()
            raise
        return child

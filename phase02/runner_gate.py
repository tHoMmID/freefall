"""Read-only gate for a manually authorized standard hosted Windows Server runner."""

import ctypes as c
from ctypes import wintypes as w
import os
import platform
import sys


class Blocked(RuntimeError):
    pass


def require_hosted():
    expected = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch",
                "RUNNER_ENVIRONMENT": "github-hosted", "RUNNER_OS": "Windows", "RUNNER_ARCH": "X64",
                "FREEFALL_PHASE02_APPROVAL": "fixture-only"}
    if any(os.environ.get(key) != value for key, value in expected.items()):
        raise Blocked("manual hosted Windows x64 fixture authorization missing")
    if (os.name != "nt" or platform.machine().lower() not in {"amd64", "x86_64"}
            or sys.getwindowsversion().product_type != 3):
        raise Blocked("expected a Windows Server x64 guest; host live input is disabled")


def signature(dll, name, arguments, result):
    function = getattr(dll, name)
    function.argtypes, function.restype = arguments, result
    return function


def interactive_desktop():
    require_hosted()
    user = c.WinDLL("user32", use_last_error=True)
    kernel = c.WinDLL("kernel32", use_last_error=True)
    session = w.DWORD()
    session_of = signature(kernel, "ProcessIdToSessionId", [w.DWORD, c.POINTER(w.DWORD)], w.BOOL)
    if not session_of(os.getpid(), c.byref(session)) or not session.value:
        raise Blocked("runner process is not in an interactive session")
    open_input = signature(user, "OpenInputDesktop", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
    close = signature(user, "CloseDesktop", [w.HANDLE], w.BOOL)
    get_thread = signature(user, "GetThreadDesktop", [w.DWORD], w.HANDLE)
    current_thread = signature(kernel, "GetCurrentThreadId", [], w.DWORD)
    info = signature(user, "GetUserObjectInformationW", [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.POINTER(w.DWORD)], w.BOOL)

    def name(handle):
        result = c.create_unicode_buffer(256)
        size = w.DWORD()
        if not handle or not info(handle, 2, result, c.sizeof(result), c.byref(size)):
            return None
        return result.value.casefold()

    desktop = open_input(0, False, 1)  # DESKTOP_READOBJECTS only.
    if not desktop:
        raise Blocked("input desktop is locked or inaccessible")
    try:
        if name(desktop) != "default" or name(get_thread(current_thread())) != "default":
            raise Blocked("runner thread is not on the active Default input desktop")
    finally:
        close(desktop)
    return session.value

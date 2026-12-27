"""A disposable Tk fixture with independent widget and tagged-input readback.

This program opens test windows and observes events. It never sends input,
changes Windows display settings, or reads another window's text.
"""

import argparse
import ctypes as ct
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import time

from matrix import BASE_TEXT, DPI_VALUES, EXPECTED_STATES, trial_id
from runner_gate import interactive_desktop, signature


# Must match clients/core/src/safety.rs at the pinned source revision.
FREEFALL_TAG = 0x05C7D1FE
STIMULUS_TAG = 0x05C7E5C0
HOOK_KEYBOARD = 13
HOOK_MOUSE = 14


def entry_boundary(entry, index):
    # Python's Entry.bbox is the grid geometry alias, not Tk's entry bbox.
    values = entry.tk.splitlist(entry.tk.call(str(entry), "bbox", index))
    if len(values) != 4:
        raise RuntimeError("The fixture entry character geometry is unavailable.")
    x, y, width, height = map(int, values)
    position = x + 1
    if width < 2 or height < 2 or entry.index(f"@{position}") != index:
        raise RuntimeError("The fixture entry character boundary cannot be verified.")
    return position, y + height // 2


class KeyHookData(ct.Structure):
    _fields_ = [("vk", w.DWORD), ("scan", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ct.c_size_t)]


class MouseHookData(ct.Structure):
    _fields_ = [("point", w.POINT), ("data", w.DWORD), ("flags", w.DWORD),
                ("time", w.DWORD), ("extra", ct.c_size_t)]


class Win32:
    def __init__(self):
        if os.name != "nt":
            raise RuntimeError("The fixture needs Windows.")
        self.user = ct.WinDLL("user32", use_last_error=True)
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.callback = ct.WINFUNCTYPE(ct.c_ssize_t, ct.c_int, w.WPARAM, w.LPARAM)
        self.user.SetProcessDpiAwarenessContext.argtypes = [w.HANDLE]
        self.user.SetProcessDpiAwarenessContext.restype = w.BOOL
        # Set process DPI awareness before creating the first window.
        if not self.user.SetProcessDpiAwarenessContext(w.HANDLE(-4)):
            raise ct.WinError(ct.get_last_error())
        signatures = {
            "GetAncestor": ([w.HWND, w.UINT], w.HWND),
            "GetForegroundWindow": ([], w.HWND),
            "GetWindowThreadProcessId": ([w.HWND, ct.POINTER(w.DWORD)], w.DWORD),
            "GetDpiForWindow": ([w.HWND], w.UINT),
            "ClientToScreen": ([w.HWND, ct.POINTER(w.POINT)], w.BOOL),
            "WindowFromPoint": ([w.POINT], w.HWND),
            "SetWindowsHookExW": ([ct.c_int, self.callback, w.HINSTANCE, w.DWORD], w.HANDLE),
            "UnhookWindowsHookEx": ([w.HANDLE], w.BOOL),
            "CallNextHookEx": ([w.HANDLE, ct.c_int, w.WPARAM, w.LPARAM], ct.c_ssize_t),
        }
        for name, (argtypes, restype) in signatures.items():
            function = getattr(self.user, name)
            function.argtypes = argtypes
            function.restype = restype
        self.kernel.GetModuleHandleW.argtypes = [w.LPCWSTR]
        self.kernel.GetModuleHandleW.restype = w.HMODULE

    def pid(self, hwnd):
        pid = w.DWORD()
        if hwnd:
            self.user.GetWindowThreadProcessId(hwnd, ct.byref(pid))
        return pid.value

    def front_pid(self):
        return self.pid(self.user.GetForegroundWindow())

    def point(self, hwnd, x, y):
        point = w.POINT(x, y)
        if not self.user.ClientToScreen(hwnd, ct.byref(point)):
            raise ct.WinError(ct.get_last_error())
        return [point.x, point.y]


class TaggedObserver:
    """Observe only events carrying Freefall's tag. Never retain key codes."""

    def __init__(self, win):
        self.win = win
        self.records = []
        self.error = False
        self.callbacks = []
        self.handles = []
        try:
            self.install(HOOK_KEYBOARD, KeyHookData)
            self.install(HOOK_MOUSE, MouseHookData)
        except Exception:
            self.close()
            raise

    def install(self, kind, data_type):
        @self.win.callback
        def record(code, message, address):
            try:
                if code >= 0:
                    data = ct.cast(address, ct.POINTER(data_type)).contents
                    if data.extra in (FREEFALL_TAG, STIMULUS_TAG):
                        event = {"kind": "tagged_input" if data.extra == FREEFALL_TAG else "stop_stimulus", "ns": time.perf_counter_ns(),
                                 "front_pid": self.win.front_pid(), "message": message,
                                 "device": "mouse" if kind == HOOK_MOUSE else "keyboard"}
                        if kind == HOOK_MOUSE:
                            event["xy"] = [data.point.x, data.point.y]
                            event["hit_pid"] = self.win.pid(self.win.user.WindowFromPoint(data.point))
                        self.records.append(event)
            except Exception:
                self.error = True
            return self.win.user.CallNextHookEx(None, code, message, address)

        handle = self.win.user.SetWindowsHookExW(kind, record, self.win.kernel.GetModuleHandleW(None), 0)
        if not handle:
            raise ct.WinError(ct.get_last_error())
        self.callbacks.append(record)
        self.handles.append(handle)

    def close(self):
        for handle in self.handles:
            self.win.user.UnhookWindowsHookEx(handle)


class Fixture:
    def __init__(self, tk, win, args, log):
        self.tk, self.win, self.log = tk, win, log
        self.case = args.case
        self.root = root = tk.Tk()
        root.title(f"Freefall Phase 02 Fixture — {args.case}")
        root.geometry("570x365" if args.case != "sentinel" else "240x140")
        root.resizable(False, False)
        self.clicks = self.doubles = self.shortcuts = self.revision = 0
        self.token = "source"
        self.dragging = False
        self.targets = {}
        self.observer = None
        if args.case == "sentinel":
            tk.Label(root, text="Freefall focus sentinel\nNo input should land here", padx=16, pady=18).pack()
            self.entry = tk.Entry(root, exportselection=False)
            self.entry.pack()
        else:
            tk.Label(root, text=f"Freefall fixture  •  {args.case}  •  DPI {args.dpi}").pack(pady=6)
            self.entry = tk.Entry(root, width=45, font=("Consolas", 14), exportselection=False)
            self.entry.pack(pady=7)
            if args.case == "select_text":
                self.entry.insert(0, BASE_TEXT)
            self.canvas = tk.Canvas(root, width=540, height=245, highlightthickness=0, background="#f0f4fa")
            self.canvas.pack()
            self.boxes = {"single": (30, 22, 150, 84), "double": (202, 22, 322, 84),
                          "source": (40, 132, 150, 213), "drop": (335, 132, 500, 213)}
            for key, box in self.boxes.items():
                self.canvas.create_rectangle(*box, fill="#d1dceb", outline="#25374c")
                self.canvas.create_text((box[0] + box[2]) // 2, box[1] - 9, text=key)
            self.token_item = self.canvas.create_oval(80, 155, 110, 185, fill="#175fb4", outline="")
            self.marker = self.canvas.create_rectangle(518, 15, 538, 35, fill="#19375b", outline="")
            self.canvas.bind("<ButtonPress-1>", self.press)
            self.canvas.bind("<Double-Button-1>", self.double_press)
            self.canvas.bind("<ButtonRelease-1>", self.release)
            self.root.bind("<Control-Shift-KeyPress-K>", self.shortcut)
            self.root.bind("<Control-Shift-KeyPress-k>", self.shortcut)
        self.entry.bind("<KeyRelease>", self.entry_event)
        self.entry.bind("<ButtonRelease-1>", self.entry_event)
        root.update_idletasks()
        root.update()
        self.hwnd = win.user.GetAncestor(root.winfo_id(), 2)
        move = signature(win.user, "SetWindowPos", [w.HWND, w.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, w.UINT], w.BOOL)
        if not move(self.hwnd, None, args.left, args.top, 0, 0, 0x0015):
            root.destroy()
            raise RuntimeError("The fixture could not be positioned on the observed monitor.")
        self.entry.focus_force()
        root.update()
        observed_dpi = win.user.GetDpiForWindow(self.hwnd)
        if args.case != "sentinel":
            self.make_targets()
            self.observer = TaggedObserver(win)
        self.record({"kind": "ready", "trial_id": trial_id(args.dpi, args.case, args.trial),
                     "pid": os.getpid(), "hwnd": int(self.hwnd), "dpi": observed_dpi,
                     "canvas_hwnd": self.canvas.winfo_id() if args.case != "sentinel" else None,
                     "targets": self.targets, "state": self.state(), "front_pid": win.front_pid()})
        self.root.after(25, self.flush)

    def make_targets(self):
        for name, (left, top, right, bottom) in self.boxes.items():
            self.targets[name] = self.win.point(self.canvas.winfo_id(), (left + right) // 2, (top + bottom) // 2)
        self.targets["marker"] = self.win.point(self.canvas.winfo_id(), 528, 25)
        if self.case == "select_text":
            for name, index in (("select_start", 6), ("select_end", 11)):
                self.targets[name] = self.win.point(self.entry.winfo_id(), *entry_boundary(self.entry, index))

    def state(self):
        selection = None
        if self.entry.selection_present():
            selection = [self.entry.index("sel.first"), self.entry.index("sel.last")]
        return {"text": self.entry.get(), "selection": selection, "clicks": self.clicks,
                "doubles": self.doubles, "shortcuts": self.shortcuts, "token": self.token,
                "revision": self.revision, "marker_rgb": self.marker_color()}

    def record(self, value):
        value.setdefault("ns", time.perf_counter_ns())
        self.log.write(json.dumps(value, ensure_ascii=True) + "\n")
        self.log.flush()

    def flush(self):
        if self.observer:
            pending, self.observer.records = self.observer.records, []
            for event in pending:
                self.record(event)
        self.record({"kind": "state", "state": self.state(), "front_pid": self.win.front_pid(),
                     "observer_ok": self.observer is not None and not self.observer.error})
        self.root.after(50, self.flush)

    def region(self, event):
        return next((name for name, (x1, y1, x2, y2) in self.boxes.items()
                     if x1 <= event.x < x2 and y1 <= event.y < y2), None)

    def changed(self):
        self.revision += 1
        if self.case != "sentinel":
            self.canvas.itemconfigure(self.marker, fill="#%02x%02x%02x" % tuple(self.marker_color()))

    def marker_color(self):
        return [(25 + 57 * self.revision) % 256, (55 + 97 * self.revision) % 256,
                (91 + 131 * self.revision) % 256]

    def press(self, event):
        where = self.region(event)
        if where == "single":
            self.clicks += 1
            self.changed()
        self.dragging = where == "source"

    def double_press(self, event):
        if self.region(event) == "double":
            self.doubles += 1
            self.changed()

    def release(self, event):
        if self.dragging and self.region(event) == "drop":
            self.token = "drop"
            self.canvas.coords(self.token_item, 402, 155, 432, 185)
            self.changed()
        self.dragging = False

    def shortcut(self, _event):
        self.shortcuts += 1
        self.changed()
        return "break"

    def entry_event(self, _event):
        self.changed()

    def run(self):
        try:
            self.root.mainloop()
        finally:
            if self.observer:
                self.observer.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", required=True, choices=[*EXPECTED_STATES, "sentinel"])
    parser.add_argument("--dpi", required=True, type=int, choices=DPI_VALUES)
    parser.add_argument("--trial", required=True, type=int, choices=range(1, 4))
    parser.add_argument("--left", required=True, type=int)
    parser.add_argument("--top", required=True, type=int)
    parser.add_argument("--log", required=True, type=Path)
    args = parser.parse_args()
    interactive_desktop()
    win = Win32()
    import tkinter as tk

    with args.log.open("x", encoding="utf-8") as log:
        Fixture(tk, win, args, log).run()


if __name__ == "__main__":
    main()

"""Minimal command window and notification-area launcher for the task worker."""

import argparse
import ctypes as ct
from ctypes import wintypes as wt
from pathlib import Path, PureWindowsPath
import queue
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from control import Controls, Target


def api(dll, name, result, *args):
    call = getattr(dll, name)
    call.restype, call.argtypes = result, args
    return call


class Windows:
    def __init__(self):
        self.user = ct.WinDLL("user32", use_last_error=True)
        self.kernel = ct.WinDLL("kernel32", use_last_error=True)
        self.foreground = api(self.user, "GetForegroundWindow", wt.HWND)
        self.window_pid = api(self.user, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, ct.POINTER(wt.DWORD))
        self.open = api(self.kernel, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
        self.close = api(self.kernel, "CloseHandle", wt.BOOL, wt.HANDLE)
        times = ct.POINTER(wt.FILETIME)
        self.times = api(self.kernel, "GetProcessTimes", wt.BOOL, wt.HANDLE, times, times, times, times)
        self.image = api(self.kernel, "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD,
                         wt.LPWSTR, ct.POINTER(wt.DWORD))

    def resolve(self, hwnd):
        if not hwnd:
            return None
        pid = wt.DWORD()
        if not self.window_pid(hwnd, ct.byref(pid)):
            return None
        process = self.open(0x1000, False, pid.value)
        if not process:
            return None
        try:
            fields = [wt.FILETIME() for _ in range(4)]
            path = ct.create_unicode_buffer(32768)
            size = wt.DWORD(len(path))
            if not self.times(process, *(ct.byref(t) for t in fields)) or not self.image(process, 0, path, ct.byref(size)):
                return None
            created = (fields[0].dwHighDateTime << 32) | fields[0].dwLowDateTime
            return Target(hwnd, pid.value, created, PureWindowsPath(path.value).name)
        finally:
            self.close(process)


class IconData(ct.Structure):
    _fields_ = [("size", wt.DWORD), ("window", wt.HWND), ("id", wt.UINT), ("flags", wt.UINT),
                ("message", wt.UINT), ("icon", wt.HICON), ("tip", wt.WCHAR * 128),
                ("state", wt.DWORD), ("mask", wt.DWORD), ("info", wt.WCHAR * 256),
                ("version", wt.UINT), ("title", wt.WCHAR * 64), ("info_flags", wt.DWORD),
                ("guid", ct.c_ubyte * 16), ("balloon_icon", wt.HICON)]


class Tray:
    MESSAGE = 0x8000 + 37

    def __init__(self, root, win):
        self.root = root
        root.update_idletasks()
        root_window = api(win.user, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
        self.window = root_window(root.winfo_id(), 2)
        load = api(win.user, "LoadIconW", wt.HICON, wt.HINSTANCE, ct.c_void_p)
        self.replace = api(win.user, "SetWindowLongPtrW", ct.c_void_p, wt.HWND, ct.c_int, ct.c_void_p)
        self.forward = api(win.user, "CallWindowProcW", ct.c_ssize_t, ct.c_void_p, wt.HWND, wt.UINT,
                           ct.c_size_t, ct.c_ssize_t)
        self.notify = api(ct.WinDLL("shell32"), "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ct.POINTER(IconData))
        signature = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, ct.c_size_t, ct.c_ssize_t)
        self.callback = signature(self.message)
        self.previous = self.replace(self.window, -4, ct.cast(self.callback, ct.c_void_p))
        self.data = IconData(size=ct.sizeof(IconData), window=self.window, id=1, flags=7,
                             message=self.MESSAGE, icon=load(None, 32512), tip="Freefall command window")
        self.available = bool(self.previous and self.data.icon and self.notify(0, ct.byref(self.data)))

    def message(self, hwnd, message, wp, lp):
        if message == self.MESSAGE and lp in {0x0202, 0x0203, 0x0205}:
            self.root.after_idle(self.restore)
            return 0
        return self.forward(self.previous, hwnd, message, wp, lp)

    def restore(self):
        self.root.deiconify()
        self.root.lift()

    def close(self):
        if self.available:
            self.notify(2, ct.byref(self.data))
        if self.previous:
            self.replace(self.window, -4, self.previous)


class App:
    def __init__(self, root, worker, model):
        self.root = root
        self.win = Windows()
        self.worker, self.model = worker, model
        self.controls = Controls()
        self.process = None
        self.events = queue.Queue()
        self.closing = False
        self.picking = False
        root.title("Freefall")
        root.minsize(440, 190)
        panel = ttk.Frame(root, padding=14)
        panel.pack(fill="both", expand=True)
        self.target = tk.StringVar(value="No target selected")
        self.status = tk.StringVar(value="Choose an app to control.")
        self.request = tk.StringVar()
        ttk.Label(panel, textvariable=self.target).pack(anchor="w")
        self.choose_button = ttk.Button(panel, text="Choose target", command=self.choose)
        self.choose_button.pack(anchor="w", pady=(5, 12))
        ttk.Label(panel, text="Task").pack(anchor="w")
        ttk.Entry(panel, textvariable=self.request).pack(fill="x", pady=(3, 8))
        row = ttk.Frame(panel)
        row.pack(fill="x")
        self.start_button = ttk.Button(row, text="Start", command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(row, text="Stop", command=self.stop)
        self.stop_button.pack(side="left", padx=6)
        ttk.Label(panel, textvariable=self.status, wraplength=390).pack(anchor="w", pady=(10, 0))
        self.tray = Tray(root, self.win)
        if self.tray.available:
            ttk.Button(row, text="Hide to tray", command=root.withdraw).pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.refresh()
        self.root.after(50, self.pump)

    def refresh(self):
        idle = not (self.controls.active or self.picking)
        self.choose_button.configure(state="normal" if idle else "disabled")
        self.start_button.configure(state="normal" if idle and self.controls.target else "disabled")
        self.stop_button.configure(state="normal" if self.controls.active else "disabled")

    def choose(self):
        self.picking = True
        self.status.set("Bring the app you want to control to the foreground within 3 seconds.")
        self.refresh()
        self.root.after(3000, self.pick_foreground)

    def pick_foreground(self):
        selected = self.win.resolve(self.win.foreground())
        own_pid = self.win.resolve(self.tray.window)
        if selected and (own_pid is None or selected.pid != own_pid.pid):
            def approve(target):
                return messagebox.askyesno("Choose target", f"Select {target.name} (PID {target.pid}) as the target?",
                                           default=messagebox.NO, parent=self.root)
            if self.controls.choose(selected, approve):
                self.target.set(f"Target: {selected.name} (PID {selected.pid})")
                self.status.set("Ready. Start asks for approval for the task.")
            else:
                self.status.set("Target change cancelled.")
        else:
            self.status.set("No other app was selected. Try Choose target again.")
        self.picking = False
        self.refresh()

    def start(self):
        try:
            target, request = self.controls.begin(self.request.get(), self.win.resolve)
            self.process = subprocess.Popen(
                [str(self.worker), sys.executable, str(Path(__file__).with_name("brain.py").resolve()),
                 f"ollama:{self.model}", str(target.window), str(target.pid), str(target.created)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
            )
            threading.Thread(target=self.read_status, args=(self.process,), daemon=True).start()
            self.process.stdin.write(request + "\n")
            self.process.stdin.flush()
            self.status.set("Review the Windows Drive approval dialog.")
        except (OSError, RuntimeError) as error:
            if self.process is None:
                self.controls.complete()
            else:
                self.stop()
            self.status.set(str(error))
        self.refresh()

    def read_status(self, process):
        with process.stdout:
            for line in process.stdout:
                self.events.put(line.strip())
        code = process.wait()
        self.events.put((process, code))

    def stop(self):
        if self.process and not self.process.stdin.closed:
            try:
                self.process.stdin.close()
            except OSError:
                pass
            self.status.set("Stopping. If the approval dialog is still open, choose No.")

    def pump(self):
        while not self.events.empty():
            event = self.events.get_nowait()
            if isinstance(event, tuple):
                process, code = event
                if not process.stdin.closed:
                    process.stdin.close()
                self.process = None
                self.controls.complete()
                self.refresh()
                if self.closing:
                    self.close()
                    return
                if code and not self.status.get().startswith("Error:"):
                    self.status.set("The task worker exited before finishing.")
                continue
            code, _, detail = event.partition(" ")
            self.status.set({"DENIED": "Approval denied. No task started.", "FOCUS": detail,
                             "STARTED": "Drive task active. Stop or double-Esc ends it.",
                             "STOPPED": "Task stopped.", "FINISHED": "Task finished.",
                             "ERROR": "Error: " + detail}.get(code, self.status.get()))
        self.root.after(50, self.pump)

    def close(self):
        self.closing = True
        if self.process:
            self.stop()
        else:
            self.tray.close()
            self.root.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--model", required=True, help="Name of an available local Ollama vision model")
    args = parser.parse_args()
    root = tk.Tk()
    App(root, args.worker.resolve(), args.model)
    root.mainloop()


if __name__ == "__main__":
    main()

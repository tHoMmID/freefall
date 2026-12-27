"""Hosted Win32 assertions. Operates only its own synthetic fixture and task dialogs."""

import ctypes as ct
from ctypes import wintypes as wt
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import unittest

from app import App, Windows, api
from control import Controls


def allowed():
    required = {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch", "RUNNER_OS": "Windows",
                "RUNNER_ARCH": "X64", "RUNNER_ENVIRONMENT": "github-hosted", "FREEFALL_PHASE04_TEST": "fixture-only"}
    return all(os.environ.get(key) == value for key, value in required.items()) and sys.getwindowsversion().product_type == 3


class Hosted(unittest.TestCase):
    def setUp(self):
        if not allowed():
            self.fail("Hosted fixture authorization required")
        self.win = Windows()
        user = self.win.user
        self.enum_type = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
        self.enum = api(user, "EnumWindows", wt.BOOL, self.enum_type, wt.LPARAM)
        self.class_name = api(user, "GetClassNameW", ct.c_int, wt.HWND, wt.LPWSTR, ct.c_int)
        self.item = api(user, "GetDlgItem", wt.HWND, wt.HWND, ct.c_int)
        self.post = api(user, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.send = api(user, "SendMessageW", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        self.focus = api(user, "SetForegroundWindow", wt.BOOL, wt.HWND)
        self.bin = Path(os.environ["FREEFALL_PHASE04_BIN"])
        self.one = self.spawn("freefall-fixture.exe")
        self.a = self.win.resolve(self.window(self.one.pid, "FreefallFixture"))
        self.assertIsNotNone(self.a)

    def spawn(self, binary, *args):
        child = subprocess.Popen([str(self.bin / binary), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
                                 creationflags=subprocess.CREATE_NO_WINDOW)
        self.addCleanup(self.cleanup, child)
        return child

    @staticmethod
    def cleanup(child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)
        child.stdin.close()
        child.stdout.close()

    def window(self, expected_pid, expected_class):
        until = time.monotonic() + 8
        while time.monotonic() < until:
            matches = []

            @self.enum_type
            def inspect(hwnd, _):
                pid = wt.DWORD()
                self.win.window_pid(hwnd, ct.byref(pid))
                if pid.value == expected_pid:
                    buffer = ct.create_unicode_buffer(100)
                    self.class_name(hwnd, buffer, len(buffer))
                    if buffer.value == expected_class:
                        matches.append(hwnd)
                return True

            self.enum(inspect, 0)
            if len(matches) == 1:
                return matches[0]
            time.sleep(.04)
        self.fail(f"The synthetic {expected_class} window did not appear")

    def worker(self, target, pid=None):
        child = self.spawn("freefall-task.exe", sys.executable, str(Path(__file__).with_name("brain.py")), "fake:scripted",
                           str(target.window), str(target.pid if pid is None else pid), str(target.created))
        child.stdin.write("Move the synthetic clip to lane two.\n")
        child.stdin.flush()
        return child

    def respond(self, child, approved):
        dialog = self.window(child.pid, "#32770")
        button = self.item(dialog, 6 if approved else 7)
        self.assertTrue(button, "The owned approval dialog has no expected Yes/No button")
        self.assertTrue(self.post(button, 0x00F5, 0, 0))  # BM_CLICK to the worker's own dialog only.

    def output(self, worker):
        # communicate() would close the command pipe and act like pressing Stop.
        lines = queue.Queue()
        reader = threading.Thread(target=lambda: [lines.put(line.rstrip()) for line in worker.stdout], daemon=True)
        reader.start()
        return lines

    def assert_blank_fixture(self, target):
        field = self.item(target.window, 1)
        self.assertTrue(field)
        self.assertEqual(self.send(field, 0x000E, 0, 0), 0)  # WM_GETTEXTLENGTH on the synthetic Name field.

    def wait_for(self, events, prefix, seconds=20):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                line = events.get(timeout=min(.2, max(0, end - time.monotonic())))
            except queue.Empty:
                continue
            print(f"PHASE04 worker {line}", flush=True)
            if line.startswith(prefix):
                return line
            if line.startswith("ERROR "):
                self.fail(line)
        self.fail(f"Missing worker status {prefix}")

    def test_denied_approval_and_process_bound_switch(self):
        controls = Controls()
        self.assertTrue(controls.choose(self.a, lambda _: True))
        child = self.worker(self.a)
        output = self.output(child)
        self.respond(child, False)
        self.wait_for(output, "DENIED")
        self.assertEqual(child.wait(timeout=5), 0)
        self.assertTrue(output.empty())
        two = self.spawn("freefall-fixture.exe")
        b = self.win.resolve(self.window(two.pid, "FreefallFixture"))
        self.assertFalse(controls.choose(b, lambda _: False))
        self.assertEqual(controls.target, self.a)
        self.assertTrue(controls.choose(b, lambda _: True))
        stale = self.worker(b, pid=self.a.pid)
        self.wait_for(self.output(stale), "ERROR The selected target changed")
        self.assertNotEqual(stale.wait(timeout=5), 0)
        new = self.worker(b)
        output = self.output(new)
        self.respond(new, False)
        self.wait_for(output, "DENIED")
        self.assertEqual(new.wait(timeout=5), 0)
        self.assert_blank_fixture(self.a)
        self.assert_blank_fixture(b)

    def test_approved_scripted_provider_preserves_drive_refusal(self):
        child = self.worker(self.a)
        pending = self.output(child)
        self.respond(child, True)
        self.wait_for(pending, "FOCUS ")
        for _ in range(30):
            if self.win.foreground() == self.a.window:
                break
            self.focus(self.a.window)
            time.sleep(.05)
        else:
            self.skipTest("Windows declined to foreground the synthetic fixture")
        self.wait_for(pending, "STARTED")
        refused = self.wait_for(pending, "ERROR ")
        self.assertRegex(refused.lower(), r"script|dry.run|guide|background")
        self.assertNotEqual(child.wait(timeout=5), 0)
        self.assertEqual(self.one.poll(), None)
        self.assert_blank_fixture(self.a)

    def test_stop_during_focus_wait(self):
        child = self.worker(self.a)
        events = self.output(child)
        self.respond(child, True)
        child.stdin.close()
        self.wait_for(events, "STOPPED")
        self.assertEqual(child.wait(timeout=5), 0)
        self.assertTrue(events.empty())
        self.assert_blank_fixture(self.a)

    def test_unapproved_foreground_is_never_used(self):
        two = self.spawn("freefall-fixture.exe")
        b = self.win.resolve(self.window(two.pid, "FreefallFixture"))
        self.focus(b.window)
        if self.win.foreground() != b.window:
            self.skipTest("Windows declined to foreground the second fixture")
        child = self.worker(self.a)
        events = self.output(child)
        self.respond(child, True)
        self.wait_for(events, "FOCUS ")
        self.assertEqual(self.win.foreground(), b.window)
        end = self.wait_for(events, "ERROR The approved window did not come to the foreground", seconds=16)
        self.assertIn("approved window", end)
        self.assertNotEqual(child.wait(timeout=5), 0)
        self.assert_blank_fixture(self.a)
        self.assert_blank_fixture(b)

    def test_command_window_controls_and_tray(self):
        root = tk.Tk()
        app = App(root, self.bin / "freefall-task.exe", "fixture-only")
        try:
            root.update()
            self.assertTrue(app.start_button.instate(["disabled"]))
            self.assertTrue(app.stop_button.instate(["disabled"]))
            app.controls.choose(self.a, lambda _: True)
            app.refresh()
            self.assertTrue(app.start_button.instate(["!disabled"]))
            if app.tray.available:
                root.withdraw()
                app.tray.restore()
                root.update()
                self.assertNotEqual(root.state(), "withdrawn")
                print("PHASE04 tray REGISTERED_AND_RESTORED", flush=True)
            else:
                print("PHASE04 tray BLOCKED notification area unavailable", flush=True)
        finally:
            app.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

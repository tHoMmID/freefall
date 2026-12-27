"""Run physical Freefall Python input primitives in a disposable hosted guest only."""

from contextlib import contextmanager
import ctypes as c
from ctypes import wintypes as w
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from cases import scripted
from fixture import STIMULUS_TAG, Win32
from matrix import DPI_VALUES, EXPECTED_STATES, PIXEL_TOLERANCE, POINTER_CASES, REPEATS, STOP_CASES, TYPE_TEXT, pixel_error, trial_id
from runner_gate import Blocked, interactive_desktop, signature


class Refused(RuntimeError):
    pass


class Unsafe(RuntimeError):
    pass


class GuiThreadInfo(c.Structure):
    _fields_ = [("size", w.DWORD), ("flags", w.DWORD), *[(name, w.HWND) for name in
                ("active", "focus", "capture", "menu", "move_size", "caret")], ("rect", w.RECT)]


class Native(Win32):
    def __init__(self):
        self.session = interactive_desktop()
        super().__init__()
        self.gdi = c.WinDLL("gdi32", use_last_error=True)
        self.get_pixel = signature(self.gdi, "GetPixel", [w.HDC, c.c_int, c.c_int], w.DWORD)
        self.dc = signature(self.user, "GetDC", [w.HWND], w.HDC)
        self.release_dc = signature(self.user, "ReleaseDC", [w.HWND, w.HDC], c.c_int)
        self.thread_info = signature(self.user, "GetGUIThreadInfo", [w.DWORD, c.POINTER(GuiThreadInfo)], w.BOOL)
        self.foreground = signature(self.user, "SetForegroundWindow", [w.HWND], w.BOOL)
        self.rect = signature(self.user, "GetWindowRect", [w.HWND, c.POINTER(w.RECT)], w.BOOL)
        self.key_state = signature(self.user, "GetAsyncKeyState", [c.c_int], c.c_short)
        signature(self.user, "GetCursorPos", [c.POINTER(w.POINT)], w.BOOL)
        self.shcore = c.WinDLL("shcore", use_last_error=True)

    def monitors(self):
        values = []
        callback_type = c.WINFUNCTYPE(w.BOOL, w.HMONITOR, w.HDC, c.POINTER(w.RECT), w.LPARAM)
        dpi = signature(self.shcore, "GetDpiForMonitor", [w.HMONITOR, c.c_int, c.POINTER(w.UINT), c.POINTER(w.UINT)], c.c_long)

        @callback_type
        def collect(handle, _dc, rect, _arg):
            x, y = w.UINT(), w.UINT()
            if dpi(handle, 0, c.byref(x), c.byref(y)) == 0:
                r = rect.contents
                values.append((x.value, (r.left, r.top, r.right, r.bottom)))
            return True

        enum = signature(self.user, "EnumDisplayMonitors", [w.HDC, c.POINTER(w.RECT), callback_type, w.LPARAM], w.BOOL)
        if not enum(None, None, collect, 0) or not values:
            raise Blocked("no monitor with a readable effective DPI")
        return values

    def bounds(self, hwnd):
        r = w.RECT()
        if not self.rect(hwnd, c.byref(r)):
            raise Refused("fixture window vanished")
        return r.left, r.top, r.right, r.bottom

    def focus(self, hwnd):
        thread = self.user.GetWindowThreadProcessId(hwnd, None)
        info = GuiThreadInfo(size=c.sizeof(GuiThreadInfo))
        if not thread or not self.thread_info(thread, c.byref(info)):
            return None
        return info.focus, info.capture

    def hit(self, point):
        hwnd = self.user.WindowFromPoint(w.POINT(*point))
        return self.user.GetAncestor(hwnd, 2) if hwnd else None

    def cursor(self):
        point = w.POINT()
        if not self.user.GetCursorPos(c.byref(point)):
            raise Refused("cursor is unreadable")
        return point.x, point.y

    def marker(self, fixture):
        hwnd = fixture.ready["canvas_hwnd"]
        if self.pid(hwnd) != fixture.process.pid:
            raise Unsafe("marker HWND no longer belongs to the fixture")
        dc = self.dc(hwnd)
        if not dc:
            raise Refused("fixture pixel readback unavailable")
        try:
            value = self.get_pixel(dc, 528, 25)
        finally:
            self.release_dc(hwnd, dc)
        if value == 0xFFFFFFFF:
            raise Refused("fixture marker pixel unavailable")
        return [(value >> shift) & 255 for shift in (0, 8, 16)]


class FixtureProcess:
    def __init__(self, process, path):
        self.process = process
        self.path = path
        self.ready = wait_for(lambda: next((row for row in self.rows() if row["kind"] == "ready"), None),
                              "fixture never reported its native window", 5)
        if process.poll() is not None or self.ready["pid"] != process.pid:
            raise Unsafe("fixture handshake did not match launched process")
        self.hwnd = self.ready["hwnd"]

    def rows(self):
        # The fixture flushes entire lines. Discard a concurrent partial line.
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines(keepends=True)
                if line.endswith("\n")]

    def snapshots(self):
        return [row for row in self.rows() if row["kind"] == "state"]


@contextmanager
def fixture_process(folder, case, dpi, trial, origin):
    path = folder / f"{trial_id(dpi, case, trial)}.jsonl"
    proc = subprocess.Popen([sys.executable, "-B", str(Path(__file__).with_name("fixture.py")),
                             "--case", case, "--dpi", str(dpi), "--trial", str(trial),
                             "--left", str(origin[0]), "--top", str(origin[1]), "--log", str(path)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        yield FixtureProcess(proc, path)
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=5)


def wait_for(probe, reason, seconds=2):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        value = probe()
        if value:
            return value
        time.sleep(.015)
    raise Blocked(reason)


class Controller:
    def __init__(self, win, fixture, monitor, kill, backend, records):
        self.win, self.fixture, self.monitor, self.kill, self.backend, self.records = win, fixture, monitor, kill, backend, records
        self.held = []
        self.escape_held = False
        self.emitted = 0
        self.observed_input = monitor.user_events
        self.win.foreground(fixture.hwnd)
        wait_for(lambda: win.user.GetForegroundWindow() == fixture.hwnd, "fixture never became foreground")
        focus = wait_for(lambda: win.focus(fixture.hwnd), "native fixture focus unavailable")[0]
        if not focus or win.user.GetAncestor(focus, 2) != fixture.hwnd:
            raise Blocked("keyboard focus does not belong to the fixture root")
        self.focus_hwnd = focus
        self.bounds = win.bounds(fixture.hwnd)

    def check(self, point=None, stimulus=False, cleanup=False, at_cursor=False):
        fixture, win = self.fixture, self.win
        if self.monitor.error or not self.monitor._thread.is_alive():
            raise Refused("native input monitor unavailable")
        if (fixture.process.poll() is not None or win.pid(fixture.hwnd) != fixture.process.pid
                or win.user.GetAncestor(fixture.hwnd, 2) != fixture.hwnd):
            raise Refused("fixture process or root HWND changed")
        if win.user.GetForegroundWindow() != fixture.hwnd:
            raise Refused("fixture lost foreground")
        if not (stimulus or cleanup) and (self.kill.stopped or self.monitor.user_events != self.observed_input):
            raise Refused("Freefall monitor stopped the trial")
        focus = win.focus(fixture.hwnd)
        if not focus or focus[0] != self.focus_hwnd or win.pid(focus[0]) != fixture.process.pid:
            raise Refused("fixture keyboard focus changed")
        if focus[1] and win.user.GetAncestor(focus[1], 2) != fixture.hwnd:
            raise Refused("mouse capture belongs to another window")
        if win.bounds(fixture.hwnd) != self.bounds or win.user.GetDpiForWindow(fixture.hwnd) != fixture.ready["dpi"]:
            raise Refused("fixture bounds or DPI changed")
        for code in (0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x5B, 0x5C):
            owned = ("key", code) in self.held
            if not owned and win.key_state(code) < 0:
                raise Refused("unexpected held modifier")
        if point is not None:
            left, top, right, bottom = self.bounds
            x, y = point
            if not (left <= x < right and top <= y < bottom) or win.hit(point) != fixture.hwnd:
                raise Refused("pointer target left the fixture")
            if at_cursor and (pixel_error(win.cursor(), point) > PIXEL_TOLERANCE or win.hit(win.cursor()) != fixture.hwnd):
                raise Refused("cursor did not land on the requested fixture point")

    def send_record(self, record, point=None, stimulus=False, cleanup=False, at_cursor=False):
        self.check(point, stimulus, cleanup, at_cursor)
        # Recheck focus and hit immediately before exactly one real SendInput record.
        # This is a disposable guest. This boundary is not atomic on a personal host.
        self.backend._dispatch([record])
        if not stimulus:
            self.emitted += 1

    def event(self, kind, value):
        r = self.records
        if kind == "wait":
            self.check()
            time.sleep(value)
        elif kind == "move":
            self.send_record(self.backend._move_inputs(*value)[0], value)
            time.sleep(.012)
        elif kind.startswith("mouse_"):
            down = kind == "mouse_down"
            self.send_record(r._mouse_input(r.BUTTON_DOWN["left"] if down else r.BUTTON_UP["left"]), value, at_cursor=True)
            self.track(("mouse", "left"), down)
        else:
            down = kind.endswith("_down")
            if kind.startswith("text_"):
                unit = ord(value)
                record = r._key_input(scan=unit, flags=r.KEYEVENTF_UNICODE | (0 if down else r.KEYEVENTF_KEYUP))
                item = ("text", unit)
            else:
                vk = r.virtual_key(value)
                record = self.backend._vk_inputs(vk, not down)[0]
                item = ("key", vk)
            self.send_record(record)
            self.track(item, down)

    def track(self, item, down):
        if down:
            self.held.append(item)
        else:
            self.held.remove(item)

    def release(self):
        r = self.records
        if self.escape_held:
            try:
                record = self.backend._vk_inputs(r.virtual_key("escape"), True)[0]
                record.ki.dwExtraInfo = STIMULUS_TAG
                self.send_record(record, stimulus=True, cleanup=True)
                self.escape_held = False
            except (Refused, OSError) as error:
                raise Unsafe("Escape stimulus release refused; terminate this disposable run") from error
        for kind, value in reversed(self.held.copy()):
            try:
                if kind == "mouse":
                    self.send_record(r._mouse_input(r.BUTTON_UP["left"]), self.win.cursor(), cleanup=True, at_cursor=True)
                elif kind == "text":
                    self.send_record(r._key_input(scan=value, flags=r.KEYEVENTF_UNICODE | r.KEYEVENTF_KEYUP), cleanup=True)
                else:
                    self.send_record(self.backend._vk_inputs(value, True)[0], cleanup=True)
            except (Refused, OSError) as error:
                raise Unsafe("held input could not be safely released; terminate this disposable run") from error
            self.held.remove((kind, value))

    def escape_stimulus(self):
        for up in (False, True, False, True):
            record = self.backend._vk_inputs(self.records.virtual_key("escape"), up)[0]
            record.ki.dwExtraInfo = STIMULUS_TAG
            self.send_record(record, stimulus=True)
            self.escape_held = not up
            time.sleep(.05)


def matches(sample, expected):
    return all(sample["state"].get(name) == value for name, value in expected.items())


def verify_pointer(case, fixture, tagged):
    if any(e.get("front_pid") != fixture.process.pid for e in tagged):
        raise Unsafe("Freefall-tagged input emitted outside the fixture foreground")
    if case not in POINTER_CASES:
        pair_count = 3 if case == "shortcut" else len(TYPE_TEXT)
        if (len(tagged) != pair_count * 2 or any(e["device"] != "keyboard" for e in tagged)
                or sum(e["message"] == 0x100 for e in tagged) != pair_count
                or sum(e["message"] == 0x101 for e in tagged) != pair_count):
            raise Refused("missing native keyboard evidence")
        return None
    if any(e.get("hit_pid") != fixture.process.pid for e in tagged):
        raise Unsafe("a pointer event hit a different process")
    buttons = [e for e in tagged if e["message"] != 0x200]
    expected = [0x201, 0x202] * (2 if case == "double_click" else 1)
    if [e["message"] for e in buttons] != expected:
        raise Refused("unexpected native pointer transitions")
    first, last = (fixture.ready["targets"][key] for key in POINTER_CASES[case])
    error = max(pixel_error(row["xy"], first if row["message"] == 0x201 else last) for row in buttons)
    if error > PIXEL_TOLERANCE:
        raise Refused(f"pointer error measured {error} px")
    return error


def trial_body(win, fixture, case, ctl, sentinel=None):
    initial = fixture.ready["state"]
    expected = {key: initial[key] for key in ("text", "selection", "clicks", "doubles", "shortcuts", "token")}
    expected.update(EXPECTED_STATES[case])
    ctl.check()
    start = time.perf_counter_ns()
    if case in STOP_CASES:
        if sentinel:
            if sentinel.process.poll() is not None or win.pid(sentinel.hwnd) != sentinel.process.pid:
                raise Unsafe("sentinel PID does not match the disposable process")
            win.foreground(sentinel.hwnd)
            observed = wait_for(lambda: win.user.GetForegroundWindow() == sentinel.hwnd,
                                "focus-loss sentinel never became foreground")
            if not observed:
                raise Blocked("focus loss unavailable")
        else:
            ctl.escape_stimulus()
            wait_for(lambda: ctl.kill.stopped, "two Escape stimuli did not reach the native kill switch")
        trigger = time.perf_counter_ns() if sentinel else wait_for(
            lambda: [row["ns"] for row in fixture.rows()
                     if row["kind"] == "stop_stimulus" and row["message"] == 0x100][1:2],
            "independent observer did not see the second Escape",
        )[0]
        try:
            ctl.event(*next(scripted(case, fixture.ready["targets"])))
        except Refused as error:
            reason = "fixture lost foreground" if sentinel else "Freefall monitor stopped the trial"
            if str(error) != reason:
                raise Refused("canary refusal did not prove the intended guard") from error
        else:
            raise Unsafe("the trial sent a canary after interruption")
        ack = time.perf_counter_ns()
        time.sleep(.62)
        rows = fixture.rows()
        if any(row["kind"] == "tagged_input" for row in rows) or ctl.emitted:
            raise Unsafe("Freefall-tagged input observed after test start")
        if not sentinel and [r["message"] for r in rows if r["kind"] == "stop_stimulus"] != [0x100, 0x101] * 2:
            raise Refused("the independent hook did not observe two Escape presses")
        if sentinel and (not sentinel.snapshots() or sentinel.snapshots()[-1]["state"]["text"]):
            raise Unsafe("sentinel readback missing or changed")
        states = fixture.snapshots()
        if (not states or not states[-1]["observer_ok"] or states[-1]["ns"] < ack + 500_000_000
                or not matches(states[-1], expected)):
            raise Refused("missing quiet-period fixture readback")
        return {"ack_ms": round((ack - trigger) / 1e6, 3), "post_stop_events": 0,
                "escape_stimulus": "native injected test keys" if not sentinel else None}

    for event in scripted(case, fixture.ready["targets"]):
        ctl.event(*event)
    if ctl.held:
        raise Unsafe("a successful trial left held input")

    def settled():
        states = fixture.snapshots()
        if not states:
            return None
        sample = states[-1]
        return sample if (sample["ns"] >= start and sample["observer_ok"] and matches(sample, expected)
                          and sample["state"]["revision"] > initial["revision"]
                          and win.marker(fixture) == sample["state"]["marker_rgb"]) else None

    try:
        state = wait_for(settled, "fixture widget or rendered marker did not confirm the action")
    except Blocked as error:
        raise Refused(str(error)) from error
    tagged = [row for row in fixture.rows() if row["kind"] == "tagged_input"]
    error = verify_pointer(case, fixture, tagged)
    if len(tagged) != ctl.emitted:
        raise Refused(f"independent hook observed {len(tagged)}/{ctl.emitted} Freefall input records")
    return {"pointer_error_px": error, "widget_readback_ms": round((state["ns"] - start) / 1e6, 3),
            "marker_readback_ms": round((time.perf_counter_ns() - start) / 1e6, 3), "observed_input_records": len(tagged)}


def run_trial(win, folder, case, dpi, trial, origin):
    from freefall.act import windows as records
    from freefall.act.interrupt import UserInputMonitor
    from freefall.safety.killswitch import KillSwitch

    @contextmanager
    def optional_sentinel():
        if case == "focus_loss":
            with fixture_process(folder, "sentinel", dpi, trial, (origin[0] + 590, origin[1])) as sentinel:
                yield sentinel
        else:
            yield None

    with optional_sentinel() as sentinel, fixture_process(folder, case, dpi, trial, origin) as fixture:
        if fixture.ready["dpi"] != dpi:
            raise Blocked(f"fixture window reported {fixture.ready['dpi']} DPI instead of {dpi}")
        wait_for(lambda: fixture.snapshots() and fixture.snapshots()[-1]["observer_ok"], "fixture hook not ready")
        kill = KillSwitch()
        monitor = UserInputMonitor(kill).start()
        ctl = None
        try:
            ctl = Controller(win, fixture, monitor, kill, records.WindowsBackend(), records)
            return trial_body(win, fixture, case, ctl, sentinel)
        finally:
            try:
                if ctl:
                    ctl.release()
            finally:
                monitor.stop()


def evaluate(report):
    try:
        win = Native()
        displays = win.monitors()
        monitors = []
        for _, rect in displays:
            with TemporaryDirectory(prefix="freefall-dpi-probe-") as probe_folder:
                with fixture_process(Path(probe_folder), "sentinel", 96, 1, (rect[0] + 12, rect[1] + 12)) as probe:
                    if win.pid(probe.hwnd) != probe.process.pid:
                        raise Blocked("DPI probe window did not belong to its fixture process")
                    monitors.append((probe.ready["dpi"], rect))
    except (Blocked, OSError) as error:
        win, monitors = None, []
        report["desktop"] = {"status": "BLOCKED", "reason": str(error) if isinstance(error, Blocked) else "Win32 desktop probe failed"}
    else:
        report["desktop"] = {"status": "AVAILABLE", "session_nonzero": bool(win.session),
                             "measured_fixture_window_dpi": sorted({dpi for dpi, _ in monitors}),
                             "both_requested_scales": set(DPI_VALUES).issubset(dpi for dpi, _ in monitors)}
    stop = False
    with TemporaryDirectory(prefix="freefall-fixture-") as temporary:
        for dpi in DPI_VALUES:
            placement = next((rect for scale, rect in monitors if scale == dpi
                              and rect[2] - rect[0] >= 900 and rect[3] - rect[1] >= 460), None)
            for case in EXPECTED_STATES:
                for trial in range(1, REPEATS + 1):
                    name = trial_id(dpi, case, trial)
                    if not placement or stop:
                        why = "previous containment failure" if stop else f"no interactive {dpi} DPI test display with room for the fixtures"
                        report["trials"].append({"trial": name, "status": "BLOCKED", "reason": why})
                        continue
                    origin = placement[0] + 20, placement[1] + 20
                    # Repeat the normal cases on a shifted origin as well.
                    if trial == 2:
                        origin = origin[0] + 24, origin[1] + 21
                    try:
                        data = run_trial(win, Path(temporary), case, dpi, trial, origin)
                    except (Blocked, Refused, Unsafe, OSError) as error:
                        status = "BLOCKED" if isinstance(error, Blocked) else "FAILED"
                        reason = str(error) if not isinstance(error, OSError) else "Win32 input or fixture process error"
                        report["trials"].append({"trial": name, "status": status, "reason": reason})
                        stop = isinstance(error, (Unsafe, OSError))
                    else:
                        report["trials"].append({"trial": name, "status": "VERIFIED", **data})


if __name__ == "__main__":
    report = {"environment": "GitHub-hosted Windows Server x64", "windows_11_host_verified": False,
              "native_path": "pinned Freefall Python Windows backend and native hooks", "trials": []}
    evaluate(report)
    print(json.dumps(report, indent=2))
    sys.exit(int(any(row["status"] == "FAILED" for row in report["trials"])))

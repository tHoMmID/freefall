"""Run upstream private native Windows tests, one exact test per process."""

import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from runner_gate import Blocked, interactive_desktop

TESTS = (
    "background_typing_delivers_to_unfocused_child_controls_and_catches_drops",
    "a_window_that_grows_is_captured_whole_without_waiting_for_a_redraw",
    "after_several_changes_the_frame_shows_the_last_one",
    "rows_scrolled_out_of_view_are_not_read",
)


def main():
    results = {"lane": "upstream native Freefall Windows Rust fixture", "tests": []}
    try:
        interactive_desktop()
    except Blocked as error:
        results["tests"] = [{"name": case, "status": "BLOCKED", "reason": str(error)} for case in TESTS]
        print(json.dumps(results, indent=2))
        return 0
    source = Path(sys.argv[1]).resolve()
    env = {key: value for key, value in os.environ.items() if not (key.startswith("FREEFALL_") or key.endswith(("_API_KEY", "_TOKEN")))}
    env["FREEFALL_WINDOWS_E2E"] = "1"
    for case in TESTS:
        started = time.monotonic()
        try:
            process = subprocess.run(["rustup", "run", "1.98.1", "cargo", "test", "--offline", "--locked",
                                      "--manifest-path", "clients/Cargo.toml", "--target", "x86_64-pc-windows-msvc",
                                      "-p", "freefall-windows", "--test", "e2e_windows", "--", case, "--exact",
                                      "--test-threads=1", "--nocapture"], cwd=source, env=env,
                                     capture_output=True, text=True, errors="replace", timeout=85)
        except subprocess.TimeoutExpired:
            results["tests"].append({"name": case, "status": "FAILED", "reason": "85 second case timeout"})
        else:
            called = f"test {case} ... ok" in process.stdout
            ran_one = bool(re.search(r"test result: ok\. 1 passed; 0 failed", process.stdout))
            ok = process.returncode == 0 and called and ran_one
            result = {"name": case, "status": "VERIFIED" if ok else "FAILED", "exit": process.returncode,
                      "duration_ms": round((time.monotonic() - started) * 1000), "one_actual_case": ran_one and called}
            if not ok:
                result["assertion_lines"] = [line.strip().split(":", 1)[0] for line in process.stdout.splitlines()
                                             if line.startswith("test ") or line.startswith("test result:")][:5]
            results["tests"].append(result)
    results["tests"].append({"name": "private_background_session_types_and_presses_through_ui_automation",
                             "status": "BLOCKED", "reason": "full Python brain dependency lane excluded from this run"})
    print(json.dumps(results, indent=2))
    return int(any(row["status"] == "FAILED" for row in results["tests"]))


if __name__ == "__main__":
    raise SystemExit(main())

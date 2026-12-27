"""Run the Phase 03 overlay in the approved disposable hosted job only."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from runner_gate import Blocked, interactive_desktop


PIN = "a77b9499a4286cd9ce2b0c9aadf0e7e2f35309ff"
CASES = ("editing", "stop")
HERE = Path(__file__).resolve().parent


def step(args, cwd, env, seconds, *, capture=False):
    return subprocess.run(args, cwd=cwd, env=env, timeout=seconds, check=False,
                          capture_output=capture, text=True, errors="replace")


def require(args, cwd, env, seconds, reason):
    try:
        result = step(args, cwd, env, seconds)
    except subprocess.TimeoutExpired as exc:
        raise Blocked(f"{reason}: timed out") from exc
    if result.returncode:
        raise Blocked(f"{reason}: exit {result.returncode}")


def prepare(source, env):
    rev = step(["git", "rev-parse", "HEAD"], source, env, 10, capture=True)
    if rev.returncode or rev.stdout.strip() != PIN:
        raise Blocked("official source pin does not match")
    if sys.version_info[:2] != (3, 13):
        raise Blocked("upstream Windows wheel lock requires Python 3.13")
    python = Path(os.environ["RUNNER_TEMP"]) / "phase03-venv" / "Scripts" / "python.exe"
    lock = source / "scripts" / "brain-lock-windows.txt"
    require([sys.executable, "-I", "scripts/dmg_brain.py", "check-lock", "--target", "windows"],
            source, env, 30, "upstream Python dependency lock check failed")
    require([sys.executable, "-I", "-m", "venv", str(python.parents[1])],
            source, env, 100, "disposable Python environment unavailable")
    pip_env = {k: v for k, v in env.items() if not k.upper().startswith("PIP_")}
    pip_env.update(PIP_CONFIG_FILE=os.devnull, PIP_NO_INPUT="1")
    require([str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
             "--no-cache-dir", "--only-binary", ":all:", "--require-hashes", "--no-deps",
             "--index-url", "https://pypi.org/simple", "-r", str(lock)],
            source, pip_env, 240, "hash-locked Windows Python wheels unavailable")
    require([str(python), "-I", "-m", "pip", "check"], source, pip_env, 30, "locked dependencies inconsistent")
    pillow = "13.0.0"
    require([str(python), "-I", "-c", f"import PIL; assert PIL.__version__ == {pillow!r}; print('Pillow ' + PIL.__version__)"],
            source, env, 20, "locked Pillow import failed")
    env["PYTHONPATH"] = str(source / "src")
    env["FREEFALL_PYTHON"] = str(python)
    regression_env = env | {"PYTHONPATH": os.pathsep.join((env["PYTHONPATH"], str(HERE.parent / "phase02")))}
    require([str(python), "-B", str(HERE / "test_correction.py")], source, regression_env, 30,
            "synthetic completion regression failed")

    windows = source / "clients" / "windows"
    (windows / "tests" / "phase03").mkdir()
    with (windows / "tests" / "e2e_windows.rs").open("a", encoding="utf-8") as test:
        test.write('\n#[path = "phase03/session.rs"]\nmod phase03;\n')
    shutil.copyfile(HERE / "session.rs", windows / "tests" / "phase03" / "session.rs")
    shutil.copyfile(HERE / "fixture.rs", windows / "src" / "bin" / "fixture.rs")
    brain = source / "clients" / "scripts" / "fake_brain.py"
    shutil.copyfile(brain, brain.with_name("fake_brain_upstream.py"))
    shutil.copyfile(HERE / "brain_observer.py", brain)

    require(["rustup", "toolchain", "install", "1.98.1", "--profile", "minimal", "--no-self-update"],
            source, env, 220, "official Rust toolchain unavailable")
    require(["rustup", "target", "add", "x86_64-pc-windows-msvc", "--toolchain", "1.98.1"],
            source, env, 90, "Windows MSVC Rust target unavailable")
    cargo = ["rustup", "run", "1.98.1", "cargo"]
    manifest = ["--locked", "--manifest-path", "clients/Cargo.toml", "--target", "x86_64-pc-windows-msvc"]
    require(cargo + ["fetch"] + manifest, source, env, 220, "locked Rust dependencies unavailable")
    test = cargo + ["test", "--offline"] + manifest + ["-p", "freefall-windows", "--test", "e2e_windows"]
    require(test + ["--no-run"], source, env, 420, "native session test could not build")
    return test + ["--", "phase03::private_fixture_session", "--exact", "--test-threads=1", "--nocapture"]


def evaluate(case, run):
    output = run.stdout + "\n" + run.stderr
    lines = [line[line.index("PHASE03 "):] for line in output.splitlines() if "PHASE03 " in line]
    reasons = [line.removeprefix("PHASE03 blocked reason=") for line in lines if line.startswith("PHASE03 blocked reason=")]
    result = {"case": case, "evidence": lines, "exit": run.returncode}
    if run.returncode or "test result: ok. 1 passed; 0 failed" not in run.stdout:
        return result | {"status": "FAILED", "reason": "real session assertion failed or did not run"}
    if reasons:
        return result | {"status": "BLOCKED", "reason": reasons[0]}
    if f"PHASE03 case_complete={case}" not in lines:
        return result | {"status": "FAILED", "reason": "session test produced no completion evidence"}
    observed = re.findall(r"turn=(\d+) seq=(\d+) marker=(\w+) refusal=(\d) emitted=(\w+)", "\n".join(lines))
    if case == "editing":
        expected = [("initial", "press"), ("selected", "press"), ("trimmed", "type"),
                    ("trimmed", "type"), ("labelled", "drag")]
        sequences = [int(row[1]) for row in observed]
        passed = ([(row[2], row[4]) for row in observed[:5]] == expected and sequences[0] > 0 and
                  sequences[0] < sequences[1] < sequences[2] <= sequences[3] < sequences[4] and
                  observed[3][3:] == ("1", "type"))
        if not passed:
            return result | {"status": "FAILED", "reason": "fresh planner feedback or refusal callback missing"}
        result["selection_trim_label_and_refusal_recovery"] = "VERIFIED"
        drag = next((line for line in lines if line.startswith("PHASE03 drag lane_changed=")), "")
        if ("lane_changed=false" in drag and not any(row[4] == "done" for row in observed)
                and any(line.startswith("PHASE03 final case=editing terminal=stopped ") for line in lines)):
            reason = ("Background dispatched the drag without completing held-pointer movement"
                      if "command_dispatched=true" in drag else
                      "the real planning or safety path did not dispatch the requested drag")
            return result | {"status": "BLOCKED", "reason": reason}
        if not ("lane_changed=true" in drag and len(observed) == 6 and observed[5][2] == "complete"
                and observed[5][4] == "done" and sequences[5] > sequences[4]
                and "PHASE03 completion marker=complete final_claim=1 accepted=1" in lines):
            return result | {"status": "FAILED", "reason": "exact drag state and final frame were not both verified"}
    return result | {"status": "VERIFIED"}


def main(source):
    report = {"phase": 3, "source": PIN, "build": "BLOCKED", "cases": []}
    env = {k: v for k, v in os.environ.items()
           if not (k.upper().startswith(("FREEFALL_", "PYTHON")) or k.upper().endswith(("_TOKEN", "_API_KEY")))}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        if os.environ.get("FREEFALL_PHASE03_APPROVAL") != "phase03-fixture-only":
            raise Blocked("Phase 03 dispatch authorization missing")
        interactive_desktop()
        command = prepare(source, env)
        report["build"] = "VERIFIED"
    except (Blocked, OSError) as exc:
        report["reason"] = str(exc)
        report["cases"] = [{"case": case, "status": "BLOCKED", "reason": str(exc)} for case in CASES]
    else:
        env["FREEFALL_WINDOWS_E2E"] = "1"
        for case in CASES:
            try:
                interactive_desktop()
                result = step(command, source, env | {"FREEFALL_PHASE03_CASE": case}, 90, capture=True)
                print(result.stdout, result.stderr, sep="\n", flush=True)
                report["cases"].append(evaluate(case, result))
            except (Blocked, OSError, subprocess.TimeoutExpired) as exc:
                report["cases"].append({"case": case, "status": "BLOCKED", "reason": type(exc).__name__})
    print(json.dumps(report, separators=(",", ":")))
    return int(report["build"] != "VERIFIED" or any(row["status"] == "FAILED" for row in report["cases"]))


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1]).resolve()))

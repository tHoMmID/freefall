# Freefall Phase 02 hosted fixture run

Publication candidate for the dedicated `phase02-hosted` default branch in a public Freefall fork. The branch contains this MIT-licensed test harness and one manual-only workflow. It checks out upstream Freefall at `a77b9499a4286cd9ce2b0c9aadf0e7e2f35309ff` read-only. The staged branch contains no personal files, tokens, model connectors, release installers or captures.

The job uses the standard public `windows-2025` x64 image with a 35-minute timeout. It follows upstream CI’s Python 3.12 and Rust 1.98.1 pins and locked MSVC build. Each selected Rust end-to-end test runs in a separate process, against its own fixture. The allowlist omits full-desktop capture and upstream tests that post unbound Drive input. The upstream fake-brain test that requires native Python dependencies is reported separately as blocked.

The extended 48-case lane uses the pinned Freefall **Python Windows input backend** and its actual native input hooks through a fixed test-only dispatcher. It cannot use upstream CLI Drive, a planner, voice or network providers. There is a fresh private fixture process per trial. Each input record rechecks process/root HWND, foreground, focus, bounds, DPI and pointer hit. The adapter requires a manually authorized GitHub-hosted Windows Server workflow; it has no host execution switch. Tests compare fixture widget state and tagged hook observations. A rendered color marker is sampled from the fixture canvas only. The Rust lane checks the upstream Windows capture backend independently.

The focus-loss stimulus is a second harmless fixture. Double-Escape uses separately tagged test keypresses delivered through the runner’s actual Windows input stream and observed by Freefall’s native stop hook. It is evidence about that hook on the runner, with no claim about a human keypress or a Windows 11 client. The build and both lanes are distinct in the report.

The workflow probes for the active input desktop and reads actual DPI from native fixture windows. It neither changes display scaling nor substitutes a resized image. If no usable interactive desktop or no actual 96/144-DPI display is available, the corresponding cases are blocked. Counterexamples or unexpected cleanup failures can halt further input. The logs retain structured pass/fail counts, timing and pixel errors, with no screenshot uploads or artifacts.

To rehearse pure checks locally, use `python -B -m unittest discover -s phase02 -p test_offline.py`. These checks do not open windows, exercise actual input or run a workflow.

"""Run upstream's real fake-brain server and record only synthetic assertions."""

from io import BytesIO
import os
from pathlib import Path
import re
import runpy
import sys

from PIL import Image

from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider


def loopback_only(event, args):
    if event in {"socket.bind", "socket.connect", "socket.getaddrinfo"}:
        address = args[0] if event == "socket.getaddrinfo" else args[1]
        host = address[0] if isinstance(address, tuple) else address
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise PermissionError("Phase 03 brain permits loopback sockets only")


def marker(frame):
    with Image.open(BytesIO(frame.jpeg)) as image:
        r, g, b = image.convert("RGB").getpixel((image.width // 14, image.height // 5))
    if r > 140 and g > 140 and b < 95:
        return "labelled"
    if r > 135 and max(g, b) < 100:
        return "initial"
    if g > 115 and max(r, b) < 110:
        return "selected"
    if b > 135 and max(r, g) < 115:
        return "trimmed"
    return "unknown"


stream_original = FakeProvider.stream
decide_original = FakeDecider.decide


async def decide(self, questions, *, text="", images=(), state=None):
    answers = await decide_original(self, questions, text=text, images=images, state=state)
    for answer in answers:
        if answer.name == "step_done":
            # The early check also asks step_done after each action. Only
            # accept the scripted final claim when its own frame shows the label.
            final_claim = "\nExpected effect: fixture edited" in text
            observed = marker(images[-1]) if images else "absent"
            answer.probability = float(final_claim and observed == "labelled")
            print(f"PHASE03 completion marker={observed} final_claim={int(final_claim)} "
                  f"accepted={int(answer.probability)}", file=sys.stderr, flush=True)
    return answers


async def scripted(self, messages, *, images=(), tools=(), max_tokens=800):
    scenario = os.environ["FREEFALL_PHASE03_CASE"]
    select, trim, locked, label = map(int, Path(os.environ["FREEFALL_FAKE_SCRIPT_FILE"]).read_text().split())
    turn = len(self.calls)
    frames = [frame for frame in images if frame.seq and frame.width >= 400 and frame.height >= 240]
    latest = max(frames, key=lambda frame: frame.seq, default=None)
    observed = marker(latest) if latest else "absent"
    sequence = latest.seq if latest else 0
    feedback = "\n".join(message.content for message in messages)
    refused = bool(re.search(r"read.only|field cannot be written to", feedback, re.IGNORECASE))
    reply = 'say "Fixture evidence unavailable"\n'
    if scenario == "editing":
        steps = (
            ("initial", f"press #{select}"),
            ("selected", f"press #{trim}"),
            ("trimmed", f'type #{locked} "Cut A"'),
            ("trimmed", f'type #{label} "Cut A"'),
            ("labelled", 'done "fixture edited"'),
        )
        if turn < len(steps) and steps[turn][0] == observed and (turn != 3 or refused):
            reply = steps[turn][1] + "\n"
    elif scenario == "drag":
        if turn == 0 and observed == "initial":
            reply = f"press #{select}\n"
        elif turn == 1 and observed == "selected" and (latest.width, latest.height) == (640, 340):
            reply = "drag 192 208 400 248\n"
        else:
            reply = 'say "The drag probe has ended"\n'
    elif scenario == "stop" and turn == 0 and observed == "initial":
        reply = 'wait 4500\nclick 190 36\ndone "canary ran"\n'
    print(f"PHASE03 provider case={scenario} turn={turn} seq={sequence} marker={observed} "
          f"refusal={int(refused)} emitted={reply.split()[0]}", file=sys.stderr, flush=True)
    self.scripts = [reply] * (turn + 1)
    async for piece in stream_original(self, messages, images=images, tools=tools, max_tokens=max_tokens):
        yield piece


if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    FakeProvider.stream = scripted
    FakeDecider.decide = decide
    runpy.run_path(str(Path(__file__).with_name("fake_brain_upstream.py")), run_name="__main__")

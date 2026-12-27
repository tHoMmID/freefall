"""Run upstream's real fake-brain server and record only synthetic assertions."""

from io import BytesIO
import os
from pathlib import Path
import re
import runpy
import sys

from freefall.decide.fake import FakeDecider
from freefall.providers.fake import FakeProvider


def loopback_only(event, args):
    if event in {"socket.bind", "socket.connect", "socket.getaddrinfo"}:
        address = args[0] if event == "socket.getaddrinfo" else args[1]
        host = address[0] if isinstance(address, tuple) else address
        if host not in {"127.0.0.1", "::1", "localhost"}:
            raise PermissionError("Phase 03 brain permits loopback sockets only")


def marker(frame):
    from PIL import Image

    with Image.open(BytesIO(frame.jpeg)) as image:
        if image.size != (640, 340):
            return "unknown"
        rgb = image.convert("RGB")
        r, g, b = rgb.getpixel((46, 68))

    def clip_at(x, y):
        red, green, blue = rgb.getpixel((x, y))
        return 60 < red < 135 and green > 140 and blue > 195

    if r > 140 and b > 135 and g < 95:
        return "complete" if (clip_at(365, 248) and clip_at(425, 248) and
                              not clip_at(433, 248) and not clip_at(192, 208)) else "unknown"
    if not clip_at(158, 208):
        return "unknown"
    if r > 140 and g > 140 and b < 95:
        return "labelled" if clip_at(215, 208) and not clip_at(226, 208) else "unknown"
    if r > 135 and max(g, b) < 100:
        return "initial" if clip_at(252, 208) else "unknown"
    if g > 115 and max(r, b) < 110:
        return "selected" if clip_at(252, 208) else "unknown"
    if b > 135 and max(r, g) < 115:
        return "trimmed" if clip_at(215, 208) and not clip_at(226, 208) else "unknown"
    return "unknown"


stream_original = FakeProvider.stream
decide_original = FakeDecider.decide


async def decide(self, questions, *, text="", images=(), state=None):
    answers = await decide_original(self, questions, text=text, images=images, state=state)
    for answer in answers:
        if answer.name == "step_done":
            # The early check also asks step_done after each action. Only
            # accept the scripted final claim when its frame shows the trimmed and moved clip.
            final_claim = "\nExpected effect: fixture edited" in text
            observed = marker(images[-1]) if images else "absent"
            answer.probability = float(final_claim and observed == "complete")
            print(f"PHASE03 completion marker={observed} final_claim={int(final_claim)} "
                  f"accepted={int(answer.probability)}", file=sys.stderr, flush=True)
    return answers


def editing_reply(turn, observed, refused, controls):
    select, trim, locked, label = controls
    steps = (
        ("initial", f"press #{select}"),
        ("selected", f"press #{trim}"),
        ("trimmed", f'type #{locked} "Cut A"'),
        ("trimmed", f'type #{label} "Cut A"'),
        ("labelled", "drag 192 208 400 248"),
        ("complete", 'done "fixture edited"'),
    )
    if turn < len(steps) and steps[turn][0] == observed and (turn != 3 or refused):
        return steps[turn][1] + "\n"
    return "wait 150\n"


async def scripted(self, messages, *, images=(), tools=(), max_tokens=800):
    scenario = os.environ["FREEFALL_PHASE03_CASE"]
    controls = tuple(map(int, Path(os.environ["FREEFALL_FAKE_SCRIPT_FILE"]).read_text().split()))
    turn = len(self.calls)
    frames = [frame for frame in images if frame.seq and frame.width >= 400 and frame.height >= 240]
    latest = max(frames, key=lambda frame: frame.seq, default=None)
    observed = marker(latest) if latest else "absent"
    sequence = latest.seq if latest else 0
    feedback = "\n".join(message.content for message in messages)
    refused = bool(re.search(r"read.only|field cannot be written to", feedback, re.IGNORECASE))
    reply = 'say "Fixture evidence unavailable"\n'
    if scenario == "editing":
        reply = editing_reply(turn, observed, refused, controls)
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

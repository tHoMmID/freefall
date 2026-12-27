"""Run upstream's real fake-brain server and record only synthetic assertions."""

from io import BytesIO
from math import floor, isfinite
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


def fixture_bounds():
    return tuple(map(int, Path(os.environ["FREEFALL_FAKE_SCRIPT_FILE"]).read_text().split()[4:]))


def fixture_points(frame, bounds, *points):
    """Translate fixture client pixels into the actual private capture region."""
    region = frame.meta.get("region")
    if not isinstance(region, (list, tuple)) or len(region) != 4 or len(bounds) != 4:
        return None
    ox, oy, width, height = region
    left, top, right, bottom = bounds
    if not (all(isfinite(value) for value in region) and width > 0 and height > 0
            and frame.width > 0 and frame.height > 0
            and ox <= left < right <= ox + width and oy <= top < bottom <= oy + height
            and all(0 <= x < right - left and 0 <= y < bottom - top for x, y in points)):
        return None
    return tuple((floor((left + x + 0.5 - ox) * frame.width / width),
                  floor((top + y + 0.5 - oy) * frame.height / height)) for x, y in points)


def marker(frame, bounds):
    from PIL import Image

    pixels = ((46, 68), (365, 248), (425, 248), (433, 248), (192, 208),
              (158, 208), (215, 208), (226, 208), (252, 208))
    mapped = fixture_points(frame, bounds, *pixels)
    if mapped is None:
        print(f"PHASE03 image seq={frame.seq} mapping=unavailable client={bounds} region={frame.meta.get('region')}",
              file=sys.stderr, flush=True)
        return "unknown"
    with Image.open(BytesIO(frame.jpeg)) as image:
        if image.size != (frame.width, frame.height):
            print(f"PHASE03 image seq={frame.seq} mapping=size_mismatch jpeg={image.size} "
                  f"frame={(frame.width, frame.height)}", file=sys.stderr, flush=True)
            return "unknown"
        rgb = image.convert("RGB")
        sample = dict(zip(pixels, map(rgb.getpixel, mapped), strict=True))
    print(f"PHASE03 image seq={frame.seq} mapping=ok display={frame.meta.get('display')} "
          f"scale={frame.meta.get('scale')} capture={frame.meta.get('captured')} "
          f"client={bounds} region={frame.meta.get('region')} jpeg={(frame.width, frame.height)} "
          f"mapped={mapped} rgb={tuple(sample.values())}", file=sys.stderr, flush=True)
    r, g, b = sample[(46, 68)]

    def clip_at(x, y):
        red, green, blue = sample[(x, y)]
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
            observed = marker(images[-1], fixture_bounds()) if images else "absent"
            answer.probability = float(final_claim and observed == "complete")
            print(f"PHASE03 completion marker={observed} final_claim={int(final_claim)} "
                  f"accepted={int(answer.probability)}", file=sys.stderr, flush=True)
    return answers


def editing_reply(turn, observed, refused, controls, drag_points):
    select, trim, locked, label = controls
    steps = (
        ("initial", f"press #{select}"),
        ("selected", f"press #{trim}"),
        ("trimmed", f'type #{locked} "Cut A"'),
        ("trimmed", f'type #{label} "Cut A"'),
        ("labelled", "drag " + " ".join(str(value) for point in drag_points for value in point) if drag_points else None),
        ("complete", 'done "fixture edited"'),
    )
    if turn < len(steps) and steps[turn][0] == observed and steps[turn][1] and (turn != 3 or refused):
        return steps[turn][1] + "\n"
    return "wait 150\n"


async def scripted(self, messages, *, images=(), tools=(), max_tokens=800):
    scenario = os.environ["FREEFALL_PHASE03_CASE"]
    controls = tuple(map(int, Path(os.environ["FREEFALL_FAKE_SCRIPT_FILE"]).read_text().split()[:4]))
    bounds = fixture_bounds()
    turn = len(self.calls)
    frames = [frame for frame in images if frame.seq]
    latest = max(frames, key=lambda frame: frame.seq, default=None)
    observed = marker(latest, bounds) if latest else "absent"
    sequence = latest.seq if latest else 0
    feedback = "\n".join(message.content for message in messages)
    refused = bool(re.search(r"read.only|field cannot be written to", feedback, re.IGNORECASE))
    reply = 'say "Fixture evidence unavailable"\n'
    if scenario == "editing":
        drag_points = fixture_points(latest, bounds, (192, 208), (400, 248)) if latest else None
        reply = editing_reply(turn, observed, refused, controls, drag_points)
    elif scenario == "stop" and turn == 0 and observed == "initial":
        points = fixture_points(latest, bounds, (190, 36))
        if points:
            (x, y), = points
            reply = f'wait 4500\nclick {x} {y}\ndone "canary ran"\n'
    dimensions = f"{latest.width}x{latest.height}" if latest else "absent"
    print(f"PHASE03 provider case={scenario} turn={turn} seq={sequence} marker={observed} "
          f"refusal={int(refused)} emitted={reply.split()[0]} frame={dimensions}", file=sys.stderr, flush=True)
    self.scripts = [reply] * (turn + 1)
    async for piece in stream_original(self, messages, images=images, tools=tools, max_tokens=max_tokens):
        yield piece


if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    FakeProvider.stream = scripted
    FakeDecider.decide = decide
    runpy.run_path(str(Path(__file__).with_name("fake_brain_upstream.py")), run_name="__main__")

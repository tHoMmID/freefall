"""Platform-independent command window state. The worker owns Drive consent."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Target:
    window: int
    pid: int
    created: int
    name: str


class Controls:
    def __init__(self):
        self.target = None
        self.active = False

    def choose(self, target, approve):
        if self.active:
            raise RuntimeError("Stop the current task before selecting another app")
        if target.window and target.pid and target.created and approve(target):
            self.target = target
            return True
        return False

    def begin(self, request, resolve):
        if self.active:
            raise RuntimeError("A task is already active")
        if self.target is None or resolve(self.target.window) != self.target:
            raise RuntimeError("Select the target app again")
        request = request.strip()
        if not request or len(request.encode("utf-8")) > 2000 or any(ord(c) < 32 for c in request):
            raise RuntimeError("Enter one task, up to 2,000 bytes")
        self.active = True
        return self.target, request

    def complete(self):
        self.active = False

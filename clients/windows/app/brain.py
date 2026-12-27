"""Task-owned upstream brain, with only a scripted provider or local Ollama."""

import asyncio
import sys
import tempfile

from websockets.asyncio.server import serve

from freefall.config import Config
from freefall.server import Hub, take_owner_token


def restrict_network(event, args):
    if event in {"socket.bind", "socket.connect", "socket.getaddrinfo"}:
        address = args[0] if event == "socket.getaddrinfo" else args[1]
        host = address[0] if isinstance(address, tuple) else address
        if host != "127.0.0.1":
            raise PermissionError("This Freefall task uses IPv4 loopback only")


async def run(provider, port):
    token = take_owner_token()
    if not token:
        raise ValueError("The task worker must own this brain")
    if provider != "fake:scripted" and not provider.startswith("ollama:"):
        raise ValueError("Only a local provider is allowed")
    with tempfile.TemporaryDirectory(prefix="freefall-task-") as work:
        cfg = Config(provider=provider, decider="local", stt="off", data_dir=work)
        cfg.base_urls["ollama"] = "http://127.0.0.1:11434/v1"
        hub = Hub(cfg, owner_token=token)
        async with serve(hub.websocket, "127.0.0.1", port, max_size=8 << 20, origins=[None]):
            await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)


if __name__ == "__main__":
    sys.addaudithook(restrict_network)
    asyncio.run(run(sys.argv[1], int(sys.argv[2])))

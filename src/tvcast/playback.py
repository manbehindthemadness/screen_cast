"""Programmatic control of an individual receiver and queued playback."""

import asyncio
import contextlib
import math
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .devices import CastPlayer, Device, DlnaPlayer
from .media import IMAGES, TYPES, LocalMedia, convert, expand


@dataclass(frozen=True)
class Options:
    """Set seconds=0 for manual stepping, or fps>0 to render a folder as a movie."""

    seconds: float = 5
    loop: bool = False
    fps: float = 0
    mp4: bool = False
    start: int = 0
    once: bool = False


class Session:
    """Keep one TV connected for successive show() calls in an async context."""

    def __init__(self, device: Device):
        if device.via not in {"cast", "dlna"}:
            raise ValueError("Unknown receiver protocol")
        self.device = device
        self.player = (CastPlayer if device.via == "cast" else DlnaPlayer)(device)
        self._stack = None
        self.interval = 0.65 if device.via == "dlna" else 0.18
        self._lock = asyncio.Lock()

    async def __aenter__(self):
        if self._stack:
            raise RuntimeError("Session already open")
        async with contextlib.AsyncExitStack() as stack:
            self.server = await stack.enter_async_context(LocalMedia(self.device.host))
            stack.push_async_callback(self.player.close)
            await self.player.connect()
            self._stack = stack.pop_all()
        return self

    async def __aexit__(self, *exc):
        stack, self._stack = self._stack, None
        await stack.__aexit__(*exc)

    async def status(self) -> str:
        if not self._stack:
            raise RuntimeError("Use async with Session(device)")
        return await self.player.status()

    async def show(self, path: str | Path, *, timeout: float = 25) -> str:
        """Return after the TV requests the image or reports video playback.

        Keep the context open while the receiver needs the media. Serializes loads.
        """
        if not self._stack:
            raise RuntimeError("Use async with Session(device)")
        path = Path(path).expanduser().resolve()
        suffix = path.suffix.lower()
        if not path.is_file() or suffix not in TYPES:
            raise ValueError(f"Unsupported or missing file: {path}")
        image = suffix in IMAGES
        async with self._lock:
            url = self.server.offer(path)
            await self.player.load(url, TYPES[suffix], path.name)
            deadline = asyncio.get_running_loop().time() + timeout
            while True:
                status = await self.status()
                check_state(status)
                if self.server.fetch.is_set() and (image or status in {"PLAYING", "PAUSED", "FINISHED"}):
                    return status
                if asyncio.get_running_loop().time() >= deadline:
                    if not self.server.fetch.is_set():
                        raise RuntimeError(
                            f"TV did not request the file from {self.server.address}:{self.server.port}. "
                            "Check LAN access or try the other protocol."
                        )
                    raise RuntimeError(
                        "TV fetched the file but did not report playback. Try H.264 conversion."
                    )
                await asyncio.sleep(self.interval)


def check_state(state):
    if state in {"ERROR", "CANCELLED", "INTERRUPTED", "REPLACED"}:
        raise RuntimeError(f"TV reported {state}. Playback ended.")


async def _advance(session, queue, seconds, image, status, label, notify):
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds if image and seconds else None
    while True:
        check_state(status)
        if not image and status in {"FINISHED", "STOPPED", "NO_MEDIA_PRESENT"}:
            return None
        if end is not None and end <= loop.time():
            return None
        delay = min(session.interval, end - loop.time()) if end is not None else session.interval
        try:
            cmd = await asyncio.wait_for(queue.get(), delay)
        except TimeoutError:
            updated = await session.status()
            if status != updated and updated in {"PAUSED", "BUFFERING", "PLAYING"} and not image:
                notify(updated.title() + "  " + label)
            status = updated
            continue
        if cmd in ("next", "prev", "stop") or isinstance(cmd, int):
            return cmd
        raise ValueError(f"Unrecognized playback command: {cmd}")


async def play(
    device: Device,
    paths: str | Path | Iterable[str | Path],
    options: Options = Options(),
    commands: asyncio.Queue | None = None,
    notify: Callable[[str], None] | None = None,
) -> None:
    """Display a file or playlist. Send next, prev, stop or a zero-based index through commands."""
    items = expand(paths)
    if not math.isfinite(options.seconds) or options.seconds < 0:
        raise ValueError("Slide time must be finite and nonnegative.")
    if options.fps and (
        not math.isfinite(options.fps)
        or options.fps <= 0
        or any(p.suffix.lower() not in IMAGES for p in items)
    ):
        raise ValueError("Frame mode requires only images and a positive frame rate.")
    if not 0 <= options.start < len(items):
        raise ValueError("Choose an item in the playlist.")
    if commands is None:
        commands = asyncio.Queue()
    notify = notify or (lambda text: None)
    with tempfile.TemporaryDirectory(prefix="tvcast-") as scratch:
        if options.fps:
            notify(f"Encoding {len(items)} frames at {options.fps:g} fps…")
            clip = Path(scratch) / "sequence.mp4"
            await convert(items, clip, options.fps)
            items = [clip]
        index = 0 if options.fps else options.start
        notify(f"Connecting to {device}…")
        async with Session(device) as session:
            while True:
                source = items[index]
                image = source.suffix.lower() in IMAGES
                media = source
                if not image and options.mp4 and not options.fps:
                    media = Path(scratch) / f"{index}.mp4"
                    if not media.exists():
                        notify("Converting " + source.name + " to H.264…")
                        await convert([source], media)
                label = f"{index + 1}/{len(items)}  {source.name}"
                notify("Loading " + label)
                status = await session.show(media)
                notify(("TV requested image  " if image else "Playing  ") + label)
                duration = options.seconds if options.once or len(items) > 1 else 0
                cmd = await _advance(session, commands, duration, image, status, label, notify)
                if cmd == "stop":
                    return
                if isinstance(cmd, int):
                    if 0 <= cmd < len(items):
                        index = cmd
                    else:
                        notify("No such playlist item")
                elif cmd is not None:
                    index = (index + (1 if cmd == "next" else -1)) % len(items)
                elif index + 1 < len(items):
                    index += 1
                elif options.loop:
                    index = 0
                else:
                    return

"""Cast local pictures, slideshows and videos to a TV on your network."""

import argparse
import asyncio
import os
import signal
import sys

from . import Options, discover, play, select


async def cli(args):
    devices = await discover()
    if args.list:
        for d in devices:
            print(d)
        if not devices:
            print("No Cast or DLNA displays found on the local network.")
        return
    d = select(devices, args.tv, args.via)
    opts = Options(args.seconds, args.loop, args.fps, args.mp4, 0, args.once)
    q = asyncio.Queue()
    loop = asyncio.get_running_loop()

    def read():
        s = sys.stdin.readline()
        if not s:
            loop.remove_reader(sys.stdin.fileno())
            return
        s = s.strip().lower()
        if s in ("q", "quit", "stop"):
            q.put_nowait("stop")
        elif s in ("p", "prev", "previous"):
            q.put_nowait("prev")
        elif s in ("n", "next", ""):
            q.put_nowait("next")
        elif s.isdigit() and int(s) > 0:
            q.put_nowait(int(s) - 1)

    if sys.stdin.isatty() and os.name == "posix":
        print("Enter to advance, p then Enter to go back, number to jump, q then Enter to stop.")
        loop.add_reader(sys.stdin.fileno(), read)
    if os.name == "posix":
        loop.add_signal_handler(signal.SIGTERM, asyncio.current_task().cancel)
    try:
        await play(d, args.files, opts, q, lambda line: print(line, flush=True))
    finally:
        if sys.stdin.isatty() and os.name == "posix":
            loop.remove_reader(sys.stdin.fileno())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--list", action="store_true", help="discover TVs and exit")
    p.add_argument("--tv", help="TV name or IPv4 address from --list")
    p.add_argument("--via", choices=("cast", "dlna"), help="prefer Google Cast if both are available")
    p.add_argument("--seconds", type=float, default=5, help="seconds per slide, 0 to step manually")
    p.add_argument("--once", action="store_true", help="apply the slide timer even to a single image")
    p.add_argument("--loop", action="store_true", help="repeat the playlist")
    p.add_argument(
        "--fps", type=float, default=0, help="encode an image sequence as one H.264 movie at this rate"
    )
    p.add_argument("--mp4", action="store_true", help="make temporary H.264/AAC copies of videos")
    p.add_argument("files", nargs="*", help="files or folders in display order")
    args = p.parse_args()
    if not args.tv and not args.list:
        try:
            from .panel import open_panel
        except ImportError as exc:
            p.error(f"The panel needs Tk and tvcast[desktop]. {exc}")

        open_panel(args.files)
        return
    if not args.list and not args.files:
        p.error("Choose a video, image or folder to cast.")
    try:
        asyncio.run(cli(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except Exception as exc:  # noqa: BLE001 - present backend errors at the UI boundary
        p.exit(1, f"TV Cast: {exc or type(exc).__name__}\n")

"""Selected file delivery and optional video encoding."""

import asyncio
import ipaddress
import math
import os
import re
import secrets
import socket
import tempfile
from pathlib import Path

from aiohttp import web

IMAGES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
VIDEO = {
    ".mp4": "video/mp4",
    ".m4v": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".mkv": "video/x-matroska",
    ".avi": "video/x-msvideo",
}
TYPES = IMAGES | VIDEO


def sort_key(path):
    return [int(s) if s.isdigit() else s.casefold() for s in re.split("([0-9]+)", path.name)]


def expand(paths):
    if isinstance(paths, (str, os.PathLike)):
        paths = [paths]
    media = []
    for name in paths:
        p = Path(name).expanduser()
        if p.is_dir():
            media.extend(
                sorted(
                    (
                        c.resolve()
                        for c in p.iterdir()
                        if not c.name.startswith(".")
                        and c.is_file()
                        and not c.is_symlink()
                        and c.suffix.lower() in TYPES
                    ),
                    key=sort_key,
                )
            )
        elif p.is_file() and p.suffix.lower() in TYPES:
            media.append(p.resolve())
        else:
            raise ValueError(f"Unsupported or missing file: {name}")
    if not media:
        raise ValueError("No playable pictures or videos selected.")
    return media


def lan_address(host):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect((str(ipaddress.IPv4Address(host)), 1900))
        return sock.getsockname()[0]


class ExactFile(web.FileResponse):
    # FileResponse normally also serves compressed siblings. Only offer the selected file.
    def _get_file_path_stat_encoding(self, accept_encoding):
        return super()._get_file_path_stat_encoding("")


class LocalMedia:
    """Temporary receiver-only HTTP endpoint, including HEAD, byte ranges and CORS."""

    def __init__(self, host):
        self.host = host
        self.address = lan_address(host)
        self.path = self.file = None
        self.fetch = asyncio.Event()

    async def __aenter__(self):
        app = web.Application()
        app.router.add_route("*", "/{name}", self.request)
        self.runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await self.runner.setup()
        try:
            site = web.TCPSite(self.runner, self.address, 0)
            await site.start()
            self.port = self.runner.addresses[0][1]
            return self
        except BaseException:
            await self.runner.cleanup()
            raise

    async def __aexit__(self, *exc):
        await self.runner.cleanup()

    def offer(self, path):
        self.file = path
        self.fetch.clear()
        self.path = "/" + secrets.token_urlsafe(24) + path.suffix.lower()
        return f"http://{self.address}:{self.port}{self.path}"

    async def request(self, request):
        if not self.path or request.remote != self.host or request.path != self.path:
            raise web.HTTPNotFound()
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": "Range, Content-Type, Accept, Origin",
            "Access-Control-Expose-Headers": "Content-Length, Content-Range, Accept-Ranges",
            "Cache-Control": "no-store",
            "transferMode.dlna.org": "Streaming",
            "contentFeatures.dlna.org": "DLNA.ORG_OP=01;DLNA.ORG_CI=0",
        }
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=headers)
        if request.method not in ("GET", "HEAD"):
            raise web.HTTPMethodNotAllowed(request.method, ["GET", "HEAD", "OPTIONS"])
        if not self.file.is_file():
            raise web.HTTPNotFound()
        if request.method == "GET":
            self.fetch.set()
        headers["Content-Type"] = TYPES[self.file.suffix.lower()]
        return ExactFile(self.file, headers=headers)


async def convert(files, path, fps=0):
    """Create one temporary H.264 MP4. Only explicit conversion changes source pixels."""
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
    except ImportError as exc:
        raise RuntimeError("Install the tvcast[video] extra for FFmpeg conversion.") from exc

    cmd = [get_ffmpeg_exe(), "-loglevel", "error", "-nostdin", "-y"]
    if fps:
        from PIL import Image, ImageOps

        if not math.isfinite(fps) or fps <= 0 or any(p.suffix.lower() not in IMAGES for p in files):
            raise ValueError("Choose only still images and a positive frame rate.")
        with Image.open(files[0]) as im:
            width, height = ImageOps.exif_transpose(im).size
        size = (width + width % 2, height + height % 2)

        def frame(p):
            with Image.open(p) as im:
                return ImageOps.pad(
                    ImageOps.exif_transpose(im).convert("RGB"), size, color="black"
                ).tobytes()

        cmd += [
            "-f",
            "rawvideo",
            "-pixel_format",
            "rgb24",
            "-video_size",
            f"{size[0]}x{size[1]}",
            "-framerate",
            str(fps),
            "-i",
            "pipe:0",
        ]
    else:
        cmd += [
            "-i",
            str(files[0]),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:a",
            "aac",
            "-ac",
            "2",
            "-vf",
            "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        ]
    cmd += [
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-preset",
        "veryfast",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(path),
    ]
    with tempfile.TemporaryFile() as errors:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE if fps else None,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=errors,
        )
        try:
            if fps:
                for src in files:
                    proc.stdin.write(await asyncio.to_thread(frame, src))
                    await proc.stdin.drain()
                proc.stdin.close()
            await proc.wait()
        except (BrokenPipeError, ConnectionResetError):
            await proc.wait()
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
        if proc.returncode:
            errors.seek(0)
            raise RuntimeError("FFmpeg: " + errors.read().decode(errors="replace")[-600:])

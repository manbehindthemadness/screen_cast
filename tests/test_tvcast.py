"""Offline checks. No test sends playback commands to real hardware."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
from PIL import Image

from tvcast import Device, Options, Session, play, select
from tvcast.devices import CastPlayer, DlnaPlayer
from tvcast.media import LocalMedia, convert, expand

DISPLAY = Device("Living room", "127.0.0.1", "cast")


class LocalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.files = [self.folder / "img2.png", self.folder / "img10.png"]
        for p, color in zip(self.files, ("blue", "green")):
            Image.new("RGB", (101, 51), color).save(p)

    def test_selection(self):
        other = Device(DISPLAY.name, DISPLAY.host, "dlna")
        self.assertEqual(select([other, DISPLAY], DISPLAY.name.upper()), DISPLAY)
        self.assertEqual(select([other, DISPLAY], DISPLAY.host, "dlna"), other)
        with self.assertRaises(ValueError):
            select([DISPLAY, Device(DISPLAY.name, "127.0.0.2", "cast")], DISPLAY.name)

    def test_expansion(self):
        (self.folder / "hidden.txt").write_text("skip")
        (self.folder / ".private.png").write_text("skip")
        self.assertEqual(expand(self.folder), self.files)
        self.assertEqual(expand(self.files[::-1]), self.files[::-1])
        with self.assertRaises(ValueError):
            expand(self.folder / "missing.jpg")

    async def test_one_asset_and_seek(self):
        f = self.files[0]
        original = f.read_bytes()
        Path(str(f) + ".gz").write_bytes(b"no")
        async with aiohttp.ClientSession() as client, LocalMedia(DISPLAY.host) as server:
            url = server.offer(f)
            self.assertNotIn(f.name, url)
            async with client.head(url) as r:
                self.assertEqual(r.content_length, len(original))
                self.assertEqual(r.content_type, "image/png")
            self.assertFalse(server.fetch.is_set())
            async with client.get(url, headers={"Range": "bytes=3-10"}) as r:
                self.assertEqual(r.status, 206)
                self.assertEqual(await r.read(), original[3:11])
            self.assertTrue(server.fetch.is_set())
            async with client.get(url, headers={"Range": "bytes=1000000-"}) as r:
                self.assertEqual(r.status, 416)
            async with client.get(url) as r:
                self.assertEqual(await r.read(), original)
            server.offer(self.files[1])
            async with client.get(url) as r:
                self.assertEqual(r.status, 404)
            async with client.get(url.rsplit("/", 1)[0] + "/") as r:
                self.assertEqual(r.status, 404)
            async with client.get(url.rsplit("/", 1)[0] + "/img10.png") as r:
                self.assertEqual(r.status, 404)

    async def test_receiver_restriction(self):
        async with aiohttp.ClientSession() as client, LocalMedia(DISPLAY.host) as server:
            url = server.offer(self.files[0])
            server.host = "127.0.0.2"
            async with client.get(url) as r:
                self.assertEqual(r.status, 404)
            self.assertFalse(server.fetch.is_set())

    async def test_video(self):
        clip = self.folder / "clip.mp4"
        converted = self.folder / "temp.mp4"
        await convert(self.files * 4, clip, 8)
        await convert([clip], converted)
        from imageio_ffmpeg import get_ffmpeg_exe

        for path in [clip, converted]:
            with path.open("rb") as f:
                self.assertEqual(f.read(8)[4:], b"ftyp")
            decode = await asyncio.create_subprocess_exec(
                get_ffmpeg_exe(),
                "-v",
                "error",
                "-i",
                str(path),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
                stdout=asyncio.subprocess.PIPE,
            )
            raw, _ = await decode.communicate()
            self.assertEqual(decode.returncode, 0)
            self.assertEqual(len(raw), 102 * 52 * 3 * 8)

    async def test_programmatic_session_and_commands(self):
        events = []

        class Receiver:
            def __init__(self, d):
                pass

            async def connect(self):
                events.append("connect")

            async def load(self, uri, mime, name):
                async with aiohttp.ClientSession() as client, client.get(uri) as response:
                    selftest.assertEqual(await response.read(), (selftest.folder / name).read_bytes())
                events.append(name)

            async def status(self):
                return "PLAYING"

            async def close(self):
                events.append("close")

        selftest = self
        with patch("tvcast.playback.CastPlayer", Receiver):
            async with Session(DISPLAY) as session:
                await session.show(self.files[0])
                await session.show(self.files[1])
            self.assertEqual(events, ["connect", "img2.png", "img10.png", "close"])
            events.clear()
            commands = asyncio.Queue()
            for cmd in ["next", "prev", 1, "stop"]:
                commands.put_nowait(cmd)
            await play(DISPLAY, self.folder, Options(seconds=0), commands)
            self.assertEqual(
                events, ["connect", "img2.png", "img10.png", "img2.png", "img10.png", "close"]
            )
            events.clear()
            await play(DISPLAY, self.files, Options(seconds=0.02))
            self.assertEqual(events, ["connect", "img2.png", "img10.png", "close"])

    async def test_only_stop_own_cast(self):
        p = CastPlayer(DISPLAY)
        p.cast = Mock()
        p.mc = Mock()
        p.mc.status = SimpleNamespace(content_id="other")
        await p.load("image", "image/png", "name")
        self.assertEqual(p.mc.play_media.call_args.kwargs["metadata"], {"metadataType": 4})
        await p.close()
        p.mc.stop.assert_not_called()
        p.cast.disconnect.assert_called_once()

    async def test_dlna_transport(self):
        p = DlnaPlayer(Device("test", "127.0.0.1", "dlna"))
        p.call = AsyncMock(
            side_effect=[{}, {"CurrentTransportState": "PLAYING"}, {"CurrentURI": "example"}, {}]
        )
        p.dmr = AsyncMock()
        await p.load("example", "video/mp4", "title")
        p.dmr.async_set_transport_uri.assert_awaited_once()
        self.assertEqual(await p.status(), "PLAYING")
        await p.close()
        self.assertEqual(
            [call.args[0] for call in p.call.await_args_list],
            ["Play", "GetTransportInfo", "GetMediaInfo", "Stop"],
        )

    async def test_bad_frame_rate(self):
        with self.assertRaises(ValueError):
            await play(DISPLAY, self.files, Options(fps=float("nan")))


if __name__ == "__main__":
    unittest.main()

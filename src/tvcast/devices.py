"""Local discovery and receiver protocol clients."""

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import pychromecast as cc
from async_upnp_client.aiohttp import AiohttpRequester
from async_upnp_client.client_factory import UpnpFactory
from async_upnp_client.profiles.dlna import DmrDevice
from async_upnp_client.search import async_search

logger = logging.getLogger(__name__)
AVT = "urn:schemas-upnp-org:service:AVTransport:1"


@dataclass(frozen=True)
class Device:
    name: str
    host: str
    via: str
    port: int = 0
    identifier: str = ""
    model: str = ""
    location: str = ""

    def __str__(self):
        return f"{self.name}   ·   {'Google Cast' if self.via == 'cast' else 'DLNA'}   ·   {self.host}"


def discover_cast(timeout):
    found, browser = cc.discovery.discover_chromecasts(timeout=timeout)
    try:
        return [
            Device(
                item.friendly_name or item.host,
                item.host,
                "cast",
                item.port,
                str(item.uuid),
                item.model_name,
            )
            for item in found
            if item.host and ":" not in item.host and item.cast_type not in ("group", "audio")
        ]
    finally:
        browser.stop_discovery()


async def get_renderer(url):
    device = await UpnpFactory(AiohttpRequester(timeout=4), non_strict=True).async_create_device(url)
    if not device.service(AVT):
        raise RuntimeError("Receiver has no AVTransport service")
    return device


async def discover_dlna(timeout):
    locations = {}

    async def receive(headers):
        url = headers.get("location", "")
        parsed = urlsplit(url)
        source = headers["_remote_addr"][0]
        if parsed.scheme in ("http", "https") and parsed.hostname == source and ":" not in source:
            locations[source] = url

    await async_search(
        receive, timeout=timeout, search_target="urn:schemas-upnp-org:device:MediaRenderer:1"
    )

    async def describe(host, url):
        device = await asyncio.wait_for(get_renderer(url), 6)
        name = device.friendly_name.removesuffix(f"({host})").strip()
        return Device(name or host, host, "dlna", location=url)

    items = await asyncio.gather(*(describe(h, u) for h, u in locations.items()), return_exceptions=True)
    return [item for item in items if isinstance(item, Device)]


async def discover(timeout: int = 3) -> list[Device]:
    """Find nearby Cast and DLNA receivers without taking over playback."""
    results = await asyncio.gather(
        asyncio.to_thread(discover_cast, timeout), discover_dlna(timeout), return_exceptions=True
    )
    devices = {}
    for result in results:
        if isinstance(result, Exception):
            logger.warning("Discovery failed on one protocol: %s", result)
            continue
        for item in result:
            devices[(item.host, item.via)] = item
    return sorted(devices.values(), key=lambda d: (d.host, d.via))


def select(devices: list[Device], tv: str, via: str | None = None) -> Device:
    """Choose a display by exact friendly name or IPv4. Prefer Cast on dual receivers."""
    matches = [
        d for d in devices if (not via or d.via == via) and tv.casefold() in {d.name.casefold(), d.host}
    ]
    if not matches:
        raise ValueError("No matching TV. Use --list to check the name, IP and protocol.")
    if len({d.host for d in matches}) != 1:
        raise ValueError("More than one TV has that name. Use its IP address.")
    return min(matches, key=lambda d: d.via != "cast")


class CastPlayer:
    def __init__(self, device):
        self.device = device
        self.cast = self.url = None
        self.seen = False

    async def connect(self):
        d = self.device
        self.cast = await asyncio.to_thread(
            cc.get_chromecast_from_host,
            (d.host, d.port, UUID(d.identifier), d.model, d.name),
            tries=1,
            timeout=5,
        )
        await asyncio.to_thread(self.cast.wait, timeout=8)
        self.mc = self.cast.media_controller

    async def load(self, url, mime, title):
        self.url = url
        self.seen = False
        await asyncio.to_thread(
            self.mc.play_media,
            url,
            mime,
            stream_type="BUFFERED",
            title=title,
            metadata={"metadataType": 4 if mime.startswith("image/") else 1},
        )

    async def status(self):
        s = self.mc.status
        if s.content_id == self.url:
            self.seen = True
        elif self.seen and s.content_id:
            return "REPLACED"
        elif not self.seen:
            return "LOADING"
        if s.player_state == "IDLE":
            return s.idle_reason or "IDLE"
        return s.player_state

    async def close(self):
        if self.cast:
            try:
                if (
                    self.url
                    and self.mc.status.content_id == self.url
                    and self.mc.status.player_state != "IDLE"
                ):
                    await asyncio.to_thread(self.mc.stop, timeout=4)
            finally:
                await asyncio.to_thread(self.cast.disconnect, timeout=5)


class DlnaPlayer:
    def __init__(self, device):
        self.device = device
        self.url = None

    async def connect(self):
        d = await get_renderer(self.device.location)
        self.service = d.service(AVT)
        self.dmr = DmrDevice(d, None)

    async def call(self, method, **kw):
        return await self.service.action(method).async_call(InstanceID=0, **kw)

    async def load(self, url, mime, title):
        xml = await self.dmr.construct_play_media_metadata(
            url, title, override_mime_type=mime, override_dlna_features="*"
        )
        await self.dmr.async_set_transport_uri(url, title, meta_data=xml)
        self.url = url
        await self.call("Play", Speed="1")

    async def status(self):
        state = (await self.call("GetTransportInfo"))["CurrentTransportState"]
        if state == "PAUSED_PLAYBACK":
            return "PAUSED"
        return state

    async def close(self):
        if self.url:
            info = await self.call("GetMediaInfo")
            if info.get("CurrentURI") == self.url:
                await self.call("Stop")

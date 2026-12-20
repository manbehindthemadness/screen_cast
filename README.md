# TV Cast

Send a still image, playlist, folder of numbered frames or video file to a Google Cast or DLNA MediaRenderer on the same IPv4 network. The receiver fetches the selected file from the sending computer. The desktop stays private. AirPlay and Miracast screen mirroring are outside this package.

## Install

Use Python 3.11 or later. Install the library directly from GitHub over SSH.

```sh
python -m pip install 'git+ssh://git@github.com/manbehindthemadness/screen_cast.git@main'
```

For development, you can also install from a local Git checkout.

```sh
python -m pip install 'git+file:///absolute/path/to/tv-cast@main'
```

From a checkout, choose the installation that fits your application.

| Command | Features |
| --- | --- |
| `python -m pip install .` | Async library and CLI for original image and video files |
| `python -m pip install '.[video]'` | Also encode numbered frames and convert videos with FFmpeg |
| `python -m pip install -e '.[desktop]'` | Editable install with the Tk panel, image previews and video support |

The desktop panel also needs Tk provided by the Python installation or system package manager. The library and CLI can run headless. Importing `tvcast` starts no discovery, playback or UI.

## Use from Python

For a measurement workflow, keep one connection open and advance the display from your own application.

```python
import asyncio
from tvcast import Session, discover, select

async def main():
    tv = select(await discover(), "Living room TV")
    async with Session(tv) as display:
        await display.show("near.png")
        await asyncio.sleep(10)
        await display.show("far.png")
        await asyncio.sleep(10)

asyncio.run(main())
```

`discover()` returns a list of `Device` entries. A TV may have two entries. `select` matches a name or IPv4 address and prefers Google Cast. Pass `via="dlna"` to choose the other receiver. `show` waits for an image request or video playback status. The image request cannot confirm that pixels have appeared on the panel. Keep the session open while displaying media. Closing it requests a stop if the TV still reports the session's URL and closes the HTTP listener.

For timed playback use `play` with a single path, a directory or a list of paths.

```python
from tvcast import Options, play

async def presentation(tv):
    await play(tv, ["one.jpg", "two.png", "movie.mp4"], Options(seconds=6))
    await play(tv, "numbered-frames", Options(fps=20))
```

For external control pass `commands=queue` where `queue` is an `asyncio.Queue`. Send `"next"`, `"prev"`, `"stop"` or a zero-based item index. The queue is read during playback. Cancel the task to interrupt preparation. Pass `notify=print` for status text.

## Desktop and command line

Run `tvcast` to open the panel. Pick a receiver, add media and press **Cast selected**. Left and Right change items, double-click jumps to an item and Escape stops the session. **Manual** holds each photo. **Slideshow** advances a playlist on a timer. **Frames → video** encodes all listed frames in order into one temporary MP4.

```sh
tvcast --list
tvcast --tv "Living room TV" still.png
tvcast --tv "Living room TV" --seconds 4 --loop slides/
tvcast --tv "Living room TV" --fps 20 frames/
tvcast --tv "Living room TV" --via dlna movie.mp4
tvcast --tv "Living room TV" --mp4 movie.mov
```

Explicit paths keep their order. Folders are nonrecursive with natural numeric ordering. A single image stays up until stopped unless `--once` is given. Set `--seconds 0` to step manually. In a POSIX terminal, Enter advances, `p` goes back, a one-based number jumps to that item and `q` stops. Confirm each command with Enter.

## Media and network behavior

- Direct delivery preserves the original bytes. Supported extensions are PNG, JPEG, WebP, GIF, MP4, M4V, WebM, MOV, MKV and AVI. Decoding, scaling, overscan and image hold behavior depend on the receiver. Check physical dimensions on the screen when using measured targets.
- `--fps` uses the first frame's size, rounded up to even dimensions. It fits later frames with black padding. `--mp4` converts video to H.264 with AAC audio when present. Both use temporary storage for the session. Direct playback avoids that encoding step.
- Discovery uses mDNS and SSDP. If discovery works but loading times out, check whether the TV can connect back to the computer over TCP. Guest isolation or a local firewall can block this.
- Use a trusted LAN. The temporary HTTP listener binds to the address used to reach the selected TV. It serves the current file at a random URL to the receiver IP, with HEAD and range support. Traffic is unencrypted. Casting may replace content currently on the TV.

## Test locally

Install the video extra, then run `python -m unittest discover -s tests -v`. These checks use a loopback server, simulated receiver actions and a local FFmpeg encode/decode. They do not cast to a TV.

"""A link to one finished video that works only while Instagram downloads it.

Instagram loses bigger files that are sent to it directly, but takes the full HD video from a link
(seen live, 2026-12-25). The video stays on this computer: a small server gives out that one file
at an address nobody can guess, and Cloudflare's free ``cloudflared`` makes it reachable from the
internet. Both stop when the ``with`` block ends.

No link is never an exception: the caller gets ``None`` and the log says why.
"""

import logging
import re
import secrets
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import IO

import httpx2
from pydantic import BaseModel, Field, ValidationError

from agents.publisher.instagram_addresses import REAL_INSTAGRAM_ADDRESSES, InstagramAddresses

logger = logging.getLogger(__name__)

OpenVideoLink = Callable[[Path], AbstractContextManager[str | None]]

CLOUDFLARED = "cloudflared"
PUBLIC_ADDRESS = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
CONNECTED_MESSAGE = "Registered tunnel connection"
MOST_SECONDS_TO_START = 40.0
# A new address can take minutes to exist (seen live, 2026-12-29: from 5 seconds to nearly 4
# minutes). Opening it too early makes the network remember for a while that it doesn't, so Simone
# first asks Cloudflare whether it does.
CLOUDFLARE_ADDRESS_BOOK = "https://cloudflare-dns.com/dns-query"
SECONDS_BETWEEN_CHECKS = 5.0
MOST_SECONDS_UNTIL_THE_LINK_WORKS = 600.0
CHECK_TIMEOUT_SECONDS = 10.0
SECONDS_TO_STOP = 10.0
SECONDS_TO_NOTICE_A_STOP = 0.05

BYTES_PER_PIECE = 256 * 1024
ASKED_PART = re.compile(r"bytes=(\d+)-(\d*)")


def choose_link_opener(addresses: InstagramAddresses) -> OpenVideoLink:
    """A public link only for the real Instagram. The pretend one runs on this computer, so a
    test never puts a video on the internet."""
    if addresses == REAL_INSTAGRAM_ADDRESSES:
        return open_public_link
    return open_link_on_this_computer


@contextmanager
def open_public_link(video_path: Path) -> Iterator[str | None]:
    """A link anyone who has it can open, until the block ends. ``None`` when there is none."""
    program = shutil.which(CLOUDFLARED)
    if program is None:
        logger.warning("cloudflared isn't installed, so there is no link to the full HD video")
        yield None
        return
    with _serve_one_video(video_path) as served:
        if served is None:
            yield None
            return
        local_address, secret_path = served
        with _run_cloudflared(program, local_address) as public_address:
            link = None if public_address is None else f"{public_address}{secret_path}"
            yield link if link is not None and _wait_until_it_works(link) else None


@contextmanager
def open_link_on_this_computer(video_path: Path) -> Iterator[str | None]:
    """A link that works only on this computer, for the pretend Instagram."""
    with _serve_one_video(video_path) as served:
        yield None if served is None else "".join(served)


# --- giving out the one file ---------------------------------------------------------------------


@contextmanager
def _serve_one_video(video_path: Path) -> Iterator[tuple[str, str] | None]:
    """Serve the video to this computer only. Gives the server's address and the secret path."""
    try:
        file_size = video_path.stat().st_size
    except OSError:
        logger.warning("the video file couldn't be read, so there is no link to it")
        yield None
        return
    server = _OneVideoServer(video_path, file_size)
    threading.Thread(
        target=server.serve_forever, args=(SECONDS_TO_NOTICE_A_STOP,), daemon=True
    ).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server.secret_path
    finally:
        server.shutdown()
        server.server_close()


class _OneVideoHandler(BaseHTTPRequestHandler):
    """Answers for the secret path only. Everything else doesn't exist."""

    protocol_version = "HTTP/1.1"
    timeout = 60  # a visitor that goes quiet doesn't hold the server up

    @property
    def _offered(self) -> "_OneVideoServer":
        if not isinstance(self.server, _OneVideoServer):  # only narrows the type
            raise TypeError("this handler belongs to _OneVideoServer")
        return self.server

    def do_GET(self) -> None:
        part = self._send_headers()
        if part is not None:
            self._send_part(*part)

    def do_HEAD(self) -> None:
        self._send_headers()

    def log_message(self, format: str, *args: object) -> None:
        """Say nothing: the path works like a key, so it must not reach the log."""

    def _send_headers(self) -> tuple[int, int] | None:
        """Gives the first byte to send and how many, or None when there is nothing to."""
        if self.path != self._offered.secret_path:
            self._send_empty(404)
            return None
        asked = ASKED_PART.fullmatch(self.headers.get("Range", ""))
        first = 0 if asked is None else int(asked[1])
        last = self._offered.file_size - 1
        if asked is not None and asked[2]:
            last = min(int(asked[2]), last)
        if first > last:
            self._send_empty(416)
            return None
        self.send_response(200 if asked is None else 206)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")  # Cloudflare must not keep a copy
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(last - first + 1))
        if asked is not None:
            self.send_header("Content-Range", f"bytes {first}-{last}/{self._offered.file_size}")
        self.end_headers()
        return first, last - first + 1

    def _send_empty(self, status: int) -> None:
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_part(self, first: int, bytes_left: int) -> None:
        try:
            with self._offered.video_path.open("rb") as video_file:
                video_file.seek(first)
                while bytes_left > 0:
                    piece = video_file.read(min(BYTES_PER_PIECE, bytes_left))
                    if not piece:
                        break
                    self.wfile.write(piece)
                    bytes_left -= len(piece)
        except OSError:
            self.close_connection = True  # the visitor left, or the file can't be read


class _OneVideoServer(ThreadingHTTPServer):
    """Reachable from this computer only, on a free port."""

    def __init__(self, video_path: Path, file_size: int) -> None:
        super().__init__(("127.0.0.1", 0), _OneVideoHandler)
        self.video_path = video_path
        self.file_size = file_size
        self.secret_path = f"/{secrets.token_urlsafe(32)}.mp4"

    def handle_error(self, request: object, client_address: object) -> None:
        """A visitor that hangs up is normal, so one quiet line instead of a stack trace."""
        logger.warning("a download of the video was broken off")


# --- making it reachable from the internet -------------------------------------------------------


class _CloudflaredMessages:
    """Reads what cloudflared says, for as long as it runs, so it never has to wait for a reader."""

    def __init__(self, messages: IO[str]) -> None:
        self._messages = messages
        self._settled = threading.Event()  # connected, or ended
        self._address: str | None = None
        self._is_connected = False
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self._messages:
            found = PUBLIC_ADDRESS.search(line)
            if found is not None and self._address is None:
                self._address = found[0]
            if CONNECTED_MESSAGE in line:
                self._is_connected = True
                self._settled.set()
        self._settled.set()

    def wait_for_address(self) -> str | None:
        self._settled.wait(MOST_SECONDS_TO_START)
        return self._address if self._is_connected else None


@contextmanager
def _run_cloudflared(program: str, local_address: str) -> Iterator[str | None]:
    """Run cloudflared until the block ends. Gives the public address, or None without one."""
    try:
        process = subprocess.Popen(
            [program, "tunnel", "--no-autoupdate", "--url", local_address],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
        )
    except OSError:
        logger.warning("cloudflared couldn't be started, so there is no link")
        yield None
        return
    try:
        address = None
        if process.stderr is not None:
            address = _CloudflaredMessages(process.stderr).wait_for_address()
        if address is None:
            logger.warning("cloudflared gave no working address, so there is no link")
        yield address
    finally:
        _stop(process)


def _stop(process: "subprocess.Popen[str]") -> None:
    process.terminate()
    try:
        process.wait(SECONDS_TO_STOP)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def _wait_until_it_works(link: str) -> bool:
    give_up_at = time.monotonic() + MOST_SECONDS_UNTIL_THE_LINK_WORKS
    while time.monotonic() < give_up_at:
        time.sleep(SECONDS_BETWEEN_CHECKS)
        if _address_exists(link) and _link_works(link):
            return True
    logger.warning("the link to the full HD video never started working")
    return False


class _AddressBookAnswer(BaseModel):
    """Cloudflare's answer about one name. No addresses means the name doesn't exist yet."""

    addresses: list[object] = Field(default_factory=list, alias="Answer")


def _address_exists(link: str) -> bool:
    """Ask Cloudflare about the link's name, never its secret path. True when there is no clear
    answer (a network may block the question): then trying the link is the only way to know."""
    try:
        response = httpx2.get(
            CLOUDFLARE_ADDRESS_BOOK,
            params={"name": httpx2.URL(link).host, "type": "A"},
            headers={"Accept": "application/dns-json"},
            timeout=CHECK_TIMEOUT_SECONDS,
        )
        if response.status_code != 200:
            return True
        return bool(_AddressBookAnswer.model_validate_json(response.content).addresses)
    except (httpx2.HTTPError, ValidationError):
        return True


def _link_works(link: str) -> bool:
    try:
        return httpx2.head(link, timeout=CHECK_TIMEOUT_SECONDS).status_code == 200
    except httpx2.HTTPError:
        return False

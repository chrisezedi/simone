"""The short-lived link Instagram downloads a video from. Nothing here leaves this computer: the
public link is tried with a made-up ``cloudflared``."""

import stat
from pathlib import Path

import httpx2
import pytest

from agents.publisher import temporary_video_link
from agents.publisher.instagram_addresses import REAL_INSTAGRAM_ADDRESSES, InstagramAddresses
from agents.publisher.temporary_video_link import (
    choose_link_opener,
    open_link_on_this_computer,
    open_public_link,
)

VIDEO = bytes(range(256)) * 4000


@pytest.fixture
def video_path(tmp_path: Path) -> Path:
    path = tmp_path / "My finished video.mp4"
    path.write_bytes(VIDEO)
    return path


def test_the_link_gives_the_whole_video_and_stops_working_afterwards(video_path: Path) -> None:
    with open_link_on_this_computer(video_path) as link:
        assert link is not None
        whole = httpx2.get(link)
        assert (whole.status_code, whole.content) == (200, VIDEO)
        assert whole.headers["content-type"] == "video/mp4"
        assert whole.headers["cache-control"] == "no-store"  # Cloudflare keeps no copy
        assert httpx2.head(link).headers["content-length"] == str(len(VIDEO))
    with pytest.raises(httpx2.ConnectError):
        httpx2.get(link)


@pytest.mark.parametrize(
    ("asked", "given", "where"),
    [
        ("bytes=10-19", VIDEO[10:20], f"bytes 10-19/{len(VIDEO)}"),
        ("bytes=1023990-", VIDEO[1023990:], f"bytes 1023990-1023999/{len(VIDEO)}"),
        ("bytes=1023990-9999999", VIDEO[1023990:], f"bytes 1023990-1023999/{len(VIDEO)}"),
    ],
)
def test_a_part_of_the_video_can_be_asked_for(
    video_path: Path, asked: str, given: bytes, where: str
) -> None:
    with open_link_on_this_computer(video_path) as link:
        assert link is not None
        part = httpx2.get(link, headers={"Range": asked})
    assert (part.status_code, part.content) == (206, given)
    assert part.headers["content-range"] == where


def test_a_part_past_the_end_is_refused(video_path: Path) -> None:
    with open_link_on_this_computer(video_path) as link:
        assert link is not None
        assert httpx2.get(link, headers={"Range": "bytes=9999999-"}).status_code == 416


def test_nothing_but_the_video_can_be_reached_and_the_link_cannot_be_guessed(
    video_path: Path,
) -> None:
    with (
        open_link_on_this_computer(video_path) as first,
        open_link_on_this_computer(video_path) as second,
    ):
        assert first is not None and second is not None
        address = httpx2.URL(first)
        assert address.path != httpx2.URL(second).path
        assert len(address.path) > 30 and "finished" not in first
        for path in ("/", "/My%20finished%20video.mp4", "/../" + video_path.name, "/x.mp4"):
            assert httpx2.get(address.copy_with(path=path)).status_code == 404


def test_only_the_real_instagram_gets_a_public_link() -> None:
    pretend = InstagramAddresses("http://127.0.0.1:8003/v27.0")
    assert choose_link_opener(REAL_INSTAGRAM_ADDRESSES) is open_public_link
    assert choose_link_opener(pretend) is open_link_on_this_computer


# --- the public link -----------------------------------------------------------------------------


def install_made_up_cloudflared(folder: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> Path:
    """A ``cloudflared`` that writes its arguments down and then does what ``script`` says."""
    arguments_path = folder / "arguments.txt"
    program = folder / "cloudflared"
    program.write_text(f'#!/bin/sh\necho "$@" > "{arguments_path}"\n{script}\n')
    program.chmod(program.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(temporary_video_link, "CLOUDFLARED", str(program))
    return arguments_path


ANNOUNCES_A_LINK = """echo 'INF |  https://made-up-words.trycloudflare.com  |' >&2
echo 'INF Registered tunnel connection connIndex=0' >&2
exec sleep 60"""


def test_the_public_link_is_cloudflares_address_with_the_secret_path(
    video_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    arguments_path = install_made_up_cloudflared(tmp_path, monkeypatch, ANNOUNCES_A_LINK)
    links_checked: list[str] = []

    def works(link: str) -> bool:
        links_checked.append(link)
        return True

    monkeypatch.setattr(temporary_video_link, "_address_exists", lambda link: True)
    monkeypatch.setattr(temporary_video_link, "_link_works", works)
    monkeypatch.setattr(temporary_video_link, "SECONDS_BETWEEN_CHECKS", 0.05)

    with open_public_link(video_path) as link:
        assert link is not None
        assert link.startswith("https://made-up-words.trycloudflare.com/")
        local_address = arguments_path.read_text().split()[-1]
        assert local_address.startswith("http://127.0.0.1:")
        assert httpx2.get(local_address + httpx2.URL(link).path).content == VIDEO

    assert links_checked == [link]
    with pytest.raises(httpx2.ConnectError):
        httpx2.get(local_address)


@pytest.mark.parametrize("script", ["exit 1", "exec sleep 60"])
def test_without_an_address_from_cloudflare_there_is_no_link(
    video_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str
) -> None:
    install_made_up_cloudflared(tmp_path, monkeypatch, script)
    monkeypatch.setattr(temporary_video_link, "MOST_SECONDS_TO_START", 0.5)
    with open_public_link(video_path) as link:
        assert link is None


def test_a_link_that_never_works_is_not_given(
    video_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_made_up_cloudflared(tmp_path, monkeypatch, ANNOUNCES_A_LINK)
    monkeypatch.setattr(temporary_video_link, "_address_exists", lambda link: True)
    monkeypatch.setattr(temporary_video_link, "_link_works", lambda link: False)
    monkeypatch.setattr(temporary_video_link, "SECONDS_BETWEEN_CHECKS", 0.05)
    monkeypatch.setattr(temporary_video_link, "MOST_SECONDS_UNTIL_THE_LINK_WORKS", 0.2)
    with open_public_link(video_path) as link:
        assert link is None


def test_the_link_is_not_opened_before_its_address_exists(
    video_path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening it too early makes the network remember that it doesn't exist."""
    install_made_up_cloudflared(tmp_path, monkeypatch, ANNOUNCES_A_LINK)
    steps: list[str] = []

    def exists_the_third_time(link: str) -> bool:
        steps.append("asked whether it exists")
        return len(steps) == 3

    def works(link: str) -> bool:
        steps.append("opened it")
        return True

    monkeypatch.setattr(temporary_video_link, "_address_exists", exists_the_third_time)
    monkeypatch.setattr(temporary_video_link, "_link_works", works)
    monkeypatch.setattr(temporary_video_link, "SECONDS_BETWEEN_CHECKS", 0.05)

    with open_public_link(video_path) as link:
        assert link is not None
    assert steps == ["asked whether it exists"] * 3 + ["opened it"]


LINK = "https://made-up-words.trycloudflare.com/secret.mp4"


@pytest.mark.parametrize(
    ("answer", "exists"),
    [
        (httpx2.Response(200, json={"Status": 0, "Answer": [{"data": "104.16.230.132"}]}), True),
        (httpx2.Response(200, json={"Status": 3}), False),
        # Without a clear answer, Simone just tries the link.
        (httpx2.Response(503, text="busy"), True),
        (httpx2.Response(200, text="not an answer"), True),
        (httpx2.ConnectError("blocked on this network"), True),
    ],
)
def test_cloudflare_says_whether_the_address_exists_and_never_sees_the_secret_path(
    monkeypatch: pytest.MonkeyPatch, answer: httpx2.Response | httpx2.ConnectError, exists: bool
) -> None:
    names_asked_for: list[str] = []

    def ask(address: str, *, params: dict[str, str], **_: object) -> httpx2.Response:
        names_asked_for.append(params["name"])
        if isinstance(answer, httpx2.ConnectError):
            raise answer
        return answer

    monkeypatch.setattr(httpx2, "get", ask)
    assert temporary_video_link._address_exists(LINK) is exists
    assert names_asked_for == ["made-up-words.trycloudflare.com"]


def test_without_cloudflared_there_is_no_link(
    video_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(temporary_video_link, "CLOUDFLARED", "no-such-program-here")
    with open_public_link(video_path) as link:
        assert link is None


def test_a_missing_video_gives_no_link(tmp_path: Path) -> None:
    with open_link_on_this_computer(tmp_path / "gone.mp4") as link:
        assert link is None

"""Serve the pretend Google and YouTube: `uv run python -m tests.pretend_youtube --port 8002`.

It only listens on 127.0.0.1, so nothing outside this computer can reach it."""

import argparse

import uvicorn

from tests.pretend_youtube.pretend_server import create_pretend_server

LOCAL_ONLY_HOST = "127.0.0.1"


def read_port_from_command_line() -> int:
    parser = argparse.ArgumentParser(description="Serve the pretend Google and YouTube.")
    parser.add_argument("--port", type=int, default=8002)
    return int(parser.parse_args().port)


def main() -> None:
    uvicorn.run(create_pretend_server(), host=LOCAL_ONLY_HOST, port=read_port_from_command_line())


if __name__ == "__main__":
    main()

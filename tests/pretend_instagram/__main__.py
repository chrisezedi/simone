"""Serve the pretend Instagram: `uv run python -m tests.pretend_instagram --port 8003`.

It only listens on 127.0.0.1, so nothing outside this computer can reach it."""

import argparse

import uvicorn

from tests.pretend_instagram.pretend_server import create_pretend_instagram

LOCAL_ONLY_HOST = "127.0.0.1"


def read_port_from_command_line() -> int:
    parser = argparse.ArgumentParser(description="Serve the pretend Instagram.")
    parser.add_argument("--port", type=int, default=8003)
    return int(parser.parse_args().port)


def main() -> None:
    port = read_port_from_command_line()
    uvicorn.run(create_pretend_instagram(), host=LOCAL_ONLY_HOST, port=port)


if __name__ == "__main__":
    main()

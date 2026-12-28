"""Docker opens Simone to this computer only: it has no login, so nobody else may reach it."""

import re
from pathlib import Path

COMPOSE_FILE = Path(__file__).resolve().parent.parent / "docker-compose.yml"
SERVICES_WITH_A_PORT = 3  # the database, the server and the board


def find_published_ports(compose_text: str) -> list[str]:
    """Every item of every ``ports:`` list, without its quotes."""
    port_lists = re.findall(r"^ +ports:\n((?: +(?:#|-).*\n)+)", compose_text, re.MULTILINE)
    return [
        port.strip("\"'")
        for port_list in port_lists
        for port in re.findall(r"^ +- (\S+)", port_list, re.MULTILINE)
    ]


def test_every_published_port_is_reachable_from_this_computer_only() -> None:
    published_ports = find_published_ports(COMPOSE_FILE.read_text(encoding="utf-8"))
    assert len(published_ports) == SERVICES_WITH_A_PORT
    for port in published_ports:
        assert port.startswith("127.0.0.1:"), f"{port} would open Simone to the whole network"


def test_a_port_open_to_the_network_is_found() -> None:
    assert find_published_ports('    ports:\n      # a note\n      - "8000:8000"\n') == [
        "8000:8000"
    ]

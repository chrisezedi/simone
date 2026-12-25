"""Lets a test's httpx2 client talk to the pretend Instagram without starting a server."""

import httpx2
from fastapi.testclient import TestClient

HEADERS_THE_PRETEND_READS = ("authorization", "content-type", "offset", "file_size")


class PretendInstagramTransport(httpx2.BaseTransport):
    """Hands every request to the pretend Instagram, whatever host it was sent to."""

    def __init__(self, pretend: TestClient) -> None:
        self._pretend = pretend

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        headers = {
            name: request.headers[name]
            for name in HEADERS_THE_PRETEND_READS
            if name in request.headers
        }
        reply = self._pretend.request(
            request.method, str(request.url), content=request.read(), headers=headers
        )
        return httpx2.Response(reply.status_code, json=reply.json())

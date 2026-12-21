"""Fake DNS and HTTP connections for code that fetches through source_capture.fetch_public.

The fakes sit at the system boundary (socket and http.client), so the public-host
guard itself runs in the test.
"""
from __future__ import annotations

import io
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import MagicMock, patch

PUBLIC_ADDRESS = "93.184.216.34"


def dns(address: str = PUBLIC_ADDRESS) -> list[tuple]:
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]


def response(data: bytes = b"", status: int = 200, location: str = "") -> MagicMock:
    reply = MagicMock(status=status)
    reply.read1.side_effect = io.BytesIO(data).read1
    headers = {"Content-Type": "application/octet-stream", "Location": location}
    reply.getheader.side_effect = lambda name, default=None: headers.get(name, default)
    return reply


@contextmanager
def public_network(*replies: object, address: str = PUBLIC_ADDRESS) -> Iterator[MagicMock]:
    """Answer DNS with `address` and each request with the next reply (or raise it).

    Yields the HTTPS connection class, so a test can count connections and requests.
    """
    with patch("socket.getaddrinfo", return_value=dns(address)), \
            patch("socket.create_connection"), \
            patch("http.client.HTTPConnection") as plain, \
            patch("http.client.HTTPSConnection") as secure:
        for constructor in (plain, secure):
            constructor.return_value.sock = None
        secure.return_value.getresponse.side_effect = list(replies)
        secure.plain = plain
        yield secure

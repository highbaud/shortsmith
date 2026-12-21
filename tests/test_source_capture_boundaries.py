"""Pin the accept and reject sides of source URL and raster header checks."""

from __future__ import annotations

import struct
from unittest.mock import patch

import pytest

from shortsmith.rendering import source_capture

_WHITESPACE = "whitespace or control characters"
_NOT_HTTP = "must use public HTTP or HTTPS"
_CREDENTIALS = "must not contain user credentials"
_HOST = "host is not public"
_ADDRESS = "resolves to a non-public address"


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (123, _WHITESPACE),
        ("http://exa mple.com/", _WHITESPACE),
        ("http://example.com/\x7f", _WHITESPACE),
        ("ftp://exa mple.com/", _WHITESPACE),
        ("http://example.com\\a", "contains a backslash"),
        ("ftp://example.com/", _NOT_HTTP),
        ("http:///path", _NOT_HTTP),
        ("ftp://user@localhost/", _NOT_HTTP),
        ("http://user@example.com/", _CREDENTIALS),
        ("http://:pw@example.com/", _CREDENTIALS),
        ("http://user@localhost/", _CREDENTIALS),
        ("http://LOCALHOST./", _HOST),
        ("http://a.localhost/", _HOST),
        ("http://printer.local/", _HOST),
        ("http://db.internal/", _HOST),
        ("http://10.0.0.1/", _ADDRESS),
        ("http://[::ffff:127.0.0.1]/", _ADDRESS),
        ("http://224.0.0.1/", _ADDRESS),
    ],
)
def test_public_url_rejects_each_unsafe_form_with_its_message(url: object, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        source_capture._public_url(url)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "host", "port", "clean"),
    [
        ("https://Example.COM./a?b=1#frag", "example.com", 443, "https://Example.COM./a?b=1"),
        ("http://93.184.216.34:8080/x", "93.184.216.34", 8080, "http://93.184.216.34:8080/x"),
        ("http://b\u00fccher.example/", "xn--bcher-kva.example", 80, "http://b\u00fccher.example/"),
        ("https://local.example.org/", "local.example.org", 443, "https://local.example.org/"),
    ],
)
def test_public_url_accepts_public_hosts(url: str, host: str, port: int, clean: str) -> None:
    parsed, actual_host, actual_port, actual_clean = source_capture._public_url(url)
    assert (actual_host, actual_port, actual_clean) == (host, port, clean)
    assert parsed.scheme == url.split(":", 1)[0]


def _jpeg(*segments: bytes) -> bytes:
    return b"\xff\xd8" + b"".join(segments)


_SOF0 = b"\xff\xc0" + struct.pack(">HBHHB", 8, 8, 1, 2, 1)
_APP0 = b"\xff\xe0" + struct.pack(">H", 4) + b"JF"


@pytest.mark.parametrize(
    "data",
    [
        b"BM" + bytes(12) + struct.pack("<IHH", 12, 2, 1),
        b"BM" + bytes(12) + struct.pack("<Iii", 40, 2, -1),
        _jpeg(_APP0, _SOF0),
        _jpeg(b"\xff\xff\xff" + _SOF0[1:]),
        _jpeg(b"\xff\xd0\xff\x01", _SOF0),
        _jpeg(b"\xff\xc4" + struct.pack(">H", 2), b"\xff\xc2" + _SOF0[2:]),
        b"II*\x00"
        + struct.pack("<IH", 8, 2)
        + struct.pack("<HHIHH", 256, 3, 1, 2, 0)
        + struct.pack("<HHIHH", 257, 3, 1, 1, 0),
        b"MM\x00*"
        + struct.pack(">IH", 8, 4)
        + struct.pack(">HHII", 256, 4, 2, 9)
        + struct.pack(">HHII", 256, 5, 1, 9)
        + struct.pack(">HHII", 256, 4, 1, 2)
        + struct.pack(">HHII", 257, 4, 1, 1),
    ],
)
def test_raster_dimensions_accept_more_header_layouts(data: bytes) -> None:
    assert source_capture._raster_dimensions(data) == (2, 1)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"plain text",
        b"\x89PNG\r\n\x1a\n" + bytes(4) + b"XXXX" + struct.pack(">II", 2, 1),
        b"BM" + bytes(12) + struct.pack("<Iii", 20, 2, 1),
        _jpeg(_APP0, b"\x00"),
        _jpeg(b"\xff\xda", _SOF0),
        _jpeg(b"\xff\xd9", _SOF0),
        _jpeg(b"\xff\xe0" + struct.pack(">H", 1), _SOF0),
        _jpeg(b"\xff\xe0" + struct.pack(">H", 200)),
        _jpeg(_APP0),
        b"II*\x00" + struct.pack("<IH", 8, 1) + struct.pack("<HHII", 256, 4, 1, 2),
        b"RIFF" + bytes(4) + b"WEBPVP8X" + bytes(10),
        b"RIFF" + bytes(4) + b"WEBPVP8 " + bytes(7) + b"\x00\x00\x00" + bytes(4),
        b"RIFF" + bytes(4) + b"WEBPVP8L" + bytes(4) + b"\x00" + bytes(4),
        b"RIFF" + bytes(4) + b"WEBPABCD" + bytes(20),
    ],
)
def test_raster_dimensions_reject_bad_headers(data: bytes) -> None:
    with pytest.raises(ValueError, match="invalid or unsupported raster dimensions"):
        source_capture._raster_dimensions(data)


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (b"plain text", "not a supported raster image"),
        (b"RIFF" + bytes(4) + b"AVI " + bytes(20), "not a supported raster image"),
        (b"\x89PNG\r\n\x1a\n" + bytes(40) + b"IEND", "PNG is truncated"),
        (b"\x89PNG\r\n\x1a\n" + bytes(60), "PNG is truncated"),
        (b"GIF89a" + struct.pack("<HH", 0, 1), "pixel limit"),
        (b"GIF89a" + struct.pack("<HH", 2, 0), "pixel limit"),
        (b"BM" + bytes(12) + struct.pack("<Iii", 40, -2, 1), "pixel limit"),
    ],
)
def test_decode_raster_rejects_before_decode(data: bytes, message: str) -> None:
    with patch("cv2.imdecode") as decode:
        with pytest.raises(ValueError, match=message):
            source_capture._decode_raster(data)
    decode.assert_not_called()


def test_decode_raster_reports_decoder_failures() -> None:
    import cv2
    import numpy as np

    header = b"GIF89a" + struct.pack("<HH", 2, 1)
    for result in [
        {"return_value": None},
        {"return_value": np.zeros((0, 0), np.uint8)},
        {"side_effect": cv2.error("bad")},
    ]:
        with patch("cv2.imdecode", **result):
            with pytest.raises(ValueError, match="cannot be decoded"):
                source_capture._decode_raster(header)

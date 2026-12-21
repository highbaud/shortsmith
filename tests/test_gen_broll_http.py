"""Tests for the cached + throttled HTTP layer in shortsmith/rendering/broll_assets.py.

The module exposes _http_get and _cache_path_for, and reads a module-level
_LAST_FETCH_AT for throttle bookkeeping.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from shortsmith.rendering import broll_assets
from tests._public_http_fakes import public_network, response


def test_cache_path_is_stable_per_url(tmp_path: Path) -> None:
    """Same URL -> same sha1 path; different URLs -> different paths."""
    url_a = "https://commons.wikimedia.org/foo.svg"
    url_b = "https://commons.wikimedia.org/bar.svg"
    a1 = broll_assets._cache_path_for(url_a)
    a2 = broll_assets._cache_path_for(url_a)
    b = broll_assets._cache_path_for(url_b)
    assert a1 == a2
    assert a1 != b
    # Extension hint preserved.
    assert a1.suffix == ".svg"


def test_cache_path_preserves_known_extensions() -> None:
    for ext in (".svg", ".png", ".jpg", ".webp", ".json"):
        p = broll_assets._cache_path_for(f"https://x.test/asset{ext}")
        assert p.suffix == ext


def test_cache_hit_short_circuits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cached file returns immediately without touching the network."""
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', tmp_path)

    url = "https://commons.wikimedia.org/cached.svg"
    cached_payload = b"<svg>cached</svg>"
    broll_assets._cache_path_for(url).write_bytes(cached_payload)

    with public_network() as connection:
        data = broll_assets._http_get(url)

    assert data == cached_payload
    connection.assert_not_called()


def test_offline_returns_none_for_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SHORTSMITH_BROLL_OFFLINE=1 must never hit the network."""
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', tmp_path)
    monkeypatch.setenv("SHORTSMITH_BROLL_OFFLINE", "1")

    with public_network() as connection:
        data = broll_assets._http_get("https://x.test/never-fetched.svg")

    assert data is None
    connection.assert_not_called()


def test_nocache_forces_refetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SHORTSMITH_BROLL_NOCACHE=1 must bypass the cache even if a file exists."""
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', tmp_path)
    monkeypatch.setattr(broll_assets, '_THROTTLE_SECONDS', 0.0)
    monkeypatch.setenv("SHORTSMITH_BROLL_NOCACHE", "1")

    url = "https://commons.wikimedia.org/file.svg"
    broll_assets._cache_path_for(url).write_bytes(b"stale")

    with public_network(response(b"<svg>fresh</svg>")):
        data = broll_assets._http_get(url)

    assert data == b"<svg>fresh</svg>"


def test_successful_fetch_writes_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 200 response gets stored to the cache for future hits."""
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', tmp_path)
    monkeypatch.setattr(broll_assets, '_THROTTLE_SECONDS', 0.0)
    # Make sure offline / nocache aren't set
    monkeypatch.delenv("SHORTSMITH_BROLL_OFFLINE", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_NOCACHE", raising=False)

    payload = b"<svg>once</svg>"

    url = "https://commons.wikimedia.org/fresh.svg"
    with public_network(response(payload)) as connection:
        first = broll_assets._http_get(url)
        # Second call should be served from cache without the network.
        second = broll_assets._http_get(url)

    assert first == payload
    assert second == payload
    assert connection.call_count == 1
    assert broll_assets._cache_path_for(url).read_bytes() == payload


def test_retry_on_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """429 backs off and retries; eventually returns the success payload."""
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', tmp_path)
    monkeypatch.setattr(broll_assets, '_THROTTLE_SECONDS', 0.0)
    monkeypatch.delenv("SHORTSMITH_BROLL_OFFLINE", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_NOCACHE", raising=False)

    # No-op sleep so the test doesn't actually wait.
    monkeypatch.setattr("time.sleep", lambda s: None)

    replies = [response(status=429), response(status=429), response(b"<svg>ok</svg>")]
    with public_network(*replies) as connection:
        data = broll_assets._http_get("https://x.test/asset.svg", max_retries=4)

    assert data == b"<svg>ok</svg>"
    assert connection.return_value.getresponse.call_count == 3


def test_non_retriable_status_aborts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 fails fast — no retries."""
    monkeypatch.setattr(broll_assets, '_CACHE_DIR', tmp_path)
    monkeypatch.setattr(broll_assets, '_THROTTLE_SECONDS', 0.0)
    monkeypatch.delenv("SHORTSMITH_BROLL_OFFLINE", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_NOCACHE", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)

    with public_network(response(status=404), response(b"second try")) as connection:
        data = broll_assets._http_get("https://x.test/missing.svg", max_retries=5)

    assert data is None
    assert connection.return_value.getresponse.call_count == 1


@pytest.mark.parametrize("url", ["file:///C:/Windows/win.ini", "ftp://x.test/a.png", "data:,x", "x.png"])
def test_non_web_urls_are_refused_before_cache_or_network(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Photo URLs come from API responses, so only http(s) may be fetched."""
    monkeypatch.setattr(broll_assets, "_CACHE_DIR", tmp_path)
    monkeypatch.delenv("SHORTSMITH_BROLL_NOCACHE", raising=False)
    broll_assets._cache_path_for(url).write_bytes(b"planted")

    with public_network() as connection:
        assert broll_assets._http_get(url) is None

    connection.assert_not_called()
    connection.plain.assert_not_called()


def _live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty cache, no throttle, online, and no real sleep."""
    monkeypatch.setattr(broll_assets, "_CACHE_DIR", tmp_path)
    monkeypatch.setattr(broll_assets, "_THROTTLE_SECONDS", 0.0)
    monkeypatch.delenv("SHORTSMITH_BROLL_OFFLINE", raising=False)
    monkeypatch.delenv("SHORTSMITH_BROLL_NOCACHE", raising=False)
    monkeypatch.setattr("time.sleep", lambda s: None)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/logo.png", "http://localhost/logo.png", "http://[::1]/logo.png",
    "http://169.254.169.254/latest/meta-data", "http://10.0.0.1/logo.png",
    "https://intranet.internal/logo.png", "https://user:pass@x.test/logo.png",
])
def test_non_public_urls_are_refused_before_any_connection(
    url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Photo and logo URLs come from API responses, so they must not reach private hosts."""
    _live(tmp_path, monkeypatch)

    with public_network(response(b"private")) as connection, \
            patch("urllib.request.urlopen") as urlopen:
        assert broll_assets._http_get(url) is None

    connection.assert_not_called()
    connection.plain.assert_not_called()
    urlopen.assert_not_called()
    assert list(tmp_path.iterdir()) == []


def test_a_host_that_resolves_to_a_private_address_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live(tmp_path, monkeypatch)

    with public_network(response(b"private"), address="10.0.0.1") as connection:
        assert broll_assets._http_get("https://x.test/logo.png") is None

    connection.assert_not_called()


def test_a_redirect_to_a_private_host_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live(tmp_path, monkeypatch)
    replies = [response(status=302, location="http://127.0.0.1/secret"), response(b"secret")]

    with public_network(*replies) as connection:
        assert broll_assets._http_get("https://x.test/logo.png") is None

    assert connection.return_value.getresponse.call_count == 1
    connection.plain.assert_not_called()


def test_a_public_redirect_is_followed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _live(tmp_path, monkeypatch)
    replies = [response(status=302, location="/moved.png"), response(b"moved")]

    with public_network(*replies):
        assert broll_assets._http_get("https://x.test/logo.png") == b"moved"


def test_requests_keep_the_user_agent_with_the_contact_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wikimedia asks API clients for a User-Agent that says how to reach them."""
    _live(tmp_path, monkeypatch)

    with public_network(response(b"{}")) as connection:
        broll_assets._http_get("https://www.wikidata.org/w/api.php?action=wbsearchentities")

    headers = connection.return_value.request.call_args.kwargs["headers"]
    assert headers["User-Agent"] == broll_assets.UA
    assert "github.com/highbaud/shortsmith" in broll_assets.UA


def test_retry_on_503_gives_up_after_max_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live(tmp_path, monkeypatch)

    with public_network(*[response(status=503)] * 3, response(b"late")) as connection:
        assert broll_assets._http_get("https://x.test/logo.png", max_retries=3) is None

    assert connection.return_value.getresponse.call_count == 3


def test_an_empty_body_is_a_failed_fetch_and_is_not_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every caller treats empty bytes as a miss, so an empty answer must not stick in the cache."""
    _live(tmp_path, monkeypatch)

    with public_network(response(b""), response(b"second try")) as connection:
        assert broll_assets._http_get("https://x.test/logo.png") is None

    assert connection.return_value.getresponse.call_count == 1
    assert list(tmp_path.iterdir()) == []

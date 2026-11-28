import logging
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest

from seclayer.ingest.history.github import (
    AssetNotFound,
    DownloadError,
    GitHubClient,
    GitHubRateLimited,
    RangeNotSupported,
    RangeReader,
)
from seclayer.ingest.history.testing import FakeGitHub, make_settings

DAY = date(2025, 9, 22)
TAR = bytes(range(256)) * 40


def setup(tmp_path, *, clock=None, sleeps=None, **kw):
    fake = FakeGitHub()
    fake.add_day(DAY, TAR)
    settings = make_settings(tmp_path, **kw)
    client = httpx.Client(transport=httpx.MockTransport(fake))
    extra = {"clock": clock} if clock else {}
    gh = GitHubClient(settings, client, sleep=(sleeps.append if sleeps is not None else (lambda s: None)), **extra)
    return fake, gh, settings


def test_resolve_and_cache(tmp_path):
    fake, gh, settings = setup(tmp_path, GITHUB_TOKEN="tok123")
    asset = gh.resolve_release(DAY)
    assert asset.asset_name.endswith(".tar.aa") and asset.first_part_size == len(TAR)
    api = fake.requests[0]
    assert api.headers["accept"] == "application/vnd.github+json"
    assert api.headers["x-github-api-version"] == "2022-11-28"
    assert api.headers["authorization"] == "Bearer tok123"
    assert (settings.cache_dir / "releases" / f"{asset.tag}.json").exists()
    n = len(fake.requests)
    assert gh.resolve_release(DAY) == asset and len(fake.requests) == n  # disk cache, zero requests

    RangeReader(gh, asset, settings).read(0, 512)
    assert all("authorization" not in r.headers for r in fake.requests[1:])  # never to github.com or the signed host

    with pytest.raises(AssetNotFound):
        gh.resolve_release(date(2025, 9, 23))
    n = len(fake.requests)
    with pytest.raises(AssetNotFound):
        gh.resolve_release(date(2023, 5, 1))
    assert len(fake.requests) == n


def test_rate_limited_api_falls_back_to_probe(tmp_path, caplog):
    fake, gh, _ = setup(tmp_path)
    fake.api_rate_limited = True
    with caplog.at_level(logging.WARNING):
        asset = gh.resolve_release(DAY)
    assert asset.first_part_size is None and asset.asset_name.endswith(".tar.aa")
    assert [r.method for r in fake.requests] == ["GET", "HEAD"]
    assert "rate limited" in caplog.text
    fake.add_day(date(2025, 9, 23), TAR)
    fake.probe_rate_limited = True
    with pytest.raises(GitHubRateLimited) as ei:
        gh.resolve_release(date(2025, 9, 23))
    assert ei.value.reset_at == datetime.fromtimestamp(1795000000, UTC)


def test_signed_url_expiry(tmp_path):
    now = [datetime(2026, 11, 28, 0, 0, tzinfo=UTC)]
    se = "2026-11-28T00:40:00Z"  # 40 minutes after first sight
    fake, gh, _ = setup(tmp_path, clock=lambda: now[0])
    fake.signed_urls = [fake.signed_url_for(DAY, "A", se)]
    asset = gh.resolve_release(DAY)
    heads = lambda: sum(r.method == "HEAD" for r in fake.requests)  # noqa: E731
    su = gh.signed_url(asset)
    assert su.expires_at == now[0] + timedelta(minutes=30) and heads() == 1  # min(se, first_seen + 30 min)
    now[0] += timedelta(minutes=20)  # 10 min left, margin is 3 min
    assert gh.signed_url(asset) == su and heads() == 1
    now[0] += timedelta(minutes=7, seconds=30)  # 2.5 min left: inside the margin
    gh.signed_url(asset)
    assert heads() == 2

    fake2, gh2, _ = setup(tmp_path / "b", clock=lambda: now[0])
    fake2.signed_urls = [fake2.signed_url_for(DAY, "B", "2026-11-28T00:50:00Z")]  # se 10 min after now
    asset2 = gh2.resolve_release(DAY)
    assert gh2.signed_url(asset2).expires_at == datetime(2026, 11, 28, 0, 50, tzinfo=UTC)


def test_403_reresolve_requires_new_url(tmp_path):
    sleeps = []
    fake, gh, settings = setup(tmp_path, sleeps=sleeps)
    a, b = fake.signed_url_for(DAY, "A"), fake.signed_url_for(DAY, "B")
    fake.signed_urls = [a, a, b]
    fake.forbid = {a}
    asset = gh.resolve_release(DAY)
    reader = RangeReader(gh, asset, settings, sleep=sleeps.append)
    assert reader.read(100, 512) == TAR[100:612]
    assert sleeps == [30]
    gets = [r for r in fake.requests if r.method == "GET" and "githubusercontent" in r.url]
    assert [r.status for r in gets] == [403, 206] and gets[1].url == b

    # the same URL forever: DownloadError after max_retries HEADs
    fake3, gh3, settings3 = setup(tmp_path / "c", max_retries=3)
    u = fake3.signed_url_for(DAY, "A")
    fake3.signed_urls, fake3.forbid = [u], {u}
    asset3 = gh3.resolve_release(DAY)
    with pytest.raises(DownloadError, match="not renewed"):
        RangeReader(gh3, asset3, settings3, sleep=lambda s: None).read(0, 512)
    assert sum(r.method == "HEAD" for r in fake3.requests) == 1 + 3  # first signed_url, then 3 forced


def test_range_validation(tmp_path):
    fake, gh, settings = setup(tmp_path)
    asset = gh.resolve_release(DAY)
    reader = RangeReader(gh, asset, settings, sleep=lambda s: None)
    assert reader.read(100, 512) == TAR[100:612]
    last = fake.requests[-1]
    assert last.range == "bytes=100-611" and last.headers["accept-encoding"] == "identity"

    fake.ignore_range = True
    with pytest.raises(RangeNotSupported):
        reader.read(100, 512)
    fake.ignore_range = False
    fake.cr_start_shift = 1
    with pytest.raises(DownloadError):
        reader.read(100, 512)
    fake.cr_start_shift, fake.cr_total = 0, len(TAR) + 5
    with pytest.raises(DownloadError):
        reader.read(100, 512)

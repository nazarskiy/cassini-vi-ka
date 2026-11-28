"""GitHub release resolution, signed-URL handling and resumable Range downloads."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx

from seclayer.models import utcnow

from .config import HistorySettings
from .plan import repo_for

log = logging.getLogger(__name__)

API = "https://api.github.com"
_CONTENT_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$")
_CHUNK = 256 * 1024


class AssetNotFound(RuntimeError):
    """No usable release for the day."""


class GitHubRateLimited(RuntimeError):
    def __init__(self, message: str, reset_at: datetime | None = None) -> None:
        super().__init__(message)
        self.reset_at = reset_at


class GitHubUnavailable(RuntimeError):
    """No network or an unexpected answer from GitHub (CLI exit 3)."""


class RangeNotSupported(RuntimeError):
    pass


class DownloadError(RuntimeError):
    """Retries exhausted (the .part file is kept) or a response that must not be trusted."""


def tag_for(day: date) -> str:
    return f"v{day:%Y.%m.%d}-planes-readsb-prod-0"


@dataclass(frozen=True)
class ReleaseAsset:
    repo: str
    tag: str
    day: date
    asset_name: str  # first tar part: '<tag>.tar.aa', or '<tag>.tar' for days under 2 GB
    first_part_size: int | None  # None when resolved by probing
    download_url: str  # unsigned, stable


@dataclass(frozen=True)
class SignedUrl:
    url: str
    expires_at: datetime  # UTC


def _download_url(repo: str, tag: str, name: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/{name}"


def _reset_at(resp: httpx.Response) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(resp.headers["x-ratelimit-reset"]), UTC)
    except (KeyError, ValueError):
        return None


def _is_rate_limited(resp: httpx.Response) -> bool:
    return resp.status_code in (403, 429) and resp.headers.get("x-ratelimit-remaining") == "0"


def _se_bound(url: str) -> datetime | None:
    """Expiry encoded in a signed URL: Azure-style `se=`, else AWS-style X-Amz-Date + X-Amz-Expires."""
    q = parse_qs(urlsplit(url).query)
    try:
        if "se" in q:
            return datetime.fromisoformat(q["se"][0].replace("Z", "+00:00")).astimezone(UTC)
        if "X-Amz-Date" in q and "X-Amz-Expires" in q:
            t = datetime.strptime(q["X-Amz-Date"][0], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
            return t + timedelta(seconds=int(q["X-Amz-Expires"][0]))
    except ValueError:
        return None
    return None


class GitHubClient:
    def __init__(
        self,
        settings: HistorySettings,
        client: httpx.Client,
        *,
        clock: Callable[[], datetime] = utcnow,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.client = client
        self._clock = clock
        self._sleep = sleep
        self._signed: dict[str, SignedUrl] = {}
        self._first_seen: dict[str, datetime] = {}  # signed url string -> first time a HEAD returned it

    # --- release resolution -------------------------------------------------
    def _cache_file(self, tag: str) -> Path:
        return self.settings.cache_dir / "releases" / f"{tag}.json"

    def resolve_release(self, day: date) -> ReleaseAsset:
        repo = repo_for(day)
        if repo is None:
            raise AssetNotFound(f"{day}: outside the covered range")
        tag = tag_for(day)
        cache = self._cache_file(tag)
        try:
            d = json.loads(cache.read_text(encoding="utf-8"))
            d["day"] = date.fromisoformat(d["day"])
            return ReleaseAsset(**d)
        except (OSError, ValueError, KeyError, TypeError):
            pass
        asset = self._from_api(repo, tag, day)
        cache.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache.with_name("." + cache.name + ".tmp")
        tmp.write_text(json.dumps({**asdict(asset), "day": day.isoformat()}), encoding="utf-8")
        os.replace(tmp, cache)
        return asset

    def _headers(self) -> dict[str, str]:
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
             "User-Agent": self.settings.user_agent}
        if self.settings.github_token is not None:  # only ever sent to api.github.com
            h["Authorization"] = f"Bearer {self.settings.github_token.get_secret_value()}"
        return h

    def _request(self, method: str, url: str, **kw) -> httpx.Response:
        try:
            return self.client.request(method, url, **kw)
        except httpx.TransportError as e:
            raise GitHubUnavailable(f"{method} {url}: {e}") from e

    def _from_api(self, repo: str, tag: str, day: date) -> ReleaseAsset:
        resp = self._request("GET", f"{API}/repos/{repo}/releases/tags/{tag}", headers=self._headers())
        if resp.status_code == 404:
            raise AssetNotFound(f"{day}: no release {tag} in {repo}")
        if _is_rate_limited(resp):
            return self._probe(repo, tag, day)
        if resp.status_code != 200:
            raise GitHubUnavailable(f"GitHub API answered {resp.status_code} for {tag}")
        sizes = {a.get("name"): a.get("size") for a in resp.json().get("assets", [])}
        for name in (f"{tag}.tar.aa", f"{tag}.tar"):
            if name in sizes:
                return ReleaseAsset(repo, tag, day, name, sizes[name], _download_url(repo, tag, name))
        raise AssetNotFound(f"{day}: release {tag} has no .tar.aa or .tar asset")

    def _probe(self, repo: str, tag: str, day: date) -> ReleaseAsset:
        log.warning("GitHub API rate limited; probing asset, size unchecked")
        for name in (f"{tag}.tar.aa", f"{tag}.tar"):
            url = _download_url(repo, tag, name)
            resp = self._request("HEAD", url, headers={"User-Agent": self.settings.user_agent}, follow_redirects=False)
            if _is_rate_limited(resp):
                raise GitHubRateLimited("GitHub rate limited, no fallback left", _reset_at(resp))
            if resp.status_code == 404:
                continue
            if resp.status_code in (200, 301, 302, 303, 307, 308):
                return ReleaseAsset(repo, tag, day, name, None, url)
            raise GitHubUnavailable(f"probe of {url} answered {resp.status_code}")
        raise AssetNotFound(f"{day}: release {tag} not found")

    # --- signed URLs --------------------------------------------------------
    def _head_signed(self, asset: ReleaseAsset) -> SignedUrl:
        resp = self._request(
            "HEAD", asset.download_url, headers={"User-Agent": self.settings.user_agent}, follow_redirects=False
        )
        if resp.status_code == 404:
            raise AssetNotFound(f"{asset.download_url}: not found")
        if resp.status_code in (301, 302, 303, 307, 308) and resp.headers.get("location"):
            url = resp.headers["location"]
        elif resp.status_code == 200:
            url = asset.download_url
        elif _is_rate_limited(resp):
            raise GitHubRateLimited("GitHub rate limited", _reset_at(resp))
        else:
            raise GitHubUnavailable(f"HEAD {asset.download_url} answered {resp.status_code}")
        now = self._clock()
        first = self._first_seen.setdefault(url, now)
        expires = first + timedelta(seconds=self.settings.signed_url_ttl_s)
        se = _se_bound(url)
        if se is not None:
            expires = min(expires, se)
        signed = SignedUrl(url, expires)
        self._signed[asset.download_url] = signed
        return signed

    def signed_url(self, asset: ReleaseAsset, *, force: bool = False, avoid: str | None = None) -> SignedUrl:
        cached = self._signed.get(asset.download_url)
        margin = self.settings.signed_url_margin_s
        if cached is not None and not force and (cached.expires_at - self._clock()).total_seconds() > margin:
            return cached
        if not (force and avoid is not None):
            return self._head_signed(asset)
        # GitHub reuses a signed URL until it nears expiry: a forced refresh must produce a NEW one
        tries = max(1, self.settings.max_retries)
        for i in range(tries):
            signed = self._head_signed(asset)
            if signed.url != avoid:
                return signed
            if i < tries - 1:
                self._sleep(30)
        raise DownloadError("signed URL not renewed")


class RangeReader:
    def __init__(
        self,
        gh: GitHubClient,
        asset: ReleaseAsset,
        settings: HistorySettings,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._gh = gh
        self._asset = asset
        self._s = settings
        self._sleep = sleep

    def _transfer(self, start: int, length: int, done: int, write: Callable[[bytes], None]) -> int:
        """Fetch bytes [start+done, start+length) in chunks via `write`. Returns bytes fetched in this call."""
        fetched = 0
        attempt = 0  # consecutive failures without progress
        failed_url: str | None = None
        forced_url: str | None = None  # URL obtained by a forced renewal

        def fail(delay: float | None = None) -> None:
            nonlocal attempt
            self._sleep(min(30, 2**attempt) if delay is None else delay)
            attempt += 1
            if attempt >= self._s.max_retries:
                raise DownloadError(f"giving up after {attempt} attempts without progress")

        timeout = httpx.Timeout(self._s.timeout_s, connect=10.0)
        while done < length:
            if failed_url is not None:
                url = self._gh.signed_url(self._asset, force=True, avoid=failed_url).url
                forced_url, failed_url = url, None
            else:
                url = self._gh.signed_url(self._asset).url
            a, b = start + done, start + length - 1
            headers = {"Range": f"bytes={a}-{b}", "Accept-Encoding": "identity", "User-Agent": self._s.user_agent}
            try:
                with self._gh.client.stream("GET", url, headers=headers, timeout=timeout) as resp:
                    sc = resp.status_code
                    if sc == 200:
                        raise RangeNotSupported("server ignored the Range header")
                    if sc in (400, 401, 403):
                        if url == forced_url:  # a renewed URL that is rejected again is a failed attempt
                            fail()
                        failed_url = url
                        continue
                    if sc == 429:
                        try:
                            wait = min(60, int(resp.headers.get("retry-after", "")))
                        except ValueError:
                            wait = None
                        fail(wait)
                        continue
                    if sc >= 500:
                        fail()
                        continue
                    if sc != 206:
                        raise DownloadError(f"unexpected HTTP {sc} for range {a}-{b}")
                    m = _CONTENT_RANGE.match(resp.headers.get("content-range", ""))
                    if not m or int(m.group(1)) != a:
                        raise DownloadError(f"bad Content-Range {resp.headers.get('content-range')!r}, wanted start {a}")
                    total = self._asset.first_part_size
                    if total is not None and m.group(3) != str(total):
                        raise DownloadError(f"Content-Range total {m.group(3)} != asset size {total}")
                    want = b - a + 1
                    got = 0
                    for chunk in resp.iter_raw(_CHUNK):
                        if got + len(chunk) > want:
                            raise DownloadError("server sent more bytes than requested")
                        write(chunk)
                        got += len(chunk)
                        done += len(chunk)
                        fetched += len(chunk)
                        attempt = 0
                    if got < want:
                        fail()
            except (httpx.TransportError, httpx.StreamError):
                fail()
        return fetched

    def read(self, start: int, length: int) -> bytes:
        buf = bytearray()
        self._transfer(start, length, 0, buf.extend)
        return bytes(buf)

    def download_to(self, start: int, length: int, dest: Path, *, on_bytes: Callable[[int], None] | None = None) -> int:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        n = part.stat().st_size if part.exists() else 0
        if n > length:
            part.unlink()
            n = 0
        fetched = 0
        if n < length:
            with open(part, "ab") as f:
                def write(chunk: bytes) -> None:
                    f.write(chunk)
                    if on_bytes:
                        on_bytes(len(chunk))

                try:
                    fetched = self._transfer(start, length, n, write)
                finally:
                    f.flush()
                os.fsync(f.fileno())
        if part.stat().st_size != length:
            raise DownloadError(f"{part}: size {part.stat().st_size} != {length}")
        os.replace(part, dest)
        return fetched

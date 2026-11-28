from datetime import date

import httpx
import pytest

from seclayer.ingest.history.github import DownloadError, GitHubClient, RangeReader
from seclayer.ingest.history.testing import FakeGitHub, make_settings

DAY = date(2025, 9, 22)
TAR = bytes((i * 7 + i // 251) % 256 for i in range(30000))
START, LENGTH = 3000, 12000


def setup(tmp_path, **kw):
    fake = FakeGitHub()
    fake.add_day(DAY, TAR)
    settings = make_settings(tmp_path, **kw)
    sleeps = []
    gh = GitHubClient(settings, httpx.Client(transport=httpx.MockTransport(fake)), sleep=sleeps.append)
    reader = RangeReader(gh, gh.resolve_release(DAY), settings, sleep=sleeps.append)
    fake.requests.clear()
    return fake, reader, sleeps, tmp_path / "raw" / "05.bin.ttf"


def gets(fake):
    return [r for r in fake.requests if r.method == "GET"]


def test_resume_from_part_file(tmp_path):
    fake, reader, _, dest = setup(tmp_path)
    dest.parent.mkdir(parents=True)
    part = dest.with_name(dest.name + ".part")
    part.write_bytes(TAR[START : START + 1000])
    seen = []
    n = reader.download_to(START, LENGTH, dest, on_bytes=seen.append)
    assert [r.range for r in gets(fake)] == [f"bytes={START + 1000}-{START + LENGTH - 1}"]
    assert dest.read_bytes() == TAR[START : START + LENGTH] and not part.exists()
    assert n == sum(seen) == LENGTH - 1000

    # a .part longer than the member is deleted and the download restarts at `start`
    dest.unlink()
    fake.requests.clear()
    part.write_bytes(b"z" * (LENGTH + 5))
    reader.download_to(START, LENGTH, dest)
    assert gets(fake)[0].range == f"bytes={START}-{START + LENGTH - 1}"
    assert dest.read_bytes() == TAR[START : START + LENGTH]

    # a .part of exactly `length` bytes is renamed with no request
    dest.unlink()
    fake.requests.clear()
    part.write_bytes(TAR[START : START + LENGTH])
    assert reader.download_to(START, LENGTH, dest) == 0
    assert fake.requests == [] and dest.read_bytes() == TAR[START : START + LENGTH]


def test_retry_after_dropped_connection(tmp_path):
    fake, reader, sleeps, dest = setup(tmp_path)
    fake.drop_after_bytes = 4000
    reader.download_to(START, LENGTH, dest)
    assert [r.range for r in gets(fake)] == [
        f"bytes={START}-{START + LENGTH - 1}",
        f"bytes={START + 4000}-{START + LENGTH - 1}",
    ]
    assert sleeps == [1]  # the counter was reset by the progress before the drop
    assert dest.read_bytes() == TAR[START : START + LENGTH]

    fake2, reader2, sleeps2, dest2 = setup(tmp_path / "x", max_retries=3)
    dest2.parent.mkdir(parents=True)
    dest2.with_name(dest2.name + ".part").write_bytes(TAR[START : START + 10])
    fake2.always_status = 503
    with pytest.raises(DownloadError):
        reader2.download_to(START, LENGTH, dest2)
    assert len(gets(fake2)) == 3 and sleeps2 == [1, 2, 4]
    assert dest2.with_name(dest2.name + ".part").exists() and not dest2.exists()

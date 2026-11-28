import asyncio
import pytest
import json

import httpx

from devconsole.traffic import SseFrameParser, TrafficRecorder


async def test_ring_buffer_capacity(make_app):
    _a, client, traffic = make_app(lambda r: httpx.Response(200, json={}), traffic_buffer=10)
    for _ in range(15):
        await client.get("/proxy/layer/v1/health")
    items = traffic.list(limit=100)
    assert [e["seq"] for e in items] == list(range(15, 5, -1))
    assert traffic.get("tr_00000001") is None
    q = traffic.subscribe()
    r = await client.delete("/console/api/traffic")
    assert r.json() == {"removed": 10}
    assert traffic.list() == []
    assert q.get_nowait()[0] == "cleared"


async def test_traffic_include_body(make_app):
    _a, client, _t = make_app(
        lambda r: httpx.Response(200, json={"jsonrpc": "2.0", "id": "1", "result": {}})
    )
    for i in range(2):
        await client.post("/proxy/layer/a2a", content=json.dumps(
            {"jsonrpc": "2.0", "id": str(i), "method": "SendMessage"}))
    full = (await client.get("/console/api/traffic?include=body")).json()["items"]
    assert len(full) == 2
    for e in full:
        assert "SendMessage" in e["request_body"] and e["response_body"] and e["frames"] == []
    plain = (await client.get("/console/api/traffic")).json()["items"]
    for e in plain:
        assert "request_body" not in e and "response_body" not in e and "frames" not in e
        assert "frames_count" in e
    assert (await client.get("/console/api/traffic?include=body&limit=500")).status_code == 422
    assert (await client.get("/console/api/traffic?include=nope")).status_code == 422


async def test_traffic_filters_and_order(make_app):
    _a, client, _t = make_app(lambda r: httpx.Response(200, json={"hello": "world"}))
    await client.get("/proxy/layer/v1/health")
    await client.post("/proxy/layer/a2a", content=b'{"jsonrpc":"2.0","id":"1","method":"SendMessage"}')
    await client.post("/proxy/layer/mcp", content=b'{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
    await client.get("/proxy/alerts/api/alerts")
    items = (await client.get("/console/api/traffic?channel=a2a")).json()["items"]
    assert [e["channel"] for e in items] == ["a2a"]
    items = (await client.get("/console/api/traffic?q=sendmessage")).json()["items"]
    assert len(items) == 1 and items[0]["jsonrpc"]["method"] == "SendMessage"
    items = (await client.get("/console/api/traffic?q=hello")).json()["items"]
    assert len(items) == 3  # layer response bodies match; alerts mock answers differently
    allitems = (await client.get("/console/api/traffic?limit=3")).json()["items"]
    assert [e["seq"] for e in allitems] == [4, 3, 2]
    assert (await client.get("/console/api/traffic?upstream=alerts")).json()["items"][0]["seq"] == 4
    assert (await client.get("/console/api/traffic/tr_00000099")).status_code == 404


def _frames(chunks, parser=None):
    p = parser or SseFrameParser()
    out = []
    for c in chunks:
        out += p.push(c)
    out += p.flush()
    return out


def test_sse_parser_split_everywhere():
    data = b'data: {"a":1}\n\nevent: x\ndata: 2\ndata: 3\n\n: keepalive\n\n'
    whole = _frames([data])
    assert [f["data"] for f in whole] == ['{"a":1}', "2\n3", ""]
    assert whole[1]["event"] == "x" and whole[2]["comment"] is True and whole[2]["event"] is None
    for i in range(1, len(data)):
        assert _frames([data[:i], data[i:]]) == whole
    crlf = _frames([b"data: a\r\n\r\ndata: b\r\rdata: c\n\n"])
    assert [f["data"] for f in crlf] == ["a", "b", "c"]


async def test_traffic_subscriber_drop_oldest():
    rec = TrafficRecorder(10)
    q = rec.subscribe()
    for _ in range(1100):
        rec.start(direction="inbound", upstream="layer", channel="webhook", method="POST", path="/x")
    assert q.qsize() == 1000
    rec.unsubscribe(q)
    assert rec._subscribers == []


# ---- streaming tests against real uvicorn servers ---------------------------------


async def _read_sse(client, url, sink, stop):
    async with client.stream("GET", url) as r:
        async for line in r.aiter_lines():
            sink.append(line)
            if stop.is_set():
                break


async def test_sse_passthrough_records_frames(live_console):
    base, app, traffic = live_console
    chunks = [b'data: {"a"', b':1}\n\nevent: x\ndata: 2\n\n', b": keepalive\n\n"]
    app.state.fake["chunks"] = chunks
    async with httpx.AsyncClient(timeout=5) as client:
        lines: list[str] = []
        stop = asyncio.Event()
        watcher = asyncio.create_task(_read_sse(client, f"{base}/console/api/traffic/stream", lines, stop))
        await asyncio.sleep(0.3)
        got = b""
        async with client.stream("GET", f"{base}/proxy/layer/v1/sse") as r:
            assert r.headers["content-type"].startswith("text/event-stream")
            assert r.headers.get("x-accel-buffering") == "no"
            async for c in r.aiter_raw():
                got += c
        await asyncio.sleep(0.3)
        stop.set()
        watcher.cancel()
    assert got == b"".join(chunks)
    e = [x for x in traffic.list(include_body=True) if x["path"] == "/v1/sse"][0]
    assert e["sse"] is True and e["state"] == "done" and e["response_body"] is None
    assert len(e["frames"]) == 3
    assert e["frames"][0]["data"] == '{"a":1}'
    assert e["frames"][1]["event"] == "x" and e["frames"][1]["data"] == "2"
    assert e["frames"][2]["comment"] is True
    offs = [f["t_offset_ms"] for f in e["frames"]]
    assert offs == sorted(offs)
    events = [ln for ln in lines if ln.startswith("event:")]
    sse_events = [ln for ln in events]
    assert sse_events.count("event: frame") == 3
    # entry created (open) and finished (done) for the proxied request, nothing in between
    names = [ln[7:] for ln in events if ln.startswith("event: ")]
    assert names[0] == "entry" and names[-1] == "entry"


async def test_sse_client_disconnect_finalizes(live_console):
    base, app, traffic = live_console
    app.state.fake.update(chunks=[b"data: 1\n\n"], hang=True)
    async with httpx.AsyncClient(timeout=5) as client:
        async with client.stream("GET", f"{base}/proxy/layer/v1/sse") as r:
            async for _ in r.aiter_raw():
                break
    for _ in range(50):
        e = next(x for x in traffic.list() if x["path"] == "/v1/sse")
        if e["state"] != "open":
            break
        await asyncio.sleep(0.1)
    assert e["state"] == "done" and e["note"] == "client_closed"
    for _ in range(50):
        if app.state.fake.get("closed"):
            break
        await asyncio.sleep(0.1)
    assert app.state.fake.get("closed") is True


async def test_traffic_stream_endpoint(live_console):
    base, app, traffic = live_console
    lines: list[str] = []
    async with httpx.AsyncClient(timeout=5) as client:
        async with client.stream("GET", f"{base}/console/api/traffic/stream") as r:
            it = r.aiter_lines()
            assert await it.__anext__() == "retry: 3000"
            await client.get(f"{base}/proxy/layer/v1/hello")
            while len([x for x in lines if x.startswith("data:")]) < 2:
                lines.append(await asyncio.wait_for(it.__anext__(), 5))
    datas = [json.loads(x[6:]) for x in lines if x.startswith("data:")]
    assert [x for x in lines if x.startswith("event:")] == ["event: entry", "event: entry"]
    assert datas[0]["state"] == "open" and datas[1]["state"] == "done"
    assert all("request_body" not in d and "response_body" not in d for d in datas)
    for _ in range(20):
        if not traffic._subscribers:
            break
        await asyncio.sleep(0.05)
    assert len(traffic._subscribers) == 0


async def test_traffic_stream_ends_on_shutdown(live_console):
    base, app, _traffic = live_console
    shutdown = app.state.shutdown
    async with httpx.AsyncClient(timeout=5) as client:
        async with client.stream("GET", f"{base}/console/api/traffic/stream") as r:
            it = r.aiter_lines()
            assert await asyncio.wait_for(it.__anext__(), 3) == "retry: 3000"
            # the event belongs to the server thread's loop; set it from there
            shutdown._loop.call_soon_threadsafe(shutdown.set)
            with pytest.raises(StopAsyncIteration):
                while True:  # the blank line ending the first frame may still be pending
                    await asyncio.wait_for(it.__anext__(), 2)

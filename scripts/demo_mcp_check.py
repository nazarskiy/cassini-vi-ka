"""Call query_events and explain_event on the layer's /mcp endpoint (use 127.0.0.1, not localhost aliases).
Usage: .venv/bin/python scripts/demo_mcp_check.py http://127.0.0.1:8210/mcp demo-key
"""
import asyncio
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


async def main(url: str, key: str) -> None:
    async with streamablehttp_client(url, headers={"X-API-Key": key}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            print("tools:", [t.name for t in (await s.list_tools()).tools])
            res = await s.call_tool("query_events", {"limit": 5})
            import json
            print("query_events: %d item(s); first:" % len(res.content), res.content[0].text[:500])
            eid = json.loads(res.content[0].text)["id"]
            ex = await s.call_tool("explain_event", {"id": eid})
            print("explain_event:\n", ex.content[0].text[:1500])

asyncio.run(main(sys.argv[1], sys.argv[2]))

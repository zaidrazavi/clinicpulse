"""Spawn the MCP server over stdio and drive it with the official MCP client."""
import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

mcp = pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters  # noqa: E402
from mcp.client.stdio import stdio_client  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _payload(result):
    assert not result.isError, result.content
    if getattr(result, "structuredContent", None):
        sc = result.structuredContent
        return sc.get("result", sc)
    return json.loads(result.content[0].text)


def test_mcp_server_end_to_end(tmp_path):
    env = {**os.environ, "DB_PATH": str(tmp_path / "mcp.db"), "GEMINI_API_KEY": "", "TRIAGE_ENGINE": "rules",
           "ANTHROPIC_API_KEY": "", "CLAUDE_ENABLED": "", "PYTHONIOENCODING": "utf-8"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "app.mcp_server"], cwd=str(ROOT), env=env)

    async def go():
        async with stdio_client(params) as (r, w), ClientSession(r, w) as session:
            await session.initialize()
            names = {t.name for t in (await session.list_tools()).tools}
            assert names == {"triage_enquiry", "search_clinic_kb", "check_availability", "list_leads",
                             "draft_followup", "eval_summary"}
            hits = _payload(await session.call_tool("search_clinic_kb", {"query": "invisalign price"}))
            assert hits[0]["id"] == "prices#invisalign-and-aligners-price"
            t = _payload(await session.call_tool("triage_enquiry", {
                "message": "My throat is closing up after the filler", "name": "Omar"}))
            assert t["urgency"] == "emergency" and t["red_flags"] == ["airway"] and t["engine"] == "rules"
            slots = _payload(await session.call_tool("check_availability", {"days_ahead": 3}))
            assert isinstance(slots, list)
            assert _payload(await session.call_tool("list_leads", {})) == []
    asyncio.run(go())

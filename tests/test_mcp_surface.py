import asyncio

from midea_mcp.server import mcp


def test_mcp_exposes_exactly_the_six_mvp_tools():
    tools = asyncio.run(mcp.list_tools())

    assert {tool.name for tool in tools} == {
        "list_devices",
        "get_device",
        "refresh_device",
        "set_device_state",
        "discover_lan_devices",
        "diagnose_device",
    }

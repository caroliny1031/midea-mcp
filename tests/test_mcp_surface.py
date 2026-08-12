import asyncio

from midea_mcp.server import mcp


def test_mcp_exposes_control_and_audit_tools():
    tools = asyncio.run(mcp.list_tools())

    assert {tool.name for tool in tools} == {
        "list_devices",
        "get_device",
        "get_device_log",
        "refresh_device",
        "set_device_state",
        "discover_lan_devices",
        "diagnose_device",
    }

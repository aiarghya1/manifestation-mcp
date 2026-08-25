"""M0 smoke tests: the package imports and a server can be built."""

import pytest


def test_package_imports():
    import manifestation_mcp

    assert manifestation_mcp.__version__


def test_build_server_returns_named_server():
    from manifestation_mcp.server import build_server

    server = build_server()
    assert server.name == "manifestation"


@pytest.mark.asyncio
async def test_server_exposes_health_tool():
    from manifestation_mcp.server import build_server

    server = build_server()
    tools = await server.list_tools()
    names = {t.name for t in tools}
    assert "health" in names

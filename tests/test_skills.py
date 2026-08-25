"""M8: bundled skills library + MCP resource exposure."""

import pytest

from manifestation_mcp import skills
from manifestation_mcp.llm import FakeLLMClient
from manifestation_mcp.server import build_server
from manifestation_mcp.state import Store


def test_skills_text_includes_core_skills():
    skills.skills_text.cache_clear()
    text = skills.skills_text()
    assert "Red" in text  # from tdd.md
    assert "YAGNI" in text
    assert "dry" in [n for n in skills.skill_names()]


def test_read_skill_by_name_and_unknown():
    assert "Red" in skills.read_skill("tdd")
    with pytest.raises(KeyError):
        skills.read_skill("nope")


@pytest.fixture
def server(tmp_path):
    return build_server(store=Store(registry_root=tmp_path), llm=FakeLLMClient())


@pytest.mark.asyncio
async def test_skills_resource_listed_and_readable(server):
    uris = {str(r.uri) for r in await server.list_resources()}
    assert "skills://all" in uris
    contents = list(await server.read_resource("skills://all"))
    assert any("YAGNI" in c.content for c in contents)

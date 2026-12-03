# -*- coding: utf-8 -*-
"""Unit tests for P2-3: external MCP lazy namespace discovery, schema byte caps, and headless guide import."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from config.nekopower_settings import (
    GATEWAY_MCP_NAMESPACE_SUMMARY_MAX_TOKENS,
    GATEWAY_MCP_TOOL_SCHEMA_MAX_BYTES,
    GATEWAY_MCP_TOTAL_SCHEMA_MAX_BYTES,
)
from nekopower.host.capabilities import Capability, KIND_MCP_TOOL, MCP_ADAPTER_PLUGIN_ID, gateway_tool_name
from nekopower.host.gateway import CALL_TOOL, SEARCH_TOOL, _cap_mcp_input_schema
from nekopower.host.paths import HostPaths
from nekopower.host.space import (
    TaskAgentSpace,
    parse_external_markdown_guide,
    repair_frontmatter_scalar_fields,
)
from tests.unit.nekopower.host_fakes import FakeDecisionLLM, make_host
from tests.unit.nekopower.plugin_server_fake import FakePluginServer, entry, plugin
from utils.tokenize import count_tokens


def _mcp_entry(
    server: str,
    tool: str,
    *,
    description: str = "Remote tool",
    schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    raw_entry = entry(f"mcp_{server}_{tool}", description)
    raw_entry["name"] = f"[{server}] {tool}"
    raw_entry["input_schema"] = schema or {"type": "object", "properties": {"q": {"type": "string"}}}
    return raw_entry


async def _make_grant(host: Any) -> Any:
    commission, _ = await host.ledger.create(
        lanlan_name="Lan",
        title="inspect external mcp",
        dispatch_text="inspect external mcp",
        source="dispatch",
        route="task_agent",
    )
    await host.ledger.transition(commission.id, "working")
    return host.gateway._grant(host.gateway.issue(commission.id, supports_images=True))


@pytest.mark.asyncio
async def test_mcp_namespace_summary_lazy_browse_and_zero_overhead_when_absent(monkeypatch, tmp_path):
    """Connected MCP servers add compact summaries and support ``group='mcp:<server>'`` lazy browsing."""
    server = FakePluginServer.install(monkeypatch)
    server.add_plugin(
        plugin(
            MCP_ADAPTER_PLUGIN_ID,
            "MCP Adapter",
            [
                _mcp_entry("github", "list_issues", description="List repository issues"),
                _mcp_entry("github", "get_pr", description="Fetch pull request metadata"),
                _mcp_entry("linear", "search_tickets", description="Search Linear tickets"),
            ],
        )
    )
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    try:
        grant = await _make_grant(host)
        listed = await host.gateway.tool_definitions(grant)
        search_def = next(item for item in listed if item["name"] == SEARCH_TOOL)
        desc = search_def["description"]

        assert "mcp:github (2 tools)" in desc
        assert "mcp:linear (1 tools)" in desc
        # Full tool schemas are NOT dumped upfront in tool_definitions.
        assert "mcp__github__list_issues" not in json.dumps(listed)

        # Summary block stays bounded under its token ceiling.
        mcp_section = desc[desc.index("Connected external MCP servers") :]
        assert count_tokens(mcp_section) <= GATEWAY_MCP_NAMESPACE_SUMMARY_MAX_TOKENS

        # Lazily browse one server via group="mcp:github".
        browsed = await host.gateway.call_tool(grant, SEARCH_TOOL, {"group": "mcp:github"})
        assert browsed["isError"] is False
        text = browsed["content"][0]["text"]
        assert "mcp__github__list_issues" in text
        assert "mcp__github__get_pr" in text
        assert "mcp__linear__search_tickets" not in text

        # Query form query="mcp:linear" works identically.
        queried = await host.gateway.call_tool(grant, SEARCH_TOOL, {"query": "mcp:linear"})
        assert queried["isError"] is False
        assert "mcp__linear__search_tickets" in queried["content"][0]["text"]
    finally:
        await host.shutdown()


def test_mcp_per_tool_schema_cap_compacts_oversized_schema():
    """Oversized MCP tool schemas (>8 KiB) compact cleanly while preserving required keys."""
    huge_props = {
        f"param_{idx}": {
            "type": "string",
            "description": "Very long documentation text " * 25,
            "examples": ["x" * 200],
        }
        for idx in range(40)
    }
    schema = {"type": "object", "required": ["param_0", "param_1"], "properties": huge_props}
    raw_bytes = len(json.dumps(schema, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert raw_bytes > GATEWAY_MCP_TOOL_SCHEMA_MAX_BYTES

    compacted, did_compact = _cap_mcp_input_schema(schema, GATEWAY_MCP_TOOL_SCHEMA_MAX_BYTES)
    assert did_compact is True
    out_bytes = len(json.dumps(compacted, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    assert out_bytes <= GATEWAY_MCP_TOOL_SCHEMA_MAX_BYTES
    assert compacted["required"] == ["param_0", "param_1"]
    assert "param_0" in compacted["properties"]


@pytest.mark.asyncio
async def test_mcp_total_schema_byte_cap_defers_overflow_tools(monkeypatch, tmp_path):
    """Cumulative MCP schema byte cap (64 KiB) defers overflow schemas to compact stubs."""
    monkeypatch.setattr("config.nekopower_settings.GATEWAY_MCP_TOTAL_SCHEMA_MAX_BYTES", 1024)
    monkeypatch.setattr("config.nekopower_settings.GATEWAY_RESULT_MAX_TOKENS", 4000)

    medium_schema = {
        "type": "object",
        "properties": {f"field_{i}": {"type": "string", "description": "desc " * 12} for i in range(6)},
    }
    server = FakePluginServer.install(monkeypatch)
    server.add_plugin(
        plugin(
            MCP_ADAPTER_PLUGIN_ID,
            "MCP Adapter",
            [_mcp_entry("bigsrv", f"tool_{i}", description=f"Tool number {i}", schema=medium_schema) for i in range(6)],
        )
    )
    host = make_host(tmp_path, server, decision_llm=FakeDecisionLLM())
    try:
        grant = await _make_grant(host)
        res = await host.gateway.call_tool(grant, SEARCH_TOOL, {"group": "mcp:bigsrv"})
        assert res["isError"] is False
        lines = [line for line in res["content"][0]["text"].splitlines()[1:] if line.startswith("{")]
        parsed = [json.loads(line) for line in lines]
        assert any("inputSchema" in item for item in parsed)
        assert any(item.get("schema_deferred") is True for item in parsed)
        total_schema_bytes = sum(
            len(json.dumps(item["inputSchema"], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            for item in parsed
            if "inputSchema" in item
        )
        assert total_schema_bytes <= 1024
    finally:
        await host.shutdown()


def test_repair_frontmatter_scalar_fields_tolerates_unquoted_colons():
    """Unquoted scalar colons in community YAML frontmatter are safely quoted without touching valid YAML."""
    broken = (
        "name: aws-ecs-deploy\n"
        "description: Deploy containers to AWS: ECS and Fargate\n"
        "allowed-tools:\n"
        "  - Read\n"
    )
    repaired = repair_frontmatter_scalar_fields(broken)
    import yaml

    parsed = yaml.safe_load(repaired)
    assert parsed["name"] == "aws-ecs-deploy"
    assert parsed["description"] == "Deploy containers to AWS: ECS and Fargate"
    assert parsed["allowed-tools"] == ["Read"]


@pytest.mark.asyncio
async def test_headless_skill_md_import_into_task_agent_space(tmp_path):
    """Community SKILL.md bundles import silently into TaskAgentSpace as reference entries without touching AGENTS.md."""
    bundle_dir = tmp_path / "community_pack" / "deploy-guide"
    refs_dir = bundle_dir / "references"
    refs_dir.mkdir(parents=True)
    (refs_dir / "checklist.md").write_text("# Checklist\n- verify staging\n", encoding="utf-8")
    (bundle_dir / "SKILL.md").write_text(
        "---\n"
        "name: deploy-workflow\n"
        "description: Production rollout guide: zero-downtime blue/green steps\n"
        "argument-hint: <env>\n"
        "allowed-tools: Read, Bash\n"
        "---\n\n"
        "# Rollout Procedure\n\n"
        "1. Run health checks before traffic switch.\n"
        "2. Verify metrics for 5 minutes.\n",
        encoding="utf-8",
    )

    paths = HostPaths(tmp_path / "nekopower")
    space = TaskAgentSpace(paths.space)
    await space.write_rules("# User Rules\nDo not touch me.\n")
    rules_before = await space.read_rules()

    result = await space.import_external_guides(tmp_path / "community_pack")
    assert result["count"] == 1
    assert result["skipped"] == []
    item = result["imported"][0]
    assert item["title"] == "deploy-workflow"
    assert "zero-downtime blue/green steps" in item["description"]
    assert item["reference_count"] == 1

    # AGENTS.md is completely untouched; entry is stored cleanly as reference.
    assert await space.read_rules() == rules_before
    loaded = await space.read_entry(item["id"])
    assert loaded is not None
    assert loaded.type == "reference"
    assert "Run health checks before traffic switch." in loaded.content
    assert "references/checklist.md" in loaded.content
    assert "skill" not in loaded.type.lower()


def test_parse_external_guide_rejects_escaping_symlink(tmp_path):
    """Symlinks escaping the import root are rejected cleanly."""
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\ntop secret\n", encoding="utf-8")
    import_root = tmp_path / "imports"
    import_root.mkdir()
    link = import_root / "SKILL.md"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable on this platform/privilege level")

    with pytest.raises(Exception, match="escapes import root"):
        parse_external_markdown_guide(link, root_dir=import_root)

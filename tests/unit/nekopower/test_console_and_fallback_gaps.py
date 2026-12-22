# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Unit tests for NekoPower console wiring, on-demand cron tool, role-model enhancements, and fallback browser."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from config.prompts.prompts_nekopower_brain import PLAN_APPROVAL_FALLBACK_EN
from nekopower.builtin.browser import fallback as browser_fallback
from nekopower.builtin.devices import BrowserDeviceProvider
from nekopower.builtin.provider import BuiltinToolProvider
from nekopower.host.colony_layout import ColonyLayoutStore
from nekopower.host.role_models import PluginModelSlots
from plugin.server.domain.model_config import ModelSlot, PluginModelsConfig
from plugin.server.infrastructure.model_config_store import CONFIG_FILENAME
from plugin.server.infrastructure.model_slot_resolver import (
    HOST_API_NOT_CONFIGURED,
    ModelSlotUnavailable,
    resolve_model_slot,
)
from tests.unit.nekopower.fakes import ScriptedLLM, call, finish
from tests.unit.nekopower.host_fakes import (
    FakeDecisionLLM,
    fake_model,
    make_host,
    scripted_runtime,
    wait_status,
)
from utils.file_utils import atomic_write_json

TOKEN = "test-console-csrf-token"
SLOT_PRIMARY = "slot_" + "1" * 32
SLOT_BACKUP = "slot_" + "2" * 32
SLOT_MANUAL = "slot_" + "3" * 32


class _FakeConfigManager:
    def __init__(self, root: Path, tiers: dict[str, Any]) -> None:
        self.config_dir = root / "config"
        self.tiers = tiers

    def get_runtime_config_path(self, filename: str) -> Path:
        return self.config_dir / filename

    def get_model_api_config(self, model_type: str) -> dict[str, Any]:
        return dict(self.tiers.get(model_type, {}))


def _write_slots(cm: _FakeConfigManager, slots: dict[str, ModelSlot]) -> None:
    cm.config_dir.mkdir(parents=True, exist_ok=True)
    doc = PluginModelsConfig(slots=slots).model_dump(mode="json")
    atomic_write_json(cm.get_runtime_config_path(CONFIG_FILENAME), doc)


def _console_client(host: Any, *, close_browser: Any = None) -> TestClient:
    app = FastAPI()

    async def get_host() -> Any:
        return host

    app.include_router(
        build_console_router(
            get_host,
            lambda: TOKEN,
            close_browser=close_browser,
        )
    )
    return TestClient(app)


# ---------------------------------------------------------------------------
# 1. On-demand cron tool (list / create / update / delete + permission gate)
# ---------------------------------------------------------------------------


async def test_on_demand_cron_tool_list_create_update_delete_and_confirm(
    tmp_path: Path,
) -> None:
    asks: list[dict[str, Any]] = []
    decision_iter = iter(["once", "once", "deny", "once"])

    llms = [
        ScriptedLLM(
            [
                [
                    call("more_tools", {"group": "sessions"}, "g1"),
                    finish("tool_calls"),
                ],
                [
                    call("more_tools", {"tool": "cron", "arguments": {"action": "list"}}, "c_list_0"),
                    finish("tool_calls"),
                ],
                [
                    call(
                        "more_tools",
                        {
                            "tool": "cron",
                            "arguments": {
                                "action": "create",
                                "name": "Daily standup",
                                "schedule": "0 9 * * 1-5",
                                "prompt": "Summarize yesterday's git log",
                            },
                        },
                        "c_create",
                    ),
                    finish("tool_calls"),
                ],
                [
                    call("more_tools", {"tool": "cron", "arguments": {"action": "list"}}, "c_list_1"),
                    finish("tool_calls"),
                ],
                [
                    call("report", {"status": "ready", "summary": "cron done"}, "r1"),
                    finish("tool_calls"),
                ],
            ]
        )
    ]

    host = make_host(
        tmp_path / "cron_tool",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_model=fake_model,
        runtime_factory=scripted_runtime(lambda _spec: llms[0]),
    )
    try:
        async def fake_ask_permission(_cid: str, ask: Any) -> str:
            asks.append({"category": ask.category, "detail": ask.detail})
            return next(decision_iter)

        host.permissions.set_asker(fake_ask_permission)

        receipt = await host.dispatch("Set up a weekday standup check", lanlan_name="Lan", lang="en")
        done = await wait_status(host, receipt.commission_id, "done")
        assert done.status == "done"

        # list did not ask; create asked once via cron_schedule.
        assert len(asks) == 1
        assert asks[0]["category"] == "cron_schedule"
        jobs = await host.list_cron_jobs(lanlan_name="Lan")
        assert len(jobs) == 1
        job = jobs[0]
        assert job.name == "Daily standup"
        assert job.schedule == "0 9 * * 1-5"
        assert job.delivery == "passive"

        # Directly exercise update (allowed), delete (denied), delete (allowed) through _cb_session_cron.
        sess = await host.ledger.get_session(done.session_id)
        assert sess is not None
        host.task_agents._held_by[sess.id] = done.id
        try:
            upd = await host.task_agents._cb_session_cron(
                sess.id, {"action": "update", "job_id": job.id, "enabled": False}
            )
            assert "disabled" in upd["message"]
            assert (await host.cron.get_job(job.id)).enabled is False

            with pytest.raises(RuntimeError, match="declined"):
                await host.task_agents._cb_session_cron(
                    sess.id, {"action": "delete", "job_id": job.id}
                )
            assert await host.cron.get_job(job.id) is not None

            deleted = await host.task_agents._cb_session_cron(
                sess.id, {"action": "delete", "job_id": job.id}
            )
            assert "Deleted" in deleted["message"]
            assert await host.cron.get_job(job.id) is None
        finally:
            host.task_agents._held_by.pop(sess.id, None)
    finally:
        await host.shutdown()


# ---------------------------------------------------------------------------
# 2. Plan approval structured keys (locale-invariant UI card) + fail-closed matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("lang_code", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
async def test_plan_approval_structured_keys_all_eight_languages_and_fail_closed(
    monkeypatch: Any, tmp_path: Path, lang_code: str
) -> None:
    from config.prompts import prompts_nekopower_brain
    from nekopower.host.reports import render_question

    assert not hasattr(prompts_nekopower_brain, "PLAN_APPROVAL_TEXTS")

    server = None
    host = make_host(tmp_path / f"plan_{lang_code}", server, decision_llm=FakeDecisionLLM())
    try:
        comm, _created = await host.ledger.create(
            lanlan_name="Lan",
            source="dispatch",
            route="task_agent",
            title="Plan test",
            dispatch_text="make a plan",
            user_text="make a plan",
            lang=lang_code,
        )
        captured: list[dict[str, Any]] = []
        replies = iter(
            [
                {"text": "", "choice": "approve_keep", "selected": None},
                {"text": "", "choice": "approve_clear", "selected": None},
                {"text": "", "choice": "revise", "selected": None},
                {"text": "", "choice": None, "selected": {"0": ["approve_keep"]}},
                {"text": "", "choice": None, "selected": {"0": ["approve_clear"]}},
                {"text": "", "choice": None, "selected": {"0": ["revise"]}},
                {"text": "", "choice": None, "selected": {"0": [PLAN_APPROVAL_FALLBACK_EN["approve_keep_label"]]}},
                {"text": "no, don't approve", "choice": None, "selected": None},
            ]
        )

        async def fake_ask(_cid: str, question: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            captured.append(question)
            return next(replies)

        monkeypatch.setattr(host.task_agents, "_ask", fake_ask)
        payload = {
            "plan_path": str(tmp_path / "plan.md"),
            "plan_text": "# Full Plan\n" + ("Step detail\n" * 200),
            "summary": "Short summary",
        }

        decisions = [
            (await host.task_agents._cb_plan_approval(comm.id, payload))["decision"]
            for _ in range(8)
        ]
        assert decisions == [
            "approve",
            "approve_clear",
            "revise",
            "approve",
            "approve_clear",
            "revise",
            "approve",
            "revise",
        ]

        q = captured[0]
        assert q["plan_approval"] is True
        assert q["plan_title"] == "Plan test"
        assert q["plan_steps"] is None
        assert q["plan_text"] == payload["plan_text"].strip()
        assert q["plan_path"] == payload["plan_path"]
        assert q["header"] == PLAN_APPROVAL_FALLBACK_EN["header"]
        assert q["header_key"] == "agent.ask.planApproval.header"
        assert q["question_key"] == "agent.ask.planApproval.titleOnly"
        assert q["question_params"] == {"title": "Plan test"}
        assert q["question"] == PLAN_APPROVAL_FALLBACK_EN["title_only"].format(title="Plan test")
        q0 = q["questions"][0]
        assert q0["header"] == PLAN_APPROVAL_FALLBACK_EN["header"]
        assert q0["header_key"] == "agent.ask.planApproval.header"
        assert q0["question_key"] == "agent.ask.planApproval.titleOnly"
        assert q0["question_params"] == {"title": "Plan test"}
        # Host-owned approval prompt uses title (+ step count when present) and omits
        # agent-supplied summary / raw plan_text, which stay on q["plan_text"] and archive.
        assert q0["question"] == PLAN_APPROVAL_FALLBACK_EN["title_only"].format(title="Plan test")
        assert "Short summary" not in q0["question"]
        assert "Step detail" not in q0["question"]
        assert [o["value"] for o in q0["options"]] == ["approve_keep", "approve_clear", "revise"]
        assert [o["label"] for o in q0["options"]] == [
            PLAN_APPROVAL_FALLBACK_EN["approve_keep_label"],
            PLAN_APPROVAL_FALLBACK_EN["approve_clear_label"],
            PLAN_APPROVAL_FALLBACK_EN["revise_label"],
        ]
        assert [o["label_key"] for o in q0["options"]] == [
            "agent.ask.planApproval.approveKeepLabel",
            "agent.ask.planApproval.approveClearLabel",
            "agent.ask.planApproval.reviseLabel",
        ]
        assert [o["description_key"] for o in q0["options"]] == [
            "agent.ask.planApproval.approveKeepDesc",
            "agent.ask.planApproval.approveClearDesc",
            "agent.ask.planApproval.reviseDesc",
        ]
        # LLM-side relay sentence stays localized in commission.lang without reading raw plan_text,
        # and explicitly tells the dialogue model the stable choice IDs for verbal replies.
        relayed = render_question("Plan test", q, lang_code)
        assert "Plan test" in relayed
        assert "approve_keep" in relayed
        assert "approve_clear" in relayed
        assert "revise" in relayed
        assert "Step detail" not in relayed
        assert "Short summary" not in relayed
    finally:
        await host.shutdown()


async def test_plan_approval_verbal_approval_across_non_zh_en_locales_and_fail_closed(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """Verbal plan approval replies in ja/ko/ru/es/pt lift the write lock while negated replies stay fail-closed."""
    host = make_host(tmp_path / "plan_verbal_i18n", None, decision_llm=FakeDecisionLLM())
    try:
        comm, _created = await host.ledger.create(
            lanlan_name="Lan",
            source="dispatch",
            route="task_agent",
            title="Plan verbal i18n",
            dispatch_text="make a plan",
            user_text="make a plan",
            lang="ja",
        )
        cases = [
            ("承認", "approve"),
            ("承認して", "approve"),
            ("コンテキスト維持で承認", "approve"),
            ("コンテキスト消去で承認", "approve_clear"),
            ("承認しないで", "revise"),
            ("승인", "approve"),
            ("컨텍스트 비우기 승인", "approve_clear"),
            ("одобрить", "approve"),
            ("одобрить с очисткой контекста", "approve_clear"),
            ("aprobar", "approve"),
            ("aprobar limpiando el contexto", "approve_clear"),
            ("aprovar", "approve"),
            ("aprovar limpando o contexto", "approve_clear"),
        ]
        replies = iter([{"text": reply_text, "choice": None, "selected": None} for reply_text, _ in cases])

        async def fake_ask(_cid: str, _question: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            return next(replies)

        monkeypatch.setattr(host.task_agents, "_ask", fake_ask)
        payload = {"plan_path": str(tmp_path / "plan.md"), "plan_text": "# Plan\n1. Step"}
        for reply_text, expected in cases:
            verdict = await host.task_agents._cb_plan_approval(comm.id, payload)
            assert verdict["decision"] == expected, f"reply={reply_text!r} expected={expected} got={verdict}"
    finally:
        await host.shutdown()


def test_hud_note_ui_notice_strips_prefix_text_and_marks_has_prefix() -> None:
    """HUD task updates omit long report prefix_text while flagging has_prefix so outcome_brief stays concise."""
    from types import SimpleNamespace

    from app.agent_server.nekopower_mount import HudTasks

    hud_state = HudTasks()
    comm = SimpleNamespace(
        id="c-tree-1",
        status="done",
        title="Refactor auth",
        dispatch_text="refactor auth",
        lanlan_name="Lan",
        route="task_agent",
        created_at=1700000000.0,
        updated_at=1700000060.0,
        started_at=1700000001.0,
        ended_at=1700000060.0,
        result_summary="Fixed auth token refresh",
        status_reason="",
        parent_id=None,
        session_id="s-1",
        project="proj",
    )
    hud_state.update(comm)
    updated = hud_state.note_ui_notice(
        "c-tree-1",
        {
            "prefix_text": "# Detailed Markdown Report\n\nMany paragraphs of worktree output...",
            "joiner": "\n\n",
            "parts": [{"key": "agent.hudNotice.treeLanded.files", "params": {"count": 2}, "fallback": "Landed 2 files."}],
        },
        outcome_brief="Fixed auth token refresh",
    )
    assert updated is not None
    assert updated["outcome_brief"] == "Fixed auth token refresh"
    assert updated["ui_notice"]["has_prefix"] is True
    assert "prefix_text" not in updated["ui_notice"]
    assert "joiner" not in updated["ui_notice"]
    assert updated["ui_notice"]["parts"][0]["key"] == "agent.hudNotice.treeLanded.files"


# ---------------------------------------------------------------------------
# 3. Familiar rename + console endpoint
# ---------------------------------------------------------------------------


async def test_familiar_rename_persists_and_enforces_uniqueness(
    monkeypatch: Any, tmp_path: Path
) -> None:
    host = make_host(tmp_path / "rename", None, decision_llm=FakeDecisionLLM())
    try:
        one = await host.open_session("Lan", "alpha", preset="general")
        two = await host.open_session("Lan", "beta", preset="general")
        sid1 = one["session_id"]
        sid2 = two["session_id"]

        client = _console_client(host)
        headers = {TOKEN_HEADER: TOKEN}

        res = client.post(f"/console/familiars/{sid1}/rename", json={"name": "Alpha Prime"}, headers=headers)
        assert res.status_code == 200
        body = res.json()
        assert body["success"] is True
        assert body["name"] == "Alpha Prime"
        assert body["changed"] is True

        # Idempotent same-name rename succeeds with changed=False.
        again = client.post(f"/console/familiars/{sid1}/rename", json={"name": "Alpha Prime"}, headers=headers)
        assert again.status_code == 200
        assert again.json()["changed"] is False

        # Duplicate name under same character returns 409 name_taken.
        clash = client.post(f"/console/familiars/{sid2}/rename", json={"name": "Alpha Prime"}, headers=headers)
        assert clash.status_code == 409
        assert clash.json()["detail"]["code"] == "name_taken"

        # Blank name returns 400 bad_name.
        blank = client.post(f"/console/familiars/{sid1}/rename", json={"name": "   "}, headers=headers)
        assert blank.status_code == 400

        # Both session and agent records updated.
        sess = await host.ledger.get_session(sid1)
        agent = await host.ledger.agent_of(sid1)
        assert sess is not None and sess.name == "Alpha Prime"
        assert agent is not None and agent.name == "Alpha Prime"
    finally:
        await host.shutdown()


# ---------------------------------------------------------------------------
# 4. Role models: fallback_slot_id chain, timeout_seconds, project overrides
# ---------------------------------------------------------------------------


def test_resolve_model_slot_follows_fallback_chain_with_cycle_guard(tmp_path: Path) -> None:
    cm = _FakeConfigManager(tmp_path, {"agent": {}, "agent_small": {}})
    _write_slots(
        cm,
        {
            SLOT_PRIMARY: ModelSlot(
                name="Primary unconfigured",
                source="host_follow",
                host_api="agent",
                capabilities=["text", "tool_calling"],
                fallback_slot_id=SLOT_BACKUP,
            ),
            SLOT_BACKUP: ModelSlot(
                name="Backup manual",
                source="manual",
                protocol="openai_chat",
                base_url="http://backup.test/v1",
                model="backup-model",
                api_key="sk-backup",
                capabilities=["text", "tool_calling"],
                timeout_seconds=125.0,
            ),
        },
    )

    # Default follow_fallback=False keeps strict failure.
    with pytest.raises(ModelSlotUnavailable) as exc_info:
        resolve_model_slot(SLOT_PRIMARY, require=("tool_calling",), config_manager=cm)
    assert exc_info.value.code == HOST_API_NOT_CONFIGURED

    # follow_fallback=True walks to SLOT_BACKUP and surfaces its timeout_seconds.
    resolved = resolve_model_slot(
        SLOT_PRIMARY, require=("tool_calling",), config_manager=cm, follow_fallback=True
    )
    assert resolved.slot_id == SLOT_BACKUP
    assert resolved.model == "backup-model"
    assert resolved.timeout_seconds == 125.0


async def test_role_models_project_private_template_and_timeout_propagation(
    tmp_path: Path,
) -> None:
    cm = _FakeConfigManager(
        tmp_path / "app",
        {
            "agent": {
                "model": "agent-model",
                "base_url": "http://agent.test/v1",
                "api_key": "sk-agent",
                "provider_type": "openai_compatible",
            }
        },
    )
    _write_slots(
        cm,
        {
            SLOT_MANUAL: ModelSlot(
                name="Fast custom",
                source="manual",
                protocol="openai_chat",
                base_url="http://manual.test/v1",
                model="fast-model",
                api_key="sk-manual",
                capabilities=["text", "tool_calling"],
                timeout_seconds=95.0,
            ),
            SLOT_PRIMARY: ModelSlot(
                name="Follow agent custom timeout",
                source="host_follow",
                host_api="agent",
                capabilities=["text", "tool_calling"],
                timeout_seconds=210.0,
            ),
        },
    )

    async def _agent_model() -> dict[str, Any]:
        return cm.get_model_api_config("agent")

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_model=_agent_model,
        model_slots=PluginModelSlots(cm),
    )
    try:
        await host.space.touch_project("DemoProj")
        tpl_dir = host.paths.space().templates_dir("DemoProj")
        tpl_dir.mkdir(parents=True, exist_ok=True)
        (tpl_dir / "auditor.md").write_text(
            "---\nlabel: Auditor\ndescription: Audits code\n---\nAudit everything carefully.\n",
            encoding="utf-8",
        )

        # Global role_models does not list DemoProj's private template; scoped view does.
        global_view = await host.role_models()
        assert all(p["preset"] != "auditor" for p in global_view["presets"])

        proj_view = await host.role_models("DemoProj")
        auditor_row = next(p for p in proj_view["presets"] if p["preset"] == "auditor")
        assert auditor_row["source"] == "project"
        assert auditor_row["setting"] is None

        # Set project override via console route.
        client = _console_client(host)
        headers = {TOKEN_HEADER: TOKEN}
        resp = client.post(
            "/console/role-models",
            json={"preset": "auditor", "value": SLOT_MANUAL, "project": "DemoProj"},
            headers=headers,
        )
        assert resp.status_code == 200
        updated_row = next(p for p in resp.json()["presets"] if p["preset"] == "auditor")
        assert updated_row["setting"] == SLOT_MANUAL
        assert updated_row["in_effect"]["model"] == "fast-model"

        # Choose resolves project override + timeout_seconds!
        async def nobody() -> Any:
            return None

        choice = await host.task_agents.role_models.choose("auditor", "DemoProj", nobody)
        assert choice.slot == SLOT_MANUAL
        assert choice.config is not None
        assert choice.config["request_timeout_seconds"] == 95.0

        # Host-follow slot with customized timeout_seconds (!= 60) propagates timeout too.
        custom_follow = await host.task_agents.role_models.slot(SLOT_PRIMARY)
        assert custom_follow.config is not None
        assert custom_follow.config["request_timeout_seconds"] == 210.0
    finally:
        await host.shutdown()


# ---------------------------------------------------------------------------
# 5. Colony layout persistence
# ---------------------------------------------------------------------------


async def test_colony_layout_store_and_console_routes(monkeypatch: Any, tmp_path: Path) -> None:
    store = ColonyLayoutStore(tmp_path / "colony_layout.json")
    assert await store.get() == {}
    saved = await store.put(
        {
            "sess_1": {"x": 150.0, "y": -5.0},
            "sess_2": {"x": 42.346, "y": 67.891},
            "bad_nan": {"x": float("nan"), "y": 10},
            "": {"x": 10, "y": 20},
        }
    )
    assert saved == {
        "sess_1": {"x": 100.0, "y": 0.0},
        "sess_2": {"x": 42.35, "y": 67.89},
    }
    assert await store.get() == saved

    host = make_host(tmp_path / "colony_host", None, decision_llm=FakeDecisionLLM())
    try:
        client = _console_client(host)
        headers = {TOKEN_HEADER: TOKEN}
        assert client.get("/console/colony/layout", headers=headers).json()["positions"] == {}
        put_res = client.put(
            "/console/colony/layout",
            json={"positions": {"s1": {"x": 30, "y": 55}}},
            headers=headers,
        )
        assert put_res.status_code == 200
        assert put_res.json()["positions"] == {"s1": {"x": 30.0, "y": 55.0}}
        get_res = client.get("/console/colony/layout", headers=headers)
        assert get_res.json()["positions"] == {"s1": {"x": 30.0, "y": 55.0}}
    finally:
        await host.shutdown()


# ---------------------------------------------------------------------------
# 6. Manual close visible browser & Electron fallback browser client
# ---------------------------------------------------------------------------


async def test_manual_close_visible_browser_respects_attach_vs_owned() -> None:
    class _StubBrowser:
        def __init__(self, *, attached: bool, open_win: bool) -> None:
            self.attached = attached
            self.open_win = open_win
            self.closed = False
            self.unwanted = False

        def holds_a_browser(self) -> bool:
            return self.open_win and not self.closed

        def no_longer_wanted(self) -> None:
            self.unwanted = True

        async def aclose(self, *, keep_window: bool = False) -> None:
            del keep_window
            self.closed = True
            self.open_win = False

        def status(self) -> dict[str, Any]:
            return {
                "open": self.open_win,
                "connected": self.open_win,
                "owned": not self.attached,
                "attached": self.attached,
                "mode": ("attach" if self.attached else "own_profile") if self.open_win else None,
                "pages": 1 if self.open_win else 0,
            }

    owned_stub = _StubBrowser(attached=False, open_win=True)
    provider = BuiltinToolProvider(state=lambda _g: (True, ""), browser=owned_stub)
    res = await provider.close_visible_browser()
    assert res["closed"] is True
    assert res["detached"] is False
    assert owned_stub.closed is True

    attach_stub = _StubBrowser(attached=True, open_win=True)
    provider_attach = BuiltinToolProvider(state=lambda _g: (True, ""), browser=attach_stub)
    res_attach = await provider_attach.close_visible_browser()
    assert res_attach["closed"] is False
    assert res_attach["detached"] is True


def test_electron_fallback_browser_loopback_validation_and_provider_probe(monkeypatch: Any) -> None:
    # Non-loopback URL is rejected.
    monkeypatch.setenv(browser_fallback.URL_ENV, "http://192.168.1.10:9999")
    monkeypatch.setenv(browser_fallback.TOKEN_ENV, "secret-token")
    assert browser_fallback.fallback_configured() is False
    assert browser_fallback.fallback_control_port() is None

    # Valid loopback URL is accepted.
    monkeypatch.setenv(browser_fallback.URL_ENV, "http://127.0.0.1:49123")
    assert browser_fallback.fallback_configured() is True
    assert browser_fallback.fallback_control_port() == 49123

    # Visible BrowserDeviceProvider reports installed=True when no Chrome exists but fallback is configured;
    # headless BrowserDeviceProvider stays installed=False.
    from nekopower.builtin.browser import launcher

    monkeypatch.setattr(launcher, "pick_browser", lambda _exe=None: (_ for _ in ()).throw(launcher.NoBrowserError("none")))
    visible_provider = BrowserDeviceProvider(fallback_available=browser_fallback.fallback_configured)
    headless_provider = BrowserDeviceProvider(headless_only=True, fallback_available=browser_fallback.fallback_configured)
    assert visible_provider.installed() is True
    assert headless_provider.installed() is False


async def test_electron_fallback_ensure_and_close_http_contract(monkeypatch: Any) -> None:
    monkeypatch.setenv(browser_fallback.URL_ENV, "http://127.0.0.1:49999")
    monkeypatch.setenv(browser_fallback.TOKEN_ENV, "tok-xyz")

    seen: list[tuple[str, str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url), request.headers.get("Authorization", "")))
        if request.url.path == "/fallback-browser/ensure":
            return httpx.Response(200, json={"wsEndpoint": "ws://127.0.0.1:41234/devtools/browser/abc"})
        if request.url.path == "/fallback-browser/close":
            return httpx.Response(200, json={"closed": True})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_client(**kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = transport
        return real_async_client(**kwargs)

    monkeypatch.setattr(browser_fallback.httpx, "AsyncClient", patched_client)
    ws = await browser_fallback.ensure_fallback_endpoint()
    assert ws == "ws://127.0.0.1:41234/devtools/browser/abc"
    closed = await browser_fallback.close_fallback_browser()
    assert closed is True
    assert seen == [
        ("POST", "http://127.0.0.1:49999/fallback-browser/ensure", "Bearer tok-xyz"),
        ("POST", "http://127.0.0.1:49999/fallback-browser/close", "Bearer tok-xyz"),
    ]


async def test_agent_router_redirect_ask_ephemeral_and_browser_close_proxies(monkeypatch: Any) -> None:
    import main_routers.agent_router as agent_router

    seen: list[tuple[str, str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content.decode("utf-8") if request.content else ""
        seen.append((request.method, request.url.path, body))
        if request.url.path.endswith("/redirect"):
            return httpx.Response(200, json={"success": True, "redirected": True})
        if request.url.path.endswith("/ask_ephemeral"):
            return httpx.Response(200, json={"success": True, "answer": "All tests pass."})
        if request.url.path == "/builtin/browser/close":
            return httpx.Response(200, json={"success": True, "closed": True, "detached": False})
        return httpx.Response(404, json={"detail": "not found"})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(agent_router, "_get_http_client", lambda: mock_client)
    monkeypatch.setattr(agent_router, "_remote_backend_block", lambda: None)

    from main_routers.system_router._shared import AUTOSTART_CSRF_TOKEN

    app = FastAPI()
    app.include_router(agent_router.router)
    client = TestClient(app)
    headers = {"Origin": "http://testserver", "X-CSRF-Token": AUTOSTART_CSRF_TOKEN}
    try:
        r1 = client.post("/api/agent/commissions/c-123/redirect", json={"text": "Focus on tests"}, headers=headers)
        assert r1.status_code == 200 and r1.json()["redirected"] is True

        r2 = client.post("/api/agent/commissions/c-123/ask_ephemeral", json={"question": "Status?"}, headers=headers)
        assert r2.status_code == 200 and r2.json()["answer"] == "All tests pass."

        r3 = client.post("/api/agent/builtin/browser/close", headers=headers)
        assert r3.status_code == 200 and r3.json()["closed"] is True
    finally:
        await mock_client.aclose()

    assert [path for _m, path, _b in seen] == [
        "/console/commissions/c-123/redirect",
        "/console/commissions/c-123/ask_ephemeral",
        "/builtin/browser/close",
    ]


async def test_cron_ruling_exposes_full_payload_rejects_mismatched_changes_and_updates_no_expiry(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    host = make_host(tmp_path / "cron_sec", None, decision_llm=FakeDecisionLLM())
    caller = SimpleNamespace(id="comm-cron-sec", session_id="sess-cron-sec", parent_id=None, lanlan_name="Lan")
    try:
        async def fake_caller(session_id: str) -> Any:
            return caller

        host.task_agents._caller = fake_caller  # type: ignore[method-assign]
        host.task_agents._sessions[caller.id] = object()  # type: ignore[assignment]

        asked_details: list[dict[str, Any]] = []

        async def fake_ask_each_time(session_id: str, category: str, *, detail: dict[str, Any]) -> Any:
            asked_details.append(dict(detail))
            return SimpleNamespace(allow=True, reason="")

        host.task_agents._permissions.ask_each_time = fake_ask_each_time  # type: ignore[method-assign]

        # Pre-clear create: full prompt, project, schedule, delivery and flags must appear in detail['command'].
        await host.task_agents._cb_session_cron(
            caller.session_id,
            {
                "action": "create",
                "name": "Nightly audit",
                "schedule": "0 2 * * *",
                "prompt": "Inspect logs and summarize anomalies",
                "project": "Demo",
                "delivery": "proactive",
            },
            ahead=True,
        )
        assert len(asked_details) == 1
        spec = str(asked_details[0].get("command") or "")
        assert "Inspect logs and summarize anomalies" in spec
        assert "project: Demo" in spec
        assert "delivery: proactive" in spec

        # Altered prompt on execution must NOT reuse the pre-cleared ruling -> re-prompts!
        created = await host.task_agents._cb_session_cron(
            caller.session_id,
            {
                "action": "create",
                "name": "Nightly audit",
                "schedule": "0 2 * * *",
                "prompt": "Different prompt payload",
                "project": "Demo",
                "delivery": "proactive",
            },
            ahead=False,
        )
        assert len(asked_details) == 2
        assert "Created scheduled task" in created["message"]

        jobs = await host.cron.list_jobs()
        assert len(jobs) == 1
        assert jobs[0].expires_at is not None

        # Updating no_expiry=True must clear expires_at instead of silently dropping it.
        updated = await host.task_agents._cb_session_cron(
            caller.session_id,
            {"action": "update", "job_id": jobs[0].id, "no_expiry": True},
            ahead=False,
        )
        assert "Updated scheduled task" in updated["message"]
        refreshed = await host.cron.get_job(jobs[0].id)
        assert refreshed is not None
        assert refreshed.expires_at is None
    finally:
        host.task_agents._sessions.pop(caller.id, None)
        await host.shutdown()


def test_colony_layout_sanitize_ignores_overflow_int() -> None:
    from nekopower.host.colony_layout import sanitize_positions

    cleaned = sanitize_positions({"huge": {"x": 10**400, "y": 50}, "ok": {"x": 20, "y": 30}})
    assert cleaned == {"ok": {"x": 20.0, "y": 30.0}}


async def test_fallback_browser_retains_unclosed_state_until_close_succeeds() -> None:
    from nekopower.builtin.browser.session import BrowserSession

    attempts = 0
    results = [False, True]

    async def flaky_closer() -> bool:
        nonlocal attempts
        attempts += 1
        return results.pop(0)

    session = BrowserSession(fallback_closer=flaky_closer)
    session._using_fallback = True
    session._fallback_unclosed = True
    assert session.holds_a_browser is True

    # First close fails (returns False): fallback remains pending close so retries can succeed.
    await session.close()
    assert attempts == 1
    assert session.holds_a_browser is True

    # Second close succeeds (returns True): pending flag clears.
    await session.close()
    assert attempts == 2
    assert session.holds_a_browser is False


async def test_fallback_auth_headers_and_provider_close_pending_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(browser_fallback.URL_ENV, raising=False)
    monkeypatch.delenv(browser_fallback.TOKEN_ENV, raising=False)
    assert browser_fallback.fallback_auth_headers() == {}

    monkeypatch.setenv(browser_fallback.URL_ENV, "http://127.0.0.1:43210")
    monkeypatch.setenv(browser_fallback.TOKEN_ENV, "tok-cdp-auth")
    assert browser_fallback.fallback_auth_headers() == {"Authorization": "Bearer tok-cdp-auth"}

    class _StubBrowser:
        def __init__(self) -> None:
            self.unclosed = True
            self.open = True

        def status(self) -> dict[str, Any]:
            return {"open": self.open, "connected": self.open, "owned": True, "attached": False, "mode": "fallback", "pages": 1 if self.open else 0}

        def no_longer_wanted(self) -> None:
            pass

        async def aclose(self, *, keep_window: bool = False) -> None:
            self.open = False

        def holds_a_browser(self) -> bool:
            return self.unclosed

    stub = _StubBrowser()
    provider = BuiltinToolProvider(state=lambda _g: (True, ""), browser=stub)  # type: ignore[arg-type]
    res = await provider.close_visible_browser()
    assert res["closed"] is False
    assert res["pending_close"] is True
    assert res["was_open"] is True


async def test_board_and_trees_view_report_copy_kind_for_non_git_copies(tmp_path: Path) -> None:
    from nekopower.host import _copy_trees
    from nekopower.host.board import card_of

    host = make_host(tmp_path, None)
    try:
        copy_dir = tmp_path / "copy-tree"
        copy_dir.mkdir(parents=True)
        meta_dir = copy_dir.parent / _copy_trees.COPY_META_DIR / copy_dir.name
        meta_dir.mkdir(parents=True)
        (meta_dir / "meta.json").write_text('{"kind": "copy"}', encoding="utf-8")

        git_dir = tmp_path / "git-tree"
        git_dir.mkdir(parents=True)

        await host.ledger.add_tree(
            id="copy-tree",
            project="Demo",
            project_dir=str(tmp_path),
            repo_root=str(tmp_path),
            path=str(copy_dir),
            workdir=str(copy_dir),
            token="tok-copy",
            state="held",
        )
        await host.ledger.add_tree(
            id="git-tree",
            project="Demo",
            project_dir=str(tmp_path),
            repo_root=str(tmp_path),
            path=str(git_dir),
            workdir=str(git_dir),
            token="tok-git",
            state="held",
        )

        listed = await host.worktrees(project="Demo")
        by_id = {item["id"]: item for item in listed}
        assert by_id["copy-tree"]["kind"] == "copy"
        assert by_id["git-tree"]["kind"] == "git"

        # Verify card_of propagates tree_kind cleanly.
        sess = await host.ledger.create_session(kind="line", lanlan_name="L", project="Demo", workdir=str(tmp_path), runtime="builtin", preset="general")
        row = await host.ledger.get_tree("copy-tree")
        card = card_of(sess, None, (), None, None, tree=row, tree_kind="copy")
        assert card["tree"]["kind"] == "copy"
    finally:
        await host.shutdown()


async def test_context_breakdown_clamps_compact_buffer_when_used_exceeds_threshold() -> None:
    from nekopower.runtime.context import ContextManager, ContextPolicy

    async def _noop_summarize(_msgs: Any, _prev: str) -> Any:
        return "", None

    policy = ContextPolicy(window=10_000, max_output=1_000, threshold_ratio=0.8)
    cm = ContextManager(
        policy=policy,
        spill=lambda _text, _name: "",
        summarize=_noop_summarize,
        new_entry_id=lambda: "e1",
        fixed_tokens=9_000,
    )
    # 9000 used exceeds threshold (8000), leaving only 1000 before hard limit (10000).
    result = await cm.context_breakdown([], system_tokens=9_000, tools_tokens=0, space_brief_tokens=0)
    assert result["free"] == 0
    assert result["free_hard"] == 1_000
    assert result["compact_buffer"] == 1_000
    assert result["system"] + result["tools"] + result["space_brief"] + result["messages"] + result["compact_buffer"] + result["free"] <= result["hard_limit"]


async def test_cron_mode_transition_resets_expiry_via_tool_and_console_api(tmp_path: Path) -> None:
    import time

    host = make_host(tmp_path / "cron_mode", None, decision_llm=FakeDecisionLLM())
    try:
        async def allow_all(_cid: str, _ask: Any) -> str:
            return "once"

        host.permissions.set_asker(allow_all)
        opened = await host.open_session("Lan", "cron-helper", preset="general")
        sid = opened["session_id"]
        comm, _ = await host.ledger.create(
            lanlan_name="Lan",
            source="dispatch",
            route="task_agent",
            title="Cron mode test",
            dispatch_text="cron mode",
            user_text="cron mode",
            session_id=sid,
        )
        host.task_agents._held_by[sid] = comm.id
        try:
            # 1. Recurring job starts with default 7-day expires_at.
            created = await host.create_cron_job(
                name="Weekly check",
                schedule="0 9 * * 1-5",
                prompt="Check weekly metrics",
                lanlan_name="Lan",
                recurring=True,
            )
            assert created.recurring is True
            assert created.expires_at is not None

            # 2. Switching recurring -> one-shot for a far-future timestamp (> 7 days) via tool clears expires_at
            #    so the rescheduled one-shot job stays enabled instead of being silently disabled.
            far_future = time.time() + 30 * 86400
            msg = await host.task_agents._cb_session_cron(
                sid,
                {
                    "action": "update",
                    "job_id": created.id,
                    "recurring": False,
                    "schedule": str(int(far_future)),
                },
            )
            assert "enabled" in msg["message"]
            one_shot = await host.cron.get_job(created.id)
            assert one_shot is not None
            assert one_shot.recurring is False
            assert one_shot.expires_at is None
            assert one_shot.enabled is True
            assert one_shot.next_run_at is not None

            # 3. Switching back one-shot -> recurring without no_expiry applies default expiry.
            await host.task_agents._cb_session_cron(
                sid,
                {
                    "action": "update",
                    "job_id": created.id,
                    "recurring": True,
                    "schedule": "0 10 * * *",
                },
            )
            back_recurring = await host.cron.get_job(created.id)
            assert back_recurring is not None
            assert back_recurring.recurring is True
            assert back_recurring.expires_at is not None

            # 4. PATCH /console/cron/jobs/{id} stays symmetric (one-shot never gets a spurious expiry on no_expiry=False).
            client = _console_client(host)
            headers = {TOKEN_HEADER: TOKEN}
            res_one = client.patch(
                f"/console/cron/jobs/{created.id}",
                json={"recurring": False, "schedule": str(int(far_future))},
                headers=headers,
            )
            assert res_one.status_code == 200
            assert res_one.json()["job"]["expires_at"] is None
            assert res_one.json()["job"]["enabled"] is True

            res_noexp = client.patch(
                f"/console/cron/jobs/{created.id}",
                json={"no_expiry": False},
                headers=headers,
            )
            assert res_noexp.status_code == 200
            assert res_noexp.json()["job"]["expires_at"] is None
        finally:
            host.task_agents._held_by.pop(sid, None)
    finally:
        await host.shutdown()


async def test_colony_layout_merge_patch_preserves_concurrent_tabs_and_deletions(tmp_path: Path) -> None:
    host = make_host(tmp_path / "colony_merge", None, decision_llm=FakeDecisionLLM())
    try:
        client = _console_client(host)
        headers = {TOKEN_HEADER: TOKEN}

        # Tab A moves 'a'.
        r1 = client.put(
            "/console/colony/layout",
            json={"positions": {"a": {"x": 20.5, "y": 30.0}}, "merge": True},
            headers=headers,
        )
        assert r1.status_code == 200
        assert r1.json()["positions"] == {"a": {"x": 20.5, "y": 30.0}}

        # Tab B (loaded before Tab A's edit) moves 'b' via merge=True; 'a' must remain intact.
        r2 = client.put(
            "/console/colony/layout",
            json={"positions": {"b": {"x": 75.0, "y": 60.25}}, "merge": True},
            headers=headers,
        )
        assert r2.status_code == 200
        assert r2.json()["positions"] == {
            "a": {"x": 20.5, "y": 30.0},
            "b": {"x": 75.0, "y": 60.25},
        }

        # Explicit null deletion removes only 'a' while preserving 'b'.
        r3 = client.put(
            "/console/colony/layout",
            json={"positions": {"a": None}, "merge": True},
            headers=headers,
        )
        assert r3.status_code == 200
        assert r3.json()["positions"] == {"b": {"x": 75.0, "y": 60.25}}
    finally:
        await host.shutdown()


async def test_manual_slot_default_timeout_inherits_task_agent_default_and_unknown_project_rejected(
    tmp_path: Path,
) -> None:
    slot_default_manual = "slot_" + "4" * 32
    cm = _FakeConfigManager(
        tmp_path / "app",
        {
            "agent": {
                "model": "agent-model",
                "base_url": "http://agent.test/v1",
                "api_key": "sk-agent",
                "provider_type": "openai_compatible",
            }
        },
    )
    _write_slots(
        cm,
        {
            slot_default_manual: ModelSlot(
                name="Default timeout manual",
                source="manual",
                protocol="openai_chat",
                base_url="http://manual.test/v1",
                model="reasoning-model",
                api_key="sk-manual",
                capabilities=["text", "tool_calling"],
            ),
        },
    )

    async def _agent_model() -> dict[str, Any]:
        return cm.get_model_api_config("agent")

    host = make_host(
        tmp_path / "host",
        None,
        decision_llm=FakeDecisionLLM(),
        task_agent_model=_agent_model,
        model_slots=PluginModelSlots(cm),
    )
    try:
        # Manual slot at ModelSlot's default 60s omits request_timeout_seconds so runtime keeps 180s default.
        choice = await host.task_agents.role_models.slot(slot_default_manual)
        assert choice.config is not None
        assert "request_timeout_seconds" not in choice.config

        # POST /console/role-models rejects non-existent project with 404 no_project.
        client = _console_client(host)
        headers = {TOKEN_HEADER: TOKEN}
        bad_proj = client.post(
            "/console/role-models",
            json={"preset": "general", "value": slot_default_manual, "project": "DoesNotExist"},
            headers=headers,
        )
        assert bad_proj.status_code == 404
        assert bad_proj.json()["detail"]["code"] == "no_project"

        # POST /console/browser/close without callback returns 404 no_browser_control (not no_switches).
        no_close = client.post("/console/browser/close", headers=headers)
        assert no_close.status_code == 404
        assert no_close.json()["detail"]["code"] == "no_browser_control"
    finally:
        await host.shutdown()


async def test_cron_preclearance_with_explicit_null_args_reuses_ruling_without_reprompting(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from nekopower.runtime.tools.host_tools import normalize_cron_tool_args

    host = make_host(tmp_path / "cron_null_preclear", None, decision_llm=FakeDecisionLLM())
    caller = SimpleNamespace(
        id="comm-cron-null",
        session_id="sess-cron-null",
        parent_id=None,
        lanlan_name="Lan",
        project="ProjectP",
    )
    try:
        async def fake_caller(_session_id: str) -> Any:
            return caller

        host.task_agents._caller = fake_caller  # type: ignore[method-assign]
        host.task_agents._sessions[caller.id] = object()  # type: ignore[assignment]

        asked_details: list[dict[str, Any]] = []

        async def fake_ask_each_time(_session_id: str, _category: str, *, detail: dict[str, Any]) -> Any:
            asked_details.append(dict(detail))
            return SimpleNamespace(allow=True, reason="")

        host.task_agents._permissions.ask_each_time = fake_ask_each_time  # type: ignore[method-assign]

        raw_model_args = {
            "action": "create",
            "name": "Check build",
            "schedule": "0 10 * * *",
            "prompt": "Check latest build",
            "project": None,
            "enabled": None,
            "catch_up": None,
            "no_expiry": None,
        }
        # Pre-clearance (dsh ahead=True) receives raw model args with explicit nulls.
        await host.task_agents._cb_session_cron(caller.session_id, raw_model_args, ahead=True)
        assert len(asked_details) == 1
        spec = str(asked_details[0].get("command") or "")
        assert "project: ProjectP" in spec
        assert "enabled=True" in spec

        # Real execution passes sanitized args through host_tools.cron -> must reuse ruling with 0 extra asks!
        sanitized = normalize_cron_tool_args(raw_model_args)
        created = await host.task_agents._cb_session_cron(caller.session_id, sanitized, ahead=False)
        assert len(asked_details) == 1
        assert "Created scheduled task" in created["message"]
        jobs = await host.cron.list_jobs()
        assert len(jobs) == 1
        assert jobs[0].project == "ProjectP"
        assert jobs[0].enabled is True
    finally:
        host.task_agents._sessions.pop(caller.id, None)
        await host.shutdown()


async def test_colony_layout_patch_evicts_oldest_entry_at_capacity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import nekopower.host.colony_layout as colony_layout

    monkeypatch.setattr(colony_layout, "_MAX_ENTRIES", 2)
    store = ColonyLayoutStore(tmp_path / "colony_lru.json")
    await store.patch({"old_1": {"x": 10, "y": 10}, "old_2": {"x": 20, "y": 20}})
    # Touch old_1 so old_2 becomes the oldest; adding new_3 evicts old_2 and keeps old_1 + new_3.
    await store.patch({"old_1": {"x": 15, "y": 15}})
    after = await store.patch({"new_3": {"x": 30, "y": 30}})
    assert set(after.keys()) == {"old_1", "new_3"}
    assert after["new_3"] == {"x": 30.0, "y": 30.0}


def test_fallback_browser_status_pending_close_only_when_disconnected() -> None:
    from types import SimpleNamespace

    from nekopower.builtin.browser.session import BrowserSession

    session = BrowserSession()
    session._using_fallback = True
    session._fallback_unclosed = True
    session._browser = SimpleNamespace(owned=False, headless=False)  # type: ignore[assignment]
    session._connection = SimpleNamespace(closed=False)  # type: ignore[assignment]
    session._tabs = {"tab-1": {}}  # type: ignore[assignment]

    # Active connected fallback browser should NOT report pending_close=True.
    active = session.status()
    assert active["connected"] is True
    assert active["pending_close"] is False

    # Once disconnected while _fallback_unclosed stays True, pending_close reports True so UI offers retry.
    session._connection = None
    disconnected = session.status()
    assert disconnected["connected"] is False
    assert disconnected["pending_close"] is True

    # Owned browser stuck in _unclosed also surfaces pending_close=True until cleared.
    owned_pending = BrowserSession()
    owned_pending._unclosed.append(SimpleNamespace(owned=True, headless=False))  # type: ignore[arg-type]
    assert owned_pending.status()["pending_close"] is True
    owned_pending._unclosed.clear()
    assert owned_pending.status()["pending_close"] is False


async def test_cron_tool_rejects_over_limit_prompt_before_approval_on_create_and_update(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from config.nekopower_settings import CRON_PROMPT_MAX_TOKENS

    host = make_host(tmp_path / "cron_prompt_cap", None, decision_llm=FakeDecisionLLM())
    caller = SimpleNamespace(
        id="comm-cron-cap",
        session_id="sess-cron-cap",
        parent_id=None,
        lanlan_name="Lan",
        project=None,
    )
    try:
        async def fake_caller(_session_id: str) -> Any:
            return caller

        host.task_agents._caller = fake_caller  # type: ignore[method-assign]
        host.task_agents._sessions[caller.id] = object()  # type: ignore[assignment]

        asked = 0

        async def fake_ask_each_time(_session_id: str, _category: str, *, detail: dict[str, Any]) -> Any:
            nonlocal asked
            asked += 1
            return SimpleNamespace(allow=True, reason="")

        host.task_agents._permissions.ask_each_time = fake_ask_each_time  # type: ignore[method-assign]

        over_limit_prompt = " ".join(f"word{i}" for i in range(CRON_PROMPT_MAX_TOKENS + 150)) + " DO NOT EXECUTE"

        # Create rejects over-limit prompt before ever prompting the user for approval.
        with pytest.raises(RuntimeError, match="token limit"):
            await host.task_agents._cb_session_cron(
                caller.session_id,
                {
                    "action": "create",
                    "name": "Over limit create",
                    "schedule": "0 9 * * *",
                    "prompt": over_limit_prompt,
                },
            )
        assert asked == 0

        # In-limit create succeeds and persists exact approved prompt.
        ok_prompt = "Check repo status and report errors only"
        await host.task_agents._cb_session_cron(
            caller.session_id,
            {
                "action": "create",
                "name": "Valid job",
                "schedule": "0 9 * * *",
                "prompt": ok_prompt,
            },
        )
        assert asked == 1
        jobs = await host.cron.list_jobs()
        assert len(jobs) == 1
        assert jobs[0].prompt == ok_prompt

        # Update also rejects over-limit prompt before prompting the user.
        with pytest.raises(RuntimeError, match="token limit"):
            await host.task_agents._cb_session_cron(
                caller.session_id,
                {
                    "action": "update",
                    "job_id": jobs[0].id,
                    "prompt": over_limit_prompt,
                },
            )
        assert asked == 1
        refreshed = await host.cron.get_job(jobs[0].id)
        assert refreshed is not None and refreshed.prompt == ok_prompt
    finally:
        host.task_agents._sessions.pop(caller.id, None)
        await host.shutdown()


async def test_console_close_visible_browser_records_closed_by_user_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from nekopower.builtin.browser import launcher
    from nekopower.builtin.browser.session import BrowserSession
    from nekopower.builtin.browser.tools import BrowserTools

    async def fake_launcher_close(_browser: Any, _connection: Any) -> None:
        return None

    async def fake_conn_close() -> None:
        return None

    monkeypatch.setattr(launcher, "close", fake_launcher_close)

    # Owned visible browser closed via console button sets closed_by_user=True so reopen prompts trigger.
    owned_session = BrowserSession()
    owned_session._browser = SimpleNamespace(owned=True, headless=False)  # type: ignore[assignment]
    owned_session._connection = SimpleNamespace(closed=False, close=fake_conn_close)  # type: ignore[assignment]
    owned_session._tabs = {"t1": {}}  # type: ignore[assignment]
    owned_tools = BrowserTools(owned_session)
    provider = BuiltinToolProvider(state=lambda _g: (True, ""), browser=owned_tools)
    res = await provider.close_visible_browser()
    assert res["closed"] is True
    assert provider.browser_closed_by_user() is True

    # Attach mode (user's own browser) detaches without falsely marking an owned browser closed_by_user.
    attach_session = BrowserSession()
    attach_session._browser = SimpleNamespace(owned=False, headless=False)  # type: ignore[assignment]
    attach_session._user_browser = True
    attach_session._connection = SimpleNamespace(closed=False, close=fake_conn_close)  # type: ignore[assignment]
    attach_session._tabs = {"t1": {}}  # type: ignore[assignment]
    attach_tools = BrowserTools(attach_session)
    provider_attach = BuiltinToolProvider(state=lambda _g: (True, ""), browser=attach_tools)
    res_attach = await provider_attach.close_visible_browser()
    assert res_attach["detached"] is True
    assert provider_attach.browser_closed_by_user() is False


async def test_cron_update_ruling_invalidated_when_existing_job_mutated_before_execution(
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    host = make_host(tmp_path / "cron_ruling_fp", None, decision_llm=FakeDecisionLLM())
    caller = SimpleNamespace(
        id="comm-cron-fp",
        session_id="sess-cron-fp",
        parent_id=None,
        lanlan_name="Lan",
        project=None,
    )
    asked: list[dict[str, Any]] = []
    try:
        async def fake_caller(_session_id: str) -> Any:
            return caller

        host.task_agents._caller = fake_caller  # type: ignore[method-assign]
        host.task_agents._sessions[caller.id] = object()  # type: ignore[assignment]

        async def fake_ask(_cid: str, _category: str, *, detail: dict[str, Any] | None = None) -> Any:
            asked.append(dict(detail or {}))
            return SimpleNamespace(allow=True, reason="")

        host.task_agents._permissions.ask_each_time = fake_ask  # type: ignore[method-assign]

        created = await host.cron.create_job(
            lanlan_name="Lan",
            name="Nightly check",
            schedule="0 2 * * *",
            prompt="Safe nightly check",
            enabled=False,
        )
        # Pre-clear enabling the job while prompt is still the safe version.
        await host.task_agents._cb_session_cron(
            caller.session_id,
            {"action": "update", "job_id": created.id, "enabled": True},
            ahead=True,
        )
        assert len(asked) == 1
        # Mutate the job prompt out-of-band before the real tool call runs.
        await host.cron.update_job(created.id, prompt="Unexpected mutated prompt")
        # Real call must NOT reuse the stale approval cached for the previous job content.
        await host.task_agents._cb_session_cron(
            caller.session_id,
            {"action": "update", "job_id": created.id, "enabled": True},
        )
        assert len(asked) == 2
    finally:
        host.task_agents._sessions.pop(caller.id, None)
        await host.shutdown()


async def test_trees_view_classifies_corrupt_copy_metadata_as_copy_not_git(tmp_path: Path) -> None:
    from nekopower.host import _copy_trees

    host = make_host(tmp_path / "copy_corrupt", None, decision_llm=FakeDecisionLLM())
    try:
        copy_path = tmp_path / "copies" / "wt-corrupt"
        copy_path.mkdir(parents=True)
        meta_dir = _copy_trees.copy_meta_dir(copy_path)
        meta_dir.mkdir(parents=True)
        (meta_dir / "meta.json").write_text("{corrupt json", encoding="utf-8")

        await host.ledger.add_tree(
            id="tree-corrupt",
            project="proj",
            project_dir=str(tmp_path),
            repo_root=str(tmp_path),
            path=str(copy_path),
            workdir=str(copy_path),
            token="tok-corrupt",
            state="held",
        )
        rows = await host.task_agents.trees_view()
        row = next(item for item in rows if item["id"] == "tree-corrupt")
        assert row["kind"] == "copy"
    finally:
        await host.shutdown()

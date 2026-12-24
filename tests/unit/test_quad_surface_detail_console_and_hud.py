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

"""Unit tests for Console detail APIs, deep-link whitelist, and HUD incremental push."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx2 as httpx
import pytest
from fastapi import FastAPI
from PIL import Image

from app.agent_server.api_console import TOKEN_HEADER, build_console_router
from app.agent_server.nekopower_mount import HudTasks, hud_task
from nekopower.host.commission_archive import write_diff_snapshot_sync
from nekopower.host.service import NekoPowerHost


def _png_bytes(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (8, 8), color=color).save(buf, format="PNG")
    return buf.getvalue()


async def _make_console_app(tmp_path: Path, token: str = "tok-123") -> tuple[NekoPowerHost, FastAPI]:
    host = NekoPowerHost(root=tmp_path / "nekopower")
    await host.ledger.open()

    async def get_host() -> NekoPowerHost:
        return host

    app = FastAPI()
    app.include_router(build_console_router(get_host, lambda: token))
    return host, app


async def test_console_commission_detail_events_diff_plan_and_artifacts(tmp_path: Path) -> None:
    token = "secret-csrf"
    headers = {TOKEN_HEADER: token}
    host, app = await _make_console_app(tmp_path, token=token)
    try:
        session_dir = tmp_path / "nekopower" / "task_agents" / "sessions" / "sess_01"
        outputs_dir = session_dir / "outputs"
        outputs_dir.mkdir(parents=True)

        # Create a session and commission.
        session = await host.ledger.create_session(
            name="coder-1",
            lanlan_name="Xiao8",
            kind="line",
            project="demo-app",
            workdir=str(tmp_path / "work"),
            session_dir=str(session_dir),
            preset="coder",
            seat="tree",
        )
        comm, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Implement feature X",
            dispatch_text="Build feature X",
            user_text="Please build feature X",
            source="dispatch",
            route="task_agent",
            project="demo-app",
            workdir=str(tmp_path / "work"),
            session_dir=str(session_dir),
            session_id=session.id,
            lang="en",
        )
        await host.ledger.transition(comm.id, "working")
        await host.ledger.add_usage(
            commission_id=comm.id,
            session_id=session.id,
            requests=1,
            tokens_in=120,
            tokens_out=45,
            cache_read=30,
            cache_write=15,
        )

        # Record events and landed files.
        await host.ledger.append_events(
            comm.id,
            [
                ("tool_start", {"tool_name": "read", "args": {"path": "a.py"}}),
                ("tool_end", {"tool_name": "read", "is_error": False}),
                ("landed", {"files": [{"path": "src/a.py", "status": "modified", "added": 5, "deleted": 1}]}),
            ],
        )

        # Write diff snapshot into <session_dir>/outputs/.
        saved_diff = write_diff_snapshot_sync(
            session_dir,
            comm.id,
            [
                {
                    "path": "src/a.py",
                    "status": "M",
                    "additions": 5,
                    "deletions": 1,
                    "binary": False,
                    "size_bytes": 120,
                    "patch": "@@ -1 +1 @@\n-old\n+new\n",
                }
            ],
        )
        assert saved_diff is not None
        await host.ledger.save_commission_diff_relpath(comm.id, saved_diff[0])
        await host.ledger.save_commission_plan_copy(comm.id, "# Plan\n1. Edit a.py\n2. Run tests\n", approved=True)

        # Create one valid PNG inside outputs/ and one escaped PNG outside allowed_roots.
        png_data = _png_bytes()
        valid_img = outputs_dir / "result.png"
        valid_img.write_bytes(png_data)
        escaped_img = tmp_path / "outside.png"
        escaped_img.write_bytes(png_data)
        sha = hashlib.sha256(png_data).hexdigest()

        await host.ledger.transition(
            comm.id,
            "done",
            reason="done",
            result_summary="Short summary",
            archive_full_result="Full untruncated report body\nwith multiple lines.",
            archive_artifacts=[
                {
                    "path": str(valid_img),
                    "mime": "image/png",
                    "alt": "Result preview",
                    "filename": "result.png",
                    "size_bytes": len(png_data),
                    "sha256": sha,
                    "width": 8,
                    "height": 8,
                },
                {
                    "path": str(escaped_img),
                    "mime": "image/png",
                    "alt": "Escaped file",
                    "filename": "outside.png",
                    "size_bytes": len(png_data),
                    "sha256": sha,
                    "width": 8,
                    "height": 8,
                },
            ],
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 0) CSRF required.
            unauth = await client.get(f"/console/commissions/{comm.id}")
            assert unauth.status_code == 403

            # 1) Detail endpoint.
            res = await client.get(f"/console/commissions/{comm.id}", headers=headers)
            assert res.status_code == 200
            detail = res.json()
            assert detail["success"] is True
            assert detail["id"] == comm.id
            assert detail["full_result"] == "Full untruncated report body\nwith multiple lines."
            assert detail["full_result_truncated"] is False
            assert detail["has_plan"] is True
            assert detail["has_diff"] is True
            assert detail["artifact_count"] == 2
            assert len(detail["landed_files"]) == 1
            assert detail["parent_id"] is None
            assert detail["plugin_id"] is None
            assert detail["entry_id"] is None
            usage = detail["usage"]
            assert usage["requests"] == 1
            assert usage["input"] == 120 and usage["tokens_in"] == 120
            assert usage["output"] == 45 and usage["tokens_out"] == 45
            assert usage["cache_read"] == 30 and usage["tokens_cache_read"] == 30
            assert usage["cache_write"] == 15 and usage["tokens_cache_write"] == 15
            assert usage["tokens"] == 210
            assert (await client.get("/console/commissions/missing", headers=headers)).status_code == 404

            # 1b) Plugin / child commission detail carries plugin_id, entry_id, and parent_id.
            plugin_comm, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="Run weather plugin",
                dispatch_text="Check weather",
                user_text="Check weather",
                source="task_agent",
                route="plugin",
                parent_id=comm.id,
                plugin_id="weather_plugin",
                entry_id="forecast",
            )
            plugin_detail = (await client.get(f"/console/commissions/{plugin_comm.id}", headers=headers)).json()
            assert plugin_detail["parent_id"] == comm.id
            assert plugin_detail["plugin_id"] == "weather_plugin"
            assert plugin_detail["entry_id"] == "forecast"

            # 2) Events pagination directly from Ledger.events.
            expected_events = await host.ledger.events(comm.id, after=0, limit=100)
            ev1 = (await client.get(f"/console/commissions/{comm.id}/events?after=0&limit=2", headers=headers)).json()
            assert ev1["success"] is True
            assert len(ev1["items"]) == 2
            assert ev1["has_more"] is True
            assert ev1["next_after"] == ev1["items"][-1]["seq"]
            ev2 = (
                await client.get(
                    f"/console/commissions/{comm.id}/events?after={ev1['next_after']}&limit=10", headers=headers
                )
            ).json()
            assert ev2["success"] is True
            assert ev2["has_more"] is False
            assert len(ev2["items"]) >= 1
            assert all(item["seq"] > ev1["next_after"] for item in ev2["items"])
            combined_events = ev1["items"] + ev2["items"]
            assert [(item["seq"], item["kind"], item["payload"]) for item in combined_events] == [
                (ev.seq, ev.type, ev.payload) for ev in expected_events
            ]

            # 3) Diff list, file patch, and path traversal guard.
            diff_list = (await client.get(f"/console/commissions/{comm.id}/diff", headers=headers)).json()
            assert diff_list["available"] is True
            assert diff_list["files"][0]["path"] == "src/a.py"

            diff_file = (
                await client.get(f"/console/commissions/{comm.id}/diff", params={"file": "src/a.py"}, headers=headers)
            ).json()
            assert diff_file["path"] == "src/a.py"
            assert "+new" in diff_file["patch"]

            bad_diff = await client.get(
                f"/console/commissions/{comm.id}/diff", params={"file": "../secret.py"}, headers=headers
            )
            assert bad_diff.status_code == 400
            missing_diff = await client.get(
                f"/console/commissions/{comm.id}/diff", params={"file": "src/missing.py"}, headers=headers
            )
            assert missing_diff.status_code == 404

            # 4) Plan endpoint.
            plan_res = (await client.get(f"/console/commissions/{comm.id}/plan", headers=headers)).json()
            assert plan_res["available"] is True
            assert "Edit a.py" in plan_res["content"]
            assert plan_res["approved_at"] is not None

            # 5) Artifacts list & content with explicit allowed_roots containment.
            arts = (await client.get(f"/console/commissions/{comm.id}/artifacts", headers=headers)).json()
            assert len(arts["items"]) == 2
            valid_item, escaped_item = arts["items"][0], arts["items"][1]
            assert valid_item["exists"] is True
            assert escaped_item["exists"] is False

            content_res = await client.get(valid_item["preview_url"], headers=headers)
            assert content_res.status_code == 200
            assert content_res.headers["content-type"].startswith("image/png")
            assert content_res.headers["x-content-type-options"] == "nosniff"
            assert content_res.content == png_data

            # Escaped artifact outside allowed_roots is rejected (404).
            esc_res = await client.get(escaped_item["preview_url"], headers=headers)
            assert esc_res.status_code == 404

            # Deleted local file gracefully reports exists=False and 404 on content.
            valid_img.unlink()
            arts_after = (await client.get(f"/console/commissions/{comm.id}/artifacts", headers=headers)).json()
            assert arts_after["items"][0]["exists"] is False
            assert (await client.get(valid_item["preview_url"], headers=headers)).status_code == 404
    finally:
        await host.shutdown()


async def test_console_artifact_non_ascii_filename_and_omitted_diff_budget_flag(tmp_path: Path) -> None:
    token = "tok-utf8"
    headers = {TOKEN_HEADER: token}
    host, app = await _make_console_app(tmp_path, token=token)
    try:
        session_dir = tmp_path / "nekopower" / "task_agents" / "sessions" / "sess_utf8"
        outputs_dir = session_dir / "outputs"
        outputs_dir.mkdir(parents=True)

        session = await host.ledger.create_session(
            name="coder-utf8",
            lanlan_name="Xiao8",
            kind="line",
            project="demo",
            workdir=str(tmp_path / "work"),
            session_dir=str(session_dir),
            preset="coder",
            seat="tree",
        )
        comm, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Chinese artifact and budget diff",
            dispatch_text="Check utf8 and budget",
            user_text="Check utf8 and budget",
            source="dispatch",
            route="task_agent",
            project="demo",
            session_dir=str(session_dir),
            session_id=session.id,
        )
        await host.ledger.transition(comm.id, "working")

        # Write diff snapshot with a budget-omitted second file.
        saved_diff = write_diff_snapshot_sync(
            session_dir,
            comm.id,
            [
                {
                    "path": "src/first.py",
                    "status": "M",
                    "additions": 2,
                    "deletions": 0,
                    "binary": False,
                    "size_bytes": 40,
                    "patch": "@@ -1 +1,3 @@\n+line1\n+line2\n",
                },
                {
                    "path": "src/omitted.py",
                    "status": "M",
                    "additions": 8,
                    "deletions": 2,
                    "binary": False,
                    "size_bytes": 240,
                    "patch": "",
                    "truncated": True,
                    "omitted_by_budget": True,
                },
            ],
        )
        assert saved_diff is not None
        await host.ledger.save_commission_diff_relpath(comm.id, saved_diff[0])

        # Create a PNG with a Chinese filename.
        png_data = _png_bytes((20, 180, 90))
        cn_img = outputs_dir / "\u7ed3\u679c.png"
        cn_img.write_bytes(png_data)
        await host.ledger.transition(
            comm.id,
            "done",
            reason="done",
            result_summary="Done",
            archive_full_result="Done",
            archive_artifacts=[
                {
                    "path": str(cn_img),
                    "mime": "image/png",
                    "alt": "Chinese result preview",
                    "filename": "\u7ed3\u679c.png",
                    "size_bytes": len(png_data),
                    "sha256": hashlib.sha256(png_data).hexdigest(),
                    "width": 8,
                    "height": 8,
                }
            ],
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            # 1) Non-ASCII artifact filename encodes safely in Latin-1 Content-Disposition with RFC 5987 filename*.
            arts = (await client.get(f"/console/commissions/{comm.id}/artifacts", headers=headers)).json()
            assert len(arts["items"]) == 1
            res = await client.get(arts["items"][0]["preview_url"], headers=headers)
            assert res.status_code == 200
            assert res.content == png_data
            cd = res.headers["content-disposition"]
            assert cd.isascii()
            assert 'filename="image.png"' in cd
            assert "filename*=UTF-8''%E7%BB%93%E6%9E%9C.png" in cd

            # Non-ASCII artifact_id must be rejected with 400.
            bad_art = await client.get(
                f"/console/commissions/{comm.id}/artifacts/%E7%BB%93%E6%9E%9C/content",
                headers=headers,
            )
            assert bad_art.status_code == 400

            # 2) Budget-omitted file reports truncated=True and omitted_by_budget=True on single-file diff endpoint.
            diff_list = (await client.get(f"/console/commissions/{comm.id}/diff", headers=headers)).json()
            assert diff_list["available"] is True
            assert diff_list["truncated"] is True

            omitted_res = (
                await client.get(
                    f"/console/commissions/{comm.id}/diff",
                    params={"file": "src/omitted.py"},
                    headers=headers,
                )
            ).json()
            assert omitted_res["path"] == "src/omitted.py"
            assert omitted_res["patch"] == ""
            assert omitted_res["truncated"] is True
            assert omitted_res["omitted_by_budget"] is True
    finally:
        await host.shutdown()


async def test_console_plan_falls_back_to_waiting_user_question_and_default_member_diff_reason(tmp_path: Path) -> None:
    token = "tok-plan"
    headers = {TOKEN_HEADER: token}
    host, app = await _make_console_app(tmp_path, token=token)
    try:
        session = await host.ledger.create_session(
            name="default-member",
            lanlan_name="Xiao8",
            kind="line",
            project="demo",
            workdir=str(tmp_path / "work"),
            seat="",
        )
        comm, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Plan work",
            dispatch_text="Plan it",
            user_text="Plan it",
            source="dispatch",
            route="task_agent",
            project="demo",
            session_id=session.id,
        )
        await host.ledger.transition(comm.id, "working")
        await host.ledger.transition(
            comm.id,
            "waiting_user",
            pending_question=json.dumps({"kind": "questions", "plan_approval": True, "plan_text": "# Live Plan\n1. A\n"}),
        )

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            plan = (await client.get(f"/console/commissions/{comm.id}/plan", headers=headers)).json()
            assert plan["available"] is True
            assert plan["content"] == "# Live Plan\n1. A\n"
            assert plan["approved_at"] is None

            # Pending plan-approval text takes precedence over a stale archived plan (e.g. failed archive update on revision).
            await host.ledger.save_commission_plan_copy(comm.id, "# Archived Plan A\n1. Old\n", approved=True)
            live_over_stale = (await client.get(f"/console/commissions/{comm.id}/plan", headers=headers)).json()
            assert live_over_stale["available"] is True
            assert live_over_stale["content"] == "# Live Plan\n1. A\n"
            assert live_over_stale["truncated"] is False
            assert live_over_stale["approved_at"] is None

            # Oversized pending plan-approval text still enforces COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES.
            from config.nekopower_settings import COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES

            oversized_live = "# Revised Plan B\n" + ("x" * (COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES + 256))
            await host.ledger.transition(comm.id, "working")
            await host.ledger.transition(
                comm.id,
                "waiting_user",
                pending_question=json.dumps({"kind": "questions", "plan_approval": True, "plan_text": oversized_live}),
            )
            bounded_live = (await client.get(f"/console/commissions/{comm.id}/plan", headers=headers)).json()
            assert bounded_live["available"] is True
            assert bounded_live["truncated"] is True
            assert bounded_live["approved_at"] is None
            assert len(bounded_live["content"].encode("utf-8")) <= COMMISSION_ARCHIVE_PLAN_COPY_MAX_BYTES
            assert bounded_live["content"].startswith("# Revised Plan B\n")

            # Non-plan-approval questions and non-waiting states fall back to the archived plan.
            await host.ledger.transition(comm.id, "working")
            await host.ledger.transition(
                comm.id,
                "waiting_user",
                pending_question=json.dumps({"kind": "questions", "plan_approval": False, "plan_text": "ignored"}),
            )
            archived_during_other_q = (await client.get(f"/console/commissions/{comm.id}/plan", headers=headers)).json()
            assert archived_during_other_q["available"] is True
            assert archived_during_other_q["content"] == "# Archived Plan A\n1. Old\n"
            assert archived_during_other_q["approved_at"] is not None

            await host.ledger.transition(comm.id, "working")
            archived_working = (await client.get(f"/console/commissions/{comm.id}/plan", headers=headers)).json()
            assert archived_working["available"] is True
            assert archived_working["content"] == "# Archived Plan A\n1. Old\n"
            assert archived_working["approved_at"] is not None

            diff = (await client.get(f"/console/commissions/{comm.id}/diff", headers=headers)).json()
            assert diff["available"] is False
            assert diff["reason"] == "no_worktree_baseline"

            # Tree-seat commissions distinguish pending_landing, snapshot_missing, and no_changes.
            tree_session = await host.ledger.create_session(
                name="tree-member",
                lanlan_name="Xiao8",
                kind="line",
                project="demo",
                workdir=str(tmp_path / "work"),
                seat="tree",
            )
            c_held, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="Held tree work",
                dispatch_text="Hold",
                user_text="Hold",
                source="dispatch",
                route="task_agent",
                project="demo",
                session_id=tree_session.id,
            )
            await host.ledger.transition(c_held.id, "working")
            await host.ledger.transition(c_held.id, "blocked", reason="waiting user")
            await host.ledger.add_tree(
                id="wt-held-1",
                project="demo",
                project_dir=str(tmp_path / "work"),
                path=str(tmp_path / "wt1"),
                workdir=str(tmp_path / "wt1"),
                session_id=tree_session.id,
                commission_id=c_held.id,
                state="held",
            )
            d_held = (await client.get(f"/console/commissions/{c_held.id}/diff", headers=headers)).json()
            assert d_held["available"] is False
            assert d_held["reason"] == "pending_landing"

            c_missing, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="Landed without snapshot",
                dispatch_text="Land",
                user_text="Land",
                source="dispatch",
                route="task_agent",
                project="demo",
                session_id=tree_session.id,
            )
            await host.ledger.transition(c_missing.id, "working")
            await host.ledger.append_event(
                c_missing.id,
                "landed",
                {"files": [{"path": "src/a.py", "status": "modified", "added": 1, "deleted": 0}]},
            )
            await host.ledger.transition(c_missing.id, "done", reason="done")
            d_missing = (await client.get(f"/console/commissions/{c_missing.id}/diff", headers=headers)).json()
            assert d_missing["available"] is False
            assert d_missing["reason"] == "snapshot_missing"

            c_empty, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="No file edits",
                dispatch_text="Inspect",
                user_text="Inspect",
                source="dispatch",
                route="task_agent",
                project="demo",
                session_id=tree_session.id,
            )
            await host.ledger.transition(c_empty.id, "working")
            await host.ledger.transition(c_empty.id, "done", reason="done")
            d_empty = (await client.get(f"/console/commissions/{c_empty.id}/diff", headers=headers)).json()
            assert d_empty["available"] is False
            assert d_empty["reason"] == "no_changes"

            # Moved data folder: recorded session_dir no longer exists, snapshot lives under current host.paths.
            old_dir = tmp_path / "removed_old_root" / "sessions" / "sess_moved"
            moved_session = await host.ledger.create_session(
                name="moved-member",
                lanlan_name="Xiao8",
                kind="line",
                project="demo",
                workdir=str(tmp_path / "work"),
                session_dir=str(old_dir),
                seat="tree",
            )
            c_moved, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="Moved data root diff",
                dispatch_text="Move",
                user_text="Move",
                source="dispatch",
                route="task_agent",
                project="demo",
                session_dir=str(old_dir),
                session_id=moved_session.id,
            )
            await host.ledger.transition(c_moved.id, "working")
            current_session_dir = host.paths.session_dir(moved_session.id, moved_session.project)
            current_session_dir.mkdir(parents=True, exist_ok=True)
            moved_saved = write_diff_snapshot_sync(
                current_session_dir,
                c_moved.id,
                [
                    {
                        "path": "src/moved.py",
                        "status": "M",
                        "additions": 1,
                        "deletions": 0,
                        "binary": False,
                        "size_bytes": 24,
                        "patch": "@@ -1 +1,2 @@\n+moved_ok\n",
                    }
                ],
            )
            assert moved_saved is not None
            await host.ledger.save_commission_diff_relpath(c_moved.id, moved_saved[0])
            await host.ledger.transition(c_moved.id, "done", reason="done")

            d_moved = (await client.get(f"/console/commissions/{c_moved.id}/diff", headers=headers)).json()
            assert d_moved["available"] is True
            assert [f["path"] for f in d_moved["files"]] == ["src/moved.py"]
            d_moved_file = (
                await client.get(
                    f"/console/commissions/{c_moved.id}/diff",
                    params={"file": "src/moved.py"},
                    headers=headers,
                )
            ).json()
            assert "+moved_ok" in d_moved_file["patch"]

            # Silent and child commissions still archive validated media artifacts for Console detail view.
            silent_dir = tmp_path / "nekopower" / "task_agents" / "sessions" / "sess_silent"
            silent_outputs = silent_dir / "outputs"
            silent_outputs.mkdir(parents=True)
            silent_png = _png_bytes((200, 80, 40))
            (silent_outputs / "silent_chart.png").write_bytes(silent_png)
            c_silent, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="Silent chart job",
                dispatch_text="Generate chart silently",
                user_text="Generate chart silently",
                source="dispatch",
                route="task_agent",
                delivery="silent",
                session_dir=str(silent_dir),
            )
            await host.ledger.transition(c_silent.id, "working")
            ended_silent = await host.task_agents._end(
                c_silent.id,
                "done",
                reason="done",
                text="Silent report finished.",
                report_artifacts=["outputs/silent_chart.png"],
            )
            assert ended_silent is True
            # Silent commission writes no outbox report, yet archives the image for Console endpoints.
            assert await host.ledger.outbox_pending() == []
            silent_arts = (await client.get(f"/console/commissions/{c_silent.id}/artifacts", headers=headers)).json()
            assert len(silent_arts["items"]) == 1
            assert silent_arts["items"][0]["name"] == "silent_chart.png"
            assert silent_arts["items"][0]["exists"] is True

            child_dir = tmp_path / "nekopower" / "task_agents" / "sessions" / "sess_child_art"
            (child_dir / "outputs").mkdir(parents=True)
            (child_dir / "outputs" / "child_plot.png").write_bytes(silent_png)
            c_child, _ = await host.ledger.create(
                lanlan_name="Xiao8",
                title="Child plot job",
                dispatch_text="Plot",
                user_text="Plot",
                source="task_agent",
                route="task_agent",
                parent_id=c_silent.id,
                session_dir=str(child_dir),
            )
            await host.ledger.transition(c_child.id, "working")
            ended_child = await host.task_agents._end(
                c_child.id,
                "done",
                reason="done",
                text="Child finished.",
                report_artifacts=["outputs/child_plot.png"],
            )
            assert ended_child is True
            child_arts = (await client.get(f"/console/commissions/{c_child.id}/artifacts", headers=headers)).json()
            assert len(child_arts["items"]) == 1
            assert child_arts["items"][0]["name"] == "child_plot.png"
    finally:
        await host.shutdown()


async def test_agent_router_dashboard_deeplink_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    from main_routers import agent_router

    async def _fake_base() -> str:
        return "http://127.0.0.1:48916"

    monkeypatch.setattr(agent_router, "_resolve_user_plugin_base", _fake_base)
    monkeypatch.delenv("NEKO_BEHIND_PROXY", raising=False)

    app = FastAPI()
    app.include_router(agent_router.router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:48911", follow_redirects=False) as client:
        # Valid commission deep link with tab and loopback opener origin.
        r1 = await client.get(
            "/api/agent/user_plugin/dashboard",
            params={
                "page": "commission",
                "commission": "c_8f3a12",
                "tab": "diff",
                "yui_opener_origin": "http://127.0.0.1:48911",
            },
        )
        assert r1.status_code == 307
        parsed1 = urlparse(r1.headers["location"])
        assert parsed1.path == "/ui/familiars/commissions/c_8f3a12"
        qs1 = parse_qs(parsed1.query)
        assert qs1["tab"] == ["diff"]
        assert qs1["yui_opener_origin"] == ["http://127.0.0.1:48911"]

        # Commission tab must reject FamiliarSpace tabs and fall back to overview.
        r2 = await client.get(
            "/api/agent/user_plugin/dashboard",
            params={"page": "commission", "commission": "c_8f3a12", "tab": "rules"},
        )
        assert urlparse(r2.headers["location"]).path == "/ui/familiars/commissions/c_8f3a12"
        assert parse_qs(urlparse(r2.headers["location"]).query)["tab"] == ["overview"]

        # Traversal and dot-only commission ids are ignored safely (stays at /ui).
        for bad_cid in ("../evil", ".", ".."):
            r3 = await client.get(
                "/api/agent/user_plugin/dashboard",
                params={"page": "commission", "commission": bad_cid},
            )
            assert urlparse(r3.headers["location"]).path == "/ui"

        # Familiar deep link honors its own 6-tab allowlist and drops commission-only tabs / bad projects / dot ids.
        r4 = await client.get(
            "/api/agent/user_plugin/dashboard",
            params={"page": "familiar", "project": "my-app", "familiar": "sess_01", "tab": "rules"},
        )
        parsed4 = urlparse(r4.headers["location"])
        assert parsed4.path == "/ui/familiars/space"
        qs4 = parse_qs(parsed4.query)
        assert qs4 == {"project": ["my-app"], "familiar": ["sess_01"], "tab": ["rules"]}

        for bad_fid in ("bad/id", ".", ".."):
            r5 = await client.get(
                "/api/agent/user_plugin/dashboard",
                params={"page": "familiar", "project": "../escape", "familiar": bad_fid, "tab": "diff"},
            )
            parsed5 = urlparse(r5.headers["location"])
            assert parsed5.path == "/ui/familiars/space"
            assert parse_qs(parsed5.query) == {"tab": ["familiars"]}

        # The knowledge base opens on its own page; what the opener adds to the link comes along.
        knowledge = await client.get(
            "/api/agent/user_plugin/dashboard",
            params={"page": "knowledge", "v": "7", "yui_opener_origin": "http://127.0.0.1:48911", "tab": "diff"},
        )
        parsed_knowledge = urlparse(knowledge.headers["location"])
        assert parsed_knowledge.path == "/ui/knowledge"
        assert parse_qs(parsed_knowledge.query) == {"v": ["7"], "yui_opener_origin": ["http://127.0.0.1:48911"]}

        # Behind reverse proxy uses relative /ui path.
        monkeypatch.setenv("NEKO_BEHIND_PROXY", "1")
        r6 = await client.get(
            "/api/agent/user_plugin/dashboard",
            params={"page": "commission", "commission": "c_proxy", "tab": "plan"},
        )
        assert r6.headers["location"] == "/ui/familiars/commissions/c_proxy?tab=plan"


def test_hud_task_and_sub_questions_commission_ref_and_doing() -> None:
    parent = SimpleNamespace(
        id="c_parent",
        parent_id=None,
        status="working",
        route="task_agent",
        title="Parent job",
        dispatch_text="Do parent job",
        lanlan_name="Xiao8",
        started_at=100.0,
        created_at=99.0,
        ended_at=None,
        updated_at=101.0,
        status_reason="",
        result_summary="",
        session_id="sess_parent",
        project="demo",
        lang="en",
        plugin_id=None,
        entry_id=None,
        question=lambda: None,
    )
    child = SimpleNamespace(
        id="c_child_01",
        parent_id="c_parent",
        status="waiting_user",
        route="task_agent",
        name="tester",
        title="Run regression tests",
        dispatch_text="Run tests",
        lanlan_name="Xiao8",
        started_at=102.0,
        created_at=101.0,
        ended_at=None,
        updated_at=102.0,
        status_reason="",
        result_summary="",
        session_id="sess_child",
        project="demo",
        lang="en",
        plugin_id=None,
        entry_id=None,
        question=lambda: {"kind": "questions", "plan_approval": True, "questions": []},
    )

    hud = HudTasks()
    t1 = hud.update(parent)
    assert t1 is not None
    assert t1["commission_ref"] == {
        "page": "commission",
        "commission": "c_parent",
        "familiar": "sess_parent",
        "project": "demo",
        "tab": "overview",
    }

    # Throttled doing update applies and deduplicates.
    assert hud.doing("c_parent", "pytest · test_auth.py") is not None
    assert hud.get("c_parent")["doing"] == "pytest · test_auth.py"
    assert hud.doing("c_parent", "pytest · test_auth.py") is None

    # Child sub_question carries its own child commission_ref (never parent id).
    t2 = hud.update(child)
    assert t2 is not None
    assert len(t2["sub_questions"]) == 1
    sub = t2["sub_questions"][0]
    assert sub["id"] == "c_child_01"
    assert sub["commission_ref"]["commission"] == "c_child_01"
    assert sub["commission_ref"]["tab"] == "plan"

    # Terminal hud_task populates rule-based outcome_brief without LLM.
    ended_parent = SimpleNamespace(
        **{
            **parent.__dict__,
            "status": "done",
            "ended_at": 120.0,
            "result_summary": "Updated 3 files and all 12 tests passed. Extra notes follow.",
        }
    )
    t3 = hud_task(ended_parent)
    assert t3 is not None
    assert t3["outcome_brief"] == "Updated 3 files and all 12 tests passed."


async def test_task_agent_manager_doing_push_is_throttled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import config.nekopower_settings as np_settings

    monkeypatch.setattr(np_settings, "TASK_AGENT_HUD_DOING_THROTTLE_SECONDS", 1.0)
    seen: list[tuple[str, str]] = []
    now = [100.0]
    scheduled: list[tuple[float, Any, SimpleNamespace]] = []

    def _fake_schedule(delay: float, callback: Any) -> SimpleNamespace:
        handle = SimpleNamespace(cancelled=False)
        handle.cancel = lambda: setattr(handle, "cancelled", True)
        scheduled.append((now[0] + delay, callback, handle))
        return handle

    host = NekoPowerHost(root=tmp_path / "np", on_doing=lambda cid, text: seen.append((cid, text)))
    monkeypatch.setattr(host.task_agents, "_doing_now", lambda: now[0])
    monkeypatch.setattr(host.task_agents, "_schedule_doing_timer", _fake_schedule)

    async def _drain_tasks() -> None:
        while True:
            pending = [task for task in list(host.task_agents._starting) if not task.done()]
            if not pending:
                break
            await asyncio.gather(*pending)

    try:
        await host.ledger.open()
        comm, _ = await host.ledger.create(
            lanlan_name="Xiao8",
            title="Check build",
            dispatch_text="Check build",
            user_text="Check build",
            source="dispatch",
            route="task_agent",
        )
        await host.ledger.transition(comm.id, "working")

        # First tool_start pushes immediately at t=100.0.
        await host.ledger.append_event(comm.id, "tool_start", {"tool_name": "read", "args": {"path": "a.py"}})
        host.task_agents._schedule_doing_update(comm.id)
        await _drain_tasks()
        assert len(seen) == 1
        assert "a.py" in seen[0][1]
        assert not seen[0][1].startswith("Check build")
        assert scheduled == []

        # Rapid second and third tool_start within the 1.0s throttle window coalesce into one trailing timer.
        now[0] = 100.2
        await host.ledger.append_event(comm.id, "tool_start", {"tool_name": "read", "args": {"path": "b.py"}})
        host.task_agents._schedule_doing_update(comm.id)
        now[0] = 100.5
        await host.ledger.append_event(comm.id, "tool_start", {"tool_name": "read", "args": {"path": "c.py"}})
        host.task_agents._schedule_doing_update(comm.id)
        await _drain_tasks()
        assert len(seen) == 1
        assert len(scheduled) == 1
        assert scheduled[0][0] == pytest.approx(101.0)

        # Advance controlled clock to window expiry and fire trailing callback: only latest tool (c.py) pushes.
        now[0] = 101.0
        _, cb, handle = scheduled.pop(0)
        assert handle.cancelled is False
        cb()
        await _drain_tasks()
        assert len(seen) == 2
        assert "c.py" in seen[1][1]
    finally:
        await host.shutdown()


async def test_doing_only_hud_update_skips_redundant_ledger_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.agent_server import nekopower_mount as mount

    familiar_calls = 0
    flag_calls = 0
    emitted: list[dict[str, Any]] = []

    async def _fake_familiar(_cid: str) -> dict[str, Any]:
        nonlocal familiar_calls
        familiar_calls += 1
        return {"session_id": "s1", "preset": "coder", "title": "Coder", "level": 2, "leveled": False, "reached": None}

    async def _fake_flags(_cid: str) -> dict[str, bool]:
        nonlocal flag_calls
        flag_calls += 1
        return {"has_plan": True, "has_diff": False, "has_artifacts": False}

    async def _fake_emit(event: str, character: Any, **kwargs: Any) -> None:
        emitted.append({"event": event, "lanlan": character, **kwargs})

    monkeypatch.setattr(mount, "_familiar_of", _fake_familiar)
    monkeypatch.setattr(mount, "_archive_flags_of", _fake_flags)
    monkeypatch.setattr(mount, "_emit_main_event", _fake_emit)
    monkeypatch.setattr(mount, "_updates", None)
    monkeypatch.setattr(mount, "_updates_worker", None)
    monkeypatch.setattr(mount, "_familiar_unread", set())

    saved_tasks = dict(mount.hud._tasks)
    mount.hud._tasks.clear()
    try:
        mount.hud._tasks["c_fast"] = {
            "id": "c_fast",
            "type": "task_agent",
            "status": "running",
            "lanlan_name": "Xiao8",
            "params": {},
            "familiar": {"session_id": "s1", "preset": "coder", "title": "Coder", "level": 2, "leveled": False, "reached": None},
            "has_plan": True,
            "has_artifacts": False,
        }
        mount._on_doing("c_fast", "pytest · test_a.py")
        assert mount._updates is not None
        await mount._updates.join()
        assert familiar_calls == 0
        assert flag_calls == 0
        assert len(emitted) == 1
        assert emitted[0]["task"]["doing"] == "pytest · test_a.py"
        assert "_doing_only" not in emitted[0]["task"]
    finally:
        worker = mount._updates_worker
        if worker is not None and not worker.done():
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker
        mount.hud._tasks.clear()
        mount.hud._tasks.update(saved_tasks)


def test_hud_tasks_explicitly_clears_ui_notice_when_commission_resumes() -> None:
    from app.agent_server.nekopower_mount import HudTasks

    hud = HudTasks(clock=lambda: 100.0)

    def _comm(status: str, summary: str = "") -> SimpleNamespace:
        return SimpleNamespace(
            id="c_resume",
            parent_id=None,
            status=status,
            title="Retryable task",
            dispatch_text="Run check",
            route="task_agent",
            plugin_id=None,
            entry_id=None,
            lanlan_name="Xiao8",
            session_id="s1",
            project="demo",
            started_at=10.0,
            created_at=10.0,
            ended_at=20.0,
            updated_at=20.0,
            result_summary=summary,
            status_reason=summary,
            lang="en",
            question=lambda: None,
        )

    blocked = hud.update(_comm("blocked", "Usage limit reached"))
    assert blocked is not None
    notice = {"parts": [{"key": "agent.hudNotice.usageLimitStopped", "params": {"used": "3k"}, "fallback": "Stopped"}]}
    noted = hud.note_ui_notice("c_resume", notice, outcome_brief="Stopped")
    assert noted is not None and noted["ui_notice"] == notice

    resumed = hud.update(_comm("working"))
    assert resumed is not None
    assert "ui_notice" in resumed and resumed["ui_notice"] is None

    done = hud.update(_comm("done", "All checks passed"))
    assert done is not None
    assert done.get("ui_notice") is None
    assert done.get("outcome_brief") == "All checks passed"

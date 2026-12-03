"""The storage completion-notice poll must stop as soon as the answer is settled.

``/api/storage/location/status`` derives ``completion_notice`` from the persisted
migration state, so once it reports ``ready`` every further response is byte for
byte the same.  The poll used to keep going until it had run all ten attempts,
which meant nine identical requests on every healthy start.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
STORAGE_LOCATION_JS = REPO_ROOT / "static" / "app" / "app-storage-location.js"


def _source() -> str:
    return STORAGE_LOCATION_JS.read_text(encoding="utf-8")


def _function_body(name: str) -> str:
    source = _source()
    start = source.index(f"function {name}(")
    end = source.find("\n    }\n", start)
    assert end != -1, f"{name} has no closing brace"
    return source[start:end]


def test_ready_state_is_reported_as_settled() -> None:
    body = _function_body("checkReadyStateCompletionNotice")

    ready_branch = body[body.index("statusPayload.ready === true") :]
    assert "applyCompletionNotice(statusPayload.completion_notice);" in ready_branch
    assert "return 'settled';" in ready_branch
    # ready 就是终点：不应该再带着“还没好的”结果回去让调用方继续轮询。
    assert "return 'pending';" not in ready_branch.split("return 'settled';")[0]


def test_unready_and_failed_checks_ask_for_another_try() -> None:
    body = _function_body("checkReadyStateCompletionNotice")
    assert body.count("return 'pending';") == 2, body
    # 旧的布尔返回值把“已经定型”和“还需要再等”混在一起，是这次多打 9 次请求的来源。
    assert "return false;" not in body
    assert "retained_root_exists" not in body


def test_poll_stops_on_any_settled_outcome() -> None:
    body = _function_body("scheduleCompletionNoticePolling")
    assert "var outcome = await checkReadyStateCompletionNotice();" in body
    assert "if (outcome !== 'pending' || state.completionPollAttempts >= 10) {" in body
    assert "var completed = await checkReadyStateCompletionNotice();" not in body
    assert re.search(r"window\.setTimeout\(tick, 500\);", body)
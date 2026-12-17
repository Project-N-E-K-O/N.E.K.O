"""Minigame LLM clients must be built with the slot's provider type.

The factory picks the wire protocol from provider_type: without it a ChatGPT
subscription slot (OAuth, Responses API) is called as an OpenAI-compatible
endpoint with no key, and every minigame line falls back to canned text.
"""

import ast
from pathlib import Path

FACTORIES = {"create_chat_llm", "create_chat_llm_async"}
REPO_ROOT = Path(__file__).resolve().parents[2]
GAME_ROUTER = REPO_ROOT / "main_routers" / "game_router"
GAME_SERVICES = REPO_ROOT / "services" / "game"
SCAN_DIRS = (GAME_ROUTER, GAME_SERVICES)


def _factory_calls(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in FACTORIES:
                yield node


def test_every_minigame_llm_factory_call_passes_provider_type():
    missing = []
    calls_by_dir = {}
    for scan_dir in SCAN_DIRS:
        dir_calls = 0
        for path in sorted(scan_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for call in _factory_calls(tree):
                dir_calls += 1
                keywords = {kw.arg for kw in call.keywords}
                # **kwargs may carry it; an explicit keyword is required otherwise.
                if "provider_type" not in keywords and None not in keywords:
                    missing.append(f"{path.relative_to(REPO_ROOT)}:{call.lineno}")
        calls_by_dir[scan_dir.relative_to(REPO_ROOT).as_posix()] = dir_calls
    for rel_dir, count in calls_by_dir.items():
        assert count, f"no LLM factory calls found in {rel_dir}; the scan no longer matches the code"
    assert not missing, "LLM factory calls without provider_type: " + ", ".join(missing)

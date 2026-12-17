"""Unit and contract tests for ``scripts/check_prompt_hygiene.py``."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_prompt_hygiene.py"


def _load_hygiene_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_prompt_hygiene_under_test", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_repo_baseline_passes_with_nonzero_coverage() -> None:
    mod = _load_hygiene_module()
    violations, stats = mod.scan_paths([mod.REPO_ROOT])
    assert violations == [], f"Unexpected violations: {violations}"
    # Guard against silent 0-file scans.
    assert stats["general_files"] >= 100
    assert stats["prompt_config_files"] >= 35


def test_excluded_ancestor_directory_name_does_not_skip_scan(tmp_path: Path) -> None:
    mod = _load_hygiene_module()
    # Checkout nested under a directory named ``build`` must still be scanned.
    checkout = tmp_path / "build" / "workspace"
    checkout.mkdir(parents=True)
    bad = checkout / "router.py"
    bad.write_text('MSG = {"en": "Error", "zh": "错误"}\n', encoding="utf-8")

    violations, stats = mod.scan_paths([checkout])
    assert stats["general_files"] == 1
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_I18N


@pytest.mark.parametrize(
    "source",
    [
        'MSG = {"en": "Hello", "zh": "你好"}\n',
        'NESTED = {"en": {"ok": "OK"}, "zh": {"ok": "确定"}}\n',
        'NESTED_TUPLE = {"en": ("en-US", "Hello"), "zh": ("zh-CN", "你好")}\n',
        'NESTED_LIST = {"en": ["Hello"], "zh": ["你好"]}\n',
        'NESTED_MIXED = {"en": {"label": "Auto", "order": 1}, "zh": {"label": "自动", "order": 1}}\n',
        'OUTER_KEYED = {"err_a": {"en": "Bad", "zh": "错误"}}\n',
    ],
)
def test_i18n_not_in_config_catches_flat_and_nested_dicts(tmp_path: Path, source: str) -> None:
    mod = _load_hygiene_module()
    target = tmp_path / "service.py"
    target.write_text(source, encoding="utf-8")

    violations, _stats = mod.scan_paths([target])
    assert len(violations) == 1
    _file, _line, _col, code, msg = violations[0]
    assert code == mod.CODE_I18N
    # Guidance must direct frontend UI copy to frontend locale bundles rather than blindly to config/prompts/.
    assert "static/locales/*.json" in msg
    assert "frontend/plugin-manager/src/i18n/" in msg
    assert "config/prompts/prompts_*.py" in msg


@pytest.mark.parametrize(
    "source",
    [
        'CODE_MAP = {"en": "en-US", "zh": "zh-CN"}\n',
        'DISPATCH = {"en": handle_en, "zh": handle_zh}\n',
        'SINGLE_LANG = {"zh": "仅中文"}\n',
        'EXEMPT = {"en": "Hello", "zh": "你好"}  # noqa: I18N_NOT_IN_CONFIG\n',
        'EXEMPT_NESTED = {"en": {"a": "Hi"}, "zh": {"a": "你好"}}  # noqa: I18N_NOT_IN_CONFIG\n',
    ],
)
def test_i18n_not_in_config_allows_non_prose_or_suppressed_dicts(tmp_path: Path, source: str) -> None:
    mod = _load_hygiene_module()
    target = tmp_path / "service.py"
    target.write_text(source, encoding="utf-8")

    violations, _stats = mod.scan_paths([target])
    assert violations == []


def test_legacy_nested_i18n_ratchet_enforces_exact_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mod = _load_hygiene_module()
    fake_repo = tmp_path / "repo"
    (fake_repo / "app").mkdir(parents=True)
    legacy_file = fake_repo / "app" / "legacy.py"

    monkeypatch.setattr(mod, "REPO_ROOT", fake_repo.resolve())
    monkeypatch.setattr(mod, "LEGACY_NESTED_I18N_EXEMPTIONS", {"app/legacy.py": 1})

    # Exact match: passes.
    legacy_file.write_text(
        'OLD = {"en": {"k": "Hi"}, "zh": {"k": "你好"}}\n',
        encoding="utf-8",
    )
    violations, _ = mod.scan_paths([fake_repo])
    assert violations == []

    # Growing past budget: fails on the extra nested dict and lists all matched lines.
    legacy_file.write_text(
        'OLD = {"en": {"k": "Hi"}, "zh": {"k": "你好"}}\n'
        'NEW = {"en": {"k": "Bye"}, "zh": {"k": "再见"}}\n',
        encoding="utf-8",
    )
    violations, _ = mod.scan_paths([fake_repo])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_I18N
    assert violations[0][1] == 2
    assert "budget" in violations[0][4]
    assert "lines 1, 2" in violations[0][4]

    # Flat multi-language dict inside a legacy-exempt file is NEVER exempt.
    legacy_file.write_text(
        'OLD = {"en": {"k": "Hi"}, "zh": {"k": "你好"}}\n'
        'FLAT = {"en": "Oops", "zh": "哎呀"}\n',
        encoding="utf-8",
    )
    violations, _ = mod.scan_paths([fake_repo])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_I18N
    assert violations[0][1] == 2

    # Flat multi-language dict nested INSIDE a legacy-exempt nested dict must STILL be caught.
    legacy_file.write_text(
        'OLD = {\n'
        '    "en": {"k": "Hi"},\n'
        '    "zh": {"k": "你好", "sub": {"en": "a", "zh": "啊"}},\n'
        '}\n',
        encoding="utf-8",
    )
    violations, _ = mod.scan_paths([fake_repo])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_I18N
    assert violations[0][1] == 3

    # Nested multi-language dict added INSIDE a legacy-exempt nested dict exceeds budget.
    legacy_file.write_text(
        'OLD = {\n'
        '    "en": {"k": "Hi"},\n'
        '    "zh": {"k": "你好", "sub": {"en": ["a"], "zh": ["啊"]}},\n'
        '}\n',
        encoding="utf-8",
    )
    violations, _ = mod.scan_paths([fake_repo])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_I18N
    assert violations[0][1] == 3
    assert "lines 1, 3" in violations[0][4]

    # Shrinking below budget on whole-repo scan reports stale exemption.
    legacy_file.write_text("CLEAN = 1\n", encoding="utf-8")
    violations, _ = mod.scan_paths([fake_repo])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_STALE_EXEMPTION


def test_noqa_on_outer_nested_dict_header_does_not_hide_inner_flat_dict(tmp_path: Path) -> None:
    mod = _load_hygiene_module()
    target = tmp_path / "service.py"
    target.write_text(
        'OUTER = {  # noqa: I18N_NOT_IN_CONFIG\n'
        '    "en": {"k": "Hi"},\n'
        '    "zh": {"k": "你好", "sub": {"en": "a", "zh": "啊"}},\n'
        '}\n',
        encoding="utf-8",
    )

    violations, _ = mod.scan_paths([target])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_I18N
    assert violations[0][1] == 3


def test_prompt_ui_copy_skips_docstrings_but_still_catches_html_literals(tmp_path: Path) -> None:
    mod = _load_hygiene_module()
    prompt_dir = tmp_path / "config" / "prompts"
    prompt_dir.mkdir(parents=True)
    prompt_file = prompt_dir / "prompts_sample.py"
    prompt_file.write_text(
        '"""Strip <div> and <button> markup from LLM outputs."""\n'
        'class Formatter:\n'
        '    """Example: <span data-i18n="x">ok</span>."""\n'
        '    def clean(self) -> str:\n'
        '        """Mentioning <div class="toast"> in docs is safe."""\n'
        '        return "plain text"\n',
        encoding="utf-8",
    )

    violations, _ = mod.scan_paths([tmp_path])
    assert violations == []

    # A real HTML literal right next to a docstring is still caught.
    prompt_file.write_text(
        '"""Strip <div> tags."""\n'
        'HTML_SNIPPET = "<div class=\\"toast\\">saved</div>"\n',
        encoding="utf-8",
    )
    violations, _ = mod.scan_paths([tmp_path])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_UI_COPY
    assert violations[0][1] == 2


@pytest.mark.parametrize(
    "source",
    [
        'TOAST_MESSAGES = {"en": "Saved", "zh": "已保存"}\n',
        'UI_NOTICE_MAP: dict[str, str] = {"en": "Done"}\n',
        'CONFIRM_BUTTON_LABEL = {"en": "Confirm", "zh": "确认"}\n',
        'FRONTEND_ERRORS = {"en": "Failed", "zh": "失败"}\n',
        'MODAL_TITLE = {"en": "Settings", "zh": "设置"}\n',
        'FORM_ERROR = {"en": "Required", "zh": "必填"}\n',
        'PAGE_SUBTITLE = {"en": "Overview", "zh": "概览"}\n',
        'def get_ui_error(lang: str) -> str:\n    return "err"\n',
        'CALLBACK = "<!DOCTYPE html><html><body>ok</body></html>"\n',
        'SNIPPET = "<div class=\\"toast\\">saved</div>"\n',
        'ATTR = "<span data-i18n=\\"settings.title\\">Title</span>"\n',
        'def render(x: str) -> str:\n    return f"<button>{x}</button>"\n',
    ],
)
def test_prompt_ui_copy_catches_ui_symbols_and_html_in_config_prompts(
    tmp_path: Path,
    source: str,
) -> None:
    mod = _load_hygiene_module()
    prompt_dir = tmp_path / "config" / "prompts"
    prompt_dir.mkdir(parents=True)
    prompt_file = prompt_dir / "prompts_sample.py"
    prompt_file.write_text(source, encoding="utf-8")

    violations, stats = mod.scan_paths([tmp_path])
    assert stats["prompt_config_files"] == 1
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_UI_COPY


@pytest.mark.parametrize(
    "source",
    [
        'UI_LOCATION_LABELS = {"en": "Settings -> Audio"}\n',
        'HEURISTIC_MODAL_NEGATIONS_BY_LANG = {"en": ("cannot",)}\n',
        'PERMISSION_BUTTONS_ONLY_TEXT = {"en": "(use buttons)"}\n',
        'CARD_TITLE_GUIDE = "Keep the title concise."\n',
        'AGENT_TASKS_HEADER = {"en": "Tasks"}\n',
        'TOOL_DOC = "Pick an option from a <select> element or <community-card-data>."\n',
        'OAUTH_HTML_PAGE = "<!DOCTYPE html><html><body>OK</body></html>"  # noqa: PROMPT_UI_COPY\n',
        'TOAST_EXEMPT = {"en": "ok"}  # noqa: PROMPT_UI_COPY  # verified exception\n',
    ],
)
def test_prompt_ui_copy_allows_legitimate_prompt_symbols_and_noqa(
    tmp_path: Path,
    source: str,
) -> None:
    mod = _load_hygiene_module()
    prompt_dir = tmp_path / "config" / "prompts"
    prompt_dir.mkdir(parents=True)
    prompt_file = prompt_dir / "prompts_sample.py"
    prompt_file.write_text(source, encoding="utf-8")

    violations, _stats = mod.scan_paths([tmp_path])
    assert violations == []


def test_prompt_ui_copy_function_body_noqa_does_not_suppress_function_name(tmp_path: Path) -> None:
    mod = _load_hygiene_module()
    prompt_dir = tmp_path / "config" / "prompts"
    prompt_dir.mkdir(parents=True)
    prompt_file = prompt_dir / "prompts_sample.py"
    prompt_file.write_text(
        'def get_ui_error(lang: str) -> str:\n'
        '    return "bad"  # noqa: PROMPT_UI_COPY\n',
        encoding="utf-8",
    )

    violations, _stats = mod.scan_paths([tmp_path])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_UI_COPY
    assert violations[0][1] == 1


@pytest.mark.parametrize(
    "source",
    [
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_sys import _loc\n"
            "def route(lang: str):\n"
            "    raise HTTPException(status_code=400, detail=_loc({}, lang))\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_visit import get_visit_debrief_fallback\n"
            "def route(lang: str):\n"
            "    raise HTTPException(400, get_visit_debrief_fallback(lang))\n"
        ),
        (
            "import config.prompts.prompts_self_settings as pss\n"
            "def payload(lang: str):\n"
            '    return {"ui_notice": pss.RESULT_CARD_ASKED[lang]}\n'
        ),
        (
            "import config.prompts.prompts_self_settings\n"
            "def payload(lang: str):\n"
            '    return {"toast": config.prompts.prompts_self_settings.RESULT_CARD_ASKED[lang]}\n'
        ),
        (
            "from config import prompts\n"
            "def payload(lang: str):\n"
            '    return {"button_label": prompts.prompts_self_settings.BOOL_ON_LABEL[lang]}\n'
        ),
        (
            "def payload(lang: str):\n"
            "    from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            '    return {"ui_error": RESULT_CARD_FAILED[lang]}\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts import prompts_sys as ps\n"
            "def route(lang: str):\n"
            "    raise HTTPException(status_code=400, detail=ps.AGENT_TASKS_HEADER[lang])\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "import config.prompts.prompts_self_settings\n"
            "import config\n"
            "def route(lang: str):\n"
            "    raise HTTPException(400, detail=config.prompts.prompts_self_settings.RESULT_CARD_FAILED[lang])\n"
        ),
        (
            "from config.prompts import prompts_sys as p\n"
            "class Handler:\n"
            "    p = None\n"
            "    def route(self, lang: str):\n"
            '        return {"ui_error": p.AGENT_TASKS_HEADER[lang]}\n'
        ),
        (
            "from config.prompts import prompts_sys as p\n"
            "def route(lang: str):\n"
            "    q = p\n"
            '    return {"ui_error": q.AGENT_TASKS_HEADER[lang]}\n'
        ),
        (
            "from config.prompts import prompts_sys as p\n"
            "def route(lang: str):\n"
            "    label = p.AGENT_TASKS_HEADER[lang]\n"
            '    return {"button_label": label}\n'
        ),
        (
            "from config.prompts import prompts_sys as p\n"
            "def route(lang: str):\n"
            "    label: str = p.AGENT_TASKS_HEADER[lang]\n"
            '    return {"button_label": label}\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "def route():\n"
            "    raise HTTPException(400, detail=[x for x in RESULT_CARD_FAILED])\n"
        ),
    ],
)
def test_prompt_ui_copy_catches_router_http_exception_and_ui_payload_refs(
    tmp_path: Path,
    source: str,
) -> None:
    mod = _load_hygiene_module()
    router_file = tmp_path / "router.py"
    router_file.write_text(source, encoding="utf-8")

    violations, _stats = mod.scan_paths([router_file])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_UI_COPY


@pytest.mark.parametrize(
    "source",
    [
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_card_assist import get_card_assist_chat_system_prompt\n"
            "def route(lang: str):\n"
            "    if not lang:\n"
            '        raise HTTPException(status_code=400, detail={"error_code": "MISSING_LANG"})\n'
            '    return {"system": get_card_assist_chat_system_prompt(lang)}\n'
        ),
        (
            "from config.prompts.prompts_self_settings import RESULT_CARD_ASKED\n"
            "def payload(setting_id: str):\n"
            '    return {"ui_notice": {"key": "selfSettings.asked", "params": {"setting": setting_id}}}\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_sys import normalize_sys_prompt_locale\n"
            "def route(lang: str):\n"
            '    raise HTTPException(status_code=400, detail=f"unsupported {normalize_sys_prompt_locale(lang)}")\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts import prompts_sys as ps\n"
            "def route(lang: str):\n"
            '    raise HTTPException(status_code=400, detail=f"unsupported {ps.normalize_sys_prompt_locale(lang)}")\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "import config.prompts.prompts_sys as ps\n"
            "def route(lang: str):\n"
            '    raise HTTPException(status_code=400, detail=f"unsupported {ps.normalize_sys_prompt_locale(lang)}")\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "def helper(lang: str):\n"
            "    from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "    return RESULT_CARD_FAILED[lang]\n"
            "def unrelated(RESULT_CARD_FAILED: str):\n"
            "    raise HTTPException(status_code=400, detail=RESULT_CARD_FAILED)\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts import prompts_sys as ps\n"
            "def unrelated(ps):\n"
            "    raise HTTPException(status_code=400, detail=ps.message)\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "def route():\n"
            '    RESULT_CARD_FAILED = "Invalid input"\n'
            "    raise HTTPException(status_code=400, detail=RESULT_CARD_FAILED)\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "def route():\n"
            '    raise HTTPException(400, detail=[RESULT_CARD_FAILED for RESULT_CARD_FAILED in ["Invalid input"]])\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "def route():\n"
            '    return [HTTPException(400, detail=RESULT_CARD_FAILED) for RESULT_CARD_FAILED in ["Invalid input"]]\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "def route():\n"
            '    raise HTTPException(400, detail=(lambda RESULT_CARD_FAILED: RESULT_CARD_FAILED)("Invalid input"))\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "import config.prompts.prompts_sys as p\n"
            "def route(lang: str):\n"
            "    q = p\n"
            '    raise HTTPException(400, detail=f"unsupported {q.normalize_sys_prompt_locale(lang)}")\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_ASKED as config\n"
            "import config\n"
            "def route():\n"
            '    raise HTTPException(400, detail=f"Invalid settings in {config.__name__}")\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "def route():\n"
            "    raise HTTPException(400, detail=str(400))\n"
            "import config.prompts.prompts_sys as str\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_ASKED as label\n"
            "def route(cache):\n"
            '    label = cache[HTTPException(400, detail=label)] = "Invalid input"\n'
            "    return label\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "def RESULT_CARD_FAILED() -> str:\n"
            '    return "Invalid input"\n'
            "def route():\n"
            "    raise HTTPException(400, detail=RESULT_CARD_FAILED())\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_self_settings import RESULT_CARD_FAILED\n"
            "class RESULT_CARD_FAILED:\n"
            '    msg = "Invalid input"\n'
            "def route():\n"
            "    raise HTTPException(400, detail=RESULT_CARD_FAILED.msg)\n"
        ),
        (
            "from config.prompts import prompts_sys as p\n"
            "def route(lang: str):\n"
            "    label = p.AGENT_TASKS_HEADER[lang]\n"
            '    label = "Save"\n'
            '    return {"button_label": label}\n'
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts import prompts_sys as p\n"
            "class Handler:\n"
            '    p = "Invalid input"\n'
            "    def route(self, err=HTTPException(400, detail=p)):\n"
            "        return err\n"
        ),
        (
            "from fastapi import HTTPException\n"
            "from config.prompts.prompts_sys import _loc\n"
            "def route(lang: str):\n"
            "    raise HTTPException(400, detail=_loc({}, lang))  # noqa: PROMPT_UI_COPY\n"
        ),
    ],
)
def test_prompt_ui_copy_allows_structured_keys_and_llm_usage_in_routers(
    tmp_path: Path,
    source: str,
) -> None:
    mod = _load_hygiene_module()
    router_file = tmp_path / "router.py"
    router_file.write_text(source, encoding="utf-8")

    violations, _stats = mod.scan_paths([router_file])
    assert violations == []


@pytest.mark.parametrize(
    "source",
    [
        'def f(cache, model, result):\n    cache[model.invoke("请用中文完整总结这段历史对话并输出报告")] = result\n',
        'def f(cache, model, result):\n    cache[model.invoke("请用中文完整总结这段历史对话并输出报告")]: int = result\n',
        'def f(cache, model, results):\n    for cache[model.invoke("请用中文完整总结这段历史对话并输出报告")] in results:\n        pass\n',
        'async def f(cache, model, results):\n    async for cache[model.invoke("请用中文完整总结这段历史对话并输出报告")] in results:\n        pass\n',
        'def f(cache, model, cm):\n    with cm as cache[model.invoke("请用中文完整总结这段历史对话并输出报告")]:\n        pass\n',
    ],
)
def test_assign_targets_still_scanned_for_inline_non_en_prompts(tmp_path: Path, source: str) -> None:
    mod = _load_hygiene_module()
    target = tmp_path / "calls.py"
    target.write_text(source, encoding="utf-8")

    violations, _stats = mod.scan_paths([target])
    assert len(violations) == 1
    assert violations[0][3] == mod.CODE_INLINE


def test_external_nested_config_prompts_targets_preserve_prompt_config_mode(tmp_path: Path) -> None:
    mod = _load_hygiene_module()
    nested_dir = tmp_path / "project" / "config" / "prompts" / "nested"
    nested_dir.mkdir(parents=True)
    cards = nested_dir / "cards.py"
    cards.write_text('CONFIRM_BUTTON_LABEL = "Save"\n', encoding="utf-8")

    # Scanning the explicit file, its nested subdirectory, or the project root
    # must all classify the file under prompt_config mode and flag PROMPT_UI_COPY.
    for target in (cards, nested_dir, tmp_path / "project"):
        violations, stats = mod.scan_paths([target])
        assert stats["prompt_config_files"] == 1
        assert len(violations) == 1
        assert violations[0][3] == mod.CODE_UI_COPY


def test_inline_prompt_non_en_still_triggers_and_main_cli_reports_cleanly(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    mod = _load_hygiene_module()
    bad_file = tmp_path / "llm_call.py"
    bad_file.write_text(
        'async def run(llm):\n'
        '    return await llm.ainvoke("请用中文完整总结这段历史对话并输出详细分析报告")\n',
        encoding="utf-8",
    )

    rc = mod.main([str(bad_file)])
    captured = capsys.readouterr()
    assert rc == 1
    assert f"{bad_file}:2:" in captured.out
    assert mod.CODE_INLINE in captured.out
    assert "static/locales/*.json" in captured.err
    assert "PROMPT_UI_COPY" in captured.err

    good_file = tmp_path / "llm_ok.py"
    good_file.write_text(
        'async def run(llm):\n'
        '    return await llm.ainvoke("Summarize this conversation in English.")\n',
        encoding="utf-8",
    )
    assert mod.main([str(good_file)]) == 0

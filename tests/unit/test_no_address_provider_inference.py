"""Production code does not identify a provider by its address.

Provider-specific behaviour follows the provider the user chose (the request
dialect, ``config.providers``). This scans production Python for the shapes the
old address rules took: a known provider host compared with or searched in a
URL (``"api.anthropic.com" in base_url``, ``host == "api.deepseek.com"``,
``url.endswith(".aliyuncs.com")``) and host-keyed lookup tables (sets / dicts of
bare provider hostnames). The old rules live on, unchanged, only in the config
migration and its reference module.

Sites that legitimately look at an address are listed in ALLOWED with the
reason; anything new fails here.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]

# Domain fragments of the hosts the address rules recognised.
PROVIDER_HOST_FRAGMENTS = (
    "anthropic.com", "googleapis.com", "aliyuncs.com", "moonshot.cn", "deepseek.com", "bigmodel.cn", "z.ai",
    "siliconflow.c", "openrouter.ai", "requesty.ai", "opper.ai", "orcarouter.ai", "atlascloud.ai", "martllm.com",
    "tencentmaas.com", "ollama.com", "opencode.ai", "kimi.com", "kimi.ai", "volces.com", "stepfun.", "openai.com",
    "x.ai", "minimax.io", "minimaxi.com", "minimax.cn", "xiaomimimo.com", "lanlan.tech", "lanlan.app",
    "stdcmpt.com", "cheaperinference.com", "baidubce.com", "api.gpt.ge",
)
_HOST_LIKE = re.compile(r"^[a-z0-9.\-:/@\[\]]+$")

EXCLUDED_DIRS = (".venv/", "tests/", "scripts/", "docs/", "node_modules/", "frontend/")
# The pre-dialect address rules, kept for the one-time config migration only.
EXCLUDED_FILES = {
    "utils/config_manager/legacy_endpoint_dialect.py",
    "utils/config_manager/api_protocol_migration.py",
}

# (file, literal) -> reason. Each is address handling that is not provider
# identification for request shaping, or is scheduled for a later change.
_FREE = "free-service (lanlan) checks: deferred to PR3"
ALLOWED: dict[tuple[str, str], str] = {
    **{("config/activity_keywords.py", lit): "activity detection keywords (window titles / sites), not requests"
       for lit in ("anthropic.com", "console.anthropic.com", "openai.com", "platform.openai.com")},
    **{("main_logic/asr_client/workers/gemini.py", lit): "Google RPC error type parsing in the Gemini ASR worker"
       for lit in ("googleapis.com", "type.googleapis.com/google.rpc.ErrorInfo")},
    ("main_logic/core/tts_runtime.py", "lanlan.tech"): _FREE,
    ("main_logic/omni_realtime_client/_client.py", "lanlan.app"): _FREE + "; realtime (decision 5)",
    ("main_logic/omni_realtime_client/_shared.py", "lanlan.app"): _FREE + "; realtime (decision 5)",
    ("main_logic/omni_realtime_client/_shared.py", "lanlan.tech"): _FREE + "; realtime (decision 5)",
    ("main_logic/omni_realtime_client/_transport.py", "lanlan.app"): _FREE + "; realtime (decision 5)",
    ("main_logic/self_settings/service.py", "lanlan.tech"): _FREE,
    ("main_logic/tts_client/workers/_step_protocol.py", "lanlan.app"): _FREE + "; TTS (A17)",
    ("main_routers/characters_router/voice_preview.py", "lanlan.app"): _FREE,
    ("main_routers/characters_router/voice_preview.py", "lanlan.tech"): _FREE,
    **{("main_routers/config_router/connectivity.py", lit): "display label of a probed URL (_identify_provider_label)"
       for lit in ("api.kimi.com", "api.moonshot.cn", "api.openai.com", "api.siliconflow.cn", "api.stepfun.com",
                   "api.xiaomimimo.com", "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
                   "dashscope-us.aliyuncs.com", "generativelanguage.googleapis.com", "lanlan.tech",
                   "open.bigmodel.cn", "token-plan.cn-beijing.maas.aliyuncs.com")},
    **{("main_routers/config_router/connectivity.py", lit): "same-provider region: MiMo Token Plan URL override check"
       for lit in ("token-plan-ams.xiaomimimo.com", "token-plan-cn.xiaomimimo.com", "token-plan-sgp.xiaomimimo.com")},
    **{("main_routers/game_router/_shared.py", lit): "display / log label only, no request shaping"
       for lit in ("aliyuncs.com", "bigmodel.cn", "googleapis.com", "lanlan.app")},
    **{("plugin/server/infrastructure/host_model_slots.py", lit):
       "manual plugin slots have no provider choice and no migration; Kimi Code requires its coding User-Agent"
       for lit in ("api.anthropic.com", "api.kimi.ai", "api.kimi.com")},
    **{("utils/api_config_loader.py", lit): "same-provider region: CosyVoice international clone model (TTS, A17)"
       for lit in ("dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com")},
    ("utils/chatgpt_auth/store.py", "auth.openai.com"): "key-leak guard: OAuth revocation endpoint must be OpenAI's",
    ("utils/config_manager/core_config.py", "lanlan.app"): _FREE,
    ("utils/config_manager/core_config.py", ".lanlan.tech"): _FREE,
    ("utils/config_manager/core_config.py", "lanlan.tech"): _FREE,
    **{("utils/config_manager/voice_storage.py", lit): "key-leak guard / region: CosyVoice keys by region (TTS, A17)"
       for lit in ("dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com")},
    **{("utils/dashscope_region.py", lit): "same-provider region selection (DashScope regions)"
       for lit in ("dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com", "dashscope-us.aliyuncs.com")},
    ("utils/decision_client/client.py", "generativelanguage.googleapis.com"):
        "URL convention: Google's own chat path derived from its decision path (no provider behaviour)",
    **{("utils/decision_client/routing.py", lit): _FREE
       for lit in ("lanlan.app", "lanlan.tech", "www.lanlan.app", "www.lanlan.tech")},
    **{("utils/decision_client/workspace.py", lit): "consistency check: Bailian workspace host validation"
       for lit in ("cn-hongkong.dashscope.aliyuncs.com", "dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com",
                   "dashscope-us.aliyuncs.com")},
    ("utils/meme_moderation.py", "api.gpt.ge"): "meme moderation endpoint (A18)",
    **{("utils/openai_tts.py", lit): "TTS (A17)" for lit in ("api.siliconflow.cn", "api.siliconflow.com")},
    **{("utils/qwen_token_plan_tts.py", lit): "TTS (A17)"
       for lit in (".aliyuncs.com", "token-plan.cn-beijing.maas.aliyuncs.com")},
}


def _provider_host(value: str) -> bool:
    lowered = value.lower()
    return bool(_HOST_LIKE.match(lowered)) and "." in lowered and any(f in lowered for f in PROVIDER_HOST_FRAGMENTS)


def _strings(nodes) -> list[str]:
    return [n.value for n in nodes if isinstance(n, ast.Constant) and isinstance(n.value, str)]


def find_address_checks(source: str) -> list[tuple[int, str]]:
    """``(line, literal)`` of every provider-host literal used to recognise an address."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        literals: list[str] = []
        if isinstance(node, ast.Compare):
            for side in (node.left, *node.comparators):
                literals += _strings([side])
                if isinstance(side, (ast.Tuple, ast.Set, ast.List)):
                    literals += _strings(side.elts)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in (
            "endswith", "startswith", "find", "index", "count", "__contains__",
        ):
            for arg in node.args:
                literals += _strings([arg])
                if isinstance(arg, ast.Tuple):
                    literals += _strings(arg.elts)
        elif isinstance(node, (ast.Set, ast.Tuple, ast.List)):
            # Host tables: bare hostnames (a full URL is an endpoint, not a lookup key).
            literals += [s for s in _strings(node.elts) if "://" not in s]
        elif isinstance(node, ast.Dict):
            literals += [s for s in _strings(node.keys) if "://" not in s]
        found += [(node.lineno, lit) for lit in literals if _provider_host(lit)]
    return found


def _production_files():
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel.startswith(EXCLUDED_DIRS) or "/tests/" in rel or rel in EXCLUDED_FILES:
            continue
        yield rel, path


def test_no_production_code_recognises_a_provider_by_its_address():
    offenders = []
    seen = set()
    for rel, path in _production_files():
        try:
            hits = find_address_checks(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for line, literal in hits:
            seen.add((rel, literal))
            if (rel, literal) not in ALLOWED:
                offenders.append(f"{rel}:{line}: {literal!r}")
    assert not offenders, (
        "Provider behaviour must follow the request dialect (config.providers), not the URL. "
        "If this is not provider identification, add it to ALLOWED with the reason:\n" + "\n".join(offenders)
    )
    stale = sorted(key for key in ALLOWED if key not in seen)
    assert not stale, f"ALLOWED entries no longer present in the code (remove them): {stale}"


def test_every_allowance_states_a_reason():
    assert all(reason.strip() for reason in ALLOWED.values())


@pytest.mark.parametrize("snippet", [
    'if "api.anthropic.com" in base_url:\n    pass\n',
    'ok = host == "api.deepseek.com"\n',
    'ok = url.endswith(".aliyuncs.com")\n',
    'ROUTERS = {"router.requesty.ai": 1}\n',
    'HOSTS = frozenset({"api.moonshot.cn", "api.stepfun.com"})\n',
    'ok = "generativelanguage.googleapis.com" not in u\n',
])
def test_the_scanner_catches_address_checks(snippet):
    assert find_address_checks(snippet)


@pytest.mark.parametrize("snippet", [
    'DEFAULT_URL = "https://api.deepseek.com/v1"\n',
    'if provider == "deepseek":\n    pass\n',
    'msg = "see api.openai.com for details"\n',
])
def test_the_scanner_ignores_endpoints_and_provider_keys(snippet):
    assert not find_address_checks(snippet)

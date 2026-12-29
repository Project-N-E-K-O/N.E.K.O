import ast
import json
import os
import re
from pathlib import Path

import pytest

from scripts.source_words import may_name


REPO_ROOT = Path(__file__).resolve().parents[2]
LOCALES_DIR = REPO_ROOT / "static" / "locales"
REQUIRED_KEYS = (
    "chat.miniGameInviteOptionsAriaLabel",
    "chat.watchTogetherInviteTitle",
    "chat.watchTogetherInviteHint",
    "chat.theaterInviteTitle",
    "chat.theaterInviteHint",
    "chat.avatarToolTemporarilyUnavailable",
    "chat.composerOverflowMenu",
    "chat.exportActionFailed",
    "memory.recentFileConflict",
    "memory.recentFileTheaterReadonly",
    "visit.socialHub.windowTitle",
    "visit.socialHub.friendFallback",
    "visit.socialHub.selfFallback",
    "visit.socialHub.avatarFallbackChar",
    "autostartPrompt.title",
    "autostartPrompt.message",
    "autostartPrompt.note",
    "autostartPrompt.startNow",
    "autostartPrompt.later",
    "autostartPrompt.never",
    "autostartPrompt.requiresApproval",
    "api.ttsProtocolHintOpenAI",
    "api.ttsProtocolHintVllmOmni",
    "memory.repetitionInsights",
    "memory.repetitionInsightsTitle",
    "memory.repetitionInsightsCheckTitle",
    "memory.repetitionInsightsCharacter",
    "memory.repetitionInsightsNoCharacter",
    "memory.repetitionInsightsLanguage",
    "memory.repetitionInsightsLanguageHelp",
    "memory.repetitionInsightsRange",
    "memory.repetitionInsightsRangeOption",
    "memory.repetitionInsightsPrivacy",
    "memory.repetitionInsightsInvite",
    "memory.repetitionInsightsAnalyze",
    "memory.repetitionInsightsAnalyzeAgain",
    "memory.repetitionInsightsClear",
    "memory.repetitionInsightsExport",
    "memory.repetitionInsightsLoading",
    "memory.repetitionInsightsNoSource",
    "memory.repetitionInsightsInsufficient",
    "memory.repetitionInsightsNoCandidates",
    "memory.repetitionInsightsAllIgnored",
    "memory.repetitionInsightsOccurrences",
    "memory.repetitionInsightsMessages",
    "memory.repetitionInsightsCoveredBy",
    "memory.repetitionInsightsIgnore",
    "memory.repetitionInsightsFound",
    "memory.repetitionInsightsFoundTruncated",
    "memory.repetitionInsightsError",
    "memory.repetitionInsightsExportAsk",
    "memory.repetitionInsightsExportWarning",
    "memory.repetitionInsightsExportEmpty",
    "memory.repetitionInsightsExported",
    "memory.repetitionInsightsResetEffects",
    "memory.repetitionInsightsSearch",
    "memory.repetitionInsightsSearchPlaceholder",
    "memory.repetitionInsightsCoverageFilter",
    "memory.repetitionInsightsEffectFilter",
    "memory.repetitionInsightsFilterAll",
    "memory.repetitionInsightsFilterCovered",
    "memory.repetitionInsightsFilterUncovered",
    "memory.repetitionInsightsFilterProcessed",
    "memory.repetitionInsightsFilterResidual",
    "memory.repetitionInsightsEffectivenessTitle",
    "memory.repetitionInsightsEffectivenessTitleDays",
    "memory.repetitionInsightsNoEffects",
    "memory.repetitionInsightsNoEffectsDays",
    "memory.repetitionInsightsEffectsUnavailable",
    "memory.repetitionInsightsRemaining",
    "memory.repetitionInsightsDetected",
    "memory.repetitionInsightsPassed",
    "memory.repetitionInsightsReduction",
    "memory.repetitionInsightsIncrease",
    "memory.repetitionInsightsVisibleCount",
    "memory.repetitionInsightsScopeTrimmed",
    "memory.repetitionInsightsReplyClipped",
    "memory.repetitionInsightsNoFilterMatches",
    "memory.repetitionInsightsResidualEffect",
    "memory.repetitionInsightsResetAsk",
    "memory.repetitionInsightsResetConfirm",
    "memory.repetitionInsightsResetDone",
    "memory.repetitionInsightsResetError",
)

CHARACTER_MANAGER_VOICE_KEYS = (
    "voice.providerUnknown",
    "voice.providerLocal",
    "voice.providerFree",
    "voice.providerFreeApi",
    "voice.sourcePreset",
    "voice.sourceClone",
    "voice.sourceDesign",
    "voice.nativeVoice.qingchunshaonv",
    "voice.nativeVoice.wenrounansheng",
)

VOICE_DESIGN_ERROR_KEYS = (
    "errors.VOICE_DESIGN_PROMPT_TOO_SHORT",
    "errors.VOICE_DESIGN_PROMPT_TOO_LONG",
)

CHARACTER_MANAGER_JS_DIR = REPO_ROOT / "static" / "js" / "character_card_manager"

PNG_TUBER_PREVIEW_LABELS = {
    "zh-CN.json": ("测试说话", "状态预览"),
    "zh-TW.json": ("測試說話", "狀態預覽"),
    "en.json": ("Test Talking", "State Preview"),
    "ja.json": ("発話をテスト", "状態プレビュー"),
    "ko.json": ("말하기 테스트", "상태 미리보기"),
    "ru.json": ("Проверить речь", "Предпросмотр состояния"),
    "es.json": ("Probar habla", "Vista previa de estado"),
    "pt.json": ("Testar fala", "Prévia de estado"),
}

PNG_TUBER_UPLOAD_LABELS = {
    "zh-CN.json": ("导入工程文件", "导入文件夹"),
    "zh-TW.json": ("導入工程檔案", "導入資料夾"),
    "en.json": ("Import Project File", "Import Folder"),
    "ja.json": ("プロジェクトファイルをインポート", "フォルダーをインポート"),
    "ko.json": ("프로젝트 파일 가져오기", "폴더 가져오기"),
    "ru.json": ("Импорт файла проекта", "Импорт папки"),
    "es.json": ("Importar archivo de proyecto", "Importar carpeta"),
    "pt.json": ("Importar arquivo de projeto", "Importar pasta"),
}

RPS_UI_KEYS = (
    "chat.toolRps",
    "chat.avatarToolRpsGestureRock",
    "chat.avatarToolRpsGestureScissors",
    "chat.avatarToolRpsGesturePaper",
    "chat.avatarToolRpsResultUserWin",
    "chat.avatarToolRpsResultAvatarWin",
    "chat.avatarToolRpsResultDraw",
    "chat.avatarToolRpsRoundAnnouncement",
)
RPS_LOCALE_FILES = {
    "en.json", "es.json", "ja.json", "ko.json",
    "pt.json", "ru.json", "zh-CN.json", "zh-TW.json",
}
RPS_ANNOUNCEMENT_KEY = "chat.avatarToolRpsRoundAnnouncement"
RPS_AVATAR_WIN_KEY = "chat.avatarToolRpsResultAvatarWin"
RPS_AVATAR_WIN_PLACEHOLDERS = ["name"]
RPS_ANNOUNCEMENT_PLACEHOLDERS = ["userGesture", "name", "avatarGesture", "result"]

# Backend status codes reach the user through translateStatusMessage in
# static/i18n-i18next.js, and i18next falls back to echoing the key when a
# translation is missing. A code with no errors.<CODE> entry therefore shows the
# raw token "errors.TURN_IMAGES_TRIMMED" in the toast instead of a sentence, in
# every language at once. Pinning individual codes by hand never kept up, so the
# scan below reads the emit sites straight out of the source tree.
STATUS_CODE_SOURCE_ROOTS = ("main_logic", "app")
# The two coroutines that carry a status payload to the websocket. Anything
# json.dumps-ed into one of them lands in translateStatusMessage.
STATUS_MESSAGE_SINKS = frozenset({"on_status_message", "send_status"})
# A scanner that quietly matches nothing is the dangerous failure mode here: it
# would keep this file green while every future status code ships untranslated.
# The floor is well under the count at the time of writing (30) so that ordinary
# churn does not trip it, but far above zero so a broken matcher cannot hide.
MIN_DISCOVERED_STATUS_CODES = 25
# Sentinels covering both call shapes the scanner has to understand: an awaited
# ``self.on_status_message(json.dumps({...}))`` and a plain
# ``await self.send_status(json.dumps({...}))``, in two different packages. A
# matcher that only handles one of them still clears the floor above.
EXPECTED_DISCOVERED_STATUS_CODES = frozenset({
    "TURN_IMAGES_TRIMMED",
    "API_KEY_REJECTED",
    "ASR_MULTIMODAL_TURN_FAILED",
    "MINI_GAME_BLOCKED_BY_EXTERNAL_ROUTE",
})


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    """Override the repo-level autouse fixture: locale coverage checks are file-only."""
    yield




def _status_sink_name(node: ast.Call) -> str | None:
    """Return the bare callee name of a call, ignoring whatever it hangs off."""
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    if isinstance(func, ast.Name):
        return func.id
    return None


def _literal_status_code(node) -> str | None:
    """Pull the literal "code" value out of a dict display, if there is one."""
    if not isinstance(node, ast.Dict):
        return None
    for key, value in zip(node.keys, node.values):
        if (
            isinstance(key, ast.Constant)
            and key.value == "code"
            and isinstance(value, ast.Constant)
            and isinstance(value.value, str)
        ):
            return value.value
    return None


def _iter_status_source_files():
    ignored_dirs = {"__pycache__", "node_modules", "dist", "build"}
    for root_name in STATUS_CODE_SOURCE_ROOTS:
        source_root = REPO_ROOT / root_name
        if not source_root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(source_root):
            dirnames[:] = [name for name in dirnames if name not in ignored_dirs]
            for filename in filenames:
                if filename.endswith(".py"):
                    yield Path(dirpath) / filename


def _discover_emitted_status_codes() -> dict[str, list[str]]:
    """Map every literal status code emitted toward the frontend to its sites.

    Only literal payloads are collected. A code assembled at runtime cannot be
    resolved statically, and guessing at one would produce false failures that
    train people to add exemptions instead of translations.
    """
    discovered: dict[str, list[str]] = {}

    for path in _iter_status_source_files():
        source = path.read_text(encoding="utf-8")
        if not may_name(source, *STATUS_MESSAGE_SINKS):
            continue  # no sink is called here, so there is nothing to collect
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _status_sink_name(node) not in STATUS_MESSAGE_SINKS:
                continue
            # The payload is normally the first positional argument, but walk
            # every argument sub-tree so a keyword form or a wrapped call is
            # still seen.
            arguments = list(node.args) + [keyword.value for keyword in node.keywords]
            for argument in arguments:
                for inner in ast.walk(argument):
                    if not isinstance(inner, ast.Call):
                        continue
                    if _status_sink_name(inner) != "dumps":
                        continue
                    for payload in inner.args:
                        code = _literal_status_code(payload)
                        if code:
                            location = f"{path.relative_to(REPO_ROOT).as_posix()}:{inner.lineno}"
                            discovered.setdefault(code, []).append(location)

    return discovered


def _flatten_leaf_strings(payload, prefix=""):
    if isinstance(payload, dict):
        for key, value in payload.items():
            dotted = f"{prefix}.{key}" if prefix else key
            yield from _flatten_leaf_strings(value, dotted)
    elif isinstance(payload, str):
        yield prefix, payload


def _iter_tracked_source_files():
    ignored_dirs = {"node_modules", "dist", "build"}
    source_roots = (REPO_ROOT / "static" / "js", REPO_ROOT / "templates")
    source_suffixes = {".html", ".js", ".jsx", ".py", ".ts", ".tsx"}
    for source_root in source_roots:
        if not source_root.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(source_root):
            dirnames[:] = [dirname for dirname in dirnames if dirname not in ignored_dirs]
            root = Path(dirpath)
            if root == LOCALES_DIR or LOCALES_DIR in root.parents:
                continue
            for filename in filenames:
                path = root / filename
                if path.suffix in source_suffixes:
                    yield path


def _extract_call(text: str, start: int) -> str | None:
    paren = text.find("(", start)
    if paren < 0:
        return None

    depth = 0
    quote = None
    escaped = False
    for index in range(paren, len(text)):
        char = text[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = None
            continue
        if char in {"'", '"', "`"}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None

def _has_nested_key(data: dict, dotted_key: str) -> bool:
    current = data
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return False
        current = current[part]
    return True


@pytest.mark.unit
def test_locale_json_objects_do_not_contain_duplicate_keys():
    duplicates: list[str] = []

    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        def reject_duplicates(pairs, *, locale_name=locale_path.name):
            result = {}
            for key, value in pairs:
                if key in result:
                    duplicates.append(f"{locale_name}: {key}")
                result[key] = value
            return result

        json.loads(
            locale_path.read_text(encoding="utf-8"),
            object_pairs_hook=reject_duplicates,
        )

    assert duplicates == []


@pytest.mark.unit
def test_required_locale_keys_exist_in_all_locales():
    missing_by_locale: dict[str, list[str]] = {}

    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        data = json.loads(locale_path.read_text(encoding="utf-8"))
        missing = [key for key in REQUIRED_KEYS if not _has_nested_key(data, key)]
        if missing:
            missing_by_locale[locale_path.name] = missing

    assert missing_by_locale == {}


@pytest.mark.unit
def test_archived_draft_card_uses_python_format_fields():
    # The server formats this card before sending it, unlike the i18next panel.
    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        labels = json.loads(locale_path.read_text(encoding="utf-8"))["lifeSurface"]
        text = labels["archivedLabel"].format(stage=3, date="2026-12-29")
        assert "3" in text and "2026-12-29" in text, locale_path.name
        assert "{" not in text and "}" not in text, locale_path.name


@pytest.mark.unit
def test_avatar_tool_rps_ui_keys_exist_in_all_locales():
    invalid_by_locale: dict[str, list[str]] = {}
    locale_paths = sorted(LOCALES_DIR.glob("*.json"))
    assert {path.name for path in locale_paths} == RPS_LOCALE_FILES

    for locale_path in locale_paths:
        data = json.loads(locale_path.read_text(encoding="utf-8"))
        invalid = []
        for key in RPS_UI_KEYS:
            if not _has_nested_key(data, key):
                invalid.append(key)
                continue
            current = data
            for part in key.split("."):
                current = current[part]
            if not isinstance(current, str) or not current.strip():
                invalid.append(key)
        if invalid:
            invalid_by_locale[locale_path.name] = invalid

    assert invalid_by_locale == {}


@pytest.mark.unit
def test_avatar_tool_rps_uses_the_confirmed_chinese_name():
    for locale_name in ("zh-CN.json", "zh-TW.json"):
        data = json.loads((LOCALES_DIR / locale_name).read_text(encoding="utf-8"))
        assert data["chat"]["toolRps"] == "猜拳"


@pytest.mark.unit
def test_avatar_tool_rps_announcement_placeholders_are_consistent():
    mismatches: dict[str, dict[str, list[str]]] = {}

    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        data = json.loads(locale_path.read_text(encoding="utf-8"))
        chat = data.get("chat", {})
        avatar_win_placeholders = re.findall(
            r"{{\s*([A-Za-z][A-Za-z0-9]*)\s*}}",
            chat.get("avatarToolRpsResultAvatarWin", ""),
        )
        announcement_placeholders = re.findall(
            r"{{\s*([A-Za-z][A-Za-z0-9]*)\s*}}",
            chat.get("avatarToolRpsRoundAnnouncement", ""),
        )
        invalid = {}
        if avatar_win_placeholders != RPS_AVATAR_WIN_PLACEHOLDERS:
            invalid[RPS_AVATAR_WIN_KEY] = avatar_win_placeholders
        if announcement_placeholders != RPS_ANNOUNCEMENT_PLACEHOLDERS:
            invalid[RPS_ANNOUNCEMENT_KEY] = announcement_placeholders
        if invalid:
            mismatches[locale_path.name] = invalid

    assert mismatches == {}


@pytest.mark.unit
def test_locale_leaf_key_sets_are_consistent():
    key_sets = {
        locale_path.name: {
            key for key, _value in _flatten_leaf_strings(
                json.loads(locale_path.read_text(encoding="utf-8"))
            )
        }
        for locale_path in sorted(LOCALES_DIR.glob("*.json"))
    }

    assert "en.json" in key_sets
    baseline = key_sets["en.json"]
    assert {name: sorted(keys ^ baseline) for name, keys in key_sets.items() if keys != baseline} == {}


@pytest.mark.unit
def test_character_manager_voice_source_labels_exist_in_all_locales():
    missing_by_locale: dict[str, list[str]] = {}

    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        data = json.loads(locale_path.read_text(encoding="utf-8"))
        missing = [key for key in CHARACTER_MANAGER_VOICE_KEYS if not _has_nested_key(data, key)]
        if missing:
            missing_by_locale[locale_path.name] = missing

    assert missing_by_locale == {}


@pytest.mark.unit
def test_voice_design_constraint_errors_exist_in_all_locales():
    missing_by_locale: dict[str, list[str]] = {}

    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        data = json.loads(locale_path.read_text(encoding="utf-8"))
        missing = [key for key in VOICE_DESIGN_ERROR_KEYS if not _has_nested_key(data, key)]
        if missing:
            missing_by_locale[locale_path.name] = missing

    assert missing_by_locale == {}


@pytest.mark.unit
def test_character_manager_voice_source_labels_do_not_use_cjk_fallbacks():
    source = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted(CHARACTER_MANAGER_JS_DIR.glob("*.js"))
    )
    relevant_start = source.index("function _panelVoiceProviderShortName(provider)")
    relevant_end = source.index("function _panelCreateVoiceSelectUi(selectEl)", relevant_start)
    relevant_source = source[relevant_start:relevant_end]
    relevant_source = re.sub(r"//.*", "", relevant_source)
    relevant_source = re.sub(r"/\*.*?\*/", "", relevant_source, flags=re.DOTALL)

    for hardcoded_label in ("其他", "本地 CosyVoice", "免费", "预制", "克隆", "描述生成"):
        assert hardcoded_label not in relevant_source


@pytest.mark.unit
def test_pngtuber_preview_labels_are_localized():
    mismatches: dict[str, tuple[str | None, str | None]] = {}

    for locale_name, expected in PNG_TUBER_PREVIEW_LABELS.items():
        data = json.loads((LOCALES_DIR / locale_name).read_text(encoding="utf-8"))
        live2d = data.get("live2d") if isinstance(data, dict) else None
        actual = (
            live2d.get("pngtuberTalkPreview") if isinstance(live2d, dict) else None,
            live2d.get("pngtuberStatePreview") if isinstance(live2d, dict) else None,
        )
        if actual != expected:
            mismatches[locale_name] = actual

    assert mismatches == {}


@pytest.mark.unit
def test_pngtuber_upload_choice_labels_are_localized():
    mismatches: dict[str, tuple[str | None, str | None]] = {}

    for locale_name, expected in PNG_TUBER_UPLOAD_LABELS.items():
        data = json.loads((LOCALES_DIR / locale_name).read_text(encoding="utf-8"))
        live2d = data.get("live2d") if isinstance(data, dict) else None
        actual = (
            live2d.get("pngtuberImportProjectFile") if isinstance(live2d, dict) else None,
            live2d.get("pngtuberImportFolder") if isinstance(live2d, dict) else None,
        )
        if actual != expected:
            mismatches[locale_name] = actual

    assert mismatches == {}


@pytest.mark.unit
def test_error_placeholder_i18n_calls_pass_error_params():
    locale_error_keys: dict[str, set[str]] = {}
    for locale_path in sorted(LOCALES_DIR.glob("*.json")):
        payload = json.loads(locale_path.read_text(encoding="utf-8"))
        locale_error_keys[locale_path.name] = {
            key for key, value in _flatten_leaf_strings(payload) if "{{error}}" in value
        }

    assert "en.json" in locale_error_keys, "en.json locale file not found - ensure it exists in the locales directory"
    baseline = locale_error_keys["en.json"]
    assert all(keys == baseline for keys in locale_error_keys.values())

    source_texts = [
        (path, path.read_text(encoding="utf-8", errors="ignore"))
        for path in _iter_tracked_source_files()
    ]
    missing_error_params: list[str] = []

    for key in sorted(baseline):
        pattern = re.compile(r"(?:window\.)?t\s*\(\s*['\"`]" + re.escape(key) + r"['\"`]")
        for path, source in source_texts:
            if key not in source:
                continue  # the pattern spells the key out
            for match in pattern.finditer(source):
                call = _extract_call(source, match.start())
                line = source.count("\n", 0, match.start()) + 1
                if call is None or not re.search(r"\berror\s*:", call):
                    missing_error_params.append(f"{path.relative_to(REPO_ROOT)}:{line}: {key}")

    assert missing_error_params == []


@pytest.mark.unit
def test_status_code_scanner_actually_finds_the_known_emitters():
    """Guard the guard: a scanner that matches nothing must not pass as clean."""
    missing_roots = [
        root_name
        for root_name in STATUS_CODE_SOURCE_ROOTS
        if not (REPO_ROOT / root_name).is_dir()
    ]
    assert missing_roots == []

    discovered = _discover_emitted_status_codes()

    assert len(discovered) >= MIN_DISCOVERED_STATUS_CODES, (
        f"only {len(discovered)} status code(s) discovered under "
        f"{list(STATUS_CODE_SOURCE_ROOTS)}; the scanner is probably no longer "
        f"matching the emit sites: {sorted(discovered)}"
    )
    assert EXPECTED_DISCOVERED_STATUS_CODES - set(discovered) == set()


@pytest.mark.unit
def test_emitted_status_codes_are_translated_in_all_locales():
    discovered = _discover_emitted_status_codes()
    locale_paths = sorted(LOCALES_DIR.glob("*.json"))
    assert {path.name for path in locale_paths} == RPS_LOCALE_FILES

    untranslated: dict[str, list[str]] = {}
    for locale_path in locale_paths:
        errors = json.loads(locale_path.read_text(encoding="utf-8")).get("errors", {})
        missing = [
            f"{code} (emitted at {', '.join(sorted(sites))})"
            for code, sites in sorted(discovered.items())
            if not isinstance(errors.get(code), str) or not errors[code].strip()
        ]
        if missing:
            untranslated[locale_path.name] = missing

    assert untranslated == {}

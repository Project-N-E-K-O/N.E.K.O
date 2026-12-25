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

"""Character manager error copy: stable refusal codes and message keys translate through the frontend."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.node_harness import run_node_script

PROJECT_ROOT = Path(__file__).resolve().parents[2]
JS_DIR = PROJECT_ROOT / "static" / "js" / "character_card_manager"
LOCALE_DIR = PROJECT_ROOT / "static" / "locales"
CORE_JS = JS_DIR / "core-and-upload.js"


@pytest.mark.unit
def test_character_api_error_message_translates_and_falls_back():
    node_path = shutil.which("node")
    if node_path is None:
        pytest.skip("node is required to run the character error message contract")
    script = f"""
const fs = require('fs');
const core = fs.readFileSync({json.dumps(CORE_JS.as_posix())}, 'utf8').replace(/\\r\\n/g, '\\n');
const start = core.indexOf('const CHARACTER_API_ERROR_I18N_KEYS');
const fnStart = core.indexOf('function characterApiErrorMessage');
const end = core.indexOf('\\n}}', fnStart) + 2;
if (start < 0 || fnStart < 0 || end < 2) throw new Error('characterApiErrorMessage definition not found');
const snippet = core.slice(start, end);
function load(window) {{
  return new Function('window', snippet + '; return characterApiErrorMessage;')(window);
}}
const calls = [];
const translated = load({{ t: (key, params) => {{ calls.push([key, params]); return key === 'character.visitDataAmbiguous'
  ? 'between ' + params.first + ' and ' + params.second : 'busy copy'; }} }});
const ambiguous = translated({{
  success: false, error_code: 'VISIT_DATA_AMBIGUOUS', message_key: 'character.visitDataAmbiguous',
  message_params: {{ first: 'Old', second: 'Other' }}, message: 'English fallback', error: 'English fallback',
}}, 'fallback');
const busyByCode = translated({{ error_code: 'VISIT_DATA_BUSY', error: 'English busy' }});
const untranslated = load({{ t: key => key }});
const fallback = untranslated({{ message_key: 'character.visitDataAmbiguous', message: 'English message', error: 'English error' }});
const errorOnly = load(undefined)({{ error_code: 'VISIT_DATA_BUSY', error: 'English error' }}, 'fallback');
const empty = load(undefined)({{}}, 'fallback');
process.stdout.write(JSON.stringify({{ ambiguous, busyByCode, calls, fallback, errorOnly, empty }}));
"""
    proc = run_node_script(node_path, script, rerun_safe=True, capture_output=True, check=True, timeout=30)
    data = json.loads(proc.stdout)
    assert data["ambiguous"] == "between Old and Other"
    assert data["busyByCode"] == "busy copy"
    assert data["calls"][0] == ["character.visitDataAmbiguous", {"first": "Old", "second": "Other"}]
    assert data["calls"][1] == ["character.visitDataBusy", {}]
    assert data["fallback"] == "English message"
    assert data["errorOnly"] == "English error"
    assert data["empty"] == "fallback"


@pytest.mark.unit
@pytest.mark.parametrize(
    "relative, markers",
    [
        ("card-form-and-actions.js", ["characterApiErrorMessage(result", "characterApiErrorMessage(errorJson", "characterApiErrorMessage(data"]),
        ("character-data-and-transfer.js", [
            "characterApiErrorMessage(errData", "characterApiErrorMessage(errorData", "characterApiErrorMessage(created",
        ]),
        ("subscriptions-and-scan.js", ["characterApiErrorMessage(addResult"]),
        ("master-profile.js", ["characterApiErrorMessage(result", "characterApiErrorMessage(payload"]),
    ],
)
def test_character_mutation_errors_use_the_shared_translator(relative, markers):
    source = (JS_DIR / relative).read_text(encoding="utf-8")
    for marker in markers:
        assert marker in source, f"{relative} must format refusal payloads with {marker}"


@pytest.mark.unit
def test_character_visit_refusal_copy_is_defined_for_every_locale():
    locales = sorted(LOCALE_DIR.glob("*.json"))
    assert {path.stem for path in locales} >= {"zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
    for path in locales:
        payload = json.loads(path.read_text(encoding="utf-8"))
        character = payload["character"]
        assert isinstance(character.get("visitDataBusy"), str) and character["visitDataBusy"]
        ambiguous = character.get("visitDataAmbiguous")
        assert isinstance(ambiguous, str) and "{{first}}" in ambiguous and "{{second}}" in ambiguous
        # Character-management copy must not tell the user to download again.
        assert ambiguous != payload["cloudsave"]["error"]["visitDataAmbiguous"]

    core = CORE_JS.read_text(encoding="utf-8")
    assert "'character.visitDataBusy'" in core
    assert "'character.visitDataAmbiguous'" in core

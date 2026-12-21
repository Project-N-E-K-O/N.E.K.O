# N.E.K.O. Automated Test Suite

This directory contains the automated test suite for Project N.E.K.O.

## Voice input test organization

- `unit/asr_runtime/` groups Core/independent ASR tests by routing, endpointing,
  overlap/pre-roll, delivery, ownership, cancellation, and recovery.
- `unit/activation/` keeps activation tests together; handoff tests are grouped
  by success, failure, cancellation, and authority.
- `unit/websocket_static/` groups frontend source contracts and Node harness
  tests by status, preview, settings synchronization, and session/microphone control.
  The Node CI shard also runs the microphone recovery route harness in
  `tests/frontend/test_game_voice_control_runtime.js`.
- `support/` contains shared fakes and environment construction. Package-local
  `_scenarios.py` modules retain shared helpers with scenario assertions; helpers
  used by only one test module stay in that module.

Keep the existing test names, decorators, fixture scopes, and module markers
when moving tests. In ASR files, `_contract` and `_runtime` suffixes preserve the
`unit_fast` and `runtime` CI populations. Frontend `_contract` and `_process`
suffixes distinguish source checks from subprocess tests where a theme has both.
The CI shards discover `tests/unit` recursively and select by marker.

Prefer behavior boundaries over a fixed line count. In particular,
`unit/websocket_static/test_settings_cas_conflict.py` exceeds 1,000 lines because
its single original test embeds a complete Node scenario. It remains intact to
preserve its assertions and event ordering. Several other settings files contain
only one or two substantial Node scenarios for the same reason; small source
contracts stay separate from runtime/subprocess tests to preserve their CI markers.

## Prerequisites

- Python 3.11+
- [uv](https://github.com/astral-sh/uv) (Fast Python package installer and resolver)

## Setup

1.  **Install dependencies**:
    ```bash
    uv sync
    ```

2.  **Install Playwright browsers** (for frontend and e2e tests):
    ```bash
    uv run playwright install
    ```
    `tests/conftest.py` also tries to install Chromium when it is missing, except
    when pytest is given only `tests/unit` files that never mention Playwright
    (that install takes minutes on a fresh CI runner).

3.  **Prepare API Keys**:
    -   Copy `tests/api_keys.json.template` to `tests/api_keys.json`.
    -   Fill in your API keys (OpenAI, Qwen, etc.).

4.  **Prepare Test Data** (optional, for vision tests):
    -   Place a screenshot at `tests/test_inputs/screenshot.png`.
    -   See `tests/test_inputs/script.md` for recording scripts.

## Running Tests

> **IMPORTANT**: All commands must be run using `uv run` to ensure the correct environment.

### Run All Tests (excluding e2e)
```bash
uv run pytest tests/ -s
```

### Run Unit Tests Only
Tests for `OmniOfflineClient`, `OmniRealtimeClient`, and provider API connectivity.
```bash
uv run pytest tests/unit -s
```

### Run Human-Like Multi-Model Evaluation
Standalone framework for evaluating naturalness, empathy, lifelikeness, continuity, and low AI-ness across multiple chat models.
```bash
uv run python tests/unit/run_human_like_multi_model_eval.py
```
See `tests/unit/README_human_like_eval.md` for full documentation.

### Run Frontend Integration Tests
Tests for Settings, Character Manager, Memory Browser, Voice Clone, and Emotion Manager pages.
```bash
uv run pytest tests/frontend -s
```

### Run End-to-End (E2E) Tests
Full user journey tests (requires `--run-e2e` flag):
```bash
uv run pytest tests/e2e --run-e2e -s
```

## Test Structure

```
tests/
├── conftest.py              # Shared fixtures (server, page, data dir)
├── api_keys.json            # API keys (gitignored)
├── unit/
│   ├── test_providers.py    # Multi-provider API test (Text/TTS/Voice/Video)
│   ├── test_text_chat.py    # OmniOfflineClient text + vision chat
│   ├── test_voice_session.py# OmniRealtimeClient WebSocket session
│   ├── test_video_session.py# OmniRealtimeClient video/screen streaming
│   ├── run_human_like_multi_model_eval.py # Human-like multi-model evaluation runner
│   ├── human_like_eval_config.py # Human-like scenario bank and scoring configuration
│   ├── human_like_eval_targets.py # Model target list and scenario-set switch
│   ├── human_like_eval_personas.py # Shared persona presets for evaluated models
│   └── README_human_like_eval.md # Detailed docs for the human-like evaluation framework
├── frontend/
│   ├── test_api_settings.py # API key settings page
│   ├── test_character_card_manager_regressions.py # Character management page
│   ├── test_memory_browser.py # Memory browser page
│   ├── test_voice_clone.py  # Voice clone page
│   └── test_emotion.py      # Live2D + VRM emotion manager pages
├── e2e/
│   └── test_e2e_full_flow.py# Full app journey (8 stages)
├── utils/
│   └── llm_judger.py        # LLM-based response quality evaluator
└── test_inputs/
    ├── script.md            # Recording scripts for audio tests
    └── screenshot.png       # Test screenshot for vision tests
```

## Key Fixtures

| Fixture | Scope | Description |
|---|---|---|
| `loaded_api_keys` | session | Loads API keys from `api_keys.json` |
| `clean_user_data_dir` | session | Temp directory for isolated config/memory |
| `running_server` | session | Starts the FastAPI backend on a random port |
| `mock_page` | function | Playwright page with error monitoring |
| `llm_judger` | session | LLM-based test output evaluator |

## Markers

| Marker | Flag |Description |
|---|---|---|
| `unit` | (none) | Unit tests, run by default |
| `frontend` | (none) | Frontend integration tests, run by default |
| `e2e` | `--run-e2e` | End-to-end tests, skipped unless flagged |
| `manual` | `--run-manual` | Manual tests, skipped unless flagged |
## LLM Judger & Reports

The test suite includes an **LLM Judger** (`tests/utils/llm_judger.py`) that evaluates the quality and correctness of AI responses using various LLM providers (OpenAI, SiliconFlow, Qwen, GLM) with automatic fallback.

### Evaluation Modes

| Mode | Method | Description |
|---|---|---|
| Single-check | `judge()` | Evaluates one input→output pair against criteria (YES/NO) |
| Conversation | `judge_conversation()` | Evaluates a full multi-turn conversation holistically with 5-dimension scoring |

**Conversation Quality Dimensions** (each scored 1-10):
- Coherence, Context Retention, Character Consistency, Response Quality, Engagement

### Report Generation
When tests involving the `llm_judger` are run, results are collected and a **narrative report** is generated at the end of the test session.

- **Storage Location**: `tests/reports/`
- **File Format**: 
  - `test_report_YYYYMMDD_HHMMSS.json`: Machine-readable results with full input/output/verdicts/scores.
  - `test_report_YYYYMMDD_HHMMSS.md`: **LLM-generated narrative report** with executive summary, detailed analysis, and recommendations. Falls back to table format if LLM is unavailable.

### LLM Provider Configuration
The judger uses keys defined in `tests/api_keys.json`. It will attempt to use providers in order of preference and skip those with missing or placeholder keys (e.g., `sk-...`).

## Human-Like Evaluation Framework

This repository also includes a separate human-like multi-model evaluation framework focused on:

- naturalness
- empathy
- lifelikeness
- context retention
- engagement
- persona warmth
- AI-ness penalty

It has its own:

- scenario bank
- persona presets
- batch runner
- Chinese judging prompts
- normalized 100-point overall score
- report generation flow

Documentation:

- `tests/unit/README_human_like_eval.md`

Important:

- Future changes to this framework should be documented in `tests/unit/README_human_like_eval.md`.

---
*(Note: Reports are gitignored and will not be committed to the repository)*

## Unit test shards

Pull requests run the four behavior markers in `unit-test-shards.yml`, while
`unit-tests.yml` runs the remaining unmarked unit tests:
`unit_fast`, `runtime`, `integration_serial`, and `frontend_contract`, plus the
Node frontend contract test. The same shard job also runs the root-level
`tests/unit/*.test.js` node:test suites, which pytest never collects. Each
Python shard fails if its marker selects no tests (pytest exit code 5).

A shard does not collect all of `tests/unit`:
`scripts/ci/select_shard_files.py` passes pytest only the test files whose
source contains `mark.<marker>`, and the shard still filters with `-m`. Write
the marker in the test file itself (module `pytestmark`, a class or function
decorator, or `pytest.param(..., marks=...)`). A marker that only arrives
through another module (an imported base class or decorator, a conftest hook)
is invisible to the selector; the `shard selection audit` job compares every
selection with a full collection on each push to `main` and fails when the
test ids differ.

The unmarked remainder of `tests/unit` is too slow (30+ minutes) for every
pull request. `unit-tests.yml` runs all of it only on pushes to `main` and on
manual dispatch; on a pull request, `scripts/ci/select_related_tests.py`
picks the files that import (directly, or through test helpers) or name a
changed file. It runs partial selections in up to four Windows shards and
forced full selections in up to six, all summarised by the
`Unit pytest (related)` check. When a test workflow fails on `main`,
`main-red-reporter.yml` opens or updates a `main-red` issue listing the
failed tests and the suspect commits. A new test helper that tests import is
picked up automatically; a test that reaches code some other way (a path
built at runtime, a subprocess) should name the file it covers so the
selector can find it.

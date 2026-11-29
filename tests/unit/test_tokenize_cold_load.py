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
"""Regressions for cold tiktoken loading, concurrency, startup warmup, and CI pre-warming.

Issue #4238 failed in ``unit-fast (Windows)`` when the first knowledge query
rendering a short card called ``truncate_to_tokens`` -> ``tiktoken.get_encoding``
on a fresh runner with no cached ``o200k_base`` blob, blowing past the 1.5 s
query budget. Even with a warm disk cache, cold in-process loading exceeds
``QueryEngine``'s 150 ms render reserve. These tests pin:

- Short texts within the UTF-8 byte bound skip encoder loading completely.
- Concurrent cold ``_get_encoder`` calls serialize and retry a single Windows
  ``FileExistsError`` cache-rename race instead of permanently caching ``None``.
- ``utils.tokenize`` keeps ``tiktoken`` lazy at import time while registering
  ``utils.tokenize:DEFAULT_ENCODER`` in ``MAIN_SERVER_WARMUP``.
- ``scripts/ci/warm_tiktoken_cache.py`` and every Windows unit-test workflow
  warm ``o200k_base`` into ``TIKTOKEN_CACHE_DIR`` before pytest workers start.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from config import PERSONA_RENDER_ENCODING
from tests.process_isolation import child_process_env
from utils import module_warmup, tokenize

pytestmark = pytest.mark.unit_fast

REPO_ROOT = Path(__file__).resolve().parents[2]
WARM_SCRIPT = REPO_ROOT / "scripts" / "ci" / "warm_tiktoken_cache.py"


@pytest.fixture
def isolated_tokenize_cache():
    """Snapshot and restore utils.tokenize encoder state around a test."""
    with tokenize._ENCODER_LOCK:
        saved_encoders = dict(tokenize._ENCODERS)
        saved_warned = tokenize._FALLBACK_WARNED
        tokenize._ENCODERS.clear()
        tokenize._FALLBACK_WARNED = False
    try:
        yield
    finally:
        with tokenize._ENCODER_LOCK:
            tokenize._ENCODERS.clear()
            tokenize._ENCODERS.update(saved_encoders)
            tokenize._FALLBACK_WARNED = saved_warned


def _load_warm_script():
    spec = importlib.util.spec_from_file_location("warm_tiktoken_cache_under_test", WARM_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_truncate_short_text_within_utf8_byte_bound_skips_encoder(monkeypatch):
    calls: list[str] = []

    def _forbidden_get_encoder(encoding: str):
        calls.append(encoding)
        raise AssertionError("encoder must not be loaded when UTF-8 bytes already fit the budget")

    monkeypatch.setattr(tokenize, "_get_encoder", _forbidden_get_encoder)

    # Exact cases from issue #4238 and the 300 ms fallback test.
    short_ascii = "violetgardentarget is reference Z."
    short_cjk = "绝绝子是网络流行语，表示非常好，常用来夸赞。"
    assert tokenize.truncate_to_tokens(short_ascii, 360) == short_ascii
    assert tokenize.truncate_to_tokens(short_cjk, 360) == short_cjk
    assert tokenize.truncate_head_tail_tokens(short_ascii, 20, 20) == short_ascii

    # Exact UTF-8 byte boundary (ASCII 1 B, CJK 3 B, emoji 4 B).
    assert tokenize.truncate_to_tokens("abcd", 4) == "abcd"
    assert tokenize.truncate_to_tokens("中文", 6) == "中文"
    assert tokenize.truncate_to_tokens("🧪", 4) == "🧪"
    assert tokenize.truncate_head_tail_tokens("中文", 3, 3) == "中文"
    assert calls == []


def test_truncate_over_utf8_byte_bound_still_uses_encoder(monkeypatch):
    calls: list[str] = []

    def _record_and_fallback(encoding: str):
        calls.append(encoding)
        return None

    monkeypatch.setattr(tokenize, "_get_encoder", _record_and_fallback)

    # 5 bytes > budget 4 must invoke the encoder (here falling back to heuristic).
    assert tokenize.truncate_to_tokens("abcde", 4) == "abcd"
    assert tokenize.truncate_head_tail_tokens("abcdefghij", 3, 3, separator="..") == "a..hij"
    assert calls == [PERSONA_RENDER_ENCODING, PERSONA_RENDER_ENCODING]


def test_import_and_short_truncation_never_import_tiktoken_in_fresh_process(tmp_path):
    cache_dir = tmp_path / "empty_tiktoken_cache"
    cache_dir.mkdir()
    env = child_process_env(tmp_path)
    env["TIKTOKEN_CACHE_DIR"] = str(cache_dir)
    env["PYTHONIOENCODING"] = "utf-8"

    probe = (
        "import sys; "
        "from utils import tokenize; "
        "assert 'tiktoken' not in sys.modules, 'import utils.tokenize loaded tiktoken'; "
        "s = 'violetgardentarget is reference Z.'; "
        "assert tokenize.truncate_to_tokens(s, 360) == s; "
        "assert tokenize.truncate_head_tail_tokens(s, 20, 20) == s; "
        "assert 'tiktoken' not in sys.modules, 'short truncation loaded tiktoken'; "
        "assert not tokenize._ENCODERS; "
        "print('OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "OK" in proc.stdout
    assert list(cache_dir.iterdir()) == []


def test_get_encoder_serializes_concurrent_cold_loads(isolated_tokenize_cache, monkeypatch):
    sentinel = object()
    load_started = threading.Event()
    allow_finish = threading.Event()
    calls = 0

    def _slow_get_encoding(name: str):
        nonlocal calls
        calls += 1
        load_started.set()
        assert allow_finish.wait(timeout=5.0), "test did not release slow load"
        return sentinel

    fake_tiktoken = MagicMock()
    fake_tiktoken.get_encoding.side_effect = _slow_get_encoding
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)

    worker_count = 4
    start_barrier = threading.Barrier(worker_count)
    results: list[object] = [None] * worker_count
    errors: list[BaseException] = []

    def _worker(index: int) -> None:
        try:
            start_barrier.wait(timeout=5.0)
            results[index] = tokenize._get_encoder(PERSONA_RENDER_ENCODING)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=_worker, args=(i,)) for i in range(worker_count)]
    try:
        for thread in threads:
            thread.start()
        assert load_started.wait(timeout=5.0)
        # Hold the first loader open briefly so sibling threads definitely enter
        # _get_encoder while the load is in flight (would overlap without lock).
        import time

        time.sleep(0.05)
        allow_finish.set()
        for thread in threads:
            thread.join(timeout=5.0)
            assert not thread.is_alive()
    finally:
        allow_finish.set()
        for thread in threads:
            thread.join(timeout=2.0)

    assert not errors
    assert calls == 1
    assert all(item is sentinel for item in results)


def test_get_encoder_retries_once_on_windows_cache_rename_race(isolated_tokenize_cache, monkeypatch):
    sentinel = object()
    attempts = 0

    def _race_once(name: str):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise FileExistsError(17, "Cannot create a file when that file already exists")
        return sentinel

    fake_tiktoken = MagicMock()
    fake_tiktoken.get_encoding.side_effect = _race_once
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)

    enc = tokenize._get_encoder(PERSONA_RENDER_ENCODING)
    assert enc is sentinel
    assert attempts == 2
    assert tokenize._ENCODERS[PERSONA_RENDER_ENCODING] is sentinel


def test_get_encoder_falls_back_when_file_exists_error_persists(isolated_tokenize_cache, monkeypatch):
    attempts = 0

    def _always_race(name: str):
        nonlocal attempts
        attempts += 1
        raise FileExistsError(17, "persistent rename error")

    fake_tiktoken = MagicMock()
    fake_tiktoken.get_encoding.side_effect = _always_race
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)

    assert tokenize._get_encoder(PERSONA_RENDER_ENCODING) is None
    assert attempts == 2
    assert tokenize._ENCODERS[PERSONA_RENDER_ENCODING] is None


def test_default_encoder_warmup_entry_registered_and_warms_cache(isolated_tokenize_cache, monkeypatch):
    entry = "utils.tokenize:DEFAULT_ENCODER"
    assert entry in module_warmup.MAIN_SERVER_WARMUP
    assert entry not in module_warmup._ENTRY_GATES
    # Keep it last so an uncached network fetch cannot delay earlier warmups.
    assert module_warmup.MAIN_SERVER_WARMUP[-1] == entry

    sentinel = object()
    fake_tiktoken = MagicMock()
    fake_tiktoken.get_encoding.return_value = sentinel
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)

    module_warmup._warm_one(entry)
    assert tokenize._ENCODERS[PERSONA_RENDER_ENCODING] is sentinel
    fake_tiktoken.get_encoding.assert_called_once_with(PERSONA_RENDER_ENCODING)

    with pytest.raises(AttributeError):
        getattr(tokenize, "NON_EXISTENT_TOKENIZE_ATTR")


def test_warm_tiktoken_cache_retries_and_exports_github_env(tmp_path, monkeypatch, capsys):
    warm = _load_warm_script()
    cache_dir = tmp_path / "cache"
    github_env = tmp_path / "github_env.txt"
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "original-cache-dir")

    sleeps: list[float] = []
    calls = 0

    def _flaky_loader(encoding: str):
        nonlocal calls
        calls += 1
        assert os.environ["TIKTOKEN_CACHE_DIR"] == str(cache_dir.resolve())
        if calls < 3:
            raise ConnectionError("transient azure blob timeout")
        # Simulate tiktoken leaving a stray .tmp and writing the real blob.
        (cache_dir / "partial.tmp").write_bytes(b"incomplete")
        (cache_dir / "o200k_blob").write_bytes(b"ok")
        return object()

    ok, count, err = warm.warm_cache(
        cache_dir,
        encoding="o200k_base",
        attempts=3,
        retry_delay=0.25,
        loader=_flaky_loader,
        sleep=sleeps.append,
    )
    assert ok is True
    assert count == 1
    assert err == ""
    assert calls == 3
    assert sleeps == [0.25, 0.25]
    assert os.environ["TIKTOKEN_CACHE_DIR"] == "original-cache-dir"

    # Empty cache dir (or .tmp-only dir) does not count as warmed.
    empty_dir = tmp_path / "empty"
    ok_empty, count_empty, err_empty = warm.warm_cache(
        empty_dir,
        attempts=1,
        retry_delay=0.0,
        loader=lambda _enc: (empty_dir / "only.tmp").write_bytes(b"tmp"),
        sleep=lambda _s: None,
    )
    assert ok_empty is False and count_empty == 0 and "empty" in err_empty

    # CLI success writes TIKTOKEN_CACHE_DIR to GITHUB_ENV; failure does not.
    monkeypatch.setattr(warm, "warm_cache", lambda *a, **k: (True, 1, ""))
    rc = warm.main(["--cache-dir", str(cache_dir), "--github-env", str(github_env)])
    assert rc == 0
    assert github_env.read_text(encoding="utf-8") == f"TIKTOKEN_CACHE_DIR={cache_dir.resolve()}\n"
    assert "[warm-tiktoken] ready:" in capsys.readouterr().out

    failed_env = tmp_path / "failed_env.txt"
    monkeypatch.setattr(warm, "warm_cache", lambda *a, **k: (False, 0, "network down"))
    assert warm.main(["--cache-dir", str(cache_dir), "--github-env", str(failed_env)]) == 0
    assert not failed_env.exists()
    assert "[warm-tiktoken] WARNING:" in capsys.readouterr().err
    assert warm.main(["--cache-dir", str(cache_dir), "--strict"]) == 1


def test_ci_python_test_workflows_warm_tiktoken_before_pytest():
    targets = (
        (".github/workflows/unit-test-shards.yml", "python-shard", "uv run pytest"),
        (".github/workflows/unit-tests.yml", "unit-pytest", "uv run pytest"),
        (".github/workflows/unit-tests.yml", "unit-pytest-related-shard", "uv run pytest"),
        (".github/workflows/random-order-tests.yml", "random-order-pytest", "uv run pytest"),
    )
    for rel_path, job_name, pytest_marker in targets:
        workflow = yaml.safe_load((REPO_ROOT / rel_path).read_text(encoding="utf-8"))
        steps = workflow["jobs"][job_name]["steps"]
        warm_indices = [
            idx
            for idx, step in enumerate(steps)
            if "scripts/ci/warm_tiktoken_cache.py" in step.get("run", "")
        ]
        assert len(warm_indices) == 1, f"{rel_path}:{job_name} must warm tiktoken cache once"
        warm_step = steps[warm_indices[0]]
        assert "--cache-dir" in warm_step["run"]
        assert "--github-env" in warm_step["run"]
        pytest_indices = [
            idx for idx, step in enumerate(steps) if pytest_marker in step.get("run", "")
        ]
        assert pytest_indices, f"{rel_path}:{job_name} missing pytest step"
        assert warm_indices[0] < pytest_indices[0], (
            f"{rel_path}:{job_name} must warm tiktoken cache before running pytest"
        )

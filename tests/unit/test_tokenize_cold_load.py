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

- Short texts within the UTF-8 byte bound skip encoder loading completely, while
  long texts (``len(text) > budget``) short-circuit before UTF-8 encoding.
- Concurrent cold ``_get_encoder`` calls serialize and retry a single Windows
  ``FileExistsError`` cache-rename race instead of permanently caching ``None``.
- Background warmup (``utils.tokenize:DEFAULT_ENCODER``) leaves ``_ENCODERS``
  unpoisoned on transient boot-time errors, runs on a dedicated daemon thread
  decoupled from ``MAIN_SERVER_WARMUP`` / ``_gated_running``, is wired into
  both ``main_server`` and ``memory_server`` startup, and is guarded against
  module-scope imports by ``scripts/check_startup_import_lazy.py``.
- ``scripts/ci/warm_tiktoken_cache.py`` and every Windows unit-test workflow
  warm ``o200k_base`` into ``TIKTOKEN_CACHE_DIR`` before pytest workers start.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import yaml

from config import PERSONA_RENDER_ENCODING
from tests.process_isolation import child_process_env
from utils import module_warmup, tokenize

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


@pytest.mark.unit_fast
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


@pytest.mark.unit_fast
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

    # Long text (len(text) > budget) must skip the fast-path str.encode() copy.
    encode_calls = 0

    class _TrackedStr(str):
        def encode(self, *args, **kwargs):
            nonlocal encode_calls
            encode_calls += 1
            return super().encode(*args, **kwargs)

    fake_enc = MagicMock()
    fake_enc.encode.side_effect = lambda text, **_kw: list(range(len(text)))
    fake_enc.decode.side_effect = lambda toks: "x" * len(toks)
    monkeypatch.setattr(tokenize, "_get_encoder", lambda _encoding: fake_enc)

    long_text = _TrackedStr("a" * 500)
    assert tokenize.truncate_to_tokens(long_text, 10) == "x" * 10
    assert tokenize.truncate_head_tail_tokens(long_text, 6, 6, separator="..") == "xxxx..xxxxxx"
    assert encode_calls == 0


@pytest.mark.integration_serial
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


@pytest.mark.integration_serial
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


@pytest.mark.unit_fast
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


@pytest.mark.unit_fast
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


@pytest.mark.unit_fast
def test_warmup_transient_failure_does_not_poison_encoder_cache(isolated_tokenize_cache, monkeypatch):
    sentinel = object()
    attempts = 0

    def _transient_then_ok(name: str):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("network not ready at boot")
        return sentinel

    fake_tiktoken = MagicMock()
    fake_tiktoken.get_encoding.side_effect = _transient_then_ok
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)
    monkeypatch.setattr(module_warmup, "_failed_entries", set())
    monkeypatch.setattr(module_warmup, "_failure_counts", {})

    # Background warmup uses _warm_entries -> DEFAULT_ENCODER (cache_failure=False).
    # A boot-time transient network error must not poison _ENCODERS with None.
    module_warmup._warm_entries(module_warmup.TOKENIZER_WARMUP, "tokenizer")
    assert PERSONA_RENDER_ENCODING not in tokenize._ENCODERS
    assert tokenize._FALLBACK_WARNED is False

    # Later real call succeeds once network is back.
    assert tokenize._get_encoder(PERSONA_RENDER_ENCODING) is sentinel
    assert tokenize._ENCODERS[PERSONA_RENDER_ENCODING] is sentinel
    assert attempts == 2


@pytest.mark.unit_fast
def test_default_encoder_warmup_decoupled_from_gated_worker_and_guarded_by_lazy_gate(
    isolated_tokenize_cache, monkeypatch
):
    from scripts.check_startup_import_lazy import BANNED_SYMBOLS, check_source

    entry = "utils.tokenize:DEFAULT_ENCODER"
    # Kept off MAIN_SERVER_WARMUP so an uncached requests.get inside tiktoken
    # cannot hold _gated_running and starve request_config_rewarm().
    assert entry not in module_warmup.MAIN_SERVER_WARMUP
    assert module_warmup.TOKENIZER_WARMUP == (entry,)
    assert module_warmup.MEMORY_SERVER_WARMUP == (entry,)

    sentinel = object()
    fake_tiktoken = MagicMock()
    fake_tiktoken.get_encoding.return_value = sentinel
    monkeypatch.setitem(sys.modules, "tiktoken", fake_tiktoken)

    module_warmup._warm_one(entry)
    assert tokenize._ENCODERS[PERSONA_RENDER_ENCODING] is sentinel
    fake_tiktoken.get_encoding.assert_called_once_with(PERSONA_RENDER_ENCODING)

    with pytest.raises(AttributeError):
        getattr(tokenize, "NON_EXISTENT_TOKENIZE_ATTR")

    # Guard against module-scope imports / reads re-introducing eager tiktoken loading.
    assert ("utils.tokenize", "DEFAULT_ENCODER") in BANNED_SYMBOLS
    for bad_src in (
        "from utils.tokenize import DEFAULT_ENCODER\n",
        "import utils.tokenize as tok\nENC = tok.DEFAULT_ENCODER\n",
    ):
        violations = check_source(Path("app/fake_module.py"), bad_src, ast.parse(bad_src))
        assert len(violations) == 1 and "DEFAULT_ENCODER" in violations[0][2]
    good_src = "from utils.tokenize import truncate_to_tokens\n"
    assert check_source(Path("app/fake_module.py"), good_src, ast.parse(good_src)) == []


@pytest.mark.integration_serial
def test_memory_server_warmup_populates_its_own_process_without_main_sdks(
    tmp_path, isolated_tokenize_cache
):
    assert module_warmup.MEMORY_SERVER_WARMUP == ("utils.tokenize:DEFAULT_ENCODER",)
    assert not tokenize._ENCODERS

    env = child_process_env(tmp_path)
    # Remove PYTEST_CURRENT_TEST in the child so start_memory_server_warmup runs
    # its real daemon thread inside the simulated standalone memory_server process.
    env.pop("PYTEST_CURRENT_TEST", None)
    env["PYTHONIOENCODING"] = "utf-8"

    probe = "\n".join([
        "import sys, threading, types",
        "from config import PERSONA_RENDER_ENCODING",
        "from utils import module_warmup, tokenize",
        "calls = []",
        "sentinel = object()",
        "fake = types.ModuleType('tiktoken')",
        "fake.get_encoding = lambda name: (calls.append(name), sentinel)[1]",
        "sys.modules['tiktoken'] = fake",
        "assert module_warmup.start_memory_server_warmup() is True",
        "assert module_warmup.start_memory_server_warmup() is False",
        "for t in [t for t in threading.enumerate() if t.name == 'module-warmup-memory']:",
        "    t.join(timeout=5.0)",
        "assert tokenize._ENCODERS.get(PERSONA_RENDER_ENCODING) is sentinel",
        "assert calls == [PERSONA_RENDER_ENCODING]",
        "assert module_warmup._gated_started is False",
        "leaked = [m for m in ('openai', 'anthropic', 'bs4', 'pyncm_async', 'google.genai') if m in sys.modules]",
        "assert not leaked, f'main-only SDKs loaded in memory process: {leaked}'",
        "print('MEMORY_WARMED_OK')",
    ])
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
    assert "MEMORY_WARMED_OK" in proc.stdout
    # Separate process isolation: warming memory_server did not populate the parent.
    assert not tokenize._ENCODERS


@pytest.mark.unit_fast
def test_tokenizer_warmup_is_idempotent_and_wired_into_both_servers(monkeypatch):
    # Under pytest, start_memory_server_warmup and start_tokenizer_warmup remain no-ops.
    assert module_warmup.start_memory_server_warmup() is False
    assert module_warmup.start_tokenizer_warmup() is False

    monkeypatch.setattr(module_warmup, "_under_pytest", lambda: False)
    monkeypatch.setattr(module_warmup, "_tokenizer_warmup_started", False)
    monkeypatch.setattr(module_warmup, "_gated_started", False)
    monkeypatch.setattr(module_warmup, "_gated_running", False)
    monkeypatch.setattr(module_warmup, "_gated_pending", False)
    monkeypatch.setattr(module_warmup, "_startup_pass_missing", False)
    spawned_tokenizer: list[str] = []
    spawned_gated: list[str] = []

    def _boom(label: str = "tokenizer"):
        raise RuntimeError("thread spawn failed")

    monkeypatch.setattr(module_warmup, "_spawn_tokenizer_worker", _boom)
    assert module_warmup.start_memory_server_warmup() is False
    assert module_warmup._tokenizer_warmup_started is False

    monkeypatch.setattr(module_warmup, "_spawn_tokenizer_worker", spawned_tokenizer.append)
    monkeypatch.setattr(
        module_warmup, "_spawn_gated_worker", lambda label, scope=None: spawned_gated.append(label)
    )
    assert module_warmup.start_memory_server_warmup() is True
    assert module_warmup.start_memory_server_warmup() is False
    assert spawned_tokenizer == ["memory"]

    # Merged-mode follow-up from main_server is a no-op for the tokenizer latch.
    assert module_warmup.start_main_server_warmup() is True
    assert spawned_gated == ["main"]
    assert spawned_tokenizer == ["memory"]

    # Standalone main_server (fresh latch) spawns its own dedicated tokenizer worker.
    monkeypatch.setattr(module_warmup, "_tokenizer_warmup_started", False)
    monkeypatch.setattr(module_warmup, "_gated_started", False)
    monkeypatch.setattr(module_warmup, "_gated_running", False)
    assert module_warmup.start_main_server_warmup() is True
    assert spawned_tokenizer == ["memory", "tokenizer"]

    # Verify app/memory_server/runtime.py calls start_memory_server_warmup() without awaiting it.
    runtime_src = (REPO_ROOT / "app" / "memory_server" / "runtime.py").read_text(encoding="utf-8")
    tree = ast.parse(runtime_src)
    init_fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "ensure_memory_server_runtime_initialized"
    )
    direct_calls = [
        node
        for node in ast.walk(init_fn)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == "start_memory_server_warmup")
            or (isinstance(node.func, ast.Attribute) and node.func.attr == "start_memory_server_warmup")
        )
    ]
    awaited_calls = [
        node
        for node in ast.walk(init_fn)
        if isinstance(node, ast.Await) and isinstance(node.value, ast.Call) and node.value in direct_calls
    ]
    assert len(direct_calls) == 1
    assert not awaited_calls


@pytest.mark.integration_serial
def test_warm_tiktoken_cache_kills_stalled_download_and_falls_back(tmp_path, monkeypatch, capsys):
    warm = _load_warm_script()
    cache_dir = tmp_path / "stalled_cache"
    cache_dir.mkdir()
    (cache_dir / "stalled.tmp").write_bytes(b"partial")
    gh_env = tmp_path / "gh_env.txt"

    monkeypatch.setattr(
        warm,
        "_build_loader_command",
        lambda _enc: [sys.executable, "-c", "import time; time.sleep(10)"],
    )

    started = time.monotonic()
    ok, count, err = warm.warm_cache(
        cache_dir,
        attempts=2,
        retry_delay=0.0,
        attempt_timeout=0.3,
    )
    elapsed = time.monotonic() - started
    assert ok is False
    assert count == 0
    assert "TimeoutExpired" in err
    assert elapsed < 5.0, f"stalled child was not terminated promptly ({elapsed:.2f}s)"
    assert not list(cache_dir.glob("*.tmp"))

    rc = warm.main([
        "--cache-dir", str(cache_dir),
        "--attempts", "1",
        "--retry-delay", "0",
        "--attempt-timeout", "0.3",
        "--github-env", str(gh_env),
    ])
    assert rc == 0
    assert not gh_env.exists()
    assert "[warm-tiktoken] WARNING:" in capsys.readouterr().err


@pytest.mark.unit_fast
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


@pytest.mark.unit_fast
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
        timeout_min = warm_step.get("timeout-minutes")
        assert isinstance(timeout_min, int) and 1 <= timeout_min <= 10, (
            f"{rel_path}:{job_name} warmup step must declare a bounded timeout-minutes"
        )
        pytest_indices = [
            idx for idx, step in enumerate(steps) if pytest_marker in step.get("run", "")
        ]
        assert pytest_indices, f"{rel_path}:{job_name} missing pytest step"
        assert warm_indices[0] < pytest_indices[0], (
            f"{rel_path}:{job_name} must warm tiktoken cache before running pytest"
        )

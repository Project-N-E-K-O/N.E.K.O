from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import json
import multiprocessing
import os
import time
from pathlib import Path
from typing import Any

import pytest

import plugin.runs.tokens as tokens_module
import plugin.settings as settings_module

pytestmark = pytest.mark.plugin_unit

_HAS_FORK = hasattr(os, "fork") and hasattr(os, "register_at_fork")


def _forge_token(run_id: str, secret: str, perm: str = "read") -> str:
    payload = {
        "run_id": run_id,
        "exp": int(time.time()) + 60,
        "nonce": "forged",
        "perm": perm,
    }
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    p1 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), p1.encode("ascii"), hashlib.sha256).digest()
    p2 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{p1}.{p2}"


def test_run_token_secret_generates_strong_random_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NEKO_RUN_TOKEN_SECRET", raising=False)
    first = settings_module._resolve_run_token_secret()
    assert isinstance(first, str)
    assert len(first) >= 32
    assert first != "dev-insecure-run-token-secret"

    monkeypatch.setenv("NEKO_RUN_TOKEN_SECRET", "   ")
    second = settings_module._resolve_run_token_secret()
    assert len(second) >= 32
    assert second != first
    assert second != "dev-insecure-run-token-secret"

    monkeypatch.setenv("NEKO_RUN_TOKEN_SECRET", "explicit-test-secret-value")
    assert settings_module._resolve_run_token_secret() == "explicit-test-secret-value"


def test_verify_run_token_rejects_non_ascii_without_unicode_encode_error() -> None:
    with pytest.raises(ValueError, match="invalid token"):
        tokens_module.verify_run_token("中文.abc")


def test_verify_run_token_rejects_legacy_hardcoded_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module, "RUN_TOKEN_SECRET", "fresh-random-secret-for-test-1234567890")
    token, _exp = tokens_module.issue_run_token(run_id="run-1")
    run_id, perm, _ = tokens_module.verify_run_token(token)
    assert run_id == "run-1"
    assert perm == "read"

    forged = _forge_token("run-1", "dev-insecure-run-token-secret")
    with pytest.raises(ValueError, match="invalid token"):
        tokens_module.verify_run_token(forged)


def test_tokens_module_reads_settings_dynamically_and_registers_fork_hook() -> None:
    source = Path(tokens_module.__file__).read_text(encoding="utf-8")
    tree = ast.parse(source)
    has_fork_call = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "register_at_fork"
        for node in ast.walk(tree)
    )
    assert has_fork_call
    if hasattr(os, "register_at_fork"):
        assert tokens_module._FORK_HOOK_REGISTERED is True


@pytest.mark.skipif(not _HAS_FORK, reason="POSIX fork required")
def test_forked_child_cannot_forge_parent_run_token_from_env_or_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent_env_secret = "parent-configured-run-token-secret-xyz"
    monkeypatch.setenv("NEKO_RUN_TOKEN_SECRET", parent_env_secret)
    monkeypatch.setattr(settings_module, "RUN_TOKEN_SECRET", parent_env_secret)

    parent_token, _ = tokens_module.issue_run_token(run_id="parent-run")
    parent_secret = settings_module.RUN_TOKEN_SECRET

    r_fd, w_fd = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r_fd)
        try:
            child_secret = settings_module.RUN_TOKEN_SECRET
            env_secret = os.environ.get("NEKO_RUN_TOKEN_SECRET")
            child_token, _ = tokens_module.issue_run_token(run_id="forged-run")
            payload = json.dumps({
                "same_secret": child_secret == parent_secret,
                "env_secret": env_secret,
                "child_token": child_token,
            }).encode("utf-8")
            os.write(w_fd, payload)
        finally:
            os.close(w_fd)
            os._exit(0)

    os.close(w_fd)
    chunks = []
    while True:
        chunk = os.read(r_fd, 4096)
        if not chunk:
            break
        chunks.append(chunk)
    os.close(r_fd)
    _, status = os.waitpid(pid, 0)
    assert os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0

    data = json.loads(b"".join(chunks).decode("utf-8"))
    assert data["same_secret"] is False
    assert data["env_secret"] is None
    assert os.environ.get("NEKO_RUN_TOKEN_SECRET") == parent_env_secret
    # Parent still validates its own token, and rejects the child's forged token.
    assert tokens_module.verify_run_token(parent_token)[0] == "parent-run"
    with pytest.raises(ValueError, match="invalid token"):
        tokens_module.verify_run_token(data["child_token"])


def _spawned_child_probe(queue: Any) -> None:
    import plugin.runs.tokens as child_tokens
    import plugin.settings as child_settings

    child_token, _ = child_tokens.issue_run_token(run_id="spawned-forged-run")
    queue.put({
        "env_secret": os.environ.get("NEKO_RUN_TOKEN_SECRET"),
        "child_secret": child_settings.RUN_TOKEN_SECRET,
        "child_token": child_token,
    })


def test_spawned_child_cannot_forge_parent_run_token_from_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from plugin.core.host import _CHILD_SCRUBBED_ENV_VARS, _EnvScrubbingStartable
    from utils import process_creation

    parent_env_secret = "parent-spawn-run-token-secret-xyz"
    monkeypatch.setenv("NEKO_RUN_TOKEN_SECRET", parent_env_secret)
    monkeypatch.setattr(settings_module, "RUN_TOKEN_SECRET", parent_env_secret)

    parent_token, _ = tokens_module.issue_run_token(run_id="parent-spawn-run")
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    proc = ctx.Process(target=_spawned_child_probe, args=(queue,))
    try:
        process_creation.start(_EnvScrubbingStartable(proc, _CHILD_SCRUBBED_ENV_VARS))
        data = queue.get(timeout=15.0)
        proc.join(timeout=10.0)
        assert proc.exitcode == 0
    finally:
        if proc.is_alive():
            proc.terminate()
            proc.join(timeout=2.0)
        queue.close()
        queue.join_thread()

    assert os.environ.get("NEKO_RUN_TOKEN_SECRET") == parent_env_secret
    assert data["env_secret"] is None
    assert data["child_secret"] != parent_env_secret
    assert tokens_module.verify_run_token(parent_token)[0] == "parent-spawn-run"
    with pytest.raises(ValueError, match="invalid token"):
        tokens_module.verify_run_token(data["child_token"])

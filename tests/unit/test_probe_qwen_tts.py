from __future__ import annotations

import argparse
import importlib.util
import io
import json
import logging
from pathlib import Path

import pytest


_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "probe_qwen_tts.py"


def _load_probe_module():
    spec = importlib.util.spec_from_file_location("probe_qwen_tts", _SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_verbose_probe_redacts_bearer_token_while_keeping_diagnostics(monkeypatch, caplog):
    probe = _load_probe_module()
    secret_token = "sk-qwen-secret-token-123456"

    class _FakeConfigManager:
        def get_core_config(self):
            return {"ASSIST_API_KEY_QWEN": secret_token}

    class _FakeWebSocket:
        def __init__(self, responses):
            self._responses = iter(responses)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def send(self, payload):
            pass

        async def recv(self):
            return next(self._responses)

    def fake_connect(url, additional_headers=None):
        ws_logger = logging.getLogger("websockets.client")
        # Simulate both debug and info logs emitting raw Bearer/token values.
        ws_logger.debug("> Authorization: Bearer %s", secret_token)
        ws_logger.info("header Authorization: Bearer %s", secret_token)
        return _FakeWebSocket(
            [
                json.dumps({"type": "session.created"}),
                json.dumps({"type": "error", "error": {"code": "BadInput", "message": "voice invalid"}}),
            ]
        )

    monkeypatch.setattr(probe, "get_config_manager", lambda: _FakeConfigManager())
    monkeypatch.setattr(probe.websockets, "connect", fake_connect)

    ws_logger = logging.getLogger("websockets.client")
    previous_ws_level = ws_logger.level
    try:
        caplog.set_level(logging.DEBUG)
        log = probe._configure_logging(verbose=True)
        args = argparse.Namespace(text="hello", voice="Momo", language_type="Auto", save_audio="")
        rc = await probe.run(args, log)

        assert rc == 1
        assert logging.getLogger("websockets").level >= logging.INFO
        assert logging.getLogger("websockets.client").level >= logging.INFO
        assert log.level == logging.DEBUG
        combined = caplog.text
        assert secret_token not in combined
        assert "<redacted>" in combined
        # Maintainer wehos #36 ruling: server error diagnostics stay intact.
        assert "server error:" in combined
        assert "voice invalid" in combined
    finally:
        ws_logger.setLevel(previous_ws_level)


def test_exception_traceback_redacts_bearer_token_while_keeping_diagnostics(caplog):
    probe = _load_probe_module()
    secret_token = "sk-qwen-exception-secret-999"
    root = logging.getLogger()
    ws_logger = logging.getLogger("websockets.client")
    probe_logger = logging.getLogger("probe")

    stream = io.StringIO()
    stream_handler = logging.StreamHandler(stream)
    stream_handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    root.addHandler(stream_handler)

    saved_levels = {
        name: logging.getLogger(name).level
        for name in ("websockets", "websockets.client", "websockets.protocol", "probe")
    }
    saved_filters = {
        target: list(target.filters)
        for target in (root, probe_logger, logging.getLogger("websockets"), ws_logger, *root.handlers)
    }
    saved_formatters = {handler: handler.formatter for handler in root.handlers}

    try:
        caplog.set_level(logging.DEBUG)
        probe._configure_logging(verbose=True)
        probe._install_credential_redaction(secret_token)

        try:
            raise RuntimeError(f"handshake failed with Authorization: Bearer {secret_token}")
        except RuntimeError:
            ws_logger.exception("ws failed Authorization: Bearer %s", secret_token)

        probe_logger.error("request failed: %s", secret_token)
        try:
            raise RuntimeError(f"upstream rejected key={secret_token}")
        except RuntimeError:
            probe_logger.exception("raw token failure")

        probe_logger.error("server error: %s", {"code": "BadInput", "message": "voice invalid"})

        rendered_stream = stream.getvalue()
        rendered_caplog = caplog.text
        for output in (rendered_stream, rendered_caplog):
            assert secret_token not in output
            assert "Bearer <redacted>" in output
            assert "RuntimeError: handshake failed with Authorization: Bearer <redacted>" in output
            assert "request failed: <redacted>" in output
            assert "RuntimeError: upstream rejected key=<redacted>" in output
            assert "server error:" in output
            assert "voice invalid" in output
    finally:
        root.removeHandler(stream_handler)
        for name, level in saved_levels.items():
            logging.getLogger(name).setLevel(level)
        for target, filters in saved_filters.items():
            target.filters[:] = filters
        for handler, formatter in saved_formatters.items():
            handler.setFormatter(formatter)

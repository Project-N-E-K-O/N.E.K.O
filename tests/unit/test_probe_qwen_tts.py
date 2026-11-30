from __future__ import annotations

import argparse
import importlib.util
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

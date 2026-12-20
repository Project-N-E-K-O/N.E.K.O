"""Agent and Memory install the httpx log filter in their own processes."""

import importlib
import logging
import sys

import pytest

import utils.logger_config as logger_config
from utils.logger_config import RateLimitedEndpointFilter


@pytest.mark.unit
@pytest.mark.parametrize("module_name", ["app.agent_server._shared", "app.memory_server._shared"])
@pytest.mark.parametrize("logger_name", ["httpx2", "httpx"])
def test_service_logging_setup_installs_httpx_filter(monkeypatch, module_name, logger_name):
    # Agent and Memory run in their own processes, so their logging setup must
    # attach the filter itself instead of relying on Main having done it.
    httpx_logger = logging.getLogger(logger_name)
    monkeypatch.setattr(httpx_logger, "filters", [])
    monkeypatch.setattr(httpx_logger, "_neko_httpx_filter_installed", False, raising=False)

    # Re-run the module body, then put the original module back (in sys.modules
    # and on the parent package) so other tests keep the shared state they use.
    package_name, _, attr = module_name.rpartition(".")
    package = importlib.import_module(package_name)
    original = importlib.import_module(module_name)
    monkeypatch.setattr(package, attr, original)
    # The re-run must not set logging up again: that would close and replace the
    # service's handlers and write the start banner to the user's log directory.
    monkeypatch.setattr(
        logger_config, "setup_logging", lambda *args, **kwargs: (original.logger, original.log_config)
    )
    monkeypatch.delitem(sys.modules, module_name)
    importlib.import_module(module_name)

    installed = [f for f in httpx_logger.filters if isinstance(f, RateLimitedEndpointFilter)]
    assert len(installed) == 1

"""The VRM path cache must not be frozen at boot defaults.

``static/js/index.js`` primes ``window.VRM_PATHS``/``VRM_PATHS_CACHE`` with the default
``/user_vrm`` and ``/static/vrm`` and waits for ``vrm-paths-loaded`` from ``vrm-init.js``.
That fetch runs only after ``pageConfigReady``, the storage-location startup barrier and the
floating-tutorial decision, so on a cold start it routinely arrives after five seconds -
or never, when the tutorial predictor skips the user model boot. Dropping the listener on
the timeout left the cache on the defaults for the whole session.
"""

from __future__ import annotations

from pathlib import Path

INDEX_JS = Path(__file__).resolve().parents[2] / "static" / "js" / "index.js"


def read_index_js() -> str:
    return INDEX_JS.read_text(encoding="utf-8")


def test_a_late_vrm_path_payload_still_updates_the_cache() -> None:
    source = read_index_js()
    timeout_block_start = source.index("// 5 秒只是提示阈值")
    timeout_block = source[timeout_block_start:source.index("}, 5000);", timeout_block_start)]

    assert "removeEventListener('vrm-paths-loaded', handleVRMPathsLoaded)" not in timeout_block, (
        "摘掉监听器会让晚到的配置永远无法覆盖默认路径"
    )
    assert "window.removeEventListener" not in timeout_block
    assert "console.warn" in timeout_block


def test_the_timeout_only_warns_for_the_model_that_uses_vrm_paths() -> None:
    source = read_index_js()
    timeout_block_start = source.index("// 5 秒只是提示阈值")
    timeout_block = source[timeout_block_start:source.index("}, 5000);", timeout_block_start)]

    assert "window.lanlan_config?.model_type" in timeout_block
    warn_index = timeout_block.index("console.warn")
    guard_index = timeout_block.index("if (modelType === 'vrm')")
    assert guard_index < warn_index, "非 VRM 模型下不应该为 VRM 路径配置打警告"


def test_the_loaded_event_still_feeds_the_cache() -> None:
    source = read_index_js()
    handler_start = source.index("const handleVRMPathsLoaded = (event) => {")
    # The handler body also contains a ``};`` inside the cache assignment, so close on the
    # handler's own dedented terminator instead of the first one.
    handler = source[handler_start:source.index("\n    };", handler_start)]

    assert "window.VRM_PATHS.isLoaded = true;" in handler
    assert "VRM_PATHS_CACHE = {" in handler
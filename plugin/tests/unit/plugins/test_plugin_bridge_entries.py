"""入口层：宿主 Result 的解包（exists 返回 Result，不是 bool）。"""

from __future__ import annotations

import unittest

from plugin.plugins.plugin_bridge import MAX_KEPT_REPORTS, PluginBridgePlugin
from plugin.plugins.plugin_bridge.bridge.flows import load_flows
from plugin.sdk.plugin import Err, Ok, SdkError


class _Logger:
    def __init__(self) -> None:
        self.lines: list[str] = []

    def debug(self, message: str) -> None:
        self.lines.append(message)

    def info(self, message: str) -> None:
        self.lines.append(message)

    def warning(self, message: str) -> None:
        self.lines.append(message)

    def error(self, message: str) -> None:
        self.lines.append(message)


class _Plugins:
    def __init__(self, result) -> None:
        self.result = result
        self.asked: list[str] = []

    async def exists(self, plugin_id: str):
        self.asked.append(plugin_id)
        return self.result


def _bare(plugins: _Plugins) -> PluginBridgePlugin:
    """不跑 __init__（那要宿主 ctx），只装出这一条路径需要的属性。"""
    instance = object.__new__(PluginBridgePlugin)
    instance.plugins = plugins
    instance.logger = _Logger()
    return instance


class PluginPresentTest(unittest.IsolatedAsyncioTestCase):
    async def test_installed_plugin_is_true(self) -> None:
        instance = _bare(_Plugins(Ok(True)))
        self.assertTrue(await instance._plugin_present("memo_reminder"))

    async def test_missing_plugin_is_false(self) -> None:
        # Ok(False) 是假值，但如果直接 bool(Result) 就永远是 True
        instance = _bare(_Plugins(Ok(False)))
        self.assertFalse(await instance._plugin_present("nope"))

    async def test_lookup_error_is_unknown(self) -> None:
        instance = _bare(_Plugins(Err(SdkError("查询失败", code="PLUGIN_NOT_FOUND"))))
        self.assertIsNone(await instance._plugin_present("broken"))


class _CallFail(_Plugins):
    """call_entry 一律返回 Err，用来走 stop 失败那条路。"""

    async def call_entry(self, ref, params, timeout=10.0):
        return Err(SdkError(f"{ref} 挂了", code="ENTRY_FAILED"))


class _CallFailLong(_Plugins):
    """错误正文很长：验证 run_id 在宿主截断之后还留着。"""

    async def call_entry(self, ref, params, timeout=10.0):
        return Err(SdkError("故障" * 600, code="ENTRY_FAILED"))


def _with_flow(body: str, plugins) -> PluginBridgePlugin:
    instance = _bare(plugins)
    book = load_flows(body)
    instance._book = lambda: book
    return instance


def _report(count: int = 3) -> dict:
    return {
        "flow": "demo",
        "ok": True,
        "run_id": "r1",
        "duration_ms": 30,
        "failed_steps": [],
        "steps": [
            {"id": f"s{index}", "entry": "a:go", "status": "ok", "duration_ms": 10, "out": {"text": "y" * 300}}
            for index in range(count)
        ],
    }


class RunFlowReportTest(unittest.IsolatedAsyncioTestCase):
    async def test_failure_message_carries_a_readable_run_id(self) -> None:
        instance = _with_flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
""",
            _CallFail(Ok(True)),
        )
        got = await instance.run_flow("demo")
        self.assertIsInstance(got, Err)
        self.assertIn("run_id=", str(got.error))
        run_id = str(got.error.details["run_id"])
        self.assertIn(run_id, instance._reports)

        back = await instance.get_run_report(run_id)
        self.assertIsInstance(back, Ok)
        self.assertIn("失败", back.value["summary"])

    async def test_run_id_survives_a_long_error_message(self) -> None:
        from utils.result_parser import parse_plugin_result

        instance = _with_flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
""",
            _CallFailLong(Ok(True)),
        )
        got = await instance.run_flow("demo")
        self.assertIsInstance(got, Err)
        # 宿主的失败分支：只格式化 error.message，并按 token 从头截断。
        text = parse_plugin_result(
            None,
            error={"message": str(got.error), "code": got.error.code},
            llm_result_fields=["summary"],
        )
        self.assertIn("run_id=", text)

    async def test_success_hides_outputs_but_keeps_them_for_readback(self) -> None:
        instance = _with_flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
""",
            _Ok1(Ok(True)),
        )
        got = await instance.run_flow("demo", include_outputs=False)
        self.assertIsInstance(got, Ok)
        self.assertNotIn("out", got.value["steps"][0])
        run_id = got.value["run_id"]
        back = await instance.get_run_report(run_id, step="fetch")
        self.assertIn("y" * 300, back.value["summary"])


class _Ok1(_Plugins):
    async def call_entry(self, ref, params, timeout=10.0):
        return Ok({"text": "y" * 300})


class RunReportTest(unittest.IsolatedAsyncioTestCase):
    async def test_unknown_run_id(self) -> None:
        instance = _bare(_Plugins(Ok(True)))
        instance._reports = {}
        got = await instance.get_run_report("nope")
        self.assertIsInstance(got, Err)
        self.assertEqual(got.error.code, "REPORT_NOT_FOUND")

    async def test_pages_and_step_lookup(self) -> None:
        instance = _bare(_Plugins(Ok(True)))
        instance._reports = {"r1": _report()}
        page = await instance.get_run_report("r1", offset=2)
        self.assertIn("s2 输出", page.value["summary"])

        one = await instance.get_run_report("r1", step="s1")
        self.assertIn("y" * 300, one.value["summary"])

        # include_outputs=False 时摘要也要跟着藏起来，只留一句怎么取。
        hidden = await instance.get_run_report("r1", step="s1", include_outputs=False)
        self.assertNotIn("y" * 300, hidden.value["summary"])
        self.assertIn("include_outputs=true", hidden.value["summary"])
        self.assertNotIn("out", hidden.value["steps"][0])

    async def test_keeps_only_the_latest_reports(self) -> None:
        instance = _bare(_Plugins(Ok(True)))
        instance._reports = {}
        for index in range(MAX_KEPT_REPORTS + 2):
            instance._remember_report(f"r{index}", _report())
        self.assertEqual(len(instance._reports), MAX_KEPT_REPORTS)
        self.assertNotIn("r0", instance._reports)

if __name__ == "__main__":
    unittest.main()
"""执行器：顺序、参数绑定、失败策略、一对多展开、返回摘要。"""

from __future__ import annotations

import json
import unittest

from plugin.plugins.plugin_bridge.bridge.errors import FlowArgsError, StepFailed
from plugin.plugins.plugin_bridge.bridge.flows import load_flows
from plugin.plugins.plugin_bridge.bridge.runner import (
    OUT_TEXT_LIMIT,
    FlowRunner,
    bounded_report,
    preview,
)


class FakeHost:
    """记录每次 call_entry，按 ref 返回固定值或抛错。"""

    def __init__(self, returns: dict | None = None, errors: dict | None = None) -> None:
        self.calls: list[dict] = []
        self.returns = returns or {}
        self.errors = errors or {}

    async def __call__(self, ref: str, params: dict, timeout: float):
        self.calls.append({"ref": ref, "params": params, "timeout": timeout})
        if ref in self.errors:
            raise self.errors[ref]
        value = self.returns.get(ref, {"ok": True})
        return value(params) if callable(value) else value


def _flow(body: str):
    return load_flows(body).flows["demo"]


CHAIN = """
[flows.demo]
name = "链条"
[flows.demo.args]
limit = 20
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
params = { limit = "{{ args.limit }}" }
[[flows.demo.steps]]
id = "digest"
entry = "worker:summarize"
params = { text = "{{ steps.fetch.out.text }}", meta = "{{ steps.fetch.out.meta }}" }
[[flows.demo.steps]]
id = "notify"
entry = ["notify:push", "archive:save"]
params = { text = "{{ steps.digest.out.text }}" }
"""


class OrderAndBindingTest(unittest.IsolatedAsyncioTestCase):
    async def test_runs_in_order_and_binds_params(self) -> None:
        host = FakeHost(
            returns={
                "source:list": {"text": "hi", "meta": {"n": 2}},
                "worker:summarize": {"text": "摘要"},
                "notify:push": {"pushed": True},
                "archive:save": {"saved": True},
            }
        )
        report = await FlowRunner(host).run(_flow(CHAIN), {"limit": 5})

        self.assertTrue(report["ok"])
        self.assertEqual(
            [call["ref"] for call in host.calls],
            ["source:list", "worker:summarize", "notify:push", "archive:save"],
        )
        self.assertEqual(host.calls[0]["params"], {"limit": 5})
        self.assertEqual(host.calls[1]["params"], {"text": "hi", "meta": {"n": 2}})
        self.assertEqual(host.calls[2]["params"], {"text": "摘要"})
        self.assertEqual(host.calls[3]["params"], {"text": "摘要"})
        self.assertEqual([step["status"] for step in report["steps"]], ["ok", "ok", "ok"])

    async def test_defaults_used_when_args_omitted(self) -> None:
        host = FakeHost(returns={"source:list": {"text": "x", "meta": {}}, "worker:summarize": {"text": "y"},
                                 "notify:push": {}, "archive:save": {}})
        report = await FlowRunner(host).run(_flow(CHAIN))
        self.assertTrue(report["ok"])
        self.assertEqual(host.calls[0]["params"], {"limit": 20})
        self.assertEqual(report["args"], {"limit": 20})

    async def test_unknown_arg_rejected_before_any_call(self) -> None:
        host = FakeHost()
        with self.assertRaises(FlowArgsError) as ctx:
            await FlowRunner(host).run(_flow(CHAIN), {"limitt": 5})
        self.assertEqual(ctx.exception.code, "FLOW_ARG_UNKNOWN")
        self.assertEqual(ctx.exception.details["accepted"], ["limit"])
        self.assertEqual(host.calls, [])

    async def test_array_args_is_rejected_not_treated_as_empty(self) -> None:
        # 入口的 input_schema 不生成运行时参数模型，[] 会一路走到这里；
        # 只有 None 才算「没传」，数组要在调用目标之前就报参数错误。
        host = FakeHost()
        with self.assertRaises(FlowArgsError):
            await FlowRunner(host).run(_flow(CHAIN), [])
        self.assertEqual(host.calls, [])

    async def test_timeout_is_forwarded(self) -> None:
        host = FakeHost()
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "one"
entry = "a:go"
timeout = 25
"""
        )
        await FlowRunner(host).run(flow)
        self.assertEqual(host.calls[0]["timeout"], 25.0)

    async def test_multi_entry_step_returns_list(self) -> None:
        host = FakeHost(returns={"a:go": 1, "b:go": 2})
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "broadcast"
entry = ["a:go", "b:go"]
"""
        )
        report = await FlowRunner(host).run(flow, include_outputs=True)
        self.assertEqual(report["steps"][0]["out"], [1, 2])

    async def test_single_entry_array_still_returns_list(self) -> None:
        """entry = ["a:go"] 按约定给数组，下游 {{steps.x.out.0.y}} 才不会错位。"""
        host = FakeHost(returns={"a:go": {"text": "hi"}})
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "broadcast"
entry = ["a:go"]
"""
        )
        report = await FlowRunner(host).run(flow, include_outputs=True)
        self.assertEqual(report["steps"][0]["out"], [{"text": "hi"}])


class FailureTest(unittest.IsolatedAsyncioTestCase):
    async def test_stop_on_error_skips_remaining(self) -> None:
        host = FakeHost(returns={"source:list": {"text": "hi", "meta": {}}},
                        errors={"worker:summarize": RuntimeError("上游 500")})
        report = await FlowRunner(host).run(_flow(CHAIN))

        self.assertFalse(report["ok"])
        self.assertEqual(report["error"]["code"], "STEP_FAILED")
        self.assertIn("上游 500", report["error"]["message"])
        self.assertEqual([step["status"] for step in report["steps"]], ["ok", "error", "skipped"])
        self.assertNotIn("notify:push", [call["ref"] for call in host.calls])

    async def test_continue_keeps_going_but_blocks_reference(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
[[flows.demo.steps]]
id = "digest"
entry = "worker:summarize"
on_error = "continue"
[[flows.demo.steps]]
id = "notify"
entry = "notify:push"
params = { text = "{{ steps.digest.out.text }}" }
"""
        )
        host = FakeHost(errors={"worker:summarize": RuntimeError("timeout")})
        report = await FlowRunner(host).run(flow)

        self.assertFalse(report["ok"])
        self.assertEqual([step["status"] for step in report["steps"]], ["ok", "error", "error"])
        # 第三步确实被调了，但它拿不到第二步的输出——不是悄悄传空值
        self.assertNotIn("notify:push", [call["ref"] for call in host.calls])
        self.assertEqual(report["steps"][2]["error"]["code"], "TEMPLATE_UNRESOLVED")

    async def test_continue_without_reference_still_succeeds(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "archive"
entry = "archive:save"
on_error = "continue"
[[flows.demo.steps]]
id = "notify"
entry = "notify:push"
params = { text = "fixed" }
"""
        )
        host = FakeHost(errors={"archive:save": RuntimeError("disk full")})
        report = await FlowRunner(host).run(flow)
        self.assertTrue(report["ok"])
        self.assertEqual(report["steps"][0]["status"], "error")
        self.assertEqual(report["steps"][1]["status"], "ok")

    async def test_host_exception_wrapped_with_entry_ref(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "only"
entry = "a:go"
"""
        )
        host = FakeHost(errors={"a:go": ConnectionError("boom")})
        with self.assertRaises(StepFailed):
            await FlowRunner(host)._call_ref(flow.steps[0], "a:go", {})  # noqa: SLF001 - 单测直接打内部接缝


class EachTest(unittest.IsolatedAsyncioTestCase):
    async def test_item_render_error_only_fails_that_item(self) -> None:
        """某一项缺字段只该让这一项失败，后面的条目仍要跑（README 的批内逐项完成）。"""
        flow = _flow(
            """
[flows.demo]
[flows.demo.args]
items = []
[[flows.demo.steps]]
id = "send"
entry = "notify:push"
each = "{{ args.items }}"
params = { text = "{{ item.title }}" }
"""
        )
        host = FakeHost()
        report = await FlowRunner(host).run(flow, {"items": [{"title": "a"}, {}, {"title": "c"}]})

        self.assertFalse(report["ok"])
        # 第 2 项渲染失败（没有 title），第 3 项照旧调用
        self.assertEqual([call["params"]["text"] for call in host.calls], ["a", "c"])
        failed = report["steps"][0]["error"]["details"]["failed_items"]
        self.assertEqual(len(failed), 1)
        self.assertEqual(failed[0]["index"], 1)
        # 只有真正发出过调用才计 attempts
        self.assertEqual(report["steps"][0]["attempts"], 2)
        self.assertEqual(report["steps"][0]["completed"], 2)

    async def test_superscript_index_only_fails_that_item(self) -> None:
        # "²".isdigit() 为真但 int() 会抛 ValueError；这里必须收成 TemplateError，
        # 否则第二项会把整个步骤掀掉，第三项不再执行。
        flow = _flow(
            """
[flows.demo]
[flows.demo.args]
items = []
[[flows.demo.steps]]
id = "send"
entry = "notify:push"
each = "{{ args.items }}"
params = { text = "{{ item.² }}" }
"""
        )
        host = FakeHost()
        report = await FlowRunner(host).run(flow, {"items": [{"²": "a"}, [], {"²": "c"}]})

        self.assertFalse(report["ok"])
        self.assertEqual([call["params"]["text"] for call in host.calls], ["a", "c"])
        failed = report["steps"][0]["error"]["details"]["failed_items"]
        self.assertEqual([item["index"] for item in failed], [1])

    async def test_fan_out_calls_once_per_item(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
[[flows.demo.steps]]
id = "send"
entry = "notify:push"
each = "{{ steps.fetch.out.items }}"
as = "row"
params = { text = "{{ row.title }}" }
"""
        )
        host = FakeHost(returns={"source:list": {"items": [{"title": "a"}, {"title": "b"}]}})
        report = await FlowRunner(host).run(flow, include_outputs=True)

        self.assertTrue(report["ok"])
        self.assertEqual([call["params"]["text"] for call in host.calls[1:]], ["a", "b"])
        self.assertEqual(report["steps"][1]["items"], 2)
        self.assertEqual(report["steps"][1]["out"], [{"ok": True}, {"ok": True}])

    async def test_each_requires_array(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
[[flows.demo.steps]]
id = "send"
entry = "notify:push"
each = "{{ steps.fetch.out }}"
params = { text = "x" }
"""
        )
        host = FakeHost(returns={"source:list": {"items": []}})
        report = await FlowRunner(host).run(flow)
        self.assertFalse(report["ok"])
        self.assertIn("不是数组", report["steps"][1]["error"]["message"])

    async def test_fan_out_item_failure_fails_step(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
[[flows.demo.steps]]
id = "send"
entry = "notify:push"
each = "{{ steps.fetch.out.items }}"
params = { text = "{{ item.title }}" }
"""
        )
        host = FakeHost(returns={"source:list": {"items": [{"title": "a"}, {"title": "b"}]}})

        original = host.__call__

        async def flaky(ref: str, params: dict, timeout: float):
            if params.get("text") == "b":
                host.calls.append({"ref": ref, "params": params, "timeout": timeout})
                raise RuntimeError("second item failed")
            return await original(ref, params, timeout)

        report = await FlowRunner(flaky).run(flow)
        self.assertFalse(report["ok"])
        self.assertEqual(report["steps"][1]["status"], "error")


class ReportShapeTest(unittest.IsolatedAsyncioTestCase):
    async def test_output_hidden_by_default(self) -> None:
        host = FakeHost(returns={"a:go": {"text": "长" * 1000}})
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "one"
entry = "a:go"
"""
        )
        report = await FlowRunner(host).run(flow)
        step = report["steps"][0]
        self.assertNotIn("out", step)
        self.assertEqual(step["preview"]["type"], "object")
        self.assertEqual(step["preview"]["keys"], ["text"])

    async def test_output_included_on_request(self) -> None:
        host = FakeHost(returns={"a:go": {"text": "hi"}})
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "one"
entry = "a:go"
"""
        )
        report = await FlowRunner(host).run(flow, include_outputs=True)
        self.assertEqual(report["steps"][0]["out"], {"text": "hi"})

    def test_preview_truncates_long_text(self) -> None:
        payload = preview("x" * 1000)
        self.assertTrue(payload["truncated"])
        self.assertEqual(len(payload["preview"]), 400)

    def test_preview_of_array(self) -> None:
        payload = preview([{"a": 1}, {"b": 2}])
        self.assertEqual(payload["type"], "array")


class BoundedReportTest(unittest.TestCase):
    """给宿主的报告必须是有界的：完整值留在缓存里，视图只带片段。"""

    @staticmethod
    def _report(size: int) -> dict:
        return {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 10,
            "failed_steps": [],
            "steps": [
                {"id": "s0", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": "z" * size},
                {"id": "s1", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": "y" * size},
            ],
        }

    def test_large_outputs_are_sliced_not_copied(self) -> None:
        payload = bounded_report(self._report(2 * 1024 * 1024))
        # 两个 2MiB 输出如果原样带走就是 4MB+，会被宿主换成 RESULT_TOO_LARGE。
        self.assertLess(len(json.dumps(payload)), 4096)
        for record in payload["steps"]:
            self.assertNotIn("out", record)
            self.assertEqual(len(record["out_text"]), OUT_TEXT_LIMIT)
            self.assertEqual(record["out_chars"], 2 * 1024 * 1024)
            self.assertEqual(record["out_next"], OUT_TEXT_LIMIT)

    def test_single_step_gets_only_its_own_segment(self) -> None:
        payload = bounded_report(self._report(500), step="s1", output_offset=100)
        # 指定 step 时视图里只有那一条，输出片段从 100 开始。
        self.assertEqual([record["id"] for record in payload["steps"]], ["s1"])
        record = payload["steps"][0]
        self.assertEqual(record["out_start"], 100)
        self.assertEqual(record["out_text"], "y" * OUT_TEXT_LIMIT)
        self.assertEqual(record["out_next"], 100 + OUT_TEXT_LIMIT)

    def test_hidden_outputs_only_keep_a_preview(self) -> None:
        payload = bounded_report(self._report(500), include_outputs=False)
        for record in payload["steps"]:
            self.assertNotIn("out_text", record)
            self.assertIn("preview", record)

    def test_last_segment_has_no_next_offset(self) -> None:
        payload = bounded_report(self._report(100), step="s0")
        self.assertNotIn("out_next", payload["steps"][0])

    def test_page_only_returns_its_own_records(self) -> None:
        payload = bounded_report(self._report(10), offset=1, limit=1)
        self.assertEqual([record["id"] for record in payload["steps"]], ["s1"])
        self.assertEqual(payload["steps_total"], 2)
        self.assertEqual(payload["offset"], 1)
        self.assertIsNone(payload["next_offset"])

    def test_page_keeps_the_next_offset(self) -> None:
        payload = bounded_report(self._report(10), offset=0, limit=1)
        self.assertEqual([record["id"] for record in payload["steps"]], ["s0"])
        self.assertEqual(payload["next_offset"], 1)

    def test_bulk_diagnostics_are_digested(self) -> None:
        huge_key = "k" * 8192
        failures = [
            {
                "index": index,
                "entry": "a:go",
                "error": {
                    "code": "TEMPLATE_UNRESOLVED",
                    "message": "引用 args.node.missing 不存在",
                    "details": {"available": [huge_key] * 20},
                },
            }
            for index in range(700)
        ]
        report = {
            "flow": "demo",
            "ok": False,
            "run_id": "r1",
            "duration_ms": 10,
            "failed_steps": ["loop"],
            "steps": [
                {
                    "id": "loop",
                    "entry": "a:go",
                    "status": "error",
                    "duration_ms": 5,
                    "error": {
                        "code": "STEP_FAILED",
                        "message": "步骤 'loop' 有 700/700 条失败",
                        "details": {"step": "loop", "failed_items": failures},
                    },
                }
            ],
            "error": {"code": "STEP_FAILED", "message": "步骤 'loop' 有 700/700 条失败"},
        }
        payload = bounded_report(report, include_outputs=False)
        text = json.dumps(payload, ensure_ascii=False)
        self.assertLess(len(text), 4096)
        error = payload["steps"][0]["error"]
        self.assertEqual(error["failed_items_count"], 700)
        self.assertEqual(len(error["failed_items"]), 2)
        self.assertEqual(payload["run_id"], "r1")

    def test_empty_output_counts_as_included(self) -> None:
        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 10,
            "failed_steps": [],
            "steps": [{"id": "s0", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": ""}],
        }
        payload = bounded_report(report)
        self.assertEqual(payload["steps"][0]["out_chars"], 0)
        self.assertNotIn("out_next", payload["steps"][0])


class PartialFailureTest(unittest.IsolatedAsyncioTestCase):
    """一个目标/一条数据失败，不该让同一步里其余的目标/条目没被调过。"""

    async def test_multi_target_step_calls_every_target(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "broadcast"
entry = ["a:go", "b:go", "c:go"]
on_error = "continue"
"""
        )
        host = FakeHost(errors={"a:go": StepFailed("a 挂了", details={"entry": "a:go"})})
        report = await FlowRunner(host).run(flow)

        self.assertEqual([call["ref"] for call in host.calls], ["a:go", "b:go", "c:go"])
        self.assertEqual(report["steps"][0]["status"], "error")
        # 报告按实际发出/成功多少次计数，不能按「本该调几次」报
        self.assertEqual(report["steps"][0]["attempts"], 3)
        self.assertEqual(report["steps"][0]["completed"], 2)
        self.assertEqual(len(report["steps"][0]["error"]["details"]["failed_targets"]), 1)
        self.assertEqual(report["failed_steps"], ["broadcast"])

    async def test_each_step_calls_every_item(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
[[flows.demo.steps]]
id = "send"
entry = "notify:push"
each = "{{ steps.fetch.out.items }}"
params = { text = "{{ item.title }}" }
on_error = "continue"
"""
        )
        host = FakeHost(returns={"source:list": {"items": [{"title": "a"}, {"title": "b"}]}})
        original = host.__call__

        async def flaky(ref: str, params: dict, timeout: float):
            if params.get("text") == "a":
                host.calls.append({"ref": ref, "params": params, "timeout": timeout})
                raise StepFailed("第一条挂了", details={"entry": ref})
            return await original(ref, params, timeout)

        report = await FlowRunner(flaky).run(flow)
        self.assertEqual([call["params"]["text"] for call in host.calls if call["ref"] == "notify:push"], ["a", "b"])
        self.assertEqual(report["steps"][1]["status"], "error")
        self.assertEqual(len(report["steps"][1]["error"]["details"]["failed_items"]), 1)

    async def test_failed_steps_surfaces_continue_errors(self) -> None:
        flow = _flow(
            """
[flows.demo]
[[flows.demo.steps]]
id = "archive"
entry = "archive:save"
on_error = "continue"
"""
        )
        host = FakeHost(errors={"archive:save": StepFailed("存不下", details={"entry": "archive:save"})})
        report = await FlowRunner(host).run(flow)

        # 整轮没被 stop，所以 ok 仍是 true；失败步骤单独列出来，调用方不必只看 ok
        self.assertTrue(report["ok"])
        self.assertEqual(report["failed_steps"], ["archive"])
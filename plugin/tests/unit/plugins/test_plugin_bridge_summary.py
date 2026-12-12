"""摘要：模型只能看到 summary 这一段文字，所以它必须带齐 id、依赖与失败原因。"""

from __future__ import annotations

import unittest

from plugin.plugins.plugin_bridge.bridge.errors import StepNotFound
from plugin.plugins.plugin_bridge.bridge.flows import load_flows
from plugin.plugins.plugin_bridge.bridge.summary import (
    flow_summary,
    flows_summary,
    fits,
    report_summary,
    run_summary,
)

_DEMO = """
version = 1
[flows.demo]
name = "取数再通知"
[flows.demo.args]
topic = "今日"
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
params = { q = "{{ args.topic }}" }
[[flows.demo.steps]]
id = "notify"
entry = "notify:push"
timeout = 5
on_error = "continue"
"""


def _public() -> dict:
    return load_flows(_DEMO).flows["demo"].to_public()


_LONG_PARAM = """
version = 1
[flows.demo]
name = "长参数"
[[flows.demo.steps]]
id = "fetch"
entry = "source:list"
params = { q = "%s" }
""" % ("甲" * 600)


class ParamPagingTest(unittest.TestCase):
    """describe_flow 的单步参数要给得完：一段读不完就用 param_offset 接着读。"""

    def test_long_params_are_segmented(self) -> None:
        payload = load_flows(_LONG_PARAM).flows["demo"].to_public()
        first = flow_summary(payload, step="fetch")
        self.assertIn("param_offset=", first)
        self.assertTrue(fits(first))
        offset = int(first.split("param_offset=")[1].split("）")[0].split(" ")[0])
        second = flow_summary(payload, step="fetch", param_offset=offset)
        self.assertNotEqual(first, second)
        self.assertIn("甲", second)

    def test_segments_survive_the_host_parser(self) -> None:
        from utils.result_parser import parse_plugin_result

        payload = load_flows(_LONG_PARAM).flows["demo"].to_public()
        text = parse_plugin_result(
            {"summary": flow_summary(payload, step="fetch")},
            llm_result_fields=["summary"],
        )
        self.assertIn("fetch", text)
        self.assertIn("param_offset=", text)

    def test_byte_fallback_still_keeps_navigation(self) -> None:
        """tiktoken 不可用时宿主按 UTF-8 字节算 token：导航句仍要留在预算内。"""
        from plugin.plugins.plugin_bridge.bridge import summary as summary_module

        payload = load_flows(_LONG_PARAM).flows["demo"].to_public()
        payload["name"] = "汉" * 100
        payload["plugins_present"] = {"source": True}
        # 12 步才会分页，导航句才有意义。
        payload["steps"] = payload["steps"] * 12
        saved = (summary_module._COUNTER, summary_module._COUNTER_READY)
        summary_module._COUNTER = None
        summary_module._COUNTER_READY = True
        try:
            text = flow_summary(payload)
            self.assertIn("offset=", text)
            self.assertTrue(fits(text))
        finally:
            summary_module._COUNTER, summary_module._COUNTER_READY = saved


class FlowsSummaryTest(unittest.TestCase):
    def test_lists_ids_dependencies_and_warnings(self) -> None:
        payload = _public()
        payload["plugins_present"] = {"source": True, "notify": False}
        text = flows_summary(
            exists=True,
            source="flows.toml",
            flows_file="C:/data/flows.toml",
            is_user=True,
            flows=[payload],
            present={"demo": {"source": True, "notify": False}},
            warnings=["flows.demo: something"],
        )
        self.assertIn("demo", text)
        self.assertIn("source已装", text)
        self.assertIn("notify未装", text)
        self.assertIn("something", text)

    def test_missing_file_points_at_the_data_dir(self) -> None:
        text = flows_summary(
            exists=False,
            source="flows.toml",
            flows_file="C:/data/flows.toml",
            is_user=False,
            flows=[],
            present={},
            warnings=[],
        )
        self.assertIn("C:/data/flows.toml", text)
        self.assertIn("还没有流程表", text)


class FlowSummaryTest(unittest.TestCase):
    def test_each_step_is_spelled_out(self) -> None:
        payload = _public()
        payload["plugins_present"] = {"source": True}
        text = flow_summary(payload)
        self.assertIn("fetch", text)
        self.assertIn("source:list", text)
        self.assertIn("timeout 10s", text)
        self.assertIn("on_error continue", text)
        self.assertIn("params=", text)


class RunSummaryTest(unittest.TestCase):
    def test_ok_run_reports_steps_and_outputs(self) -> None:
        text = run_summary(
            {
                "flow": "demo",
                "ok": True,
                "duration_ms": 12,
                "failed_steps": [],
                "steps": [
                    {"id": "fetch", "entry": "source:list", "status": "ok", "duration_ms": 10, "out": {"text": "hi"}},
                ],
            }
        )
        self.assertIn("成功", text)
        self.assertIn("fetch", text)
        self.assertIn("hi", text)

    def test_failed_step_names_the_error(self) -> None:
        text = run_summary(
            {
                "flow": "demo",
                "ok": False,
                "duration_ms": 30,
                "failed_steps": ["notify"],
                "steps": [
                    {
                        "id": "notify",
                        "entry": "notify:push",
                        "status": "error",
                        "duration_ms": 30,
                        "error": {"code": "STEP_FAILED", "message": "上游 500"},
                    }
                ],
                "error": {"code": "STEP_FAILED", "message": "上游 500"},
            }
        )
        self.assertIn("失败", text)
        self.assertIn("notify", text)
        self.assertIn("上游 500", text)


def _long_flow(count: int = 40) -> dict:
    """造一条很长的流程：宿主 200 token 的预算装不下整条。"""
    steps = [
        {
            "id": f"s{index}",
            "entry": f"p{index}:go",
            "timeout": 10.0,
            "on_error": "stop",
            "params": {"payload": "x" * 120},
        }
        for index in range(count)
    ]
    return {"id": "long", "name": "长流程", "args": {}, "steps": steps, "plugins_present": {}, "warnings": []}


class PagingTest(unittest.TestCase):
    def test_first_page_tells_where_the_rest_is(self) -> None:
        payload = _long_flow()
        text = flow_summary(payload)
        self.assertIn("s0", text)
        self.assertIn("还有", text)
        self.assertIn("offset=", text)
        self.assertTrue(fits(text))

    def test_later_page_reaches_the_tail(self) -> None:
        payload = _long_flow()
        text = flow_summary(payload, offset=38)
        self.assertIn("s38", text)
        self.assertIn("s39", text)

    def test_step_lookup_gives_full_params(self) -> None:
        payload = _long_flow()
        text = flow_summary(payload, step="s39")
        self.assertIn("s39", text)
        # 整页摘要会把参数压到 60 字，单步详情给到 400 字：这里要能看到完整 120 个 x
        self.assertIn("x" * 120, text)

    def test_step_lookup_unknown_step(self) -> None:
        with self.assertRaises(StepNotFound) as ctx:
            flow_summary(_long_flow(), step="nope")
        self.assertEqual(ctx.exception.code, "STEP_NOT_FOUND")
        self.assertIn("s0", ctx.exception.details["available"])

    def test_flows_page_also_reports_offset(self) -> None:
        payloads = [
            {"id": f"f{index}", "name": "x", "steps": [{"id": "a"}], "entries": []} for index in range(12)
        ]
        text = flows_summary(
            exists=True,
            source="flows.toml",
            flows_file="C:/data/flows.toml",
            is_user=True,
            flows=payloads,
            present={},
            warnings=[],
        )
        self.assertIn("f0", text)
        self.assertIn("offset=", text)
        self.assertTrue(fits(text))


class HostChainTest(unittest.TestCase):
    """把摘要真的过一遍宿主的结果解析：这一段就是模型能看到的全部。"""

    def test_paged_summary_survives_result_parser(self) -> None:
        from utils.result_parser import parse_plugin_result

        payload = _long_flow()
        text = parse_plugin_result(
            {"summary": flow_summary(payload, offset=38)},
            llm_result_fields=["summary"],
        )
        self.assertIn("s38", text)
        self.assertIn("s39", text)

    def test_long_params_do_not_hide_the_page(self) -> None:
        from utils.result_parser import parse_plugin_result

        payload = _long_flow()
        text = parse_plugin_result(
            {"summary": flow_summary(payload)},
            llm_result_fields=["summary"],
        )
        self.assertIn("s0", text)
        self.assertIn("offset=", text)

def _run_report(outputs: int, size: int = 300, *, ok: bool = True) -> dict:
    return {
        "flow": "demo",
        "ok": ok,
        "run_id": "r1",
        "duration_ms": 30,
        "failed_steps": [],
        "steps": [
            {"id": f"s{index}", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "z" * size}}
            for index in range(outputs)
        ],
    }


class RunSummaryOutputTest(unittest.TestCase):
    def test_partial_success_is_not_called_a_success(self) -> None:
        # on_error="continue"：ok=True 但确有步骤失败，标题不能写成「成功」。
        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 30,
            "failed_steps": ["notify"],
            "steps": [
                {"id": "fetch", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "hi"}},
                {
                    "id": "notify",
                    "entry": "b:push",
                    "status": "error",
                    "duration_ms": 20,
                    "error": {"code": "STEP_FAILED", "message": "上游 500"},
                },
            ],
        }
        text = run_summary(report, run_id="r1")
        self.assertIn("1 步失败", text)
        self.assertNotIn("全部成功", text)

    def test_report_entry_is_reserved_before_failure_details(self) -> None:
        long_error = {"code": "STEP_FAILED", "message": "故障" * 300}
        report = {
            "flow": "demo",
            "ok": False,
            "run_id": "r1",
            "duration_ms": 30,
            "failed_steps": ["notify"],
            "steps": [
                {"id": "notify", "entry": "b:push", "status": "error", "duration_ms": 20, "error": long_error}
                for _ in range(2)
            ],
            "error": long_error,
        }
        text = run_summary(report, run_id="r1")
        self.assertIn("get_run_report(run_id=r1)", text)
        self.assertTrue(fits(text))

    def test_clipped_preview_still_points_at_the_report(self) -> None:
        text = run_summary(_run_report(1, size=500), run_id="r1")
        self.assertIn("……其余用 get_run_report", text)

    def test_outputs_are_paged_with_a_way_back(self) -> None:
        text = run_summary(_run_report(3), run_id="r1")
        self.assertIn("s0 输出", text)
        self.assertIn("get_run_report(run_id=r1", text)
        self.assertTrue(fits(text))

    def test_one_output_is_clipped_to_200(self) -> None:
        text = run_summary(_run_report(1, size=500), run_id="r1")
        # _value 把整段 JSON 截到 200 字符，z 的连续段在 190 上下
        self.assertIn("z" * 190, text)
        self.assertNotIn("z" * 400, text)
        self.assertTrue(fits(text))

    def test_hidden_outputs_point_at_the_report(self) -> None:
        report = _run_report(2)
        for record in report["steps"]:
            record.pop("out")
        text = run_summary(report, run_id="r1", hidden_outputs=True)
        self.assertIn("include_outputs=false", text)
        self.assertIn("get_run_report", text)

    def test_stop_failure_survives_result_parser(self) -> None:
        from utils.result_parser import parse_plugin_result

        report = {
            "flow": "demo",
            "ok": False,
            "run_id": "r9",
            "duration_ms": 40,
            "failed_steps": ["notify"],
            "steps": [
                {"id": "fetch", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "z" * 300}},
                {
                    "id": "notify",
                    "entry": "b:push",
                    "status": "error",
                    "duration_ms": 35,
                    "error": {"code": "STEP_FAILED", "message": "上游 500"},
                },
                {"id": "archive", "entry": "c:save", "status": "ok", "duration_ms": 3, "out": {"text": "y" * 300}},
            ],
            "error": {"code": "STEP_FAILED", "message": "上游 500"},
        }
        text = parse_plugin_result(
            {"summary": run_summary(report, run_id="r9")},
            llm_result_fields=["summary"],
        )
        self.assertIn("notify", text)
        self.assertIn("上游 500", text)
        self.assertIn("get_run_report(run_id=r9", text)

    def test_no_hint_when_everything_is_shown(self) -> None:
        report = _run_report(1, size=10)
        text = run_summary(report, run_id="r1")
        self.assertIn("s0 输出", text)
        # 报告入口本身一直留着（预算先占位），但不该再出现「其余……」这种翻页提示。
        self.assertNotIn("……其余", text)

    def test_first_output_keeps_room_for_the_hint(self) -> None:
        # 首项就是一大坨 emoji：不能因为 index == 0 就整条放进去，把导航句挤掉。
        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 10,
            "failed_steps": [],
            "steps": [
                {"id": "s0", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "😀" * 200}},
                {"id": "s1", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "hi"}},
            ],
        }
        text = run_summary(report, run_id="r1")
        self.assertTrue(fits(text))
        self.assertIn("get_run_report(run_id=r1, offset=0", text)

    def test_single_page_report_keeps_the_offset_hint(self) -> None:
        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 10,
            "steps": [
                {"id": "s0", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "😀" * 200}},
                {"id": "s1", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "hi"}},
            ],
        }
        text = report_summary(report, run_id="r1", offset=0, limit=1)
        self.assertIn("offset=1", text)
        self.assertTrue(fits(text))

    def test_single_step_output_is_readable_in_segments(self) -> None:
        from plugin.plugins.plugin_bridge.bridge.runner import bounded_report

        report = _run_report(1, size=2000)
        first = report_summary(bounded_report(report, step="s0"), run_id="r1", step="s0")
        self.assertIn("output_offset=", first)
        offset = int(first.split("output_offset=")[1].split(" ")[0].split("）")[0])
        second = report_summary(
            bounded_report(report, step="s0", output_offset=offset), run_id="r1", step="s0"
        )
        self.assertNotEqual(first, second)
        self.assertIn("zzz", second)

    def test_segmented_output_keeps_offset_on_the_host_chain(self) -> None:
        """字节回退下，长步骤 id + 中文长输出仍要留下可用的 output_offset。"""
        from plugin.plugins.plugin_bridge.bridge import summary as summary_module
        from plugin.plugins.plugin_bridge.bridge.runner import bounded_report
        from utils.result_parser import parse_plugin_result

        step_id = "s" + "a" * 31
        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 10,
            "failed_steps": [],
            "steps": [
                {"id": step_id, "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "汉" * 2000}}
            ],
        }
        saved = (summary_module._COUNTER, summary_module._COUNTER_READY)
        summary_module._COUNTER = None
        summary_module._COUNTER_READY = True
        try:
            text = parse_plugin_result(
                {"summary": report_summary(bounded_report(report, step=step_id), run_id="r1", step=step_id)},
                llm_result_fields=["summary"],
            )
        finally:
            summary_module._COUNTER, summary_module._COUNTER_READY = saved
        self.assertIn("output_offset=", text)

    def test_report_page_renders_the_preview_it_kept(self) -> None:
        from plugin.plugins.plugin_bridge.bridge.runner import bounded_report

        report = _run_report(1, size=500)
        view = bounded_report(report, include_outputs=False)
        text = report_summary(view, run_id="r1", offset=0, limit=3)
        self.assertIn("输出预览", text)
        self.assertTrue(fits(text))

    def test_failed_step_does_not_suggest_include_outputs(self) -> None:
        report = {
            "flow": "demo",
            "ok": False,
            "run_id": "r1",
            "duration_ms": 30,
            "failed_steps": ["notify"],
            "steps": [
                {
                    "id": "notify",
                    "entry": "b:push",
                    "status": "error",
                    "duration_ms": 20,
                    "error": {"code": "STEP_FAILED", "message": "上游 500"},
                }
            ],
        }
        text = report_summary(report, run_id="r1", step="notify")
        self.assertNotIn("include_outputs=true", text)

    def test_long_error_does_not_push_the_page_tail_out(self) -> None:
        report = {
            "flow": "demo",
            "ok": False,
            "run_id": "r1",
            "duration_ms": 30,
            "failed_steps": ["s0", "s1"],
            "steps": [
                {
                    "id": f"s{index}",
                    "entry": "b:push",
                    "status": "error",
                    "duration_ms": 20,
                    "error": {"code": "STEP_FAILED", "message": "😀" * 300},
                }
                for index in range(3)
            ],
        }
        text = report_summary(report, run_id="r1", offset=0, limit=1)
        self.assertIn("offset=1", text)
        self.assertTrue(fits(text))

    def test_report_page_title_distinguishes_partial_failure(self) -> None:
        from plugin.plugins.plugin_bridge.bridge.runner import bounded_report

        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 30,
            "failed_steps": ["notify"],
            "steps": [
                {"id": "fetch", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": {"text": "hi"}},
                {
                    "id": "notify",
                    "entry": "b:push",
                    "status": "error",
                    "duration_ms": 20,
                    "error": {"code": "STEP_FAILED", "message": "上游 500"},
                },
            ],
        }
        text = report_summary(bounded_report(report, offset=0, limit=1), run_id="r1", offset=0, limit=1)
        self.assertIn("已完成", text)
        self.assertIn("1 步失败", text)
        self.assertIn("offset=1", text)

    def test_segments_reassemble_without_gaps(self) -> None:
        """逐段读回：拼起来必须正好等于原文，不重不漏。"""
        import re

        from plugin.plugins.plugin_bridge.bridge import summary as summary_module
        from plugin.plugins.plugin_bridge.bridge.runner import bounded_report

        body = "".join(chr(0x4E00 + (index * 7) % 500) for index in range(120))
        report = {
            "flow": "demo",
            "ok": True,
            "run_id": "r1",
            "duration_ms": 10,
            "failed_steps": [],
            "steps": [{"id": "s0", "entry": "a:go", "status": "ok", "duration_ms": 5, "out": body}],
        }
        step_id = report["steps"][0]["id"]
        saved = (summary_module._COUNTER, summary_module._COUNTER_READY)
        summary_module._COUNTER = None
        summary_module._COUNTER_READY = True
        try:
            collected = ""
            offset = 0
            for _ in range(100):
                view = bounded_report(report, step=step_id, output_offset=offset)
                text = report_summary(view, run_id="r1", step=step_id)
                collected += text.split("输出：", 1)[1].split("\n", 1)[0]
                found = re.search(r"output_offset=(\d+)", text)
                if not found:
                    break
                offset = int(found.group(1))
        finally:
            summary_module._COUNTER, summary_module._COUNTER_READY = saved
        self.assertEqual(collected, body)

    def test_hidden_view_never_prints_the_output(self) -> None:
        from plugin.plugins.plugin_bridge.bridge.runner import hide_outputs

        report = _run_report(1, size=10)
        hidden = hide_outputs(report)
        text = run_summary(hidden, run_id="r1", hidden_outputs=True)
        self.assertNotIn("zzzzzzzz", text)
        self.assertIn("include_outputs=true", text)

if __name__ == "__main__":
    unittest.main()
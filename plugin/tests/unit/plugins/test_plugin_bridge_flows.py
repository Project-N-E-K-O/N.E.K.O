"""流程表校验：拼错字段、引用错位、超时越界都要在加载期暴露。"""

from __future__ import annotations

import unittest

from plugin.plugins.plugin_bridge.bridge.errors import FlowConfigError
from plugin.plugins.plugin_bridge.bridge.flows import MAX_TIMEOUT, load_flows

_MINIMAL = """
[flows.demo]
name = "演示"
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:list_items"
"""


def _load(body: str) -> dict:
    return load_flows(body).flows


class BudgetWarningTest(unittest.TestCase):
    """静态预算告警：能算出来的 each 项数要算进去，算不出来的要说明。"""

    def test_each_items_are_counted(self) -> None:
        items = ", ".join(f'"i{index}"' for index in range(61))
        book = load_flows(
            f"""
[flows.demo]
args = {{ items = [{items}] }}
[[flows.demo.steps]]
id = "loop"
entry = "a:go"
each = "{{{{args.items}}}}"
timeout = 10
"""
        )
        joined = "\n".join(book.warnings)
        self.assertIn("610", joined)

    def test_runtime_sized_each_is_called_out(self) -> None:
        loops = "\n".join(
            f"""
[[flows.demo.steps]]
id = "loop{index}"
entry = "a:go"
each = "{{{{ steps.fetch.out }}}}"
timeout = 60
"""
            for index in range(11)
        )
        book = load_flows(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
"""
            + loops
        )
        joined = "\n".join(book.warnings)
        self.assertIn("运行时数据决定", joined)


class LoadTimeIntegerRangeTest(unittest.TestCase):
    """宿主用 ormsgpack 打包参数：超出 u64 / i64 的整数在加载期就拒。"""

    def test_u64_max_is_allowed(self) -> None:
        book = load_flows(
            """
[flows.demo]
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { value = 18446744073709551615 }
"""
        )
        self.assertEqual(book.flows["demo"].steps[0].params["value"], 2**64 - 1)

    def test_over_u64_is_rejected(self) -> None:
        body = """
[flows.demo]
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { value = 18446744073709551616 }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("超出可传输范围", str(ctx.exception))


class LoadTimeTemplateTest(unittest.TestCase):
    """写错的模板别等到跑起来才发现：加载期就拒。"""

    def test_unclosed_param_template_is_rejected(self) -> None:
        body = """
[flows.demo]
args = { topic = "x" }
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { text = "{{args.topic" }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("未闭合", str(ctx.exception))

    def test_unclosed_each_template_is_rejected(self) -> None:
        body = """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
[[flows.demo.steps]]
id = "loop"
entry = "a:go"
each = "{{ steps.fetch.out.items"
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("未闭合", str(ctx.exception))

    def test_unclosed_arg_default_is_rejected(self) -> None:
        body = """
[flows.demo]
args = { topic = "{{args.who" }
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { text = "{{args.topic}}" }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("未闭合", str(ctx.exception))

    def test_undeclared_arg_key_is_rejected(self) -> None:
        body = """
[flows.demo]
args = { topic = "x" }
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { text = "{{args.topc}}" }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        message = str(ctx.exception)
        self.assertIn("topc", message)
        self.assertIn("topic", message)

    def test_declared_arg_key_is_fine(self) -> None:
        book = load_flows(
            """
[flows.demo]
args = { topic = "x", tags = [] }
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { text = "{{args.topic}}", extra = "{{args.tags.0}}" }
"""
        )
        self.assertEqual(book.flows["demo"].steps[0].params["extra"], "{{args.tags.0}}")


class LoadTimeNumericTest(unittest.TestCase):
    """TOML 能写出来的怪数字（nan / inf / 超大整数）都不能漏到运行时。"""

    def test_huge_integer_timeout_is_clamped(self) -> None:
        # 能被 TOML 解析、但转 float 会溢出的正整数（1 后面 309 个 0）。
        book = load_flows(
            """
[flows.demo]
[[flows.demo.steps]]
id = "slow"
entry = "a:go"
timeout = 100000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000
"""
        )
        self.assertEqual(book.flows["demo"].steps[0].timeout, MAX_TIMEOUT)
        self.assertEqual(len(book.warnings), 1)
        self.assertIn("已按 60s 处理", book.warnings[0])

    def test_infinite_timeout_is_rejected(self) -> None:
        body = """
[flows.demo]
[[flows.demo.steps]]
id = "slow"
entry = "a:go"
timeout = inf
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("有限", str(ctx.exception))

    def test_nan_param_is_rejected(self) -> None:
        body = """
[flows.demo]
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { value = nan }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("有限", str(ctx.exception))

    def test_infinite_arg_default_is_rejected(self) -> None:
        body = """
[flows.demo]
args = { value = inf }
[[flows.demo.steps]]
id = "send"
entry = "a:go"
params = { value = "{{args.value}}" }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("有限", str(ctx.exception))


class EachConflictTest(unittest.TestCase):
    def test_single_element_entry_array_still_conflicts_with_each(self) -> None:
        # 单元素数组仍是「固定多目标」语义（返回数组），和 each 的逐项展开不是一回事。
        body = """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
[[flows.demo.steps]]
id = "loop"
entry = ["a:go"]
each = "{{ steps.fetch.out.items }}"
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertIn("不能和 entry 数组", str(ctx.exception))


class EachScopeTest(unittest.TestCase):
    """each 在绑定别名之前求值，所以它只能用 args / steps。"""

    def test_alias_in_each_is_rejected(self) -> None:
        body = """
[flows.demo]
args = { items = [] }
[[flows.demo.steps]]
id = "fetch"
entry = "a:go"
[[flows.demo.steps]]
id = "loop"
entry = "a:go"
each = "{{ item.items }}"
params = { text = "{{ item.title }}" }
"""
        with self.assertRaises(FlowConfigError) as ctx:
            _load(body)
        self.assertEqual(ctx.exception.code, "FLOW_CONFIG_INVALID")
        self.assertIn("each", str(ctx.exception))

    def test_alias_in_params_is_still_fine(self) -> None:
        body = """
[flows.demo]
args = { items = [] }
[[flows.demo.steps]]
id = "loop"
entry = "a:go"
each = "{{ args.items }}"
params = { text = "{{ item.title }}" }
"""
        flow = _load(body)["demo"]
        self.assertEqual(flow.steps[0].each, "{{ args.items }}")
        self.assertEqual(flow.steps[0].params["text"], "{{ item.title }}")


class RegexCostTest(unittest.TestCase):
    """截断的配置是外部输入：未闭合的 {{ 不能把加载期拖成秒级。"""

    def test_unclosed_template_with_long_spaces_is_fast(self) -> None:
        import time

        from plugin.plugins.plugin_bridge.bridge import templating
        from plugin.plugins.plugin_bridge.bridge.errors import TemplateError

        broken = "{{" + " " * 1600
        started = time.perf_counter()
        # 加载期只是收集不出表达式（没有闭合），真正报错发生在渲染时。
        self.assertEqual(templating.expressions({"text": broken}), [])
        with self.assertRaises(TemplateError):
            templating.render({"text": broken}, {"args": {}})
        self.assertLess(time.perf_counter() - started, 0.5)


class HappyPathTest(unittest.TestCase):
    def test_minimal_flow(self) -> None:
        flows = _load(_MINIMAL)
        flow = flows["demo"]
        self.assertEqual(flow.name, "演示")
        self.assertEqual(flow.plugins, ["a_plugin"])
        self.assertEqual(flow.steps[0].timeout, 10.0)
        self.assertEqual(flow.steps[0].on_error, "stop")
        self.assertEqual(flow.steps[0].alias, "item")

    def test_defaults_and_public_payload(self) -> None:
        flow = _load(
            """
[flows.demo]
name = "演示"
[flows.demo.args]
limit = 20
topic = "今日"
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:list_items"
params = { limit = "{{ args.limit }}" }
"""
        )["demo"]
        self.assertEqual(flow.defaults, {"limit": 20, "topic": "今日"})
        public = flow.to_public()
        self.assertEqual(public["steps"][0]["params"], {"limit": "{{ args.limit }}"})
        self.assertEqual(public["entries"], ["a_plugin:list_items"])

    def test_timeout_over_cap_is_clamped_with_warning(self) -> None:
        book = load_flows(
            """
[flows.demo]
[[flows.demo.steps]]
id = "slow"
entry = "a_plugin:work"
timeout = 300
"""
        )
        self.assertEqual(book.flows["demo"].steps[0].timeout, MAX_TIMEOUT)
        self.assertEqual(len(book.warnings), 1)
        self.assertIn("60", book.warnings[0])

    def test_single_element_array_stays_an_array(self) -> None:
        """entry = ["a:go"] 与 entry = "a:go" 执行语义不同，公开配置要能看出差别。"""
        flow = _load(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = ["a_plugin:go"]
"""
        )["demo"]
        self.assertTrue(flow.steps[0].multi)
        self.assertEqual(flow.steps[0].to_public()["entry"], ["a_plugin:go"])

    def test_string_entry_stays_scalar(self) -> None:
        flow = _load(_MINIMAL)["demo"]
        self.assertFalse(flow.steps[0].multi)
        self.assertEqual(flow.steps[0].to_public()["entry"], "a_plugin:list_items")
    def test_entry_array_is_kept_in_order(self) -> None:
        flow = _load(
            """
[flows.demo]
[[flows.demo.steps]]
id = "notify"
entry = ["a_plugin:push", "b_plugin:save"]
"""
        )["demo"]
        self.assertEqual(flow.steps[0].entries, ("a_plugin:push", "b_plugin:save"))

    def test_each_with_alias(self) -> None:
        flow = _load(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:list"
[[flows.demo.steps]]
id = "send"
entry = "a_plugin:push"
each = "{{ steps.fetch.out.items }}"
as = "row"
params = { text = "{{ row.title }}" }
"""
        )["demo"]
        self.assertEqual(flow.steps[1].alias, "row")


class RejectTest(unittest.TestCase):
    def assertConfigError(self, body: str, needle: str) -> None:
        with self.assertRaises(FlowConfigError) as ctx:
            load_flows(body)
        self.assertIn(needle, ctx.exception.message)

    def test_unknown_top_level_field(self) -> None:
        self.assertConfigError("extra = 1\n" + _MINIMAL, "顶层")

    def test_typo_in_step_field(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:list"
timeou = 5
""",
            "未知字段",
        )

    def test_flow_needs_steps(self) -> None:
        self.assertConfigError("[flows.demo]\nname = 'x'\n", "至少要有一个")

    def test_bad_ref_format(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "no_colon_here"
""",
            "插件:入口",
        )

    def test_duplicate_step_id(self) -> None:
        self.assertConfigError(_MINIMAL + '\n[[flows.demo.steps]]\nid = "fetch"\nentry = "b_plugin:go"\n', "重复")

    def test_forward_reference_rejected(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "first"
entry = "a_plugin:go"
params = { text = "{{ steps.second.out.text }}" }
[[flows.demo.steps]]
id = "second"
entry = "a_plugin:go"
""",
            "排在当前步骤之后",
        )

    def test_self_reference_rejected(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "loop"
entry = "a_plugin:go"
params = { text = "{{ steps.loop.out.text }}" }
""",
            "不能引用自己",
        )

    def test_unknown_root_rejected(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
params = { text = "{{ env.HOME }}" }
""",
            "不可用",
        )

    def test_timeout_must_be_positive_number(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
timeout = 0
""",
            "必须大于 0",
        )
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
timeout = "10s"
""",
            "必须是数字",
        )

    def test_on_error_values(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
on_error = "retry"
""",
            "on_error",
        )

    def test_each_must_be_full_template(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
each = "steps.fetch.out.items"
""",
            "整值模板",
        )

    def test_each_and_entry_array_conflict(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
[[flows.demo.steps]]
id = "send"
entry = ["a_plugin:push", "b_plugin:push"]
each = "{{ steps.fetch.out.items }}"
""",
            "不能和 entry 数组",
        )

    def test_reserved_alias(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
[[flows.demo.steps]]
id = "send"
entry = "a_plugin:push"
each = "{{ steps.fetch.out.items }}"
as = "steps"
""",
            "保留名",
        )

    def test_duplicate_entry_in_array(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "notify"
entry = ["a_plugin:push", "a_plugin:push"]
""",
            "重复",
        )

    def test_broken_toml(self) -> None:
        self.assertConfigError("flows = [", "不是合法 TOML")

    def test_bare_steps_reference_rejected(self) -> None:
        """裸 {{steps}} 会把失败节点连同 out=None 一起交给下游，绕过失败检查。"""
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "first"
entry = "a_plugin:go"
[[flows.demo.steps]]
id = "second"
entry = "b_plugin:go"
params = { payload = "{{ steps }}" }
""",
            "整个 steps",
        )

    def test_item_alias_rejected_without_each(self) -> None:
        """没写 each 的步骤没有当前条目，{{item.x}} 一定取不到，加载期就该判错。"""
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "send"
entry = "a_plugin:push"
params = { text = "{{ item.title }}" }
""",
            "只能用在带 each 的步骤里",
        )

    def test_nan_timeout_rejected(self) -> None:
        """TOML 允许 nan / inf，但它们不是可用的超时。"""
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
timeout = nan
""",
            "有限数字",
        )

    def test_trailing_newline_in_step_id_rejected(self) -> None:
        self.assertConfigError(
            '[flows.demo]\n[[flows.demo.steps]]\nid = "fetch\\n"\nentry = "a_plugin:go"\n',
            "不合法",
        )

    def test_total_budget_warning(self) -> None:
        body = "[flows.demo]\n" + "".join(
            f"""
[[flows.demo.steps]]
id = "step_{index}"
entry = "a_plugin:go"
timeout = 60
"""
            for index in range(11)
        )
        book = load_flows(body)
        self.assertTrue(
            any("整轮预算" in warning for warning in book.warnings),
            book.warnings,
        )

    def test_date_value_rejected(self) -> None:
        self.assertConfigError(
            """
[flows.demo]
[[flows.demo.steps]]
id = "fetch"
entry = "a_plugin:go"
params = { when = 2026-12-12 }
""",
            "JSON 类型",
        )


class SourceTest(unittest.TestCase):
    def test_source_is_recorded(self) -> None:
        book = load_flows(_MINIMAL, source="user-flows.toml")
        self.assertEqual(book.source, "user-flows.toml")
        self.assertTrue(book.exists)

    def test_empty_book_is_allowed(self) -> None:
        book = load_flows("version = 1\n")
        self.assertEqual(book.flows, {})
class FileInputTest(unittest.TestCase):
    def test_non_utf8_file_raises_config_error(self) -> None:
        """存成非 UTF-8 时 read_text 抛 UnicodeDecodeError，不能冒成 traceback。"""
        import tempfile
        from pathlib import Path

        from plugin.plugins.plugin_bridge.bridge.flows import load_flows_file

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flows.toml"
            path.write_bytes(b"[flows.demo]\nname = \"\xff\xfe\"\n")
            with self.assertRaises(FlowConfigError) as ctx:
                load_flows_file(path)
            self.assertIn("UTF-8", ctx.exception.message)
            self.assertIn(str(path), ctx.exception.message)

    def test_bom_is_tolerated(self) -> None:
        import tempfile
        from pathlib import Path

        from plugin.plugins.plugin_bridge.bridge.flows import load_flows_file

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "flows.toml"
            path.write_bytes(b"\xef\xbb\xbf" + _MINIMAL.encode("utf-8"))
            book = load_flows_file(path)
            self.assertIn("demo", book.flows)
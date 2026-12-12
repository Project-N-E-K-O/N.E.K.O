"""模板解析：显式引用、取不到就报错、整值模板保留原始类型。"""

from __future__ import annotations

import unittest

from plugin.plugins.plugin_bridge.bridge import templating
from plugin.plugins.plugin_bridge.bridge.errors import TemplateError


class ResolveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = {
            "args": {"limit": 20, "topic": "今日", "nested": {"deep": [10, 20]}},
            "steps": {"fetch": {"out": {"text": "hello", "items": [{"title": "a"}]}, "ok": True}},
        }

    def test_reads_dotted_path(self) -> None:
        self.assertEqual(templating.resolve(self.scope, "steps.fetch.out.text"), "hello")
        self.assertEqual(templating.resolve(self.scope, "args.nested.deep.1"), 20)

    def test_unknown_root_lists_available_roots(self) -> None:
        with self.assertRaises(TemplateError) as ctx:
            templating.resolve(self.scope, "env.HOME")
        self.assertEqual(ctx.exception.code, "TEMPLATE_UNRESOLVED")
        self.assertEqual(ctx.exception.details["roots"], ["args", "steps"])

    def test_missing_key_lists_available_keys(self) -> None:
        with self.assertRaises(TemplateError) as ctx:
            templating.resolve(self.scope, "steps.fetch.out.txt")
        self.assertIn("txt", ctx.exception.message)
        self.assertIn("text", ctx.exception.details["available"])

    def test_index_out_of_range(self) -> None:
        with self.assertRaises(TemplateError):
            templating.resolve(self.scope, "steps.fetch.out.items.3")

    def test_superscript_digit_index_is_a_template_error(self) -> None:
        # "²".isdigit() 为真但 int("²") 抛 ValueError：必须收成 TemplateError，
        # 否则 each 的逐项 try 接不住，整个步骤直接结束。
        scope = {"args": {}, "steps": {"fetch": {"out": {"items": ["a", "b"]}, "ok": True}}}
        with self.assertRaises(TemplateError) as ctx:
            templating.resolve(scope, "steps.fetch.out.items.²")
        self.assertEqual(ctx.exception.code, "TEMPLATE_UNRESOLVED")

    def test_none_interpolates_as_json_null(self) -> None:
        scope = {"args": {"x": None}, "steps": {}}
        self.assertEqual(templating.render("x={{args.x}}", scope), "x=null")
        self.assertIsNone(templating.render("{{args.x}}", scope))

    def test_scalar_cannot_be_walked(self) -> None:
        with self.assertRaises(TemplateError) as ctx:
            templating.resolve(self.scope, "steps.fetch.out.text.more")
        self.assertIn("解析不下去", ctx.exception.message)

    def test_failed_step_output_is_not_silently_empty(self) -> None:
        scope = {"args": {}, "steps": {"bad": {"out": None, "ok": False, "error": {"message": "上游超时"}}}}
        with self.assertRaises(TemplateError) as ctx:
            templating.resolve(scope, "steps.bad.out")
        self.assertIn("上游超时", ctx.exception.message)

    def test_failed_step_ok_flag_is_readable(self) -> None:
        scope = {"args": {}, "steps": {"bad": {"out": None, "ok": False}}}
        self.assertIs(templating.resolve(scope, "steps.bad.ok"), False)


class RenderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scope = {
            "args": {"topic": "今日", "limit": 3},
            "steps": {"fetch": {"out": {"text": "hi", "payload": {"a": [1, 2]}}, "ok": True}},
        }

    def test_whole_template_keeps_native_type(self) -> None:
        value = templating.render("{{ steps.fetch.out.payload }}", self.scope)
        self.assertEqual(value, {"a": [1, 2]})

    def test_whole_template_is_copied(self) -> None:
        value = templating.render("{{ steps.fetch.out.payload }}", self.scope)
        value["a"].append(99)
        self.assertEqual(self.scope["steps"]["fetch"]["out"]["payload"], {"a": [1, 2]})

    def test_interpolation_joins_as_text(self) -> None:
        value = templating.render("议题：{{ args.topic }}（前 {{ args.limit }} 条）", self.scope)
        self.assertEqual(value, "议题：今日（前 3 条）")

    def test_plain_string_untouched(self) -> None:
        self.assertEqual(templating.render("没有模板", self.scope), "没有模板")

    def test_nested_structures_rendered(self) -> None:
        value = templating.render({"text": "{{ steps.fetch.out.text }}", "tags": ["{{ args.topic }}", 1]}, self.scope)
        self.assertEqual(value, {"text": "hi", "tags": ["今日", 1]})

    def test_non_string_values_pass_through(self) -> None:
        self.assertEqual(templating.render(7, self.scope), 7)
        self.assertIsNone(templating.render(None, self.scope))

    def test_unclosed_template_rejected(self) -> None:
        with self.assertRaises(TemplateError):
            templating.render("{{ args.topic", self.scope)

    def test_unknown_key_rejected(self) -> None:
        with self.assertRaises(TemplateError):
            templating.render("{{ args.nope }}", self.scope)


class ExpressionHelpersTest(unittest.TestCase):
    def test_full_expression(self) -> None:
        self.assertEqual(templating.full_expression("{{ steps.a.out }}"), "steps.a.out")
        self.assertIsNone(templating.full_expression("前缀 {{ steps.a.out }}"))
        self.assertIsNone(templating.full_expression(3))

    def test_step_refs_are_ordered_and_unique(self) -> None:
        params = {
            "a": "{{ steps.fetch.out.x }}",
            "b": ["{{ steps.digest.out.y }}", "{{ steps.fetch.out.z }}"],
        }
        self.assertEqual(templating.step_refs(params), ["fetch", "digest"])

    def test_step_refs_ignores_args(self) -> None:
        self.assertEqual(templating.step_refs({"t": "{{ args.topic }} {{ item.x }}", "s": "{{ steps.one.out }}"}), ["one"])
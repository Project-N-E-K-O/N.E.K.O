"""读取并校验 ``flows.toml``。

流程表是用户手写的，所以这里把「能写什么」收得很紧：

* 未知字段直接报错——拼错的 ``timeou`` 不会静默变成默认值；
* 步骤只能引用写在它前面的步骤，写错顺序在 describe_flow 就能看到，不必等真跑一遍；
* 超时按跨插件调用上限 60s 收口，并留一条 warning 说明改了哪里；
* 解析结果是不可变对象，执行期不再改配置。
"""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import templating
from .errors import BridgeError, FlowConfigError

#: 单次跨插件调用的生效上限（宿主硬限制）。
MAX_TIMEOUT = 60.0

#: 参数里整数的可传输范围：宿主用 ormsgpack 打包，未启用大整数透传。
INT_MIN = -(2**63)
INT_MAX = 2**64 - 1
#: 不写 timeout 时用的值。宿主 call_entry 的默认值是 10s。
DEFAULT_TIMEOUT = 10.0
#: 整轮预算（秒），也是 run_flow 这个 entry 自己声明的超时。
#: 不声明的话宿主按默认 10s 掐断整条流程，多步流程会被截在半路。
TOTAL_TIMEOUT = 600.0

_ALLOWED_TOP = {"version", "flows"}
_ALLOWED_FLOW = {"name", "description", "args", "steps"}
_ALLOWED_STEP = {"id", "entry", "params", "timeout", "on_error", "each", "as"}

_ID_RE = re.compile(r"[a-z][a-z0-9_]{0,31}\Z")
_REF_RE = re.compile(r"[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+\Z")
_ALIAS_RE = re.compile(r"[a-z][a-z0-9_]{0,23}\Z")

_RESERVED_ALIASES = {"args", "steps"}
_ON_ERROR = ("stop", "continue")


@dataclass(frozen=True)
class Step:
    """一个固定步骤。"""

    id: str
    entries: tuple[str, ...]
    params: dict[str, Any]
    timeout: float
    on_error: str = "stop"
    each: str | None = None
    alias: str = "item"
    #: 配置里 entry 写的是不是数组。数组形态（哪怕只有一个元素）按约定返回结果数组，
    #: 字符串形态返回原始结果——两种写法不能混成一种，否则下游 {{steps.x.out.0.y}} 会错位。
    multi: bool = False

    def to_public(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "entry": list(self.entries) if self.multi else self.entries[0],
            "params": self.params,
            "timeout": self.timeout,
            "on_error": self.on_error,
        }
        if self.each is not None:
            payload["each"] = self.each
            payload["as"] = self.alias
        return payload


@dataclass(frozen=True)
class Flow:
    """一条写定的流程。"""

    id: str
    name: str
    description: str
    defaults: dict[str, Any]
    steps: tuple[Step, ...]
    warnings: tuple[str, ...] = ()

    @property
    def entries(self) -> list[str]:
        refs: list[str] = []
        for step in self.steps:
            refs.extend(ref for ref in step.entries if ref not in refs)
        return refs

    @property
    def plugins(self) -> list[str]:
        ids: list[str] = []
        for ref in self.entries:
            plugin_id = ref.split(":", 1)[0].strip()
            if plugin_id not in ids:
                ids.append(plugin_id)
        return ids

    def to_public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "args": self.defaults,
            "steps": [step.to_public() for step in self.steps],
            "entries": self.entries,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class FlowBook:
    """一次读到的全部流程。"""

    flows: dict[str, Flow] = field(default_factory=dict)
    source: str = "flows.toml"
    warnings: tuple[str, ...] = ()
    exists: bool = True


def load_flows(text: str, *, source: str = "flows.toml") -> FlowBook:
    """把 TOML 文本解析成 FlowBook；任何不合规都抛 FlowConfigError。"""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise FlowConfigError(
            f"{source} 不是合法 TOML：{exc}",
            details={"source": source},
        ) from exc

    unknown = sorted(set(data) - _ALLOWED_TOP)
    if unknown:
        _fail(source, f"顶层出现未知字段 {unknown}；只支持 {sorted(_ALLOWED_TOP)}")

    raw_flows = data.get("flows", {})
    if not isinstance(raw_flows, dict):
        _fail("flows", "必须是表：[flows.<flow_id>]")

    flows: dict[str, Flow] = {}
    warnings: list[str] = []
    for flow_id, raw in raw_flows.items():
        flow = _parse_flow(flow_id, raw, f"flows.{flow_id}")
        flows[flow_id] = flow
        warnings.extend(flow.warnings)
    return FlowBook(flows=flows, source=source, warnings=tuple(warnings), exists=True)


def load_flows_file(path: Path, *, source: str | None = None) -> FlowBook:
    """从磁盘读流程表（UTF-8，容忍 BOM）。"""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise FlowConfigError(
            f"读不到流程表 {path}：{exc}",
            details={"path": str(path)},
        ) from exc
    except UnicodeError as exc:
        # 存成 GBK / 混了二进制时 read_text 抛的是 UnicodeDecodeError，
        # 它不是 OSError；不在这里接住就会冒成看不懂的 traceback。
        raise FlowConfigError(
            f"流程表 {path} 不是 UTF-8 编码：{exc}",
            details={"path": str(path)},
        ) from exc
    return load_flows(text, source=source or Path(path).name)


def _parse_flow(flow_id: Any, raw: Any, location: str) -> Flow:
    if not isinstance(flow_id, str) or not _ID_RE.match(flow_id):
        _fail(location, f"流程 id {flow_id!r} 不合法：小写字母开头，只用 a-z0-9_，最长 32")
    if not isinstance(raw, dict):
        _fail(location, "必须写成 [flows.<flow_id>] 表")

    unknown = sorted(set(raw) - _ALLOWED_FLOW)
    if unknown:
        _fail(location, f"未知字段 {unknown}；只支持 {sorted(_ALLOWED_FLOW)}")

    name = _as_text(raw.get("name", flow_id), f"{location}.name")
    description = _as_text(raw.get("description", ""), f"{location}.description")

    raw_defaults = raw.get("args", {})
    if not isinstance(raw_defaults, dict):
        _fail(f"{location}.args", "必须是表，例如 args = { limit = 20 }")
    defaults = _jsonish(raw_defaults, f"{location}.args")

    raw_steps = raw.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        _fail(f"{location}.steps", "至少要有一个 [[flows.<flow_id>.steps]]")

    warnings: list[str] = []
    steps: list[Step] = []
    seen: set[str] = set()
    for index, raw_step in enumerate(raw_steps):
        step_location = f"{location}.steps[{index}]"
        step = _parse_step(raw_step, step_location, seen, warnings)
        if step.id in seen:
            _fail(step_location, f"步骤 id {step.id!r} 重复")
        seen.add(step.id)
        steps.append(step)

    # 最坏情况（每步都跑满自己的 timeout）超过整轮预算时给一条告警：
    # 这样的流程会在 run_flow 的 deadline 上被砍掉，而不是按步失败。
    worst = 0.0
    dynamic = False
    for step in steps:
        calls = max(1, len(step.entries))
        if step.each:
            count = _static_item_count(step.each, defaults)
            if count is None:
                # 项数由调用参数或上游结果决定，静态算不出来（下面会说明这一点）。
                dynamic = True
                calls = max(calls, 1)
            else:
                calls = count
        worst += step.timeout * calls
    if worst > TOTAL_TIMEOUT:
        note = "；each 展开的项数由运行时数据决定，这里按 1 项算，实际可能更长" if dynamic else ""
        warnings.append(
            f"{location}: 各步 timeout 之和约 {int(worst)}s，超过整轮预算 {int(TOTAL_TIMEOUT)}s，"
            "请把流程拆短一些或调小 timeout" + note
        )

    # 默认值本身也可能写了半个模板，一样在加载期就拒。
    unclosed = templating.first_unclosed(defaults)
    if unclosed is not None:
        _fail(f"{location}.args", f"有未闭合的 {{{{：{unclosed!r}")

    for step in steps:
        # params 里能用条目别名（each 步骤才有值）；each 本身是在绑定别名之前求值的，
        # 所以它只能用 args / steps——否则本步运行时必定报未知引用根。
        params_heads = {"args", "steps"}
        if step.each:
            params_heads.add(step.alias)
        checks = [(step.params, templating.expressions(step.params), params_heads, "params")]
        if step.each:
            checks.append((step.each, templating.expressions(step.each), {"args", "steps"}, "each"))
        for source, expressions, heads, field in checks:
            unclosed = templating.first_unclosed(source)
            if unclosed is not None:
                _fail(
                    f"{location}.steps[{step.id}].{field}",
                    f"有未闭合的 {{{{（执行前就该发现）：{unclosed!r}",
                )
            for expr in expressions:
                parts = [part for part in expr.split(".") if part]
                head = parts[0] if parts else ""
                if head == "steps" and len(parts) == 1:
                    # {{steps}} 会把整张步骤表（含失败节点的 out=None）原样交给下游，
                    # 绕过「失败步骤只能读 .ok」的检查，所以整根引用一律不收。
                    _fail(
                        f"{location}.steps[{step.id}].{field}",
                        "不能直接引用整个 steps；按步骤取值，例如 {{steps.fetch.out}}",
                    )
                if head not in heads:
                    _fail(
                        f"{location}.steps[{step.id}].{field}",
                        f"引用 {expr!r} 的根 {head!r} 不可用：只支持 "
                        + " / ".join(sorted(heads))
                        + (
                            "（each 在绑定分步别名之前求值，这里只能用 args / steps）"
                            if field == "each"
                            else ("" if step.each else f"（{step.alias} 只能用在带 each 的步骤里）")
                        ),
                    )
                # args.<key>：key 必须是这条流程声明过的参数，否则调用方也补不上，
                # 只能等执行到这一步才炸。嵌套结构不猜，只看第一段。
                if head == "args" and len(parts) >= 2 and parts[1] not in defaults:
                    _fail(
                        f"{location}.steps[{step.id}].{field}",
                        f"引用 {expr!r} 用了未声明的参数 {parts[1]!r}；"
                        f"先在 [flows.{flow_id}.args] 里声明，可选：{sorted(defaults)}",
                    )

    return Flow(
        id=flow_id,
        name=name,
        description=description,
        defaults=defaults,
        steps=tuple(steps),
        warnings=tuple(warnings),
    )


def _static_item_count(each: str, defaults: dict[str, Any]) -> int | None:
    """each 的项数在加载期能算出来就算（只靠 args 默认值的那种）。"""
    expr = templating.full_expression(each)
    if expr is None:
        return None
    try:
        value = templating.resolve({"args": defaults, "steps": {}}, expr)
    except BridgeError:
        return None
    return len(value) if isinstance(value, list) else None


def _parse_step(raw: Any, location: str, seen: set[str], warnings: list[str]) -> Step:
    if not isinstance(raw, dict):
        _fail(location, "必须是表")
    unknown = sorted(set(raw) - _ALLOWED_STEP)
    if unknown:
        _fail(location, f"未知字段 {unknown}；只支持 {sorted(_ALLOWED_STEP)}")

    step_id = raw.get("id")
    if not isinstance(step_id, str) or not _ID_RE.match(step_id):
        _fail(location, f"步骤 id {step_id!r} 不合法：小写字母开头，只用 a-z0-9_，最长 32")

    entries, multi = _parse_entries(raw.get("entry"), f"{location}.entry")
    if "each" in raw and multi:
        # 单元素数组也是「固定多目标」形态（返回结果数组），和 each 的逐项展开不是一回事。
        _fail(location, "each（一对多展开）不能和 entry 数组（固定多目标）同时用，哪怕数组里只写了一个")

    raw_params = raw.get("params", {})
    if not isinstance(raw_params, dict):
        _fail(f"{location}.params", "必须是表")
    params = _jsonish(raw_params, f"{location}.params")

    timeout = _parse_timeout(raw.get("timeout", DEFAULT_TIMEOUT), f"{location}.timeout", warnings)

    on_error = raw.get("on_error", "stop")
    if on_error not in _ON_ERROR:
        _fail(f"{location}.on_error", f"on_error 只能是 {list(_ON_ERROR)}，拿到 {on_error!r}")

    each = raw.get("each")
    if each is not None and templating.full_expression(each) is None:
        if isinstance(each, str) and templating.first_unclosed(each) is not None:
            _fail(f"{location}.each", f"有未闭合的 {{{{：{each!r}")
        _fail(f"{location}.each", "必须是一个整值模板，例如 each = \"{{ steps.fetch.out.items }}\"")

    alias = raw.get("as", "item")
    if not isinstance(alias, str) or not _ALIAS_RE.match(alias):
        _fail(f"{location}.as", f"分步别名 {alias!r} 不合法：小写字母开头，只用 a-z0-9_，最长 24")
    if alias in _RESERVED_ALIASES:
        _fail(f"{location}.as", f"别名 {alias!r} 与保留名冲突：{sorted(_RESERVED_ALIASES)}")

    for ref_step in templating.step_refs(params):
        if ref_step == step_id:
            _fail(f"{location}.params", "步骤不能引用自己")
        if ref_step not in seen:
            _fail(
                f"{location}.params",
                f"引用了步骤 {ref_step!r}，但它不存在或排在当前步骤之后；流程是顺序执行的",
            )
    if each is not None:
        for ref_step in templating.step_refs(each):
            if ref_step not in seen:
                _fail(f"{location}.each", f"引用了步骤 {ref_step!r}，但它不存在或排在当前步骤之后")

    return Step(
        id=step_id,
        entries=entries,
        params=params,
        timeout=timeout,
        on_error=str(on_error),
        each=each,
        alias=alias,
        multi=multi,
    )


def _parse_entries(raw: Any, location: str) -> tuple[tuple[str, ...], bool]:
    """返回值里第二个元素说明配置写的是数组还是字符串——两者执行语义不同。"""
    multi = isinstance(raw, list)
    if isinstance(raw, str):
        candidates: list[Any] = [raw]
    elif isinstance(raw, list) and raw:
        candidates = list(raw)
    else:
        _fail(location, "必须是 \"插件:入口\"，或非空的 \"插件:入口\" 数组")

    entries: list[str] = []
    for item in candidates:
        if not isinstance(item, str) or not _REF_RE.match(item.strip()):
            _fail(location, f"引用 {item!r} 不是 \"插件:入口\" 形式")
        entries.append(item.strip())
    if len(set(entries)) != len(entries):
        _fail(location, f"引用重复：{entries}")
    return tuple(entries), multi


def _parse_timeout(raw: Any, location: str, warnings: list[str]) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        _fail(location, f"必须是数字（秒），拿到 {raw!r}")
    if isinstance(raw, int) and raw > MAX_TIMEOUT:
        # 超大整数转 float 会抛 OverflowError（比任何合法 timeout 都大，直接按上限夹）。
        warnings.append(f"{location}: {raw}s 超过单次跨插件调用上限，已按 {MAX_TIMEOUT:g}s 处理")
        return MAX_TIMEOUT
    # TOML 允许 nan / inf，它们能通过上面的类型判断，但传给宿主只会变成
    # 一个不会触发的 deadline，所以在这里就判掉。
    try:
        value = float(raw)
    except OverflowError:
        _fail(location, f"超时太大，拿到 {raw!r}")
    if not math.isfinite(value):
        _fail(location, f"必须是有限数字（秒），拿到 {raw!r}")
    if value <= 0:
        _fail(location, f"必须大于 0，拿到 {value}")
    if value > MAX_TIMEOUT:
        warnings.append(f"{location}: {value:g}s 超过单次跨插件调用上限，已按 {MAX_TIMEOUT:g}s 处理")
        return MAX_TIMEOUT
    return value


def _jsonish(value: Any, location: str) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        # nan / inf 是合法 TOML 但不是合法 JSON 数值，传给宿主只会变成脏数据。
        if isinstance(value, float) and not math.isfinite(value):
            _fail(location, f"必须是有限数值，拿到 {value!r}")
        # 宿主用 ormsgpack 打包参数（未启用大整数透传）：超出 u64 / i64 的数会在
        # 编码阶段炸掉，请求根本到不了目标入口，所以在这里就拒。
        if isinstance(value, int) and not isinstance(value, bool):
            if not (INT_MIN <= value <= INT_MAX):
                _fail(
                    location,
                    f"整数超出可传输范围（{INT_MIN} ~ {INT_MAX}），拿到 {value!r}",
                )
        return value
    if isinstance(value, dict):
        return {str(key): _jsonish(item, f"{location}.{key}") for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonish(item, f"{location}[{index}]") for index, item in enumerate(value)]
    _fail(location, f"值 {value!r} 不是可传给 entry 的 JSON 类型")


def _as_text(value: Any, location: str) -> str:
    if not isinstance(value, str):
        _fail(location, f"必须是字符串，拿到 {value!r}")
    return value


def _fail(location: str, message: str) -> None:
    raise FlowConfigError(message, details={"location": location})
"""把流程表 / 执行报告压成一段文字。

宿主给模型看结果时只认 ``llm_result_fields`` 里声明的字段，而且数组只会被写成
「N 项」、对象直接丢掉（``utils/result_parser.py``）。所以四个入口都不声明数组或
对象字段，而是各自给一个 ``summary`` 字符串：流程 id、依赖是否装了、步骤怎么配、
哪步失败了，全部写在里面，模型读完就能决定下一步调 describe_flow 还是 run_flow。

同一个解析链路还会把字符串截到 ``TASK_DETAIL_MAX_TOKENS``（默认 200 token），所以摘要
必须自己控长度。预算直接借宿主的 ``utils.tokenize.count_tokens``：插件跑在宿主进程里，
这样跟真正截断时用的是同一个计数（tiktoken 缺失时连它的字节式回退也一致）；
数不出来才用保守的按 UTF-8 字节估算，宁可少写几行也不让导航句被截掉。
摘要放不下时按条分页、长参数和长输出按字符分段，并在末尾给下一页的 ``offset`` /
``param_offset`` / ``output_offset``，而不是让模型只在第一次看到前几步。
"""

from __future__ import annotations

import json
from typing import Any, Callable

from .errors import StepNotFound

#: 摘要的 token 预算。宿主默认 200 token，这里留一点余量给它的省略号与拼接。
TOKEN_BUDGET = 180
#: 字符数硬上限，兜住「一长串 ASCII 但 token 很少」之外的极端情况。
MAX_SUMMARY_CHARS = 520
#: 一页最多放多少条；实际还会被上面的预算再压一次。
DEFAULT_PAGE = 5
#: 单步 / 单流程里参数最多回显多少字符。整页摘要要省，单步详情可以给长一点。
PARAM_PREVIEW = 60
#: 单步详情里参数一段给多少字符；读不完用 param_offset 接着读。
STEP_PARAM_PREVIEW = 240
#: 一次输出在摘要里最多回显多少字符（宿主那 200 token 还要装标题和步骤行，所以按字符算）。
VALUE_LIMIT = 200
#: get_run_report 单步模式下一次给多少字符的输出；读不完用 output_offset 接着读。
OUTPUT_FULL = 360
#: 告警最多写几条。
MAX_WARNINGS = 2
#: 摘要里最多列几个失败步骤 id（再多就只说数量，详情用 get_run_report 看）。
_FAILED_ID_LIMIT = 4

#: 宿主的计数器（与 utils.result_parser._truncate 用的是同一个）。导入失败就退回字节估算。
_COUNTER: Callable[[str], int] | None = None
_COUNTER_READY = False


def _host_counter() -> Callable[[str], int] | None:
    global _COUNTER, _COUNTER_READY
    if not _COUNTER_READY:
        try:
            from utils.tokenize import count_tokens  # type: ignore[import-not-found]

            _COUNTER = count_tokens
        except Exception:  # noqa: BLE001 - 独立安装（没有宿主 utils）时就用本地估算
            _COUNTER = None
        _COUNTER_READY = True
    return _COUNTER


def estimate_tokens(text: str) -> float:
    """这段文字占多少 token：优先用宿主同款计数器，没有就按 UTF-8 字节保守估。"""
    if not text:
        return 0.0
    counter = _host_counter()
    if counter is not None:
        try:
            return float(counter(text))
        except Exception:  # noqa: BLE001 - 计数失败不该让整个入口挂掉
            pass
    # 与 utils.tokenize 的回退路径同口径（每字节 1 token），只会高估不会低估。
    return float(len(text.encode("utf-8", errors="surrogatepass")))


def fits(text: str) -> bool:
    """这段摘要能不能整个交给模型（宿主那条 200 token 的线上留了余量）。"""
    return len(text) <= MAX_SUMMARY_CHARS and estimate_tokens(text) <= TOKEN_BUDGET


def flows_summary(
    *,
    exists: bool,
    source: str,
    flows_file: str,
    is_user: bool,
    flows: list[dict[str, Any]],
    present: dict[str, dict[str, bool | None]],
    warnings: list[str],
    offset: int = 0,
    limit: int = DEFAULT_PAGE,
) -> str:
    """``list_flows`` 的一句话摘要：有哪些流程、依赖装没装、哪里配错了。"""
    if not exists:
        return (
            f"还没有流程表。在 {flows_file} 新建 flows.toml 写入 [flows.<id>] 后再调用；"
            "插件包内也没有内置流程。"
        )

    where = "用户文件" if is_user else "插件包内文件"
    head = f"共 {len(flows)} 条流程（{source}，{where}）"
    start = _clamp_offset(offset, len(flows))
    page = flows[start : start + max(1, limit)]

    while page:
        lines = [head]
        for payload in page:
            deps = present.get(str(payload.get("id")), {})
            lines.append(
                f"- {payload.get('id')}：{_clip(str(payload.get('name')), 40)}"
                f"（{_steps_phrase(payload)}；{_deps_phrase(deps)}）"
            )
        tail = _tail(start, len(page), len(flows), "条", offset_key="offset")
        for message in warnings[:MAX_WARNINGS]:
            lines.append(f"⚠ {_clip(message, 80)}")
        text = "\n".join(lines + ([tail] if tail else []))
        if fits(text):
            return text
        if len(page) == 1:
            return _fit_page(lines, tail, head)
        page = page[:-1]
    return head + (_tail(start, 0, len(flows), "条", offset_key="offset") or "")


def flow_summary(
    payload: dict[str, Any],
    *,
    offset: int = 0,
    limit: int = DEFAULT_PAGE,
    step: str = "",
    param_offset: int = 0,
) -> str:
    """``describe_flow`` 的摘要：每一步调谁、什么参数、超时与失败策略。

    ``step`` 非空时只写这一步，参数按 ``STEP_PARAM_PREVIEW`` 给一段，余下的用
    ``param_offset`` 接着读；否则按 ``offset`` / ``limit`` 分页，页内条目再按预算收敛。
    """
    steps = payload.get("steps") or []
    total = len(steps)

    if step:
        wanted = step.strip()
        found = next((item for item in steps if str(item.get("id")) == wanted), None)
        if found is None:
            raise StepNotFound(
                f"流程 {payload.get('id')} 没有步骤 {wanted!r}",
                details={"flow": payload.get("id"), "step": wanted, "available": step_ids(payload)},
            )
        bare = {key: item for key, item in found.items() if key != "params"}
        head = f"流程 {payload.get('id')} 的步骤 {wanted}：{_step_line(bare, param_limit=0)}"
        lines = [head]
        deps = payload.get("plugins_present") or {}
        if deps:
            lines.append(_deps_phrase(deps))
        params = found.get("params") or {}
        if params:
            text = _json(params)
            start = max(0, min(int(param_offset or 0), len(text)))

            def nav(end: int) -> str:
                return (
                    f"……params 还有 {len(text) - end} 字符："
                    f'param_offset={end} 接着读（describe_flow(flow_id="{payload.get("id")}", '
                    f'step="{wanted}", param_offset={end})）'
                )

            def build(end: int) -> list[str]:
                return [f"params：{text[start:end]}"] + ([nav(end)] if end < len(text) else [])

            end = _largest_end(lines, text, start, STEP_PARAM_PREVIEW, build)
            lines.append(f"params：{text[start:end]}")
            if end < len(text):
                lines.append(nav(end))
        return "\n".join(lines)

    head = f"流程 {payload.get('id')}：{_clip(str(payload.get('name')), 40)}（{total} 步）"
    start = _clamp_offset(offset, total)
    page = steps[start : start + max(1, limit)]

    while page:
        # 步骤 id 和翻页提示优先：默认值只是「顺带一提」，不能被它挤出页外。
        lines = [head]
        for index, item in enumerate(page, start=start + 1):
            lines.append(f"{index}. {_step_line(item)}")
        deps = payload.get("plugins_present") or {}
        if deps:
            lines.append(_deps_phrase(deps))
        tail = _tail(start, len(page), total, "步", offset_key="offset", extra='，或用 step="<id>" 看单步全文')
        defaults = payload.get("args") or {}
        if defaults:
            lines.append(f"args 默认值：{_json(defaults, PARAM_PREVIEW)}")
        text = "\n".join(lines + ([tail] if tail else []))
        if fits(text):
            return text
        if len(page) == 1:
            # 步骤行优先：先试没有流程名的短标题，实在不行才裁各行（标题最后裁）。
            kept = [line for line in lines if not line.startswith("args 默认值：")]
            short_head = f"流程 {payload.get('id')}（{total} 步）"
            candidate = "\n".join([short_head] + kept[1:] + ([tail] if tail else []))
            if fits(candidate):
                return candidate
            return _fit_page(kept[1:], tail, short_head, head_last=True)
        page = page[:-1]
    return head


def _head_line(report: dict[str, Any], flow_id: Any, total: int, failed_count: int) -> str:
    """标题只放计数，失败 id 交给明细行——标题太长会先被宿主截掉。"""
    duration = report.get("duration_ms")
    if not report.get("ok"):
        return f"流程 {flow_id} 失败：{failed_count} 步失败，用时 {duration}ms"
    if failed_count:
        return f"流程 {flow_id} 已完成，{failed_count} 步失败，共 {total} 步，用时 {duration}ms"
    return f"流程 {flow_id} 全部成功：{total} 步，用时 {duration}ms"


def step_ids(payload: dict[str, Any]) -> list[str]:
    return [str(item.get("id")) for item in payload.get("steps") or []]


def run_summary(report: dict[str, Any], *, run_id: str = "", hidden_outputs: bool = False) -> str:
    """``run_flow`` 的摘要：成没成、哪步失败、输出长什么样。

    失败步骤排在最前面——被截断时宁可少写几个成功的步骤，也不能把失败藏掉。
    输出逐条列，放不下就截短这条的预览；再放不下就停在这里，并把「其余用
    ``get_run_report(...)`` 取」写在最后。导航句的预算先留出来，不会因为它排在
    长输出后面而被宿主截掉。
    """
    flow_id = report.get("flow")
    steps = report.get("steps") or []
    failed = [record for record in steps if record.get("status") == "error"]
    skipped = [record for record in steps if record.get("status") == "skipped"]
    ok_all = [record for record in steps if record.get("status") == "ok"]

    failed_count = len(failed)
    head = _head_line(report, flow_id, len(steps), failed_count)
    lines = [head]
    # 报告入口先占位：失败明细再长，也不能把 run_id 挤出预算。
    if run_id:
        lines.append(f"报告入口：get_run_report(run_id={run_id})")
    if failed and failed_count <= _FAILED_ID_LIMIT:
        # 失败的 id 单独一行（标题里只留计数）：六个 32 字符 id 足够把导航句挤出去。
        ids = [str(record.get("id")) for record in failed]
        lines.append("失败步骤：" + "、".join(ids))

    def with_hint(extra: list[str], offset: int | None) -> str:
        """把候选行加上（如果真的还有没列的）导航句，再判断放不放得下。"""
        hint = _nav_hint(run_id, offset)
        return "\n".join(extra + ([hint] if hint else []))

    for record in failed:
        line = f"失败 {_record_line(record)}"
        if fits(with_hint(lines + [line], None)):
            lines.append(line)
            continue
        # 明细放不下就按剩余预算裁短，但别把后面的错误行整段吞掉。
        room = TOKEN_BUDGET - estimate_tokens(with_hint(lines, None)) - 4
        if room > 8:
            lines.append(_cut_tokens(line, room))
        break

    # 视图里的输出可能是完整值（直接从缓存生成摘要时），也可能只是有界片段 out_text。
    outputs = [(record, *_record_output(record)) for record in steps]
    outputs = [item for item in outputs if item[1]]
    next_offset: int | None = None
    if outputs:
        for record, text, more in outputs:
            step_index = steps.index(record)
            preview, clipped = _value_info(text)
            line = f"{record.get('id')} 输出：{preview}"
            need = step_index if (clipped or more) else None
            if fits(with_hint(lines + [line], need)):
                lines.append(line)
                if need is not None:
                    next_offset = step_index
                continue
            # 整条放不下：先试一小段预览，导航句优先。
            short = f"{record.get('id')} 输出：{_clip(text, 60)}"
            if fits(with_hint(lines + [short], step_index)):
                lines.append(short)
            next_offset = step_index
            break
    elif hidden_outputs and ok_all:
        lines.append(
            '每步输出未包含（include_outputs=false）；要某一步的输出：'
            f'get_run_report(run_id={run_id or "<run_id>"}, step="<id>")'
        )

    if hidden_outputs and outputs:
        # 隐藏视图里列的是 preview，别让模型以为这就是完整输出。
        lines.append(
            '（以上是输出预览；完整内容：get_run_report(run_id='
            f'{run_id or "<run_id>"}, step="<id>", include_outputs=true)）'
        )

    if not outputs and not hidden_outputs:
        ok_records = list(ok_all)
        while ok_records:
            remaining = len(ok_all) - len(ok_records)
            candidate = lines + [_record_line(record) for record in ok_records]
            candidate_offset = steps.index(ok_records[-1]) + 1 if remaining else None
            if fits(with_hint(candidate, candidate_offset)):
                lines = candidate
                next_offset = candidate_offset if remaining else None
                break
            ok_records = ok_records[:-1]
            if not ok_records:
                # 连一行成功步骤都放不下：至少把「去哪看」说清楚。
                next_offset = 0
                break

    if skipped:
        lines.append(f"跳过 {len(skipped)} 步：" + "、".join(str(record.get("id")) for record in skipped))

    error = report.get("error") or {}
    if isinstance(error, dict) and error.get("message"):
        message = str(error.get("message"))
        if message not in "\n".join(lines):
            lines.append(f"错误：{_clip(message, 120)}")

    hint = _nav_hint(run_id, next_offset)
    # 兜底：无论上面怎么拼，最终都要落进预算。先裁最后一行，裁不动就整行去掉，
    # 但标题和报告入口永远留着（模型靠它们才能继续读）。
    while not fits("\n".join(lines + ([hint] if hint else []))) and len(lines) > 2:
        room = TOKEN_BUDGET - estimate_tokens("\n".join(lines[:-1] + ([hint] if hint else []))) - 4
        if room > 8:
            lines[-1] = _cut_tokens(lines[-1], room)
            break
        lines.pop()
    hint = _nav_hint(run_id, next_offset)
    return "\n".join(lines + ([hint] if hint else []))


def report_summary(
    report: dict[str, Any],
    *,
    run_id: str = "",
    offset: int = 0,
    limit: int = 3,
    step: str = "",
    output_offset: int = 0,
) -> str:
    """``get_run_report`` 的摘要：不重新执行，按页读回同一次运行的报告。

    视图里的输出已经由 ``bounded_report`` 切成 ``out_text`` + ``out_next``（缓存里
    才是完整值），所以这里只负责把它们摆进预算，并给出下一段的 ``output_offset``。
    """
    steps = report.get("steps") or []
    # 视图可能只带「本页」记录：总数和绝对起点以视图里的 steps_total / offset 为准。
    total = int(report.get("steps_total") or len(steps))
    if step:
        wanted = step.strip()
        found = next((record for record in steps if str(record.get("id")) == wanted), None)
        if found is None:
            raise StepNotFound(
                f"这次运行没有步骤 {wanted!r}",
                details={"flow": report.get("flow"), "step": wanted, "available": step_ids(report)},
            )
        lines = [_record_line(found)]
        text, more = _record_output(found)
        has_full = "out" in found or "out_text" in found
        if has_full:
            window_start = int(found.get("out_start") or 0)
            total_chars = int(found.get("out_chars") or len(text))
            if not text:
                # 成功返回空字符串也是「有输出」，别把它说成被视图藏了。
                lines.append("输出：（空字符串，共 0 字符）")
                if total_chars > window_start:
                    lines.append(
                        f"……这一段读完了：output_offset={window_start} 之后还有内容"
                    )
            else:

                def nav_out(end: int) -> str:
                    # 游标必须是「窗口起点 + 实际展示字符数」：摘要把窗口又裁短过，
                    # 直接跳到 out_next 会漏掉中间那段。
                    nxt = window_start + end
                    return (
                        f"……输出还没完（共 {total_chars} 字符）："
                        f'output_offset={nxt} 接着读（get_run_report(run_id={run_id or "<run_id>"}, '
                        f'step="{wanted}", output_offset={nxt})）'
                    )

                def build_out(end: int) -> list[str]:
                    return [f"输出：{text[:end]}"] + ([nav_out(end)] if end < len(text) or more else [])

                # 步骤行 + 输出片段 + 续读提示一起算预算：提示排在输出后面，最容易被宿主截掉。
                end = _largest_end(lines, text, 0, OUTPUT_FULL, build_out)
                lines.append(f"输出：{text[:end]}")
                if end < len(text) or more:
                    lines.append(nav_out(end))
        elif found.get("preview"):
            lines.append(f"输出预览：{_value(found.get('preview'), OUTPUT_FULL)}")
            lines.append(
                "（完整输出没放进这份视图；要看用 "
                f'get_run_report(run_id={run_id or "<run_id>"}, step="{wanted}", include_outputs=true)）'
            )
        elif found.get("status") == "ok":
            # 只有「其实跑成功了、只是被视图藏起来」才值得让人去开 include_outputs；
            # 失败 / 跳过的步骤本来就没有输出，给这条提示只会误导。
            lines.append(
                "这一步的输出没有包含在这份视图里；要看用 "
                f'get_run_report(run_id={run_id or "<run_id>"}, step="{wanted}", include_outputs=true)'
            )
        return "\n".join(lines)

    failed_count = len([r for r in steps if r.get("status") == "error"])
    if report.get("failed_steps"):
        failed_count = max(failed_count, len(report.get("failed_steps") or []))
    head = _head_line(report, report.get("flow"), total, failed_count)
    if "steps_total" in report:
        # 视图已经是本页切片：起点用视图给的绝对位置，页码才对得上。
        start = _clamp_offset(int(report.get("offset") or 0), total)
        page = list(steps)
    else:
        start = _clamp_offset(offset, total)
        page = list(steps[start : start + max(1, limit)])
    while page:
        # 先确认「标题 + 本页步骤行 + 页尾」放得下，游标按实际能展示的步数算。
        tail = _tail(
            start,
            len(page),
            total,
            "步",
            offset_key="offset",
            extra='，或用 step="<id>" 看单步全文',
        )
        body = [head] + [_record_line(record) for record in page]
        if not fits("\n".join(body + ([tail] if tail else []))):
            if len(page) > 1:
                page = page[:-1]
                continue
            return _fit_page(body, tail, head)
        # 基础页放得下，再塞可选输出；塞不下就换短预览或整条略过。
        extras: list[str] = []
        for record in page:
            text, more = _record_output(record)
            if not text:
                continue
            preview, _ = _value_info(text)
            label = "输出" if ("out" in record or "out_text" in record) else "输出预览"
            candidate = f"{record.get('id')} {label}：{preview}" + ("……" if more else "")
            if fits("\n".join(body + extras + [candidate] + ([tail] if tail else []))):
                extras.append(candidate)
                continue
            short = f"{record.get('id')} {label}：{_clip(text, 60)}"
            if fits("\n".join(body + extras + [short] + ([tail] if tail else []))):
                extras.append(short)
        return "\n".join(body + extras + ([tail] if tail else []))
    return head


# --------------------------------------------------------------------- 内部


def _nav_hint(run_id: str, offset: int | None) -> str:
    """「其余用 get_run_report 取」那一句；``offset`` 为 None 表示已经全列完了。"""
    if not run_id or offset is None:
        return ""
    return f"……其余用 get_run_report(run_id={run_id}, offset={offset}) 取"


def _largest_end(
    prefix: list[str],
    text: str,
    start: int,
    cap: int,
    build: Callable[[int], list[str]],
) -> int:
    """在 ``prefix`` 之外还能放多少字符：按「拼上导航句后整段仍 fits」二分。"""
    total = len(text)
    if start >= total:
        return total
    hi = min(total, start + max(1, cap))
    lowest = min(total, start + 1)
    if not fits("\n".join(prefix + build(lowest))):
        return lowest
    low, high, best = lowest, hi, lowest
    while low <= high:
        mid = (low + high) // 2
        if fits("\n".join(prefix + build(mid))):
            best = mid
            low = mid + 1
        else:
            high = mid - 1
    return best


def _fit_page(lines: list[str], tail: str, head: str, *, head_last: bool = False) -> str:
    """单页超预算时再收一遍：逐行按剩余预算裁短，末尾的导航句必须留下。

    ``head_last=True`` 时先保正文（步骤行/记录行），标题最后再裁——标题里的流程名
    不该抢走步骤 id 和游标的预算。
    """
    text = "\n".join(lines + ([tail] if tail else []))
    if fits(text):
        return text
    tail_text = tail or ""
    kept: list[str] = []
    head_line = head
    body = list(lines)
    if head_last and body and body[0] == head:
        head_line = body.pop(0)
    for line in body:
        used = estimate_tokens("\n".join(kept + ([tail_text] if tail_text else [])))
        room = TOKEN_BUDGET - used - 2
        if room <= 4:
            break
        if estimate_tokens(line) > room:
            line = _cut_tokens(line, room)
        kept.append(line)
    if head_last:
        used = estimate_tokens("\n".join(kept + ([tail_text] if tail_text else [])))
        room = TOKEN_BUDGET - used - 2
        head_line = _cut_tokens(head_line, room) if room > 4 else ""
        # 插回去的标题仍可能顶出预算：一路缩，缩到只剩省略号还不行就不要标题，
        # 正文和页尾优先。
        while head_line:
            candidate = "\n".join([head_line] + kept + ([tail_text] if tail_text else []))
            if fits(candidate):
                kept.insert(0, head_line)
                break
            head_line = head_line[:-2] if len(head_line) > 4 else ""
    return "\n".join(kept + ([tail_text] if tail_text else [])) or head


def _cut_tokens(text: str, max_tokens: float) -> str:
    """把一行裁到 token 预算内（按字符二分），裁掉了就加省略号。"""
    if max_tokens <= 0 or not text:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if estimate_tokens(text[:mid] + "…") <= max_tokens:
            low = mid
        else:
            high = mid - 1
    return text[:low] + "…" if low else "…"


def _segment(
    text: str,
    start: int,
    limit: int,
    *,
    chars: int | None = None,
    max_tokens: float | None = None,
) -> tuple[str, int]:
    """从 ``start`` 起切一段，返回 ``(片段, 下一个字符位置)``。

    先按 ``chars``（或 ``limit``）限定字符数，再按 ``max_tokens`` 往里收——
    收的是尾部，所以返回位置可以直接当下一段的 offset 用。
    """
    total = len(text)
    start = max(0, min(int(start or 0), total))
    span = max(1, int(chars if chars is not None else limit))
    end = min(total, start + span)
    if max_tokens is not None and end > start and estimate_tokens(text[start:end]) > max_tokens:
        low, high = start, end
        while low < high:
            mid = (low + high + 1) // 2
            if estimate_tokens(text[start:mid]) <= max_tokens:
                low = mid
            else:
                high = mid - 1
        end = max(start + 1, low)
    return text[start:end], end


def _clamp_offset(offset: Any, total: int) -> int:
    try:
        value = int(offset)
    except (TypeError, ValueError):
        return 0
    return max(0, min(value, total))


def _tail(start: int, count: int, total: int, unit: str, *, offset_key: str, extra: str = "") -> str:
    """还有没列出来的条目时给一句下一步怎么查；全列完了就返回空串。"""
    shown = start + count
    if shown >= total:
        return f"（已列完 {total} {unit}）" if start else ""
    return f"……还有 {total - shown} {unit}：{offset_key}={shown}{extra}"


def _steps_phrase(payload: dict[str, Any]) -> str:
    return f"{len(payload.get('steps') or [])} 步"


def _deps_phrase(present: dict[str, bool | None]) -> str:
    if not present:
        return "不依赖别的插件"
    parts = []
    for plugin_id, installed in present.items():
        mark = "已装" if installed else ("未装" if installed is False else "状态未知")
        parts.append(f"{plugin_id}{mark}")
    return "依赖：" + "、".join(parts)


def _step_line(step: dict[str, Any], *, param_limit: int = PARAM_PREVIEW) -> str:
    entry = step.get("entry")
    target = f"[{', '.join(str(item) for item in entry)}]" if isinstance(entry, list) else str(entry)
    bits = [f"timeout {_seconds(step.get('timeout'))}s"]
    if step.get("on_error") and step.get("on_error") != "stop":
        bits.append(f"on_error {step.get('on_error')}")
    if step.get("each"):
        bits.append(f"each {step.get('each')} as {step.get('as')}")
    line = f"{step.get('id')} → {target}（{', '.join(bits)}）"
    params = step.get("params") or {}
    if not params or param_limit <= 0:
        return line
    return line + f" params={_json(params, param_limit)}"


def _record_line(record: dict[str, Any]) -> str:
    status = record.get("status")
    line = f"{record.get('id')} → {record.get('entry')}：{status}"
    if record.get("duration_ms") is not None:
        line += f"，{record['duration_ms']}ms"
    if record.get("items") is not None:
        line += f"（{record['items']} 项，调用 {record.get('attempts')}/成功 {record.get('completed')}）"
    error = record.get("error") or {}
    if isinstance(error, dict) and error.get("message"):
        line += f"；{error.get('code')}：{_clip(str(error.get('message')), 60)}"
    return line


def _seconds(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value)


def _record_output(record: dict[str, Any]) -> tuple[str, bool]:
    """取一条记录里「能看的输出」：返回 (文本, 是否还有更多在缓存里)。

    摘要可能对着完整报告算（``out``），也可能对着有界视图算（``out_text``）；
    只有 ``preview`` 时说明完整值没放出来，同样算「还有更多」。
    """
    if "out" in record:
        raw = record.get("out")
        return (raw if isinstance(raw, str) else _json(raw)), False
    if "out_text" in record:
        return str(record.get("out_text") or ""), bool(record.get("out_next"))
    if record.get("preview"):
        return str(record.get("preview")), True
    return "", False


def _value(value: Any, limit: int = VALUE_LIMIT) -> str:
    return _value_info(value, limit)[0]


def _value_info(value: Any, limit: int = VALUE_LIMIT) -> tuple[str, bool]:
    """返回 (预览文本, 是否被裁过)——裁过就得提示模型去读完整报告。"""
    text = value if isinstance(value, str) else _json(value)
    if len(text) <= limit:
        return text, False
    return _clip(text, limit), True


def _json(value: Any, limit: int | None = None) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return _clip(text, limit) if limit else text


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"
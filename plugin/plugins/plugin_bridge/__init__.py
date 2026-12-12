"""插件桥 —— 按用户写定的流程表执行固定步骤。

定位（维护方在 #3859 的结论）：**不做通用路由**。跨插件调用仍然是一次一次显式的
``call_entry``，只是把「第几步调谁、参数从哪来、失败怎么办」从对话里挪到
``flows.toml`` 里，保证每次执行走同一条路。

因此这里刻意不做这些事：

* 不订阅别的插件的完成事件，不等待回调——流程表里没有「等 B 完成」这种步骤；
* 不从输出里猜下一跳，参数只能来自 ``{{args.x}}`` / ``{{steps.id.out.y}}``；
* 不接管对话、不注入提示词、不起定时器；被调用一次就做一次；
* 不重试：失败按 ``on_error`` 决定停或继续，要重试就自己多写一步。

流程表位置：数据目录下的 ``flows.toml`` 优先（改完下次调用即生效，按 mtime 重读），
没有就用插件包内自带的 ``flows.toml``；两者都没有时 ``list_flows`` 返回 ``exists=false``。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from plugin.sdk.plugin import Err, NekoPluginBase, Ok, SdkError, neko_plugin, plugin_entry, tr

from .bridge.errors import BridgeError, FlowNotFound, StepFailed
from .bridge.flows import TOTAL_TIMEOUT, Flow, FlowBook, load_flows_file
from .bridge.runner import FlowRunner, bounded_report
from .bridge.summary import DEFAULT_PAGE, flow_summary, flows_summary, report_summary, run_summary

PLUGIN_ROOT = Path(__file__).resolve().parent

#: 最近几次运行的报告留在这里，get_run_report 按 run_id 取回；只留最近 10 次，免得吃内存。
MAX_KEPT_REPORTS = 10

_FLOW_ID_DOC = "流程 id，见 list_flows / describe_flow"
_RUN_ID_DOC = "run_flow 返回的 run_id；用它可以在不重跑流程的前提下读回这次报告"
_ARGS_DOC = "流程参数：只能填该流程在 [flows.<id>.args] 里声明过的键，没声明的会被拒绝"


@neko_plugin
class PluginBridgePlugin(NekoPluginBase):
    """固定流程执行器。"""

    def __init__(self, ctx):
        super().__init__(ctx)
        self._cache: tuple[str, float, FlowBook] | None = None
        # run_id -> 这次运行的完整报告（含每步输出）。用 dict 保序，超过上限丢最旧的。
        self._reports: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------ 流程表
    def _user_flows_path(self) -> Path:
        """用户自己写的那份流程表放在哪（数据目录）。"""
        return Path(self.data_path("flows.toml"))

    def _flows_path(self) -> tuple[Path, bool]:
        user = self._user_flows_path()
        if user.is_file():
            return user, True
        return PLUGIN_ROOT / "flows.toml", False

    def _book(self) -> FlowBook:
        path, is_user = self._flows_path()
        if not path.is_file():
            return FlowBook(flows={}, source=str(path), exists=False)
        try:
            mtime = path.stat().st_mtime
        except OSError:
            mtime = 0.0
        cached = self._cache
        if cached is not None and cached[0] == str(path) and cached[1] == mtime:
            return cached[2]
        book = load_flows_file(path)
        self._cache = (str(path), mtime, book)
        self._log("info", f"loaded {len(book.flows)} flow(s) from {path.name} (user={is_user})")
        return book

    def _flow(self, flow_id: str) -> tuple[Flow, FlowBook]:
        book = self._book()
        wanted = (flow_id or "").strip()
        flow = book.flows.get(wanted)
        if flow is None:
            raise FlowNotFound(
                f"没有流程 {wanted!r}" if wanted else "flow_id 不能为空",
                details={"flow": wanted, "available": sorted(book.flows)},
            )
        return flow, book

    # ------------------------------------------------------------------ 查询
    @plugin_entry(
        id="list_flows",
        name=tr("entries.listFlows.name", default="列出流程"),
        description=tr(
            "entries.listFlows.description",
            default="列出 flows.toml 里写定的流程、依赖的插件当前是否装了，以及流程表有没有校验告警。",
        ),
        input_schema={
            "type": "object",
            "properties": {
                "offset": {"type": "integer", "minimum": 0, "description": "从第几条开始列；默认 0，摘要里会给出下一页的值"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": f"这一页最多列几条，默认 {DEFAULT_PAGE}；实际还会按结果长度收敛",
                },
            },
        },
        # 只声明一个字符串字段：宿主按 llm_result_fields 生成给模型看的文本时，
        # 数组只会变成「N 项」、对象直接丢掉，声明 flows 数组等于让模型看不到流程 id。
        # 这里自己拼好 summary，模型读完就能直接选 flow_id 调 describe_flow / run_flow。
        llm_result_fields=["summary"],
    )
    async def list_flows(self, offset: int = 0, limit: int = DEFAULT_PAGE, **_):
        try:
            book = self._book()
        except BridgeError as exc:
            return _error_result(exc)
        flows = []
        for flow in book.flows.values():
            payload = flow.to_public()
            payload["plugins_present"] = {pid: await self._plugin_present(pid) for pid in flow.plugins}
            flows.append(payload)
        path, is_user = self._flows_path()
        user_path = self._user_flows_path()
        # 没有可用流程表时，flows_file 指向用户该建文件的位置，
        # 而不是插件包目录——那个目录用户不该写。
        flows_file = str(path if book.exists else user_path)
        present = {str(item["id"]): item["plugins_present"] for item in flows}
        return Ok(
            {
                "count": len(flows),
                "exists": book.exists,
                "source": book.source,
                "user_file": is_user,
                "flows_file": flows_file,
                "warnings": list(book.warnings),
                "flows": flows,
                "summary": flows_summary(
                    exists=book.exists,
                    source=book.source,
                    flows_file=flows_file,
                    is_user=is_user,
                    flows=flows,
                    present=present,
                    warnings=list(book.warnings),
                    offset=offset,
                    limit=limit,
                ),
            }
        )

    @plugin_entry(
        id="describe_flow",
        name=tr("entries.describeFlow.name", default="查看流程"),
        description=tr(
            "entries.describeFlow.description",
            default="展开一条流程的每一步：调哪个 entry、参数模板、超时、失败策略。执行前先看这个。",
        ),
        input_schema={
            "type": "object",
            "properties": {
                "flow_id": {"type": "string", "description": _FLOW_ID_DOC},
                "step": {"type": "string", "description": "只看某一步：填步骤 id；不填则按 offset/limit 分页"},
                "offset": {"type": "integer", "minimum": 0, "description": "从第几步开始列；默认 0，摘要里会给出下一页的值"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20,
                    "description": f"这一页最多列几步，默认 {DEFAULT_PAGE}；实际还会按结果长度收敛",
                },
                "param_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "配合 step 用：从这一步参数 JSON 的第几个字符开始读，默认 0；摘要里会给出下一段的值",
                },
            },
            "required": ["flow_id"],
        },
        # 同上：steps 是数组，声明它只会让模型看到「N 项」，看不到每步调谁。
        llm_result_fields=["summary"],
    )
    async def describe_flow(
        self,
        flow_id: str = "",
        step: str = "",
        offset: int = 0,
        limit: int = DEFAULT_PAGE,
        param_offset: int = 0,
        **_,
    ):
        try:
            flow, book = self._flow(flow_id)
            payload = flow.to_public()
            payload["source"] = book.source
            payload["plugins_present"] = {pid: await self._plugin_present(pid) for pid in flow.plugins}
            # 摘要会被宿主截到 200 token，所以按页给，并告诉模型下一页怎么取。
            payload["summary"] = flow_summary(
                payload, offset=offset, limit=limit, step=step, param_offset=param_offset
            )
        except BridgeError as exc:
            return _error_result(exc)
        return Ok(payload)

    # ------------------------------------------------------------------ 执行
    @plugin_entry(
        id="run_flow",
        name=tr("entries.runFlow.name", default="执行流程"),
        description=tr(
            "entries.runFlow.description",
            default="严格按 flows.toml 的顺序执行一条写定的流程；每一步调哪家插件的哪个入口都来自流程表，不做自动路由。",
        ),
        input_schema={
            "type": "object",
            "properties": {
                "flow_id": {"type": "string", "description": _FLOW_ID_DOC},
                "args": {"type": "object", "description": _ARGS_DOC},
                "include_outputs": {
                    "type": "boolean",
                    "description": "返回里是否带上每一步的完整输出；默认只给摘要，避免把大对象灌进对话",
                },
            },
            "required": ["flow_id"],
        },
        # 一条流程可能连续调好几个插件，按宿主默认的 10s 会把整条流程截断；
        # 单步仍然受 step.timeout 限制（上限 60s），这里只给出整轮的预算。
        timeout=TOTAL_TIMEOUT,
        # include_outputs=true 时输出本身在 steps[].out 里，数组声明同样传不过去；
        # 摘要里带上每步状态、失败原因和输出预览，模型才能回答「结果是什么」。
        llm_result_fields=["summary"],
    )
    async def run_flow(
        self,
        flow_id: str = "",
        args: dict[str, Any] | None = None,
        include_outputs: bool = False,
        **_,
    ):
        try:
            flow, _book = self._flow(flow_id)
        except BridgeError as exc:
            return _error_result(exc)

        runner = FlowRunner(self._call_entry, log=self._log)
        try:
            # 内部一律按「带输出」跑：报告要留给 get_run_report 读回，
            # 不传输出的那一份只在返回前裁掉，不然重跑一次才能看到结果。
            report = await runner.run(flow, args, include_outputs=True)
        except BridgeError as exc:
            return _error_result(exc)

        run_id = uuid.uuid4().hex[:12]
        report["run_id"] = run_id
        self._remember_report(run_id, report)

        # 返回给调用方的永远是有界视图：三步骤各 2MiB 的完整报告塞不进宿主的
        # 4.7MB 控制通道，超了整份回复会被换成 RESULT_TOO_LARGE，等于什么都读不到。
        # 完整报告留在插件缓存里，按 step / output_offset 分段取。
        visible = bounded_report(report, include_outputs=include_outputs)
        # 摘要必须按「交给调用方的那份」生成，否则 include_outputs=false 时摘要里又把 out 写出来了。
        visible["summary"] = run_summary(visible, run_id=run_id, hidden_outputs=not include_outputs)
        if report.get("ok"):
            return Ok(visible)
        error = report.get("error") or {}
        # 失败时宿主只格式化 error.message，看不到 details 里的报告；而宿主会从头截断过长的消息，
        # 所以 run_id 放在最前面，保证被截之后仍在。
        return Err(
            SdkError(
                f"[run_id={run_id}] "
                + (error.get("message") or f"流程 {flow.id!r} 失败")
                + "（用 get_run_report 读回这次报告）",
                code=str(error.get("code") or "STEP_FAILED"),
                details=visible,
            )
        )

    def _kept_reports(self) -> dict[str, dict[str, Any]]:
        # 实例可能是宿主重建出来的（或测试里 object.__new__ 出来的），按需建表。
        return self.__dict__.setdefault("_reports", {})

    def _remember_report(self, run_id: str, report: dict[str, Any]) -> None:
        reports = self._kept_reports()
        reports[run_id] = report
        while len(reports) > MAX_KEPT_REPORTS:
            reports.pop(next(iter(reports)))

    # ------------------------------------------------------------------ 读回
    @plugin_entry(
        id="get_run_report",
        name=tr("entries.getRunReport.name", default="读回运行报告"),
        description=tr(
            "entries.getRunReport.description",
            default="用 run_flow 返回的 run_id 读回那次运行的报告，不用重新跑流程；可按页看，也可指定某一步看完整输出。",
        ),
        input_schema={
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": _RUN_ID_DOC},
                "step": {"type": "string", "description": "只看某一步：填步骤 id"},
                "offset": {"type": "integer", "minimum": 0, "description": "从第几步开始看；默认 0，摘要里会给出下一页的值"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "description": "这一页最多几步，默认 3"},
                "output_offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "配合 step 用：从这一步输出的第几个字符开始读，默认 0；摘要里会给出下一段的值",
                },
                "include_outputs": {
                    "type": "boolean",
                    "description": "是否带上每步输出；默认带（这是读回报告的主要用途）",
                },
            },
            "required": ["run_id"],
        },
        llm_result_fields=["summary"],
    )
    async def get_run_report(
        self,
        run_id: str = "",
        step: str = "",
        offset: int = 0,
        limit: int = 3,
        output_offset: int = 0,
        include_outputs: bool = True,
        **_,
    ):
        wanted = (run_id or "").strip()
        reports = self._kept_reports()
        report = reports.get(wanted)
        if report is None:
            return Err(
                SdkError(
                    f"没有 {wanted!r} 这次运行的报告；只保留最近 {MAX_KEPT_REPORTS} 次"
                    + ("（插件重启后清空）" if not reports else f"，现有：{list(reports)}"),
                    code="REPORT_NOT_FOUND",
                    details={"run_id": wanted, "kept": list(reports)},
                )
            )
        # 同上：不把缓存里的完整报告原样吐回去，只给这一页的记录 + 有界片段。
        visible = bounded_report(
            report,
            include_outputs=include_outputs,
            step=step,
            output_offset=output_offset,
            offset=offset,
            limit=limit,
        )
        try:
            visible["summary"] = report_summary(
                visible,
                run_id=wanted,
                offset=offset,
                limit=limit,
                step=step,
                output_offset=output_offset,
            )
        except BridgeError as exc:
            return _error_result(exc)
        return Ok(visible)

    # ------------------------------------------------------------------ 宿主调用
    async def _call_entry(self, ref: str, params: dict[str, Any], timeout: float) -> Any:
        result = await self.plugins.call_entry(ref, params, timeout=timeout)
        if isinstance(result, Err):
            detail = result.error
            raise StepFailed(
                f"{ref} 返回错误：{detail}",
                details={"entry": ref, "host_error": _describe_error(detail)},
            )
        return result.value

    async def _plugin_present(self, plugin_id: str) -> bool | None:
        try:
            got = await self.plugins.exists(plugin_id)
        except Exception as exc:  # noqa: BLE001 - 查询失败不该让整个列表挂掉
            self._log("warning", f"plugins.exists({plugin_id}) failed: {exc}")
            return None
        # exists() 返回的是 Result，不是 bool：直接把 Result 当真值会让每个插件
        # 都显示成「已安装」，所以这里必须解包。
        if isinstance(got, Err):
            self._log("warning", f"plugins.exists({plugin_id}) 查询失败：{got.error}")
            return None
        return bool(got.value)

    def _log(self, level: str, message: str) -> None:
        try:
            logger = self.logger
            write = {
                "debug": logger.debug,
                "info": logger.info,
                "warning": logger.warning,
                "error": logger.error,
            }.get(level, logger.info)
            write(message)
        except Exception:  # noqa: BLE001 - 日志失败不该影响主流程
            pass


def _error_result(exc: BridgeError):
    payload = exc.to_dict()
    return Err(SdkError(payload["message"], code=payload["code"], details=payload.get("details")))


def _describe_error(error: Any) -> str:
    return str(error)[:600]
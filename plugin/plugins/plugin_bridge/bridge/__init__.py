"""插件桥的执行内核：流程表解析、显式引用模板、顺序执行。

三个模块刻意拆开，方便单独测：

* :mod:`bridge.flows`     读 ``flows.toml``，把用户手写的表校验成不可变对象；
* :mod:`bridge.templating` 只认 ``{{args.x}}`` / ``{{steps.id.out.y}}``；
* :mod:`bridge.runner`    按声明顺序逐步调用 ``call_entry``，不重试、不自动补步骤。
"""

from __future__ import annotations

from .errors import (
    BridgeError,
    FlowArgsError,
    FlowConfigError,
    FlowNotFound,
    StepFailed,
    TemplateError,
)
from .flows import Flow, FlowBook, Step, load_flows
from .runner import FlowRunner

__all__ = [
    "BridgeError",
    "Flow",
    "FlowArgsError",
    "FlowBook",
    "FlowConfigError",
    "FlowNotFound",
    "FlowRunner",
    "Step",
    "StepFailed",
    "TemplateError",
    "load_flows",
]
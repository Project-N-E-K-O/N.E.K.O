"""桥自己抛出的错误：``code`` 稳定、``message`` 给人看。

调用方（面板、使魔、测试）只按 ``code`` 分支，别去匹配消息文本——消息以后可能改。
"""

from __future__ import annotations

from typing import Any


class BridgeError(Exception):
    """所有桥内错误的基类。"""

    code = "BRIDGE_ERROR"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            payload["details"] = self.details
        return payload


class FlowConfigError(BridgeError):
    """``flows.toml`` 写得不对（含未知字段、引用错位、超时越界）。"""

    code = "FLOW_CONFIG_INVALID"


class FlowNotFound(BridgeError):
    """请求的 flow_id 不在当前流程表里。"""

    code = "FLOW_NOT_FOUND"


class FlowArgsError(BridgeError):
    """调用时给了流程没声明的参数。"""

    code = "FLOW_ARG_UNKNOWN"


class TemplateError(BridgeError):
    """模板引用取不到值。"""

    code = "TEMPLATE_UNRESOLVED"


class StepFailed(BridgeError):
    """某个步骤的 ``call_entry`` 失败，或它返回了错误。"""

    code = "STEP_FAILED"

class StepNotFound(BridgeError):
    """``describe_flow`` 里 step 指向的步骤不在这条流程里。"""

    code = "STEP_NOT_FOUND"
"""Host-owned access decisions for Core context and tools.

Not an identity token or a complete platform sandbox. Only trusted host code
may choose this policy; message fields and model arguments must never select it.
Live decisions must use locally cached trust state: these synchronous methods
must not perform I/O. Revocation cannot undo completed side effects or erase
context that has already reached the model.
"""
from dataclasses import dataclass
from typing import Literal, Protocol

DialogueCapability = Literal["desktop_context", "tool"]


class DialogueAccessPolicy(Protocol):
    def allows(self, capability: DialogueCapability, *, tool_name: str = "") -> bool: ...


@dataclass(frozen=True)
class RestrictedDialogueAccess:
    """No desktop context; only explicitly named tools may be considered.

    Allowlisted tools still need scoped handlers and argument validation.
    This is not a grant of owner identity or platform authorization.
    """

    allowed_tools: frozenset[str] = frozenset()

    def allows(self, capability: DialogueCapability, *, tool_name: str = "") -> bool:
        return capability == "tool" and tool_name in self.allowed_tools


def allows_dialogue_access(
    policy: DialogueAccessPolicy | None, capability: DialogueCapability, *, tool_name: str = "",
) -> bool:
    """None preserves desktop; explicit broken policies fail closed.

    Require literal True. Never log policy exceptions (may contain secrets).
    Cancellation propagates. Policies must be synchronous, not coroutines.
    """
    if policy is None:
        return True
    try:
        return policy.allows(capability, tool_name=tool_name) is True
    except Exception:
        return False


def require_desktop_dialogue_context(policy: DialogueAccessPolicy | None) -> None:
    from main_logic.dialogue_context import DialogueContextError

    if not allows_dialogue_access(policy, "desktop_context"):
        raise DialogueContextError("Dialogue context unavailable")

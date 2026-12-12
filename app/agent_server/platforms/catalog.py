"""Compose built-in transports outside the platform-neutral host."""
from pathlib import Path
from collections.abc import Callable

from nekopower.host.platform_adapters import PlatformDefinition, configured_platform_ids as probe_platform_ids


def builtin_platform_definitions() -> tuple[PlatformDefinition, ...]:
    # Registration point for built-in platforms. Configuration/login protocols
    # remain in each implementation; no generic credential schema is invented.
    from app.agent_server.platforms.builtin_qq import BuiltinQQ, QQ_DESCRIPTOR, should_restore_qq
    return (PlatformDefinition(QQ_DESCRIPTOR, BuiltinQQ, should_restore_qq),)


async def configured_platform_ids(root: Callable[[], Path]) -> tuple[str, ...]:
    return await probe_platform_ids(root, definitions=builtin_platform_definitions())

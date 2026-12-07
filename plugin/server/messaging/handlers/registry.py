from __future__ import annotations

from plugin.server.messaging.handlers.typing import RequestHandler


def build_request_handlers() -> dict[str, RequestHandler]:
    from plugin.server.messaging.handlers.plugin_to_plugin import handle_plugin_to_plugin
    from plugin.server.messaging.handlers.plugin_query import handle_plugin_query
    from plugin.server.messaging.handlers.plugin_config import (
        handle_plugin_config_base_get,
        handle_plugin_config_effective_get,
        handle_plugin_config_get,
        handle_plugin_config_profile_activate,
        handle_plugin_config_profile_delete,
        handle_plugin_config_profile_get,
        handle_plugin_config_profile_upsert,
        handle_plugin_config_profiles_get,
        handle_plugin_config_replace,
        handle_plugin_config_update,
    )
    from plugin.server.messaging.handlers.system_config import handle_plugin_system_config_get
    from plugin.server.messaging.handlers.memory import (
        handle_memory_query,
        handle_memory_search,
        handle_memory_persona_get,
    )
    from plugin.server.messaging.handlers.user_context import handle_user_context_get
    from plugin.server.messaging.handlers.conversations import (
        handle_conversation_reply_get,
        handle_conversation_interaction_get,
    )
    from plugin.server.messaging.handlers.export import handle_export_push
    from plugin.server.messaging.handlers.run_update import handle_run_update
    from plugin.server.messaging.handlers.theme_package import handle_theme_package_install_and_activate
    from plugin.server.messaging.handlers.events import handle_event_get
    from plugin.server.messaging.handlers.lifecycle import handle_lifecycle_get
    from plugin.server.messaging.handlers.llm_tools import (
        handle_llm_tool_register,
        handle_llm_tool_unregister,
    )
    from plugin.server.messaging.handlers.bus_delete import (
        handle_event_del,
        handle_lifecycle_del,
        handle_message_del,
    )
    from plugin.server.messaging.handlers.bus_subscribe import (
        handle_bus_subscribe,
        handle_bus_unsubscribe,
    )
    from plugin.server.messaging.handlers.messenger import (
        handle_messenger_inbound,
        handle_messenger_outbound_ack,
        handle_messenger_outbound_pull,
    )

    from plugin.server.application.plugins.capability_gate import (
        CAPABILITY_BY_OPERATION,
        capability_checked,
    )

    handlers: dict[str, RequestHandler] = {
        "PLUGIN_TO_PLUGIN": handle_plugin_to_plugin,
        "PLUGIN_QUERY": handle_plugin_query,
        "PLUGIN_CONFIG_GET": handle_plugin_config_get,
        "PLUGIN_CONFIG_BASE_GET": handle_plugin_config_base_get,
        "PLUGIN_CONFIG_PROFILES_GET": handle_plugin_config_profiles_get,
        "PLUGIN_CONFIG_PROFILE_GET": handle_plugin_config_profile_get,
        "PLUGIN_CONFIG_PROFILE_UPSERT": handle_plugin_config_profile_upsert,
        "PLUGIN_CONFIG_PROFILE_DELETE": handle_plugin_config_profile_delete,
        "PLUGIN_CONFIG_PROFILE_ACTIVATE": handle_plugin_config_profile_activate,
        "PLUGIN_CONFIG_EFFECTIVE_GET": handle_plugin_config_effective_get,
        "PLUGIN_CONFIG_UPDATE": handle_plugin_config_update,
        "PLUGIN_CONFIG_REPLACE": handle_plugin_config_replace,
        "PLUGIN_SYSTEM_CONFIG_GET": handle_plugin_system_config_get,
        "MEMORY_QUERY": handle_memory_query,
        "MEMORY_SEARCH": handle_memory_search,
        "MEMORY_PERSONA_GET": handle_memory_persona_get,
        "CONVERSATION_REPLY_GET": handle_conversation_reply_get,
        "CONVERSATION_INTERACTION_GET": handle_conversation_interaction_get,
        "USER_CONTEXT_GET": handle_user_context_get,
        "EXPORT_PUSH": handle_export_push,
        "RUN_UPDATE": handle_run_update,
        "THEME_PACKAGE_INSTALL_AND_ACTIVATE": handle_theme_package_install_and_activate,
        "EVENT_GET": handle_event_get,
        "LIFECYCLE_GET": handle_lifecycle_get,
        "MESSAGE_DEL": handle_message_del,
        "EVENT_DEL": handle_event_del,
        "LIFECYCLE_DEL": handle_lifecycle_del,
        "BUS_SUBSCRIBE": handle_bus_subscribe,
        "BUS_UNSUBSCRIBE": handle_bus_unsubscribe,
        # Request-response counterparts of the LLM_TOOL_REGISTER/UNREGISTER
        # notifications; distinct names so the two delivery paths never mix.
        "LLM_TOOL_REGISTER_REQUEST": handle_llm_tool_register,
        "LLM_TOOL_UNREGISTER_REQUEST": handle_llm_tool_unregister,
        "MESSENGER_INBOUND": handle_messenger_inbound,
        "MESSENGER_OUTBOUND_PULL": handle_messenger_outbound_pull,
        "MESSENGER_OUTBOUND_ACK": handle_messenger_outbound_ack,
    }
    # Every judged operation gets the same decision entry point (one table).
    for operation, capability in CAPABILITY_BY_OPERATION.items():
        handlers[operation] = capability_checked(capability, handlers[operation])
    return handlers

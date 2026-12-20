"""A read-only pre-check for GPT-Live. The existing turn check owns execution."""

from __future__ import annotations


def bind_live_intent(host, session):
    """Bind only a GPT-Live session, including one promoted after prewarming."""

    async def judge(text):
        from config.nekopower_settings import DECISION_QUESTION_TIMEOUT_SECONDS
        from config.prompts.prompts_live_intent import INSTRUCTIONS, OPTIONS, PLUGIN_OPTION
        from utils.config_manager import get_config_manager
        from utils.decision_client import ChoiceQuestion, ask_site_questions, native_decision_usable
        from utils.decision_client.routing import SITE_TURN_CHECK

        connection = session.ws
        owner = getattr(host, "_role_runtime", None)
        generation = getattr(owner, "reload_generation", None)
        serial = getattr(host, "_user_turn_serial", None)

        def current():
            return (
                host.session is session and session.ws is connection
                and connection is not None and connection.current()
                and getattr(host, "_reload_pending", False) is not True
                and getattr(host, "_user_turn_serial", None) == serial
                and getattr(host, "_role_runtime", None) is owner
                and (owner is None or (
                    owner.current() and getattr(owner, "reload_generation", None) == generation
                ))
            )

        if not current():
            return None
        manager = get_config_manager(migrate=False)
        config = await manager.aget_model_api_config("decision")
        if not current() or not native_decision_usable(config, SITE_TURN_CHECK):
            return None
        # Never fall back to chat, switch providers or pass a conversation history.
        criteria = OPTIONS
        if getattr(getattr(connection, "judgment", None), "plugin", None) is not None:
            criteria = {**OPTIONS, "plugin": PLUGIN_OPTION}
        answers = await ask_site_questions(
            SITE_TURN_CHECK,
            state=text,
            questions={"route": ChoiceQuestion(instructions=INSTRUCTIONS, criteria=criteria)},
            chat_config=None,
            decision_config=config,
            config_manager=manager,
            timeout=DECISION_QUESTION_TIMEOUT_SECONDS,
            rehost=False,
            call_type="agent",
        )
        if not answers or not current():
            return None
        return getattr(answers.get("route"), "value", None)

    return judge

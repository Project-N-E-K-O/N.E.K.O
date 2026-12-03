import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from main_routers import card_assist_router as car


def test_card_assist_lenient_json_extracts_embedded_object():
    parsed = car._loads_json_lenient(
        '好哒喵~ {"reply":"ok","actions":[{"type":"refine_field","field_key":"昵称","value":"阿特拉斯"}]} ✨'
    )

    assert parsed["reply"] == "ok"
    assert parsed["actions"][0]["field_key"] == "昵称"


def test_action_recovery_prompt_is_provider_agnostic():
    prompt = car._build_action_recovery_prompt(
        lang="zh",
        locale_code="zh-CN",
        user_instruction="招牌台词换一句",
        current_card_text='{"招牌台词":"旧台词"}',
        target_keys_text="招牌台词",
        assistant_reply="好哒喵，我来改。",
    )

    assert "动作恢复器" in prompt
    assert "不要回复用户" in prompt
    assert '"actions"' in prompt
    assert "免费" not in prompt
    assert "free" not in prompt.lower()


@pytest.mark.asyncio
async def test_card_assist_uses_agent_model_config_without_watermark(monkeypatch):
    captured = {}

    class FakeConfigManager:
        def __init__(self):
            self.model_types = []
            self.quota_sources = []

        async def aget_model_api_config(self, model_type, *, core_config=None):
            return self.get_model_api_config(model_type)

        def get_model_api_config(self, model_type):
            self.model_types.append(model_type)
            return {
                "model": "free-agent-model",
                "base_url": "https://www.lanlan.tech/text/v1",
                "api_key": "free-access",
            }

        async def aconsume_agent_daily_quota(self, source="", units=1):
            self.quota_sources.append((source, units))
            return True, {"used": 1, "limit": 500}

    class FakeResponse:
        content = '{"reply":"ok","actions":[]}'

    class FakeLLM:
        async def ainvoke(self, prompt):
            captured["prompt"] = prompt
            return FakeResponse()

        async def aclose(self):
            captured["closed"] = True

    fake_cm = FakeConfigManager()

    def fake_create_chat_llm(model, base_url, api_key, **kwargs):
        captured["model"] = model
        captured["base_url"] = base_url
        captured["api_key"] = api_key
        captured["kwargs"] = kwargs
        return FakeLLM()

    monkeypatch.setattr(car, "get_config_manager", lambda: fake_cm)
    monkeypatch.setattr("utils.llm_client.create_chat_llm", fake_create_chat_llm)

    content, err = await car._invoke_assist_detailed("hello")

    assert err is None
    assert content == '{"reply":"ok","actions":[]}'
    assert fake_cm.model_types == ["agent"]
    assert fake_cm.quota_sources == [("card_assist.invoke", 1)]
    assert captured["model"] == "free-agent-model"
    assert captured["base_url"] == "https://www.lanlan.tech/text/v1"
    assert captured["api_key"] == "free-access"
    assert captured["prompt"] == "hello"
    assert "安全水印" not in captured["prompt"]
    assert captured["closed"] is True


@pytest.mark.asyncio
async def test_card_assist_quota_exceeded_skips_llm_call(monkeypatch):
    captured = {"ainvoke": 0, "closed": 0}

    class FakeConfigManager:
        async def aget_model_api_config(self, model_type, *, core_config=None):
            return self.get_model_api_config(model_type)

        def get_model_api_config(self, model_type):
            assert model_type == "agent"
            return {
                "model": "free-agent-model",
                "base_url": "https://www.lanlan.tech/text/v1",
                "api_key": "free-access",
            }

        async def aconsume_agent_daily_quota(self, source="", units=1):
            assert source == "card_assist.invoke"
            assert units == 1
            return False, {"used": 500, "limit": 500}

    class FakeLLM:
        async def ainvoke(self, prompt):
            captured["ainvoke"] += 1
            raise AssertionError("quota failure should skip LLM call")

        async def aclose(self):
            captured["closed"] += 1

    monkeypatch.setattr(car, "get_config_manager", lambda: FakeConfigManager())
    monkeypatch.setattr("utils.llm_client.create_chat_llm", lambda *a, **kw: FakeLLM())

    content, err = await car._invoke_assist_detailed("hello")

    assert content is None
    assert err == {
        "success": False,
        "error": "AGENT_QUOTA_EXCEEDED",
        "code": "AGENT_QUOTA_EXCEEDED",
        "message": "Free agent daily quota exceeded",
    }
    assert "details" not in err
    assert captured == {"ainvoke": 0, "closed": 1}


@pytest.mark.asyncio
async def test_recover_actions_from_reply_uses_original_reply_as_context(monkeypatch):
    async def fake_invoke(prompt):
        assert "上一轮助手回复" in prompt
        assert "好哒喵，我来改。" in prompt
        return (
            '{"actions":[{"type":"refine_field","field_key":"招牌台词","value":"星光会替我说话喵~","reason":"按用户要求换一句"}]}',
            None,
        )

    monkeypatch.setattr(car, "_invoke_assist", fake_invoke)

    actions = await car._recover_actions_from_reply(
        lang="zh",
        locale_code="zh-CN",
        user_instruction="招牌台词换一句",
        current_card_text='{"招牌台词":"旧台词喵~"}',
        target_keys_text="招牌台词",
        assistant_reply="好哒喵，我来改。",
    )

    assert actions == [{
        "type": "refine_field",
        "field_key": "招牌台词",
        "reason": "按用户要求换一句",
        "value": "星光会替我说话喵~",
    }]


@pytest.mark.asyncio
async def test_full_rewrite_completion_fills_missing_actions(monkeypatch):
    async def fake_refine(prompt):
        assert "目标字段名：行为特点" in prompt
        return "在图书馆角落安静巡逻，遇到噪音会轻轻皱眉", None

    monkeypatch.setattr(car, "_invoke_assist", fake_refine)

    actions = await car._complete_full_rewrite_actions(
        lang="zh",
        locale_code="zh-CN",
        actions=[{
            "type": "refine_field",
            "field_key": "昵称",
            "value": "阿特拉斯·静光",
        }],
        user_instruction="把所有可见字段重新写一遍",
        current_card={"昵称": "阿特拉斯", "行为特点": "少言"},
        current_card_text='{"昵称":"阿特拉斯","行为特点":"少言"}',
        target_keys=["昵称", "行为特点"],
    )

    assert [a["field_key"] for a in actions] == ["昵称", "行为特点"]
    assert actions[1]["value"] == "在图书馆角落安静巡逻，遇到噪音会轻轻皱眉"


def test_chat_empty_actions_recovers_actions_without_replacing_reply(monkeypatch):
    monkeypatch.setattr(car, "_reject_untrusted_card_assist", lambda *_args, **_kwargs: None)

    async def fake_invoke_detailed(prompt):
        assert isinstance(prompt, list)
        assert "猫娘助手" in prompt[0]["content"]
        assert "动作恢复器" not in prompt[0]["content"]
        return '{"reply":"好哒喵，我来改。","actions":[]}', None

    async def fake_invoke(prompt):
        assert "动作恢复器" in prompt
        return (
            '{"actions":[{"type":"refine_field","field_key":"招牌台词","value":"星光会替我说话喵~","reason":"按用户要求换一句"}]}',
            None,
        )

    monkeypatch.setattr(car, "_invoke_assist_detailed", fake_invoke_detailed)
    monkeypatch.setattr(car, "_invoke_assist", fake_invoke)

    app = FastAPI()
    app.include_router(car.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/card-assist/chat",
            json={
                "messages": [{"role": "user", "content": "招牌台词换一句"}],
                "current_card": {"招牌台词": "旧台词喵~"},
                "target_field_keys": ["招牌台词"],
                "locale": "zh-CN",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["reply"] == "好哒喵，我来改。"
    assert body["actions"] == [{
        "type": "refine_field",
        "field_key": "招牌台词",
        "reason": "按用户要求换一句",
        "value": "星光会替我说话喵~",
    }]


def test_chat_action_only_json_does_not_echo_raw_json(monkeypatch):
    monkeypatch.setattr(car, "_reject_untrusted_card_assist", lambda *_args, **_kwargs: None)

    async def fake_invoke_detailed(prompt):
        return (
            '{"actions":[{"type":"refine_field","field_key":"招牌台词","value":"星光会替我说话喵~"}]}',
            None,
        )

    monkeypatch.setattr(car, "_invoke_assist_detailed", fake_invoke_detailed)

    app = FastAPI()
    app.include_router(car.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/card-assist/chat",
            json={
                "messages": [{"role": "user", "content": "招牌台词换一句"}],
                "current_card": {"招牌台词": "旧台词喵~"},
                "target_field_keys": ["招牌台词"],
                "locale": "zh-CN",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["reply"] == ""
    assert "warning" not in body
    assert body["actions"][0]["field_key"] == "招牌台词"


@pytest.mark.parametrize("raw_content", ['{"reply":"","actions":[]}', "", "   "])
def test_chat_empty_reply_and_no_actions_returns_structured_warning(monkeypatch, raw_content):
    monkeypatch.setattr(car, "_reject_untrusted_card_assist", lambda *_args, **_kwargs: None)

    async def fake_invoke_detailed(_prompt):
        return raw_content, None

    monkeypatch.setattr(car, "_invoke_assist_detailed", fake_invoke_detailed)

    app = FastAPI()
    app.include_router(car.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/card-assist/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "current_card": {"Nickname": "Mimi"},
                "target_field_keys": ["Nickname"],
                "locale": "ja",
            },
        )

    assert resp.status_code == 200
    assert resp.json() == {
        "success": True,
        "reply": "",
        "actions": [],
        "warning": "llm_empty_reply",
    }


def test_chat_advice_only_discards_actions_and_skips_recovery(monkeypatch):
    monkeypatch.setattr(car, "_reject_untrusted_card_assist", lambda *_args, **_kwargs: None)

    async def fake_invoke_detailed(prompt):
        assert "只读建议" in prompt[0]["content"]
        return (
            '{"reply":"这里有两点建议：一是补具体习惯，二是把关系张力写得更实。","actions":[{"type":"refine_field","field_key":"行为特征","value":"会偷偷把咖啡杯按顺序摆整齐"}]}',
            None,
        )

    async def fake_invoke(_prompt):
        raise AssertionError("advice_only should not trigger action recovery")

    monkeypatch.setattr(car, "_invoke_assist_detailed", fake_invoke_detailed)
    monkeypatch.setattr(car, "_invoke_assist", fake_invoke)

    app = FastAPI()
    app.include_router(car.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/card-assist/chat",
            json={
                "messages": [{"role": "user", "content": "看一下当前的角色设定，给我几条具体的改进建议吧。"}],
                "current_card": {"行为特征": "很认真", "人际关系": "和家人关系很好"},
                "target_field_keys": ["行为特征", "人际关系"],
                "locale": "zh-CN",
                "advice_only": True,
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["reply"].startswith("这里有两点建议")
    assert body["actions"] == []


def test_chat_advice_style_text_skips_recovery_without_flag(monkeypatch):
    monkeypatch.setattr(
        car, "_reject_untrusted_card_assist", lambda *_args, **_kwargs: None
    )

    async def fake_invoke_detailed(prompt):
        assert "只读建议" in prompt[0]["content"]
        return (
            "可以先把行为特征写得更具体，比如补一个固定小习惯；"
            "人际关系也建议加一点冲突张力。",
            None,
        )

    async def fake_invoke(_prompt):
        raise AssertionError("manual advice-style text should not trigger action recovery")

    monkeypatch.setattr(car, "_invoke_assist_detailed", fake_invoke_detailed)
    monkeypatch.setattr(car, "_invoke_assist", fake_invoke)

    app = FastAPI()
    app.include_router(car.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/card-assist/chat",
            json={
                "messages": [{"role": "user", "content": "帮我审一下并提出修改方案"}],
                "current_card": {"行为特征": "很认真", "人际关系": "和家人关系很好"},
                "target_field_keys": ["行为特征", "人际关系"],
                "locale": "zh-CN",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["reply"].startswith("可以先把行为特征")
    assert body["actions"] == []


def test_chat_advice_with_direct_edit_phrase_still_recovers_actions(monkeypatch):
    monkeypatch.setattr(
        car, "_reject_untrusted_card_assist", lambda *_args, **_kwargs: None
    )

    async def fake_invoke_detailed(prompt):
        assert "只读建议" not in prompt[0]["content"]
        return ("我先分析一下：行为特征偏空，可以补一个具体习惯喵。", None)

    async def fake_invoke(prompt):
        assert "先帮我分析一下，然后把行为特征改下" in prompt
        return (
            '{"actions":[{"type":"refine_field","field_key":"行为特征",'
            '"value":"会偷偷把咖啡杯按顺序摆整齐","reason":"补充具体习惯"}]}',
            None,
        )

    monkeypatch.setattr(car, "_invoke_assist_detailed", fake_invoke_detailed)
    monkeypatch.setattr(car, "_invoke_assist", fake_invoke)

    app = FastAPI()
    app.include_router(car.router)
    with TestClient(app) as client:
        resp = client.post(
            "/api/card-assist/chat",
            json={
                "messages": [{
                    "role": "user",
                    "content": "先帮我分析一下，然后把行为特征改下",
                }],
                "current_card": {"行为特征": "很认真", "人际关系": "和家人关系很好"},
                "target_field_keys": ["行为特征", "人际关系"],
                "locale": "zh-CN",
            },
        )

    assert resp.status_code == 200
    body = resp.json()
    assert body["success"] is True
    assert body["reply"].startswith("我先分析一下")
    assert body["actions"] == [{
        "type": "refine_field",
        "field_key": "行为特征",
        "reason": "补充具体习惯",
        "value": "会偷偷把咖啡杯按顺序摆整齐",
    }]


@pytest.mark.asyncio
async def test_card_assist_free_agent_records_billable_tokens_and_enforces_token_cap(tmp_path, monkeypatch):
    from utils.config_manager import ConfigManager

    cm = ConfigManager.__new__(ConfigManager)
    cm.config_dir = tmp_path
    cm.project_config_dir = tmp_path
    cm.app_name = "N.E.K.O"
    cm._verbose = False
    monkeypatch.setattr(
        cm,
        "get_model_api_config",
        lambda model_type: {
            "model": "free-agent-model",
            "base_url": "https://www.lanlan.tech/text/v1",
            "api_key": "free-access",
        },
    )
    monkeypatch.setattr(cm, "ensure_config_directory", lambda: None)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_limit", 500)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 1_000)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 500)

    invocations: list[Any] = []

    class FakeResponse:
        content = '{"reply":"ok","actions":[]}'
        response_metadata = {
            "token_usage": {
                "prompt_tokens": 5_200,
                "prompt_tokens_details": {"cached_tokens": 4_000},
                "completion_tokens": 120,
                "total_tokens": 5_320,
            }
        }

    class FakeLLM:
        async def ainvoke(self, prompt):
            invocations.append(prompt)
            return FakeResponse()

        async def aclose(self):
            return None

    monkeypatch.setattr(car, "get_config_manager", lambda: cm)
    monkeypatch.setattr("utils.llm_client.create_chat_llm", lambda *a, **kw: FakeLLM())

    # Call 1 succeeds and records 1,200 non-cached input (5,200 - 4,000 cached) and 120 output tokens.
    content, err = await car._invoke_assist_detailed("hello")
    assert err is None
    assert content == '{"reply":"ok","actions":[]}'
    assert invocations == ["hello"]
    status = cm.get_agent_quota_status()
    assert (status["used"], status["input_tokens"], status["output_tokens"]) == (1, 1_200, 120)

    # Call 2 is blocked BEFORE invoking the LLM because non-cached input tokens (1,200) >= 1,000 cap,
    # returning the same unified quota error without exposing dimension or counts.
    content2, err2 = await car._invoke_assist_detailed("hello again")
    assert content2 is None
    assert invocations == ["hello"]
    expected_err = {
        "success": False,
        "error": "AGENT_QUOTA_EXCEEDED",
        "code": "AGENT_QUOTA_EXCEEDED",
        "message": "Free agent daily quota exceeded",
    }
    assert err2 == expected_err
    assert "details" not in err2

    # Output token exhaustion also produces the exact same unified error payload.
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 100_000)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 100)
    content3, err3 = await car._invoke_assist_detailed("hello third")
    assert content3 is None
    assert invocations == ["hello"]
    assert err3 == expected_err
    assert "details" not in err3


@pytest.mark.asyncio
async def test_card_assist_byok_never_records_or_enforces_token_quota(tmp_path, monkeypatch):
    from utils.config_manager import ConfigManager

    cm = ConfigManager.__new__(ConfigManager)
    cm.config_dir = tmp_path
    cm.project_config_dir = tmp_path
    cm.app_name = "N.E.K.O"
    cm._verbose = False
    monkeypatch.setattr(
        cm,
        "get_model_api_config",
        lambda model_type: {
            "model": "qwen3.8-flash",
            "base_url": "https://paid.test/v1",
            "api_key": "sk-user-key",
        },
    )
    monkeypatch.setattr(cm, "ensure_config_directory", lambda: None)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_input_token_limit", 10)
    monkeypatch.setattr(ConfigManager, "_free_agent_daily_output_token_limit", 10)

    class FakeResponse:
        content = '{"reply":"ok","actions":[]}'
        response_metadata = {
            "token_usage": {
                "prompt_tokens": 50_000,
                "completion_tokens": 5_000,
                "total_tokens": 55_000,
            }
        }

    class FakeLLM:
        async def ainvoke(self, prompt):
            return FakeResponse()

        async def aclose(self):
            return None

    monkeypatch.setattr(car, "get_config_manager", lambda: cm)
    monkeypatch.setattr("utils.llm_client.create_chat_llm", lambda *a, **kw: FakeLLM())

    content1, err1 = await car._invoke_assist_detailed("one")
    content2, err2 = await car._invoke_assist_detailed("two")
    assert err1 is None and content1 == '{"reply":"ok","actions":[]}'
    assert err2 is None and content2 == '{"reply":"ok","actions":[]}'
    assert not (tmp_path / "agent_quota.json").exists()


@pytest.mark.asyncio
async def test_card_assist_closes_llm_even_when_token_recording_is_cancelled(tmp_path, monkeypatch):
    import asyncio
    from utils.config_manager import ConfigManager

    cm = ConfigManager.__new__(ConfigManager)
    cm.config_dir = tmp_path
    cm.project_config_dir = tmp_path
    cm.app_name = "N.E.K.O"
    cm._verbose = False
    monkeypatch.setattr(
        cm,
        "get_model_api_config",
        lambda model_type: {
            "model": "free-agent-model",
            "base_url": "https://free.test/v1",
            "api_key": "free-access",
        },
    )
    monkeypatch.setattr(cm, "ensure_config_directory", lambda: None)

    closed: list[bool] = []

    class FakeResponse:
        content = '{"reply":"ok","actions":[]}'
        response_metadata = {"token_usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}

    class FakeLLM:
        async def ainvoke(self, prompt):
            return FakeResponse()

        async def aclose(self):
            closed.append(True)

    async def cancelled_record(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(car, "get_config_manager", lambda: cm)
    monkeypatch.setattr("utils.llm_client.create_chat_llm", lambda *a, **kw: FakeLLM())
    monkeypatch.setattr(car, "_record_card_assist_tokens", cancelled_record)

    with pytest.raises(asyncio.CancelledError):
        await car._invoke_assist_detailed("hello")
    assert closed == [True]

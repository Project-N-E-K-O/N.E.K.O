"""Model replies handed to the story workshop must be the SDK's ModelReply (or a string)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'services' / 'gal_theater'))

import gen_service  # noqa: E402
from services.theater_workshop.sdk.model import ModelAgent, ModelReply, capture_usage  # noqa: E402


def _service(tmp_path):
    return gen_service.GenService(root=str(tmp_path), allow_model_calls=False, max_calls_per_job=50,
                                  max_input_tokens=1000, model_slot='conversation',
                                  upstream='http://127.0.0.1:1', fake_model=True)


def _job():
    return gen_service.Job('a short story', '', 'short', False, '', '', 50)


def test_guarded_model_call_reply_is_accepted_by_the_workshop(tmp_path):
    svc, job = _service(tmp_path), _job()
    agent = ModelAgent('t', lambda messages, **o: svc.guarded_model_call(job, messages, **o))
    with capture_usage() as records:
        content = agent.call_llm([{'role': 'user', 'content': 'x'}], operation='numeric_v2_story_frame')
    assert isinstance(content, str)
    assert records and records[0]['model'] == 'fake-model'
    assert job.calls == 1


def test_reply_conversion_keeps_fields():
    r = gen_service._Reply('{}', 'm', {'prompt_tokens': 3})
    r.finish_reason = 'length'
    out = gen_service._to_workshop_reply(r)
    assert isinstance(out, ModelReply)
    assert (out.content, out.model, out.usage) == ('{}', 'm', {'prompt_tokens': 3})
    assert out.finish_reason == 'length'
    assert gen_service._to_workshop_reply('plain') == 'plain'

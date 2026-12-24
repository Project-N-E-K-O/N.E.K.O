"""The nekobox picture library: templates, the scene list, lookups, and the generation step.

No network and no model: the image endpoint and the vision endpoint are a
scripted transport. Pictures are written below ``tmp_path`` only.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import hashlib
import io
import json

import httpx2 as httpx
import pytest

from tests.nekobox import keys
from tests.nekobox.frontend.headless import MAX_ATTACHED_JPEG_BYTES
from tests.nekobox.simuser.persona import load_persona
from tests.nekobox.visuals import generate, templates
from tests.nekobox.visuals.library import (
    SAMPLES_DIR,
    Library,
    VisualsError,
    _read_manifest,
    load_scenes,
    parse_scenes,
)

FARM = {
    "date_label": "第2年 春 第3天",
    "weather": "晴",
    "earnings": [["作物", 1240], ["钓鱼", 380], ["采集", 220]],
    "goal": {"label": "修温室", "have": 23500, "need": 35000},
}


@pytest.fixture(scope="module")
def persona():
    return load_persona("xiaoman")


def _jpeg_size(data: bytes) -> tuple[int, int]:
    from PIL import Image

    with Image.open(io.BytesIO(data)) as image:
        return image.size


# ------------------------------------------------------------------- templates


def test_a_template_draws_the_same_bytes_for_the_same_parameters():
    first, depicts = templates.render_jpeg("farm_day", FARM)
    second, again = templates.render_jpeg("farm_day", json.loads(json.dumps(FARM)))
    assert first == second and depicts == again
    assert first[:3] == b"\xff\xd8\xff" and _jpeg_size(first) == (templates.WIDTH, templates.HEIGHT)
    changed, _ = templates.render_jpeg("farm_day", {**FARM, "weather": "雨"})
    assert changed != first


def test_what_a_template_says_it_shows_comes_from_its_parameters():
    _image, depicts = templates.render("farm_day", FARM)
    text = "\n".join(depicts)
    # The sum is worked out, not passed in: a picture cannot disagree with its own record.
    assert "合计 1,840 金" in text and "第2年 春 第3天" in text
    assert "还差 11,500 金" in text
    _image, depicts = templates.render("farm_day", {**FARM, "goal": {"label": "修温室", "have": 35000, "need": 35000}})
    assert any("已完成" in line for line in depicts)

    _image, depicts = templates.render(
        "match_result", {"title": "羽毛球 单打", "left_name": "小满", "right_name": "老周", "left_score": 18, "right_score": 21}
    )
    assert "比分：小满 18 : 21 老周" in depicts and "胜者：老周" in depicts

    _image, depicts = templates.render(
        "leaderboard", {"title": "周榜", "rows": [["阿宁", 46], ["老周", 41], ["小满", 38]], "me": "小满", "unit": "关"}
    )
    assert depicts[1] == "第 1 名：阿宁，46 关" and depicts[-1] == "标了「我」的一行是 小满，排第 3"

    _image, depicts = templates.render(
        "info_window", {"heading": "订单详情", "rows": [["商品", "按摩仪"], ["状态", "已发货"]], "highlight": "3 天后送达"}
    )
    assert "状态：已发货" in depicts and "醒目的一行：3 天后送达" in depicts


@pytest.mark.parametrize("rows", [1, 6, 7, 8])
@pytest.mark.parametrize("footer", ["", "数据截至今天 18:00"])
def test_the_highlighted_line_of_a_full_window_is_in_the_picture(rows, footer):
    params = {
        "heading": "本周销售", "rows": [[f"第 {number} 项", str(number * 111)] for number in range(1, rows + 1)],
        "highlight": "比上周多 12%", "footer": footer,
    }
    image, depicts = templates.render("info_window", params)
    assert "醒目的一行：比上周多 12%" in depicts
    # The highlighted line sits on a panel of its own colour. All of the panel is on the canvas:
    # it is as high as it is drawn, and below it comes the background again.
    panel = (255, 247, 224)
    lines = [y for y in range(image.height) if image.getpixel((80, y)) == panel]
    assert lines and lines[-1] < image.height - 1
    assert lines[-1] - lines[0] + 1 >= templates._HIGHLIGHT_HEIGHT - 4
    if footer:
        # ... and it ends above the line of small print at the bottom.
        assert lines[-1] < 679


@pytest.mark.parametrize(
    "template, params, complaint",
    [
        ("no_such", {}, "unknown template"),
        ("farm_day", {"date_label": "x"}, "missing parameters"),
        ("farm_day", {"date_label": "x", "earnings": [["作物", "many"]]}, "whole number"),
        ("match_result", {"title": "t", "left_name": "a", "right_name": "b", "left_score": 3, "right_score": 3}, "winner"),
        ("leaderboard", {"title": "t", "rows": [["a", 1], ["b", 2]]}, "highest score down"),
        ("leaderboard", {"title": "t", "rows": [["a", 2], ["b", 1]], "me": "c"}, "not one of the rows"),
        ("info_window", {"heading": "h", "rows": []}, "1 to 8"),
    ],
)
def test_a_template_refuses_what_it_cannot_draw(template, params, complaint):
    with pytest.raises(templates.TemplateError, match=complaint):
        templates.render(template, params)


# ---------------------------------------------------------------------- scenes


def test_the_shipped_scene_list_fits_the_persona(persona):
    scenes = load_scenes(persona)
    assert len(scenes) >= 20
    ids = [scene.id for scene in scenes]
    assert len(ids) == len(set(ids))
    for scene in scenes:
        for fact_id in scene.facts:
            fact = persona.facts_by_id[fact_id]
            # A picture belongs to the day its facts are from: she cannot have a photo of tomorrow.
            assert not (scene.day and fact.day) or scene.day == fact.day, scene.id
    # Both kinds exist, and every kind of session has a usual screen.
    assert {scene.source for scene in scenes} == {"template", "generated"}
    usual = {kind for scene in scenes if scene.screen and not scene.day for kind in scene.screen.kinds}
    # Every kind of moment the routine has, the weekend's late morning and afternoon at home included.
    assert usual == {"morning", "late_morning", "noon", "afternoon", "evening", "late_night"}
    # What a template scene tells her about the picture agrees with the fact it belongs to.
    by_id = {scene.id: scene for scene in scenes}
    _image, depicts = templates.render(by_id["d04-badminton-score"].template, by_id["d04-badminton-score"].params)
    assert "21 : 17" in "".join(depicts) and "21 比 17" in persona.facts_by_id["d04-badminton-1"].text


def _scenes(persona, **overrides):
    scene = {
        "id": "s1", "source": "template", "day": 4, "facts": ["d04-badminton-1"], "chat": True, "caption": "c",
        "template": "match_result",
        "params": {"title": "t", "left_name": "a", "right_name": "b", "left_score": 2, "right_score": 1},
        **overrides,
    }
    return parse_scenes({"persona": persona.id, "scenes": [scene]}, persona)


@pytest.mark.parametrize(
    "overrides, complaint",
    [
        ({"id": "有空格 的"}, "ASCII"),
        ({"source": "photo"}, "source must be"),
        ({"facts": ["no-such-fact"]}, "unknown fact"),
        ({"day": 5}, "is of day 5 but its fact"),
        ({"facts": []}, "must belong to at least one fact"),
        ({"chat": False}, "neither in chat nor on the screen"),
        ({"caption": ""}, "no caption"),
        ({"template": "match_result", "params": {}}, "missing parameters"),
        ({"source": "generated", "prompt": ""}, "needs a prompt"),
        ({"screen": {"from": "21:00", "to": "20:00", "window_title": "w", "process_name": "p"}}, "is empty"),
        ({"screen": {"from": "21:00", "to": "23:00", "window_title": "", "process_name": "p"}}, "window_title"),
        ({"day": 0, "facts": [], "chat": False, "screen": {"window_title": "w", "process_name": "p"}}, "needs 'kinds'"),
    ],
)
def test_a_malformed_scene_is_refused(persona, overrides, complaint):
    with pytest.raises(VisualsError, match=complaint):
        _scenes(persona, **overrides)


def test_a_scene_list_for_another_persona_is_refused(persona):
    with pytest.raises(VisualsError, match="is for persona"):
        parse_scenes({"persona": "someone-else", "scenes": []}, persona)


# --------------------------------------------------------------------- library


def test_templates_are_drawn_once_and_looked_up_by_fact_and_by_time(persona, tmp_path):
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    drawn = library.render_templates()
    assert "d01-farm-day" in drawn and all(library.by_id[name].source == "template" for name in drawn)
    assert library.render_templates() == []  # nothing is drawn twice

    picture = library.picture("d04-badminton-score")
    assert picture is not None and picture.depicts_source == "template"
    assert hashlib.sha256(picture.read()).hexdigest() == picture.sha256
    assert picture.to_record()["image_id"] == "d04-badminton-score"
    # A generated scene nobody has made a picture for is simply not there.
    assert library.picture("d01-hamster-photo") is None
    assert "d01-hamster-photo" in library.summary()["missing"]

    assert [scene.id for scene in library.chat_scenes_for({"d04-badminton-1", "d01-game-1"})] == [
        "d01-farm-day", "d04-badminton-score",
    ]
    assert library.chat_scenes_for({"d01-hamster-1"})[0].id == "d01-hamster-photo"

    def screen(day, hour, minute, kind):
        scene = library.screen_scene(sim_day=day, moment=dt.datetime(2027, 3, 1, hour, minute), session_kind=kind)
        return scene.id if scene else None

    assert screen(1, 20, 0, "evening") == "d01-farm-day"
    assert screen(1, 19, 0, "evening") == "ambient-evening"  # before the game is on
    assert screen(1, 1, 30, "late_night") == "d01-farm-day"  # past midnight is still that day's night
    assert screen(1, 8, 0, "morning") == "ambient-morning"
    assert screen(2, 21, 0, "evening") == "ambient-evening"
    # The scene of day 5's evening is a generated one with no file: the usual screen stands in.
    assert screen(5, 22, 0, "evening") == "ambient-evening"


def test_a_changed_template_scene_is_drawn_again(persona, tmp_path):
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    library.render_templates()
    before = library.picture("d04-badminton-score").sha256
    manifest = _read_manifest(library.directory)
    manifest["d04-badminton-score"]["sha256"] = "stale"
    from tests.nekobox.visuals.library import write_manifest

    write_manifest(library.directory, manifest)
    assert Library(persona, directory=tmp_path / "lib").render_templates() == ["d04-badminton-score"]
    assert Library(persona, directory=tmp_path / "lib").picture("d04-badminton-score").sha256 == before


def test_the_shipped_samples_are_what_their_manifest_says(persona, tmp_path):
    manifest = _read_manifest(SAMPLES_DIR)
    assert manifest, "no shipped samples"
    sources = {entry["source"] for entry in manifest.values()}
    assert sources == {"template", "generated"}
    for scene_id, entry in manifest.items():
        data = (SAMPLES_DIR / entry["file"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], scene_id
        assert data[:3] == b"\xff\xd8\xff" and len(data) <= MAX_ATTACHED_JPEG_BYTES
        if entry["source"] == "generated":
            assert entry["observed"] and entry["prompt"] and entry["model"]
    # A library with nothing in it still finds the samples.
    empty = Library(persona, directory=tmp_path / "empty")
    generated = next(scene_id for scene_id, entry in manifest.items() if entry["source"] == "generated")
    picture = empty.picture(generated)
    assert picture is not None and picture.depicts_source == "observed" and picture.depicts
    # A shipped template sample is byte for byte what the template draws today.
    template_id = next(scene_id for scene_id, entry in manifest.items() if entry["source"] == "template")
    scene = empty.by_id[template_id]
    data, depicts = templates.render_jpeg(scene.template, scene.params)
    assert hashlib.sha256(data).hexdigest() == manifest[template_id]["sha256"]
    assert depicts == manifest[template_id]["depicts"]


# ------------------------------------------------------------------ generation


def _png(colour=(200, 120, 40), size=(1536, 1024)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


class FakeProvider:
    """Stands in for the image and the vision endpoint; counts what it is asked."""

    def __init__(self, *, fail_after: int | None = None, describe_failures: int = 0, image_tokens: int = 1132) -> None:
        self.image_requests: list[dict] = []
        self.describe_requests = 0
        self.fail_after = fail_after
        self.describe_failures = describe_failures
        self.image_tokens = image_tokens
        self.authorizations: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.authorizations.add(request.headers.get("authorization", ""))
        body = json.loads(request.content)
        if request.url.path.endswith("/images/generations"):
            if self.fail_after is not None and len(self.image_requests) >= self.fail_after:
                return httpx.Response(500, json={"error": {"message": "boom"}})
            self.image_requests.append(body)
            return httpx.Response(200, json={
                "data": [{"b64_json": base64.b64encode(_png()).decode("ascii")}],
                "usage": {"input_tokens": 90, "input_tokens_details": {"text_tokens": 90}, "output_tokens": self.image_tokens},
            })
        self.describe_requests += 1
        if self.describe_requests <= self.describe_failures:
            return httpx.Response(503, json={"error": {"message": "try again later"}})
        return httpx.Response(200, json={
            "choices": [{"message": {"content": json.dumps({"observed": ["一块橙色", "没有文字"]}, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "prompt_tokens_details": {"cache_write_tokens": 1000}},
        })


@pytest.fixture()
def key_file(tmp_path, monkeypatch):
    path = tmp_path / "keys.json"
    path.write_text(json.dumps({"openai": {
        "base_url": "https://images.example.test/v1", "api_key": "sk-unit-test-key-0123456789", "sim_user_model": "vision-model",
    }}), encoding="utf-8")
    monkeypatch.setenv("NEKOBOX_KEYS_FILE", str(path))
    return path


def test_the_plan_names_what_is_missing_and_what_it_would_cost(persona, tmp_path):
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    plan = generate.plan(library)
    generated = [scene.id for scene in library.scenes if scene.source == "generated"]
    assert [scene.id for scene in plan.todo] == generated and plan.present == []
    # Nine landscape pictures at the published medium price, a little under 35 cents,
    # and what asking a vision model about each of them is expected to cost.
    pictures = 1132 * generate.IMAGE_OUTPUT_USD_PER_MTOK / 1e6 * len(generated)
    describing = generate.DESCRIBE_ESTIMATE_USD * len(generated)
    assert pictures + describing < plan.estimate_usd < pictures + describing + 0.02
    assert pictures < generate.plan(library, describe_pictures=False).estimate_usd < pictures + 0.02
    assert plan.paid_for == [] and plan.to_dict()["to_finish_from_a_picture_already_paid_for"] == []
    assert generate.plan(library, only=["d07-park-photo"]).to_dict()["to_generate"] == ["d07-park-photo"]
    with pytest.raises(generate.GenerateError, match="not generated scenes"):
        generate.plan(library, only=["d04-badminton-score"])
    with pytest.raises(generate.GenerateError, match="no published token figures"):
        generate.plan(library, model="some-other-image-model")


def test_generation_refuses_to_start_above_the_budget(persona, tmp_path, key_file):
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    provider = FakeProvider()
    with pytest.raises(generate.GenerateError, match="above the budget"):
        asyncio.run(generate.generate(library, budget_usd=0.05, transport=httpx.MockTransport(provider), log=lambda _l: None))
    assert provider.image_requests == []  # nothing was sent


def test_generation_makes_records_and_picks_up_where_it_stopped(persona, tmp_path, key_file):
    directory = tmp_path / "lib"
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    only = ["d01-hamster-photo", "d07-park-photo", "d16-drama-screen"]
    provider = FakeProvider(fail_after=2)
    result = asyncio.run(generate.generate(library, only=only, transport=httpx.MockTransport(provider), log=lambda _l: None))
    assert result["made"] == only[:2] and result["not_made"] == only[2:] and "HTTP 500" in result["stopped"]
    # The key went to its own endpoint and nowhere into what was written or returned.
    assert provider.authorizations == {"Bearer sk-unit-test-key-0123456789"}
    assert "sk-unit-test" not in json.dumps(result) and "sk-unit-test" not in (directory / "manifest.json").read_text(encoding="utf-8")

    manifest = _read_manifest(directory)
    entry = manifest["d01-hamster-photo"]
    assert entry["observed"] == ["一块橙色", "没有文字"] and entry["observed_by"] == "vision-model"
    assert entry["prompt"] == library.by_id["d01-hamster-photo"].prompt
    # Real usage, at the published prices: 1132 image tokens and 90 prompt tokens, plus the describing call.
    image_cost = 1132 * 30 / 1e6 + 90 * 5 / 1e6
    describe_cost = (1000 * 2.5 + 100 * 10) / 1e6
    assert entry["cost_usd"] == pytest.approx(image_cost + describe_cost, abs=1e-5)
    assert result["spent_usd"] == pytest.approx(2 * (image_cost + describe_cost), abs=1e-4)
    assert (directory / "originals" / "d01-hamster-photo.jpg").is_file()
    assert provider.image_requests[0]["size"] == "1536x1024" and provider.image_requests[0]["quality"] == "medium"

    # The second pass makes only what is missing, and the library then serves what a model saw in it.
    provider = FakeProvider()
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    result = asyncio.run(generate.generate(library, only=only, transport=httpx.MockTransport(provider), log=lambda _l: None))
    assert result["made"] == only[2:] and result["skipped_present"] == only[:2] and len(provider.image_requests) == 1
    picture = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples").picture("d16-drama-screen")
    assert picture.depicts == ("一块橙色", "没有文字") and picture.depicts_source == "observed"
    # A screen-only picture is scaled the way the page scales its captures.
    assert max(_jpeg_size(picture.read())) <= 1280 and _jpeg_size(picture.read())[1] <= 720
    assert generate.library_cost(directory)["generated_pictures"] == 3


IMAGE_COST = 1132 * 30 / 1e6 + 90 * 5 / 1e6
DESCRIBE_COST = (1000 * 2.5 + 100 * 10) / 1e6


def test_a_picture_that_was_paid_for_is_not_bought_again_when_describing_it_failed(persona, tmp_path, key_file):
    directory = tmp_path / "lib"
    only = ["d01-hamster-photo"]
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    provider = FakeProvider(describe_failures=1)
    result = asyncio.run(generate.generate(library, only=only, transport=httpx.MockTransport(provider), log=lambda _l: None))
    # The picture came and was paid for; describing it failed. Nothing is in the library yet ...
    assert result["made"] == [] and result["not_made"] == only and "only needs describing" in result["stopped"]
    assert "HTTP 503" in result["stopped"] and result["spent_usd"] == pytest.approx(IMAGE_COST, abs=1e-4)
    assert len(provider.image_requests) == 1 and "d01-hamster-photo" not in _read_manifest(directory)
    # ... but the picture is kept, with what it cost.
    note = json.loads((directory / "originals" / "d01-hamster-photo.json").read_bytes())
    assert note["cost_usd"] == pytest.approx(IMAGE_COST, abs=1e-5) and note["prompt"] == library.by_id["d01-hamster-photo"].prompt
    assert (directory / "originals" / "d01-hamster-photo.jpg").is_file()

    # The next pass sees that, asks for no picture, and only describes the one it has.
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    plan = generate.plan(library, only=only)
    assert plan.paid_for == only and plan.to_dict()["to_generate"] == []
    assert plan.estimate_usd == pytest.approx(generate.DESCRIBE_ESTIMATE_USD)
    provider = FakeProvider()
    result = asyncio.run(generate.generate(library, only=only, transport=httpx.MockTransport(provider), log=lambda _l: None))
    assert result["made"] == only and result["finished_from_a_picture_already_paid_for"] == only
    assert provider.image_requests == [] and provider.describe_requests == 1
    assert result["spent_usd"] == pytest.approx(DESCRIBE_COST, abs=1e-4)
    entry = _read_manifest(directory)["d01-hamster-photo"]
    # What the library says the picture cost is all of it, whichever pass paid which part.
    assert entry["cost_usd"] == pytest.approx(IMAGE_COST + DESCRIBE_COST, abs=1e-5) and entry["observed"] == ["一块橙色", "没有文字"]

    # A picture kept for another prompt is not this scene's picture; and --force buys a new one regardless.
    directory = tmp_path / "other"
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    asyncio.run(generate.generate(
        library, only=only, transport=httpx.MockTransport(FakeProvider(describe_failures=1)), log=lambda _l: None,
    ))
    assert generate.plan(library, only=only).paid_for == only and generate.plan(library, only=only, force=True).paid_for == []
    sidecar = directory / "originals" / "d01-hamster-photo.json"
    sidecar.write_bytes(json.dumps({**json.loads(sidecar.read_bytes()), "prompt": "an earlier wording"}).encode("utf-8"))
    assert generate.plan(library, only=only).paid_for == []


def test_describing_a_picture_is_part_of_the_budget(persona, tmp_path, key_file):
    only = ["d01-hamster-photo"]
    library = Library(persona, directory=tmp_path / "lib", samples_dir=tmp_path / "no-samples")
    picture_alone = generate.plan(library, only=only, describe_pictures=False).estimate_usd
    # A budget that covers the picture and not the question about it: nothing is sent at all ...
    provider = FakeProvider()
    with pytest.raises(generate.GenerateError, match="above the budget"):
        asyncio.run(generate.generate(
            library, only=only, budget_usd=picture_alone, transport=httpx.MockTransport(provider), log=lambda _l: None,
        ))
    assert provider.image_requests == [] and provider.describe_requests == 0
    # ... unless describing is turned off, and then no room is kept for it.
    result = asyncio.run(generate.generate(
        library, only=only, budget_usd=picture_alone, describe_pictures=False,
        transport=httpx.MockTransport(provider), log=lambda _l: None,
    ))
    assert result["made"] == only and provider.describe_requests == 0 and result["spent_usd"] <= picture_alone

    # A picture that came out dearer than expected can use up the room: then it is not described
    # in this pass, the pass says so, and the picture is kept for a pass with more to spend.
    directory = tmp_path / "dear"
    library = Library(persona, directory=directory, samples_dir=tmp_path / "no-samples")
    provider = FakeProvider(image_tokens=3000)
    budget = picture_alone + generate.DESCRIBE_ESTIMATE_USD + 0.001
    result = asyncio.run(generate.generate(
        library, only=only, budget_usd=budget, transport=httpx.MockTransport(provider), log=lambda _l: None,
    ))
    assert result["made"] == [] and "describing d01-hamster-photo would pass" in result["stopped"]
    assert len(provider.image_requests) == 1 and provider.describe_requests == 0
    assert generate.plan(library, only=only).paid_for == only


def test_a_picture_is_prepared_to_fit_what_the_page_would_send():
    data, width, height = generate.prepare_jpeg(_png(size=(3072, 2048)), for_screen=False)
    assert max(width, height) == generate.CHAT_LONG_EDGE and len(data) <= MAX_ATTACHED_JPEG_BYTES
    data, width, height = generate.prepare_jpeg(_png(size=(3072, 2048)), for_screen=True)
    assert (width, height) == (1080, 720)


def test_the_cost_of_a_request_is_taken_from_its_usage():
    assert generate.usage_usd({"input_tokens": 100, "output_tokens": 1000}) == pytest.approx(0.0305)
    assert generate.chat_usage_usd({"prompt_tokens": 1000, "completion_tokens": 0, "prompt_tokens_details": {"cached_tokens": 1000}}) == pytest.approx(0.0001)
    assert keys.scrub("nothing secret here") == "nothing secret here"


def test_a_late_morning_or_an_afternoon_at_home_has_a_usual_screen_too(tmp_path):
    from tests.nekobox.simuser.persona import load_persona

    library = Library(load_persona("xiaoman"), directory=tmp_path / "library", samples_dir=tmp_path / "no-samples")
    library.render_templates()
    saturday = dt.datetime(2027, 3, 6, 10, 30)
    for kind in ("late_morning", "afternoon"):
        scene = library.screen_scene(sim_day=6, moment=saturday.replace(hour=10 if kind == "late_morning" else 15), session_kind=kind)
        assert scene is not None and scene.screen is not None, kind

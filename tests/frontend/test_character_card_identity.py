"""Card manager regression tests with an isolated roster and the real browser UI."""
from copy import deepcopy
from urllib.parse import parse_qs, unquote, urlparse

import pytest
from playwright.sync_api import Page, expect

from tests.frontend.test_stellar_chara_card import MOCK_CHARACTERS, _mount_character_card_manager


def _mount_cards(page, *, profiles=None, files=(), conflict=False, creations=()):
    roster = deepcopy(MOCK_CHARACTERS)
    if profiles:
        roster["猫娘"].update(profiles)
    active = roster["current_lanlan"]
    revision = 1
    writes = []
    created = iter(creations)

    def handle(route):
        nonlocal active, revision
        request = route.request
        url = urlparse(request.url)
        path = unquote(url.path)
        if path == "/api/characters":
            route.fulfill(json=roster)
        elif path == "/api/characters/character-card/list":
            route.fulfill(json={"success": True, "character_cards": list(files)})
        elif path == "/api/characters/current_catgirl":
            if request.method == "POST":
                active = request.post_data_json["catgirl_name"]
                revision += 1
                writes.append(("switch", active))
            route.fulfill(json={"success": True, "current_catgirl": active, "switch_revision": revision})
        elif path.endswith("/voice_mode_status"):
            route.fulfill(json={"is_voice_mode": False})
        elif path == "/api/characters/catgirl" and request.method == "POST":
            result = next(created)
            writes.append(("create", result["character_name"]))
            route.fulfill(json={"success": True, **result})
        elif request.method == "DELETE" or path == "/api/characters/catgirl/delete":
            if request.method == "DELETE":
                writes.append(("DELETE", path, parse_qs(url.query, keep_blank_values=True)))
            else:
                writes.append((request.method, path, request.post_data_json))
            if conflict:
                route.fulfill(status=409, json={"error_code": "character_delete_target_changed"})
            else:
                name = request.post_data_json["name"] if request.method == "POST" else path.rsplit("/", 1)[-1]
                roster["猫娘"].pop(name, None)
                route.fulfill(json={"success": True})
        else:
            return False
        return True

    page.emulate_media(reduced_motion="reduce")
    _mount_character_card_manager(page, api_handler=handle)
    return writes


def test_legacy_namesake_never_operates_on_saved_card(page: Page):
    saved = {"_reserved": {"character_uid": "a" * 32}}
    files = [
        # An imported file may even contain a copy of the saved identity.
        {"name": "小葵", "description": "Synthetic duplicate", "tags": [], "rawData": saved},
        {"name": "独立预览", "description": "Preview", "tags": [], "rawData": {"type": "character_settings"}},
    ]
    writes = _mount_cards(page, profiles={"小葵": saved}, files=files)

    def check(view, is_current):
        item, title = (".chara-card-item", ".card-name") if view == "card" else (".chara-list-item", ".list-name")
        page.locator(f"#chara-view-{view}-btn").click()
        twins = page.locator(item).filter(has_text="小葵")
        expect(twins).to_have_count(2)
        expect(page.locator(item + ".active")).to_have_count(1)
        expect(twins.first.locator(".card-badge,.list-badge")).to_have_count(int(is_current))
        expect(twins.last.locator(".card-badge,.list-badge,button:enabled")).to_have_count(0)
        for selector in (".switch-btn", ".delete-btn"):
            button = twins.last.locator(selector)
            expect(button).to_be_disabled()
            button.dispatch_event("click")
        twins.last.locator(title).click()
        notice = page.locator(".ccm-modal-dialog:visible")
        expect(notice.locator(".ccm-modal-desc")).to_contain_text("本地已存在同名角色")
        expect(page.locator("#catgirl-panel-wrapper")).to_have_count(0)
        notice.locator(".nk-btn--primary").click()

    check("card", True)
    check("list", True)
    assert not writes
    page.locator(".chara-list-item").filter(has_text="清夏").locator(".switch-btn").click()
    expect(page.locator(".chara-list-item.active .list-name")).to_have_text("清夏")
    check("list", False)
    check("card", False)
    page.locator(".chara-card-item").filter(has_text="小葵").first.locator(".switch-btn").click()
    expect(page.locator(".chara-card-item.active .card-name")).to_have_text("小葵")
    assert writes == [("switch", "清夏"), ("switch", "小葵")]
    # Unrelated files still support local hide/show and previews, without saved-profile deletion.
    legacy = page.locator(".chara-card-item").filter(has_text="独立预览")
    legacy.locator(".card-hide-corner").click()
    expect(legacy).to_have_count(0)
    page.locator("#toggle-hidden-btn").click()
    page.locator("#chara-view-list-btn").click()
    hidden = page.locator(".chara-list-item.hidden-catgirl-item").filter(has_text="独立预览")
    hidden.locator("button:enabled").click()
    expect(hidden).to_have_count(0)
    page.locator(".chara-list-item").filter(has_text="独立预览").locator(".list-name").click()
    expect(page.locator("#catgirl-panel-wrapper .card-nameplate-title")).to_have_text("独立预览")
    expect(page.locator(".card-panel-actions .delete-btn:enabled")).to_have_count(0)


@pytest.mark.parametrize(
    "view,name,reserved,expected",
    [
        ("card", "清夏", {"character_uid": "a" * 32, "character_id": "character_" + "1" * 32},
         {"expected_character_uid": "a" * 32}),
        ("list", "旧/角色", {"character_uid": "b" * 32}, {"expected_character_uid": "b" * 32}),
        ("panel", "星野", {"character_id": "character_" + "2" * 32},
         {"expected_character_id": "character_" + "2" * 32}),
        ("rebuilt", "新建..卡", {"character_uid": "malformed", "character_id": "character_" + "3" * 32},
         {"expected_character_id": "character_" + "3" * 32}),
    ],
)
def test_delete_uses_identity_seen_before_confirmation(page: Page, view, name, reserved, expected):
    writes = _mount_cards(page, profiles={name: {"_reserved": reserved}}, conflict=True)
    if view == "list":
        page.locator("#chara-view-list-btn").click()
        origin = page.locator(".chara-list-item").filter(has_text=name)
    else:
        origin = page.locator(".chara-card-item").filter(has_text=name)
    if view == "panel":
        origin.locator(".card-name").click()
        origin = page.locator(".card-panel-actions")
    elif view == "rebuilt":
        # If the card maker popup was blocked the existing create form becomes a saved card.
        page.evaluate("""async name => {
            openNewCatgirlPanel();
            await rebuildSavedCatgirlPanel(document.querySelector('#catgirl-panel-wrapper form'), name);
        }""", name)
        origin = page.locator(".card-panel-actions")
    origin.locator(".delete-btn").click()
    confirm = page.locator(".ccm-modal-dialog:visible .nk-btn--danger")
    expect(confirm).to_be_visible()
    # Replace the live cache while the user's decision is outstanding.
    page.evaluate("""name => {
        window.characterCards.find(c => c.originalName === name).rawData._reserved = { character_uid: 'c'.repeat(32) };
    }""", name)
    confirm.click()
    notice = page.locator(".ccm-modal-dialog:visible")
    expect(notice.locator(".ccm-modal-desc")).to_contain_text("本地角色已变更")
    notice.locator(".nk-btn--primary").click()
    expect(origin.locator(".delete-btn")).to_be_enabled()
    if view in {"list", "rebuilt"}:
        assert writes == [("POST", "/api/characters/catgirl/delete", {"name": name, **expected})]
    else:
        assert writes == [("DELETE", f"/api/characters/catgirl/{name}", {k: [v] for k, v in expected.items()})]


def test_unidentified_card_cannot_delete_and_successful_delete_leaves_file(page: Page):
    writes = _mount_cards(
        page,
        profiles={"清夏": {"_reserved": {"character_uid": "d" * 32}}, "星野": {"character_uid": "e" * 32}},
        files=[{"name": "清夏", "description": "legacy", "tags": [], "rawData": {}}],
    )
    page.locator(".chara-card-item").filter(has_text="星野").locator(".delete-btn").click()
    notice = page.locator(".ccm-modal-dialog:visible")
    expect(notice.locator(".ccm-modal-desc")).to_contain_text("本地角色已变更")
    notice.locator(".nk-btn--primary").click()
    assert not writes
    twins = page.locator(".chara-card-item").filter(has_text="清夏")
    twins.first.locator(".delete-btn").click()
    page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
    expect(twins).to_have_count(1)
    expect(twins.locator(".delete-btn")).to_be_disabled()
    assert writes == [("DELETE", "/api/characters/catgirl/清夏", {"expected_character_uid": ["d" * 32]})]


def test_rollback_keeps_each_temporary_creation_receipt(page: Page):
    writes = _mount_cards(page, creations=[
        {"character_name": "临时甲(1)", "character_uid": "a" * 32},
        {"character_name": "临时乙", "character_uid": "b" * 32},
        {"character_name": "无身份"},
    ])
    page.evaluate("""async () => {
        window.openOrFocusWindow = (url, key, options, events) => {
            if (!url.includes(encodeURIComponent('临时甲'))) events.onReuse();
            return {closed: true};
        };
        openNewCatgirlPanel();
        const form = document.querySelector('#catgirl-panel-wrapper form');
        const input = form.querySelector('[name="档案名"]');
        for (const name of ['临时甲', '临时乙', '无身份']) {
            input.value = name;
            input.dispatchEvent(new Event('input', {bubbles: true}));
            await openModelManagerForCharacterForm(form);
        }
    }""")
    assert writes == [
        ("create", "临时甲(1)"), ("create", "临时乙"),
        ("DELETE", "/api/characters/catgirl/临时乙", {"expected_character_uid": ["b" * 32]}),
        ("DELETE", "/api/characters/catgirl/临时甲(1)", {"expected_character_uid": ["a" * 32]}),
        ("create", "无身份"),
    ]


@pytest.mark.parametrize(
    "scenario,deleted",
    [
        ("saved_reuse", {"B"}),
        ("saved_then_unsaved", {"B"}),
        ("three_unsaved", {"A", "B", "C"}),
        ("save_after_cancel", set()),
        ("cancel_while_open", {"A"}),
        ("different_owner", set()),
    ],
)
def test_model_manager_temporary_card_ownership(page: Page, scenario, deleted):
    # Exercise the real singleton and the profile form; only the child editor and HTTP data are simulated.
    page.context.route("http://neko.test/model_manager?*", lambda route: route.fulfill(
        content_type="text/html",
        body="""<script>
            window._modelManagerLanlanName = new URLSearchParams(location.search).get("lanlan_name");
            window._modelManagerHasSaved = false;
        </script><button onclick="window._modelManagerHasSaved=true">Save</button>""",
    ))
    names = "ABC" if scenario == "three_unsaved" else "AB" if scenario.startswith("saved_") else "A"
    writes = _mount_cards(page, creations=[
        {"character_name": name, "character_uid": name.lower() * 32} for name in names
    ])
    page.locator(".chara-add-btn").click()

    def launch(name):
        page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill(name)
        page.locator(".catgirl-panel-card-image").hover()
        page.locator('[data-i18n="character.cardFaceModelSettings"]').click()

    def cancel():
        page.locator(".panel-close-btn").click()
        expect(page.locator(".catgirl-panel-overlay")).to_have_count(0)

    pending = scenario in {"save_after_cancel", "cancel_while_open"}
    for name in names:
        if scenario == "saved_reuse" and name == "B":
            with page.expect_response(lambda response: response.request.method == "DELETE"):
                launch(name)
            assert len(page.context.pages) == 2
        else:
            with page.expect_popup() as popup:
                launch(name)
            editor = popup.value
            editor.locator("button").wait_for()
        if pending:
            cancel()
            assert writes == [("create", "A")]
        if (name == "A" and scenario.startswith("saved_")) or scenario == "save_after_cancel":
            editor.locator("button").click()
        if scenario == "different_owner":
            editor.evaluate("window._modelManagerLanlanName = 'another role'")
        if scenario == "saved_reuse" and name == "A":
            continue
        if scenario == "cancel_while_open":
            with page.expect_response(lambda response: response.request.method == "DELETE"):
                editor.close()
        else:
            editor.close()
        page.wait_for_function("() => !Object.keys(window._openSettingsWindows).length")
    if not pending:
        cancel()
    assert [call[1] for call in writes if call[0] == "create"] == list(names)
    assert sorted(call for call in writes if call[0] != "create") == [
        ("DELETE", f"/api/characters/catgirl/{name}", {"expected_character_uid": [name.lower() * 32]})
        for name in sorted(deleted)
    ]


def test_closing_panel_before_temporary_create_returns(page: Page):
    writes = _mount_cards(page, creations=[{"character_name": "A(1)", "character_uid": "a" * 32}])
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    page.evaluate("""() => {
        const send = window.fetch;
        window.fetch = async (...args) => {
            const result = await send(...args);
            if (args[0] === '/api/characters/catgirl' && args[1]?.method === 'POST') {
                await new Promise(resolve => { window.completeCreation = resolve; });
            }
            return result;
        };
        window.managerOpens = 0;
        window.openOrFocusWindow = () => { window.managerOpens++; return {closed: true}; };
        window.creating = openModelManagerForCharacterForm(document.querySelector('#catgirl-panel-wrapper form'));
    }""")
    page.wait_for_function("() => !!window.completeCreation")
    page.locator(".panel-close-btn").click()
    expect(page.locator(".catgirl-panel-overlay")).to_have_count(0)
    page.evaluate("async () => { window.completeCreation(); await window.creating; }")
    assert page.evaluate("window.managerOpens") == 0
    assert writes == [
        ("create", "A(1)"),
        ("DELETE", "/api/characters/catgirl/A(1)", {"expected_character_uid": ["a" * 32]}),
    ]


@pytest.mark.parametrize("existing", ["same_receipt", "old_window"])
def test_cached_editor_may_only_bind_to_its_own_creation(page: Page, existing):
    writes = _mount_cards(page, creations=[{"character_name": "A", "character_uid": "a" * 32}])
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    opens = page.evaluate("""async existing => {
        const form = document.querySelector('#catgirl-panel-wrapper form');
        const editor = {closed: false, _modelManagerHasSaved: false, _modelManagerLanlanName: 'A'};
        let count = 0;
        window.openOrFocusWindow = () => { count++; return editor; };
        window.requestOpenedWindowRestoreIfMinimized = () => {};
        if (existing === 'old_window') {
            window._openSettingsWindows = {'/model_manager?lanlan_name=A': editor};
        }
        await openModelManagerForCharacterForm(form);
        await openModelManagerForCharacterForm(form);
        editor.closed = true;
        await closeCatgirlPanel();
        return count;
    }""", existing)
    expected = [("create", "A")]
    if existing == "same_receipt":
        expected.append(("DELETE", "/api/characters/catgirl/A", {"expected_character_uid": ["a" * 32]}))
    assert writes == expected
    assert opens == int(existing == "same_receipt")


def test_closing_panel_while_saving_a_temporary_profile(page: Page):
    writes = _mount_cards(page, creations=[{"character_name": "A", "character_uid": "a" * 32}])
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    page.evaluate("""async () => {
        const form = document.querySelector('#catgirl-panel-wrapper form');
        window.openOrFocusWindow = () => ({closed: true, _modelManagerHasSaved: false});
        await openModelManagerForCharacterForm(form);
        const send = window.fetch;
        window.fetch = async (...args) => {
            const result = await send(...args);
            if (args[0] === '/api/characters/catgirl/A' && args[1]?.method === 'PUT') {
                await new Promise(resolve => { window.completeSave = resolve; });
            }
            return result;
        };
        window._cardFaceNames.add('A');
        window.savePending = saveCatgirlFromPanel(form, null, true);
    }""")
    page.wait_for_function("() => !!window.completeSave", timeout=5000)
    page.locator(".panel-close-btn").click()
    expect(page.locator(".catgirl-panel-overlay")).to_have_count(0)
    assert writes == [("create", "A")]
    assert page.evaluate("async () => { window.completeSave(); return await window.savePending; }")
    assert writes == [("create", "A"), ("switch", "A")]

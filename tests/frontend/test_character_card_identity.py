"""Card manager regression tests with an isolated roster and the real browser UI."""
from copy import deepcopy
from urllib.parse import unquote, urlparse

import pytest
from playwright.sync_api import Page, expect

from tests.frontend.test_stellar_chara_card import MOCK_CHARACTERS, TEMPLATES, _fulfill_static, _mount_character_card_manager


CHECKED_DELETE = "/api/characters/catgirl/delete-checked"


def _close_save_failure(page):
    notice = page.locator(".modal-overlay")
    notice.locator(".modal-btn-primary").click()
    expect(notice).to_have_count(0)


def _discard(name, uid):
    return ("POST", CHECKED_DELETE, {"name": name, "purpose": "rollback", "expected_character_uid": uid})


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
            assert request.headers.get("x-neko-temporary-profile") == "1"
            result = next(created)
            writes.append(("create", result["character_name"]))
            route.fulfill(json={"success": True, **result})
        elif request.method == "DELETE" or path == "/api/characters/catgirl/delete":
            pytest.fail("the card manager must never use a name-only deletion endpoint")
        elif request.method == "POST" and path == CHECKED_DELETE:
            body = request.post_data_json
            writes.append((request.method, path, body))
            selected = roster["猫娘"].get(body["name"], {}).get("_reserved", {})
            stale_revision = "expected_character_id" in body and (
                body["expected_character_id"] != selected.get("character_id")
                or body.get("expected_character_revision") != selected.get("delete_revision")
            )
            if conflict or stale_revision:
                route.fulfill(status=409, json={"error_code": "character_delete_target_changed"})
            else:
                roster["猫娘"].pop(body["name"], None)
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
        ("panel", "星野", {"character_id": "character_" + "2" * 32, "delete_revision": "a" * 64},
         {"expected_character_id": "character_" + "2" * 32, "expected_character_revision": "a" * 64}),
        ("rebuilt", "新建..卡", {"character_uid": "malformed", "character_id": "character_" + "3" * 32, "delete_revision": "c" * 64},
         {"expected_character_id": "character_" + "3" * 32, "expected_character_revision": "c" * 64}),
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
    assert writes == [("POST", CHECKED_DELETE, {"name": name, "purpose": "confirmed", **expected})]


@pytest.mark.parametrize(
    "scenario,revision",
    [
        ("saved", "b"),
        ("rebuilt", "b"),
        ("different_id", "a"),
        ("different_previous_revision", "a"),
        ("unconfirmed", "a"),
        ("confirm_pending", "a"),
        ("reopened", "b"),
    ],
)
def test_legacy_panel_delete_advances_only_on_its_own_save(page: Page, scenario, revision):
    identity = "character_" + "1" * 32
    profile = {"档案名": "Archive", "性格": "before",
               "_reserved": {"character_id": identity, "delete_revision": "a" * 64}}
    writes = _mount_cards(page, profiles={"Archive": profile})

    def save(route):
        assert route.request.method == "PUT"
        assert route.request.post_data_json["性格"] == "after"
        snapshot = {"character_id": identity, "previous_revision": "a" * 64, "delete_revision": "b" * 64}
        if scenario == "different_id":
            snapshot["character_id"] = "character_" + "2" * 32
        if scenario == "different_previous_revision":
            snapshot["previous_revision"] = "c" * 64
        # A newer roster read is never authority for a deletion from the old panel.
        profile["性格"] = "after"
        profile["_reserved"]["delete_revision"] = "b" * 64
        route.fulfill(json={"success": scenario != "unconfirmed", "delete_snapshot": snapshot})

    page.route("**/api/characters/catgirl/Archive", save)
    card = page.locator(".chara-card-item").filter(has_text="Archive").locator(".card-name")
    if scenario == "rebuilt":
        page.evaluate("""async () => {
            openNewCatgirlPanel();
            await rebuildSavedCatgirlPanel(document.querySelector('#catgirl-panel-wrapper form'), 'Archive');
        }""")
    else:
        card.click()
    panel = page.locator("#catgirl-panel-wrapper")
    delete = panel.locator(".card-panel-actions .delete-btn")
    form = panel.locator("form").element_handle()
    delayed = scenario in {"confirm_pending", "reopened"}
    if delayed:
        page.evaluate("""() => {
            const send = window.fetch;
            window.fetch = async (...args) => {
                const response = await send(...args);
                if (args[0] === '/api/characters/catgirl/Archive' && args[1]?.method === 'PUT'
                        && !window.finishProfileSave) {
                    await new Promise(resolve => { window.finishProfileSave = resolve; });
                }
                return response;
            };
        }""")
    panel.locator('textarea[name="性格"]').fill("after")
    panel.locator("#save-button").click()
    if delayed:
        page.wait_for_function("() => !!window.finishProfileSave")
        if scenario == "confirm_pending":
            delete.click()
            expect(page.locator(".ccm-modal-dialog:visible .nk-btn--danger")).to_be_visible()
        else:
            panel.locator(".panel-close-btn").click()
            expect(panel).to_have_count(0)
            card.click()
        page.evaluate("window.finishProfileSave()")
    page.wait_for_function("form => form.dataset.submitting === 'false'", arg=form, timeout=6000)
    if scenario == "unconfirmed":
        _close_save_failure(page)
    if scenario == "reopened":
        # It shows the card as that save left it, so its delete button means that version too.
        expect(panel.locator('textarea[name="性格"]')).to_have_value("after")
    if scenario != "confirm_pending":
        delete.click()
    page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
    if revision == "b":
        expect(panel).to_have_count(0)
    else:
        expect(page.locator(".ccm-modal-dialog:visible .ccm-modal-desc")).to_contain_text("本地角色已变更")
    payload = {"name": "Archive", "purpose": "confirmed", "expected_character_id": identity}
    assert writes == [("POST", CHECKED_DELETE, {**payload, "expected_character_revision": revision * 64})]
    if scenario == "confirm_pending":
        # A new explicit confirmation now sees the acknowledged version. Never retry on the user's behalf.
        page.locator(".ccm-modal-dialog:visible .nk-btn--primary").click()
        delete.click()
        page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
        expect(panel).to_have_count(0)
        assert len(writes) == 2
        assert writes[1] == ("POST", CHECKED_DELETE, {**payload, "expected_character_revision": "b" * 64})


@pytest.mark.parametrize(
    "scenario,revision",
    [
        ("set_voice", "c"),
        ("clear_rebuilt", "c"),
        ("idle", "c"),
        ("voice_and_idle", "d"),
        ("stale_roster", "d"),
        ("broken_chain", "b"),
        ("rejected_voice", "b"),
    ],
)
def test_legacy_delete_follows_acknowledged_voice_and_motion_writes(page: Page, scenario, revision):
    identity = "character_" + "1" * 32
    # Keep the exact roster key across all three writes, even with a trimmed namesake.
    name = "  Archive " if scenario == "voice_and_idle" else "Archive"
    role = {"档案名": name, "性格": "original", "voice_id": "voice-stellar-1",
            "_reserved": {"character_id": identity, "delete_revision": "a" * 64}}
    motion = scenario in {"idle", "voice_and_idle", "broken_chain", "stale_roster"}
    if motion:
        role.update(model_type="live2d", live2d="Synthetic")
    profiles = {name: role}
    if name != name.strip():
        profiles[name.strip()] = {"档案名": name.strip(), "_reserved": {"character_uid": "2" * 32}}
    writes = _mount_cards(page, profiles=profiles)
    profile = ("PUT", f"/api/characters/catgirl/{name}")
    voice = ("PUT", f"/api/characters/catgirl/voice_id/{name}")
    remove = ("POST", f"/api/characters/catgirl/{name}/unregister_voice")
    idle = ("PUT", f"/api/characters/catgirl/l2d/{name}")
    mutations = []

    def change(route):
        request = route.request
        key = (request.method, unquote(urlparse(request.url).path))
        if key not in (profile, voice, remove, idle):
            if request.method == "PUT":
                mutations.append(key)
            return route.fallback()
        if key == voice:
            assert request.post_data_json == {"voice_id": "voice-stellar-2"}
        if key == idle:
            assert request.post_data_json == {"live2d_idle_animation": "idle.motion3.json"}
        mutations.append(key)
        before = role["_reserved"]["delete_revision"]
        after = {"a": "b", "b": "c", "c": "d"}[before[0]] * 64
        if key == voice and scenario == "broken_chain":
            before = "e" * 64
        successful = not (key == voice and scenario == "rejected_voice")
        if successful:
            role["_reserved"]["delete_revision"] = after
        route.fulfill(json={"success": successful, "delete_snapshot": {
            "character_id": identity, "previous_revision": before, "delete_revision": after,
        }})

    page.route("**/api/characters/catgirl/**", change)
    if scenario == "stale_roster":
        # Both reads after an explicit save can lag behind the acknowledged writes.
        stale = deepcopy(MOCK_CHARACTERS)
        stale["猫娘"][name] = deepcopy(role)
        page.route("**/api/characters", lambda route: route.fulfill(json=stale))
    if scenario == "clear_rebuilt":
        page.evaluate("""async () => {
            openNewCatgirlPanel();
            await rebuildSavedCatgirlPanel(document.querySelector('#catgirl-panel-wrapper form'), 'Archive');
        }""")
    else:
        page.locator(f'.chara-card-item[data-card-key="saved {name} 0"] .card-name').click()
    panel = page.locator("#catgirl-panel-wrapper")
    form = panel.locator("form").element_handle()
    form.evaluate("form => form._voicesLoadPromise")
    expected = [profile]
    clearing = scenario == "clear_rebuilt"
    selection = "" if clearing else "voice-stellar-1" if scenario == "idle" else "voice-stellar-2"
    panel.locator('select[name="voice_id"]').select_option(selection, force=True, timeout=4000)
    if scenario != "idle":
        expected.append(remove if clearing else voice)
    if motion:
        # Populate the actual preview selector without fetching or rendering a model.
        panel.locator("#preview-motion-select").evaluate("""select => {
            select.replaceChildren(new Option('Idle', 'idle.motion3.json', true, true));
            select.disabled = false;
            select.dataset.userChanged = 'true';
        }""", timeout=5000)
        expected.append(idle)
    panel.locator("#save-button").click(timeout=5000)
    page.wait_for_function("form => form.dataset.submitting === 'false'", arg=form, timeout=6000)
    assert mutations == expected
    if scenario == "rejected_voice":
        _close_save_failure(page)
    if scenario == "stale_roster":
        panel.locator(".panel-close-btn").click()
        expect(panel).to_have_count(0)
        page.locator(".chara-card-item").filter(has_text=name).locator(".card-name").click()
    panel.locator(".card-panel-actions .delete-btn").click()
    page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
    assert writes == [("POST", CHECKED_DELETE, {
        "name": name, "purpose": "confirmed",
        "expected_character_id": identity, "expected_character_revision": revision * 64,
    })]
    if scenario == "broken_chain":
        expect(page.locator(".ccm-modal-dialog:visible .ccm-modal-desc")).to_contain_text("本地角色已变更")
    else:
        expect(panel).to_have_count(0)


@pytest.mark.parametrize("action", ["blur", "save", "cancel", "invalid", "rejected", "grid", "list", "reopened"])
def test_legacy_profile_field_blur_respects_panel_action(page: Page, action):
    identity = "character_" + "1" * 32
    role = {"档案名": "Archive", "性格": "before",
            "_reserved": {"character_id": identity, "delete_revision": "a" * 64}}
    writes = _mount_cards(page, profiles={"Archive": role})
    updates = []

    def update(route):
        assert route.request.method == "PUT"
        updates.append(route.request.post_data_json["性格"])
        if action == "rejected" and len(updates) == 1:
            route.fulfill(status=400, json={"success": False, "error": "synthetic"})
            return
        previous = role["_reserved"]["delete_revision"]
        role["性格"] = updates[-1]
        role["_reserved"]["delete_revision"] = "b" * 64
        route.fulfill(json={"success": True, "delete_snapshot": {
            "character_id": identity, "previous_revision": previous, "delete_revision": "b" * 64,
        }})

    page.route("**/api/characters/catgirl/Archive", update)
    page.locator(".chara-card-item").filter(has_text="Archive").locator(".card-name").click()
    panel = page.locator("#catgirl-panel-wrapper")
    field = panel.locator('textarea[name="性格"][data-auto-save-attached="true"]')
    field.fill("after")
    form = panel.locator("form").element_handle()
    if action == "cancel":
        panel.locator("#cancel-button").click()
        expect(field).to_have_value("before")
    elif action == "invalid":
        # A duplicate setting fails validation before a profile request.
        form.evaluate("""form => {
            const extra = document.createElement('textarea');
            extra.name = '性格';
            extra.value = 'duplicate';
            form.appendChild(extra);
        }""")
        panel.locator("#save-button").click()
        page.wait_for_function("form => form.dataset.submitting === 'false'", arg=form, timeout=4000)
        form.evaluate("form => form.lastElementChild.remove()")
        _close_save_failure(page)
        expect(field).to_have_value("after")
    if action in {"blur", "cancel", "invalid", "grid", "list", "reopened"}:
        assert not updates
        field.fill("edited again")
        field.blur()
        page.wait_for_function("input => !hasInputChanged(input)", arg=field.element_handle(), timeout=4000)
        expected = ["edited again"]
    else:
        panel.locator("#save-button").click()
        page.wait_for_function("form => form.dataset.submitting === 'false'", arg=form, timeout=4000)
        if action == "rejected":
            assert updates == ["after"]
            _close_save_failure(page)
            expect(field).to_have_value("after")
            panel.locator("#save-button").click()
            page.wait_for_function("form => form.dataset.submitting === 'false'", arg=form, timeout=4000)
        expected = ["after", "after"] if action == "rejected" else ["after"]
    delete = panel.locator(".card-panel-actions .delete-btn")
    if action in {"grid", "list", "reopened"}:
        panel.locator(".panel-close-btn").click()
        expect(panel).to_have_count(0)
        if action == "list":
            page.locator("#chara-view-list-btn").click()
            delete = page.locator(".chara-list-item").filter(has_text="Archive").locator(".delete-btn")
        else:
            card = page.locator(".chara-card-item").filter(has_text="Archive")
            if action == "reopened":
                card.locator(".card-name").click()
                expect(field).to_have_value("edited again")
            else:
                delete = card.locator(".delete-btn")
    delete.click()
    page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
    assert updates == expected
    assert writes == [("POST", CHECKED_DELETE, {
        "name": "Archive", "purpose": "confirmed",
        "expected_character_id": identity, "expected_character_revision": "b" * 64,
    })]
    expect(panel).to_have_count(0)


@pytest.mark.parametrize("change", ["replacement", "same_id", "before_blur", "old_confirm", "overlap"])
def test_late_autosave_cannot_retarget_a_new_or_pending_selection(page: Page, change):
    identity = "character_" + "1" * 32
    role = {"档案名": "Archive", "性格": "before",
            "_reserved": {"character_id": identity, "delete_revision": "a" * 64}}
    writes = _mount_cards(page, profiles={"Archive": role})

    def save(route):
        previous = role["_reserved"]["delete_revision"]
        version = ("d" if previous.startswith("b") else "b") * 64
        role["性格"] = route.request.post_data_json["性格"]
        role["_reserved"]["delete_revision"] = version
        route.fulfill(json={"success": True, "delete_snapshot": {
            "character_id": identity, "previous_revision": previous, "delete_revision": version,
        }})

    page.route("**/api/characters/catgirl/Archive", save)
    card = page.locator(".chara-card-item").filter(has_text="Archive")
    card.locator(".card-name").click()
    panel = page.locator("#catgirl-panel-wrapper")
    field = panel.locator('textarea[name="性格"][data-auto-save-attached="true"]')
    page.evaluate("""() => {
        const send = window.fetch;
        const autosave = panelAutoSaveCatgirlField;
        window.pendingSaves = [];
        window.replies = [];
        window.panelAutoSaveCatgirlField = (...args) => window.pendingSaves.push(autosave(...args));
        window.fetch = async (...args) => {
            const response = await send(...args);
            if (args[0] === '/api/characters/catgirl/Archive' && args[1]?.method === 'PUT') {
                await new Promise(resolve => window.replies.push(resolve));
            }
            return response;
        };
    }""")

    def replace_selection():
        role["性格"] = "replacement"
        role["_reserved"]["delete_revision"] = "c" * 64
        if change == "replacement":
            role["_reserved"]["character_id"] = "character_" + "2" * 32
        page.evaluate("() => loadCharacterCards()")

    if change == "before_blur":
        replace_selection()
    field.fill("edited")
    field.blur()
    page.wait_for_function("() => window.replies.length === 1", timeout=4000)
    if change == "old_confirm":
        panel.locator(".card-panel-actions .delete-btn").click()
        expect(page.locator(".ccm-modal-dialog:visible .nk-btn--danger")).to_be_visible()
    elif change == "overlap":
        field.fill("second")
        field.blur()
        page.wait_for_function("() => window.replies.length === 2", timeout=4000)
    elif change != "before_blur":
        replace_selection()
    page.evaluate("""async () => {
        for (const [i, resume] of window.replies.entries()) {
            resume();
            await window.pendingSaves[i];
        }
    }""")
    if change != "old_confirm":
        panel.locator(".panel-close-btn").click()
        expect(panel).to_have_count(0)
        card.locator(".card-name").click()
        # The card was saved from this page, so it opens with what is stored, and deletes that version.
        shown = {"overlap": "second", "before_blur": "edited"}.get(change, "replacement")
        expect(panel.locator('form:not([inert]) textarea[name="性格"]')).to_have_value(shown, timeout=1500)
        panel.locator(".card-panel-actions .delete-btn").click()
    page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
    assert writes == [("POST", CHECKED_DELETE, {
        "name": "Archive", "purpose": "confirmed",
        "expected_character_id": role["_reserved"]["character_id"],
        "expected_character_revision": {"old_confirm": "a", "overlap": "d", "before_blur": "b"}.get(change, "c") * 64,
    })]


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
    assert writes == [
        ("POST", CHECKED_DELETE, {"name": "清夏", "purpose": "confirmed", "expected_character_uid": "d" * 32})
    ]


def test_delete_visit_refusal_uses_the_translated_message_key(page: Page):
    def fail_delete(route):
        request = route.request
        path = urlparse(request.url).path
        if request.method == "GET" and path == "/api/characters":
            roster = deepcopy(MOCK_CHARACTERS)
            roster["猫娘"]["星野"]["_reserved"] = {"character_uid": "a" * 32}
            route.fulfill(json=roster)
            return True
        if request.method == "POST" and path == CHECKED_DELETE:
            route.fulfill(status=409, json={
                "success": False,
                "error_code": "VISIT_DATA_BUSY",
                "message_key": "character.visitDataBusy",
                "message_params": {},
                "message": "Visit data under this name is still being sorted out.",
                "error": "Visit data under this name is still being sorted out.",
            })
            return True
        return False

    _mount_character_card_manager(page, api_handler=fail_delete)
    page.locator(".chara-card-item").filter(has_text="星野").locator(".delete-btn").click()
    page.locator(".ccm-modal-dialog:visible .nk-btn--danger").click()
    notice = page.locator(".ccm-modal-dialog:visible")
    expect(notice.locator(".ccm-modal-desc")).to_contain_text("串门数据")
    expect(notice.locator(".ccm-modal-desc")).not_to_contain_text("Visit data under this name")


def test_temporary_create_visit_refusal_is_shown_with_translated_copy(page: Page):
    def fail_create(route):
        request = route.request
        path = urlparse(request.url).path
        if request.method == "POST" and path == "/api/characters/catgirl":
            route.fulfill(status=409, json={
                "success": False,
                "error_code": "VISIT_DATA_AMBIGUOUS",
                "message_key": "character.visitDataAmbiguous",
                "message_params": {"first": "旧名", "second": "别名"},
                "message": 'An unfinished rename between "旧名" and "别名" left their visit data impossible to separate.',
                "error": 'An unfinished rename between "旧名" and "别名" left their visit data impossible to separate.',
            })
            return True
        if path == "/api/characters/card-faces":
            route.fulfill(json={"success": True, "names": ["A"]})
            return True
        return False

    _mount_character_card_manager(page, api_handler=fail_create)
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    page.evaluate("""() => {
        const form = document.querySelector('#catgirl-panel-wrapper form');
        window.openOrFocusWindow = () => { throw new Error('model manager must not open'); };
        window.creating = openModelManagerForCharacterForm(form);
    }""")
    notice = page.locator(".modal-overlay .modal-body")
    expect(notice).to_contain_text("请先删除这两个角色中的一个")
    expect(notice).to_contain_text("旧名")
    expect(notice).not_to_contain_text("An unfinished rename")
    page.locator(".modal-overlay .modal-btn-primary").click()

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
        _discard("临时乙", "b" * 32),
        _discard("临时甲(1)", "a" * 32),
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
            window._modelManagerCharacterName = new URLSearchParams(location.search).get("lanlan_name");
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
            with page.expect_response(lambda response: response.url.endswith(CHECKED_DELETE)):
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
            editor.evaluate("window._modelManagerCharacterName = 'another role'")
        if scenario == "saved_reuse" and name == "A":
            continue
        if scenario == "cancel_while_open":
            with page.expect_response(lambda response: response.url.endswith(CHECKED_DELETE)):
                editor.close()
        else:
            editor.close()
        page.wait_for_function("() => !Object.keys(window._openSettingsWindows).length")
    if not pending:
        cancel()
    assert [call[1] for call in writes if call[0] == "create"] == list(names)
    assert sorted((call for call in writes if call[0] != "create"), key=lambda call: call[2]["name"]) == [
        _discard(name, name.lower() * 32)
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
        _discard("A(1)", "a" * 32),
    ]


@pytest.mark.parametrize("existing", ["same_receipt", "old_window"])
def test_cached_editor_may_only_bind_to_its_own_creation(page: Page, existing):
    writes = _mount_cards(page, creations=[{"character_name": "A", "character_uid": "a" * 32}])
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    opens = page.evaluate("""async existing => {
        const form = document.querySelector('#catgirl-panel-wrapper form');
        const editor = {closed: false, _modelManagerHasSaved: false, _modelManagerCharacterName: 'A'};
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
        expected.append(_discard("A", "a" * 32))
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
            if (args[0] === '/api/characters/catgirl/A/profile/checked?expected_character_uid=' + 'a'.repeat(32)
                    && args[1]?.method === 'PUT') {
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


@pytest.mark.parametrize(
    "scenario,keep",
    [
        ("market", True),
        ("saved_after_edit", True),
        ("ordinary", True),
        ("immediate_reload", True),
        ("failed", False),
        ("cancelled", False),
        ("other_target", False),
        ("other_window", False),
        ("reload_only", False),
    ],
)
def test_temporary_manager_save_survives_reload(page: Page, scenario, keep):
    # Mount both production pages. The catalog, Market handoff, and every write stay inside the fixture.
    manager = TEMPLATES.get_template("model_manager.html").render(
        model_workshop_enabled=True,
        static_asset_version="card-save",
        vrm_defaults=dict(ambient=.25, main=.4, fill=.3, rim=.4, top=.2, bottom=.05,
                          exposure=1, toneMapping=2, outlineWidthScale=1),
    )
    launch = "/api/model-market/launch"
    task = launch + "/" + "R" * 32
    calls = []
    phase = "installed"

    def child(route):
        nonlocal phase
        request = route.request
        url = urlparse(request.url)
        if url.hostname != "neko.test":
            route.abort()
            return
        path = url.path
        if _fulfill_static(route, path):
            return
        calls.append((request.method, path))
        data = {"success": True}
        if path == "/model_manager":
            route.fulfill(content_type="text/html; charset=utf-8", body=manager)
            return
        if path == "/api/config/page_config":
            data.update(lanlan_name="A", autostart_csrf_token="test")
        elif path == "/api/characters":
            data["猫娘"] = {"A": {"档案名": "A", "_reserved": {"character_uid": "a" * 32}}}
            data["current_lanlan"] = "A"
        elif path == "/api/model/vrm/models":
            data["models"] = [{"name": "Test", "path": "/user_vrm/Test.vrm", "filename": "Test.vrm"}]
        elif path.endswith("/models"):
            data["models"] = []
        elif path == launch:
            data.update(request_id="R" * 32, character_name="A", url="https://example.invalid/")
        elif path.startswith(task):
            if path == task + "/apply":
                if scenario == "saved_after_edit":
                    editor.evaluate("window.hasUnsavedChanges = true")
                phase = scenario if scenario in ("failed", "cancelled") else "saved"
            target = "B" if scenario == "other_target" and phase == "saved" else "A"
            data.update(request_id="R" * 32, operation_id="c" * 32, character_name=target,
                        phase=phase, result={"model_format": "live2d"})
        route.fulfill(json=data)

    page.context.route("**/*", child)
    writes = _mount_cards(page, creations=[{"character_name": "A", "character_uid": "a" * 32}])
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    with page.expect_popup() as popup:
        page.locator(".catgirl-panel-card-image").hover()
        page.locator('[data-i18n="character.cardFaceModelSettings"]').click()
    editor = popup.value
    mounted = "document.querySelector('#model-workshop-panel')?.dataset.mounted === 'true'"
    editor.wait_for_function(mounted)
    if scenario == "immediate_reload":
        # Closing the parent starts deferred cleanup. Chromium drops MessageEvent.source
        # when the notifying document synchronously reloads in the same task.
        page.evaluate("window.testClosingForm = document.querySelector('#catgirl-panel-wrapper form')")
        page.locator(".panel-close-btn").click()
        expect(page.locator(".catgirl-panel-overlay")).to_have_count(0)
        with editor.expect_navigation(wait_until="commit"):
            editor.evaluate("""() => {
                notifyModelManagerCardSaved('A');
                window.opener.pendingBeforeReload = window.opener.testClosingForm._temporaryCatgirls.size;
                location.reload();
            }""")
        assert page.evaluate("window.pendingBeforeReload") == 0
    elif scenario == "ordinary":
        editor.locator('[data-model-type-tab="live3d"]').click()
        editor.wait_for_function("document.querySelector('#vrm-model-select').value === '/user_vrm/Test.vrm'")
        editor.locator("#save-position-btn").click()
        editor.wait_for_function("window._modelManagerHasSaved === true")
        assert ("PUT", "/api/characters/catgirl/l2d/A") in calls
        editor.reload()
        editor.wait_for_function(mounted)
    elif scenario in ("other_window", "reload_only"):
        if scenario == "other_window":
            # Same role and origin but no relationship with this profile's model manager.
            with page.expect_popup() as unrelated:
                page.evaluate("() => {window.open('about:blank', '_blank');}")
            unrelated.value.evaluate("""() => window.opener.dispatchEvent(new CustomEvent(
                'neko:model-manager-card-saved', {detail: {source: window, name: 'A'}}
            ))""")
            unrelated.value.close()
        editor.evaluate("sendMessageToMainPage('reload_model', {lanlan_name: 'A'})")
        editor.reload()
        editor.wait_for_function(mounted)
    else:
        # Prevent any real Market navigation. Launch, apply and ready still use the production state machine.
        editor.evaluate("window.electronShell = {openExternal: async () => ({success:true})}")
        stop = "/invalidate" if scenario in ("saved_after_edit", "other_target") else "/ready"
        with editor.expect_response(lambda response: response.url.endswith(task + stop), timeout=12000):
            editor.locator("#model-workshop-btn").click()
        assert calls.count(("POST", task + "/apply")) == 1
        assert calls.count(("GET", "/model_manager")) == (2 if scenario == "market" else 1)

    editor.close()
    page.wait_for_function("() => !Object.keys(window._openSettingsWindows).length")
    if scenario != "immediate_reload":
        page.locator(".panel-close-btn").click()
        expect(page.locator(".catgirl-panel-overlay")).to_have_count(0)
    expected = [("create", "A")]
    if not keep:
        expected.append(_discard("A", "a" * 32))
    assert writes == expected

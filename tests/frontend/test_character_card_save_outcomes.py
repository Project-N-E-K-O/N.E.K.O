"""Temporary profile saves and cleanup with a synthetic roster and intercepted HTTP writes."""

from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Page

from tests.frontend.test_stellar_chara_card import _mount_character_card_manager

BASE = "/api/characters/catgirl"
UID = "a" * 32
TARGET_CHANGED = "character_delete_target_changed"
VISIT_BUSY = "VISIT_DATA_BUSY"
CHECKED = ("PUT", BASE + "/A/profile/checked", {"expected_character_uid": [UID]})
ROLLBACK = ("POST", BASE + "/delete-checked", {"name": "A", "expected_character_uid": UID, "purpose": "rollback"})
SAVE = "() => saveCatgirlFromPanel(window.testForm, null, true)"


def _open_temporary_card(page, *, saves=(), rollback=200, uid=UID, delay_creation=False):
    replies = iter(saves)
    rollbacks = iter(rollback if isinstance(rollback, tuple) else (rollback,))
    calls = []

    def respond(route):
        request = route.request
        url = urlparse(request.url)
        if url.path == "/api/characters/card-faces":
            route.fulfill(json={"success": True, "names": ["A"]})
            return True
        if request.method == "POST" and url.path == BASE:
            calls.append("create")
            route.fulfill(json={"success": True, "character_name": "A", "character_uid": uid})
            return True
        if request.method == "PUT" and url.path.startswith(BASE + "/"):
            calls.append(("PUT", url.path, parse_qs(url.query)))
            status = next(replies, 500)
        elif request.method == "DELETE" or url.path == BASE + "/delete-checked":
            calls.append((request.method, url.path, request.post_data_json if request.method == "POST" else None))
            status = next(rollbacks, 500)
        else:
            return False
        if status == "offline":
            route.abort("failed")
        elif status in (TARGET_CHANGED, VISIT_BUSY):
            route.fulfill(status=409, json={"success": False, "error_code": status, "error": "synthetic"})
        elif status == "truncated":
            route.fulfill(status=200, content_type="application/json", body="{")
        else:
            route.fulfill(status=status, json={"success": status == 200, "error": "synthetic"})
        return True

    _mount_character_card_manager(page, api_handler=respond)
    page.locator(".chara-add-btn").click()
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("A")
    page.evaluate("""async delay => {
        const form = window.testForm = document.querySelector('#catgirl-panel-wrapper form');
        window.openOrFocusWindow = () => ({closed: true, _modelManagerHasSaved: false, _modelManagerLanlanName: 'A'});
        if (delay) {
            const send = window.fetch;
            window.fetch = async (url, options) => {
                const result = await send(url, options);
                if (url === '/api/characters/catgirl' && options?.headers?.['X-Neko-Temporary-Profile']) {
                    await new Promise(resolve => { window.deliver = resolve; });
                }
                return result;
            };
        }
        window.creating = openModelManagerForCharacterForm(form);
        if (!delay) await window.creating;
    }""", delay_creation)
    if delay_creation:
        page.wait_for_function("() => !!window.deliver")
    assert calls == ["create"]
    return calls


def test_confirm_during_temporary_creation_stays_open_for_a_checked_retry(page: Page):
    calls = _open_temporary_card(page, saves=[200], delay_creation=True)
    assert not page.evaluate(SAVE)
    assert calls == ["create"]
    assert page.evaluate("() => window.testForm.isConnected && !window.testForm._cardPanelClosed")
    page.evaluate("() => { window.deliver(); return window.creating; }")
    assert page.evaluate(SAVE)
    assert calls == ["create", CHECKED]


@pytest.mark.parametrize("status", [500, "offline", "truncated", 400])
def test_closing_during_a_put_does_not_undo_a_possible_commit(page: Page, status):
    calls = _open_temporary_card(page, saves=[status])
    page.evaluate("""() => {
        const send = window.fetch;
        window.fetch = async (url, options) => {
            if (options?.method !== 'PUT') return send(url, options);
            // The backend may have committed before its runtime refresh or response failed.
            try {
                return await send(url, options);
            } finally {
                await new Promise(resolve => { window.deliver = resolve; });
            }
        };
        window.saving = saveCatgirlFromPanel(window.testForm, null, true);
    }""")
    page.wait_for_function("() => !!window.deliver")
    # A delayed child-window cleanup can race with the explicit close.
    page.evaluate("() => rollbackAutoCreatedCatgirl(window.testForm)")
    page.evaluate("() => closeCatgirlPanel()")
    assert len(calls) == 2
    assert not page.evaluate("() => { window.deliver(); return window.saving; }")
    assert calls == ["create", CHECKED] + ([ROLLBACK] if status == 400 else [])


def test_a_later_validation_failure_cannot_disprove_an_earlier_commit(page: Page):
    calls = _open_temporary_card(page, saves=["offline", 400])
    assert not page.evaluate(SAVE)
    assert not page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", CHECKED, CHECKED]


@pytest.mark.parametrize("status", [404, TARGET_CHANGED, "offline"])
def test_failed_rollback_can_neither_clone_nor_overwrite_a_replacement(page: Page, status):
    calls = _open_temporary_card(page, saves=[TARGET_CHANGED], rollback=status)
    page.evaluate("() => rollbackAutoCreatedCatgirl(window.testForm)")
    assert not page.evaluate(SAVE)
    assert not page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", ROLLBACK] + ([CHECKED] if status == "offline" else [])


@pytest.mark.parametrize("conflict", [VISIT_BUSY, 409])
def test_non_identity_conflicts_allow_checked_retries_on_the_same_form(page: Page, conflict):
    calls = _open_temporary_card(page, rollback=conflict, saves=[conflict, 200])
    page.evaluate("() => rollbackAutoCreatedCatgirl(window.testForm)")
    assert not page.evaluate(SAVE)
    assert calls == ["create", ROLLBACK, CHECKED]
    assert page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", ROLLBACK, CHECKED, CHECKED]


def test_visit_busy_keeps_the_receipt_eligible_for_retry_on_cancel(page: Page):
    calls = _open_temporary_card(page, rollback=(VISIT_BUSY, 200))
    page.evaluate("() => rollbackAutoCreatedCatgirl(window.testForm)")
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", ROLLBACK, ROLLBACK]


def test_missing_checked_save_route_never_falls_back_to_an_unchecked_write(page: Page):
    calls = _open_temporary_card(page, saves=[404])
    assert not page.evaluate(SAVE)
    assert not page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", CHECKED]


def test_retry_after_transport_failure_targets_the_original_uid_even_after_editing_the_name(page: Page):
    calls = _open_temporary_card(page, saves=[200], rollback="offline")
    page.evaluate("() => rollbackAutoCreatedCatgirl(window.testForm)")
    name = page.locator('#catgirl-panel-wrapper form [name="档案名"]')
    for value in ("B", "A"):
        name.fill(value)
        name.dispatch_event("change")
    assert page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", ROLLBACK, CHECKED]


def test_save_during_rollback_waits_for_a_new_user_action(page: Page):
    calls = _open_temporary_card(page, rollback=TARGET_CHANGED)
    page.evaluate("""() => {
        const send = window.fetch;
        window.fetch = async (url, options) => {
            const result = await send(url, options);
            if (url.endsWith('/delete-checked')) {
                await new Promise(resolve => { window.deliver = resolve; });
            }
            return result;
        };
        window.cleaning = rollbackAutoCreatedCatgirl(window.testForm);
    }""")
    page.wait_for_function("() => !!window.deliver")
    assert not page.evaluate(SAVE)
    page.evaluate("() => { window.deliver(); return window.cleaning; }")
    assert not page.evaluate(SAVE)
    assert calls == ["create", ROLLBACK]


def test_local_validation_before_sending_leaves_a_temporary_card_disposable(page: Page):
    calls = _open_temporary_card(page)
    page.locator('#catgirl-panel-wrapper form [name="档案名"]').fill("")
    page.evaluate("() => { window.showAlertDialog = async () => {}; }")
    assert not page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create", ROLLBACK]


def test_temporary_card_without_a_uid_is_neither_updated_nor_deleted(page: Page):
    calls = _open_temporary_card(page, uid=None)
    assert not page.evaluate(SAVE)
    page.evaluate("() => closeCatgirlPanel()")
    assert calls == ["create"]

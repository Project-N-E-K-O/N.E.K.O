"""The user's own avatar on the character card page, against the real backend."""
import io

import pytest
from PIL import Image
from playwright.sync_api import Page

PHOTO = "() => document.querySelector('#master-profile-photo img')?.getAttribute('src') || ''"
CHECKED = "() => document.querySelector('input[name=master-avatar]:checked')?.value || ''"


def _open(page: Page, server: str) -> None:
    page.goto(f"{server}/character_card_manager")
    page.wait_for_load_state("networkidle")
    page.locator("#master-profile-header").click(position={"x": 8, "y": 8})
    page.wait_for_selector("#master-avatar-picker:not([hidden])")


def _open_unset(page: Page, server: str) -> None:
    """The backend is shared by the whole session, so each test starts from the same choice and the same gender."""
    _open(page, server)
    page.evaluate(
        """async () => {
            const picture = _myAvatar.custom_url && new URL(_myAvatar.custom_url, location.origin).search;
            if (picture) await saveMyAvatar('/image' + picture, { method: 'DELETE' });
            await saveMyAvatar('', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ choice: 'default' }) });
        }"""
    )
    # The default look follows the gender, which tests change too.
    _save_profile(page, 性别="男")
    _wait_photo(page, "/cartoon-boy.webp")


def _wait_photo(page: Page, part: str) -> None:
    """Wait until the picture's address holds ``part``; an empty part waits for no picture at all."""
    page.wait_for_function(
        "part => { const url = document.querySelector('#master-profile-photo img')?.getAttribute('src') || '';"
        " return part ? url.includes(part) : !url; }",
        arg=part,
    )


def _save_profile(page: Page, **fields) -> None:
    """Save through the page's own form, the way a user edits it."""
    page.evaluate(
        """async fields => {
            const name = (await (await fetch('/api/characters')).json())['主人']?.['档案名'] || '阿澄';
            await fetch('/api/characters/master', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ '档案名': name, ...fields }) });
            await loadMasterProfile();
        }""",
        fields,
    )


def _picture(width: int, height: int) -> bytes:
    """Left half red, right half blue, so the crop can be told from the pixels."""
    image = Image.new("RGB", (width, height), (220, 30, 30))
    image.paste((30, 30, 220), (width // 2, 0, width, height))
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@pytest.mark.frontend
def test_default_follows_the_gender_field_and_a_choice_survives_reload_and_profile_saves(
    mock_page: Page,
    running_server: str,
):
    _open_unset(mock_page, running_server)
    _save_profile(mock_page, 性别="女")
    _wait_photo(mock_page, "/cartoon-girl.webp")
    assert mock_page.evaluate(CHECKED) == "cartoon-girl"
    _save_profile(mock_page, 性别="不想说")
    _wait_photo(mock_page, "")
    assert mock_page.evaluate(CHECKED) == ""
    assert mock_page.locator("#master-profile-photo svg[data-nk-icon='user']").count() == 1

    mock_page.locator("input[value=cartoon-boy]").check()
    _wait_photo(mock_page, "/cartoon-boy.webp")
    # Keyboard: the presets are one radio group.
    mock_page.locator("input[value=cartoon-boy]").focus()
    mock_page.keyboard.press("ArrowLeft")
    _wait_photo(mock_page, "/cartoon-girl.webp")
    assert mock_page.evaluate("() => document.activeElement.value") == "cartoon-girl"

    _save_profile(mock_page, 性别="男", 喜欢的事="爬山")
    _open(mock_page, running_server)
    _wait_photo(mock_page, "/cartoon-girl.webp")
    assert mock_page.evaluate(CHECKED) == "cartoon-girl"
    card = mock_page.evaluate("async () => (await (await fetch('/api/characters')).json())['主人']")
    assert card["喜欢的事"] == "爬山"
    assert not any("avatar" in key.lower() for key in card)


@pytest.mark.frontend
def test_upload_is_cropped_kept_and_removable(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    with mock_page.expect_file_chooser() as chooser:
        mock_page.locator(".master-avatar-upload").click()
    chooser.value.set_files({"name": "me.png", "mimeType": "image/png", "buffer": _picture(800, 400)})

    stage = mock_page.locator(".avatar-cropper-stage")
    stage.wait_for(state="visible")
    box = stage.bounding_box()
    # Drag far past the right edge: the picture stops where the frame would show a gap.
    mock_page.mouse.move(box["x"] + 120, box["y"] + 120)
    mock_page.mouse.down()
    mock_page.mouse.move(box["x"] - 900, box["y"] + 120, steps=4)
    mock_page.mouse.up()
    mock_page.locator(".avatar-cropper .nk-btn--primary").click()
    _wait_photo(mock_page, "/avatar/image")
    assert mock_page.evaluate(CHECKED) == "custom"

    body = mock_page.request.get(running_server + mock_page.evaluate(PHOTO)).body()
    saved = Image.open(io.BytesIO(body)).convert("RGB")
    assert saved.size == (320, 320)
    for x in (4, 160, 315):
        red, _, blue = saved.getpixel((x, 160))
        assert blue > 180 and red < 80, (x, red, blue)

    # Trying a preset keeps the picture around; removing it asks first and falls back.
    mock_page.locator("input[value=cartoon-boy]").check()
    _wait_photo(mock_page, "/cartoon-boy.webp")
    mock_page.locator("input[value=custom]").check()
    _wait_photo(mock_page, "/avatar/image")
    ask = mock_page.locator(".modal-overlay")
    mock_page.locator(".master-avatar-edit").click()
    mock_page.keyboard.press("Escape")
    ask.wait_for(state="detached")
    mock_page.locator(".master-avatar-edit").click()
    with mock_page.expect_file_chooser() as chooser:
        ask.locator(".modal-btn-primary").click()
    before = mock_page.evaluate(PHOTO)
    chooser.value.set_files({"name": "me2.png", "mimeType": "image/png", "buffer": _picture(400, 400)})
    mock_page.locator(".avatar-cropper .nk-btn--primary").click()
    mock_page.wait_for_function("old => document.querySelector('#master-profile-photo img').getAttribute('src') !== old",
                                arg=before)
    assert mock_page.evaluate(PHOTO).startswith("/api/characters/master/avatar/image")
    assert mock_page.locator(".master-avatar-upload").count() == 0

    mock_page.locator(".master-avatar-edit").click()
    ask.locator(".modal-btn-danger").click()
    mock_page.wait_for_function("() => !document.querySelector('input[value=custom]')")
    assert not mock_page.evaluate(PHOTO).startswith("/api/")


@pytest.mark.frontend
def test_a_read_that_overlaps_a_choice_never_puts_the_old_avatar_back(mock_page: Page, running_server: str):
    """Filling in a field and pressing an avatar right away saves the field too, which reads the avatar again."""
    _open_unset(mock_page, running_server)
    mock_page.locator("input[value=cartoon-boy]").check()
    _wait_photo(mock_page, "/cartoon-boy.webp")
    # The read starts while the choice is being written, sees the old avatar, and answers on either side of it.
    for value, read_answers_last in (("cartoon-girl", True), ("cartoon-boy", False)):
        shown = mock_page.evaluate(
            """async ([value, readLast]) => {
                const real = window.fetch;
                const gates = {};
                const wait = name => new Promise(open => { gates[name] = open; });
                let held = false;
                const until = async name => { while (!gates[name]) await new Promise(next => setTimeout(next, 5)); };
                window.fetch = async (url, options = {}) => {
                    const mine = String(url).endsWith('/api/characters/master/avatar');
                    // The choice is sent only once the read has its (old) answer in hand.
                    if (mine && options.method === 'PUT') await until('read');
                    const response = await real(url, options);
                    if (mine && options.method === 'PUT') await wait('write');
                    else if (mine && !held) { held = true; await wait('read'); }
                    return response;
                };
                try {
                    const old = _myAvatar;
                    const write = saveMyAvatar('', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ choice: value }) });
                    const read = loadMyAvatar();
                    await Promise.all([until('write'), until('read')]);
                    for (const name of readLast ? ['write', 'read'] : ['read', 'write']) {
                        gates[name]();
                        await new Promise(next => setTimeout(next, 120));
                    }
                    await Promise.all([write, read]);
                    return [old.choice !== value, _myAvatar.choice];
                } finally {
                    window.fetch = real;
                }
            }""",
            [value, read_answers_last],
        )
        assert shown == [True, value]
        _wait_photo(mock_page, f"/{value}.webp")
        assert mock_page.evaluate(CHECKED) == value


@pytest.mark.frontend
def test_profile_changes_reach_the_avatar_here_and_on_other_pages(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    _save_profile(mock_page, 性别="男")
    _wait_photo(mock_page, "/cartoon-boy.webp")
    mock_page.evaluate("() => { window.__told = 0; new BroadcastChannel('neko-user-avatar').onmessage = () => { __told += 1; }; }")
    # Leaving the field saves it, and the default avatar follows the gender.
    mock_page.locator("#master-form textarea[name='性别']").fill("女")
    mock_page.locator("#master-profile-header").focus()
    _wait_photo(mock_page, "/cartoon-girl.webp")
    mock_page.wait_for_function("() => __told === 1")
    mock_page.locator("#master-form textarea[name='性别']").fill("男")
    mock_page.evaluate("() => saveMasterForm()")
    _wait_photo(mock_page, "/cartoon-boy.webp")
    mock_page.wait_for_function("() => __told >= 2")


@pytest.mark.frontend
def test_another_open_card_page_follows_without_losing_what_is_being_typed(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    other = mock_page.context.new_page()
    try:
        _open(other, running_server)
        _wait_photo(other, "/cartoon-boy.webp")
        other.locator("#master-form textarea[name='性别']").fill("还没写完")
        mock_page.locator("input[value=cartoon-girl]").check()
        _wait_photo(other, "/cartoon-girl.webp")
        assert other.evaluate(CHECKED) == "cartoon-girl"
        assert other.locator("#master-form textarea[name='性别']").input_value() == "还没写完"
    finally:
        other.close()


@pytest.mark.frontend
def test_a_refused_choice_does_not_swallow_a_read_that_was_on_its_way(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    _save_profile(mock_page, 性别="男")
    _wait_photo(mock_page, "/cartoon-boy.webp")
    mock_page.route("**/api/characters/master/avatar", lambda route: route.fulfill(status=503, json={"success": False})
                    if route.request.method == "PUT" else route.continue_())
    # The profile changed and its read is still out when a choice is made and refused.
    mock_page.evaluate(
        """async () => {
            await fetch('/api/characters/master', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ '性别': '女' }) });
            const read = loadMyAvatar();
            saveMyAvatar('', { method: 'PUT', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ choice: 'cartoon-boy' }) });
            await read;
        }"""
    )
    mock_page.locator(".modal-overlay").wait_for(state="visible")
    _wait_photo(mock_page, "/cartoon-girl.webp")


@pytest.mark.frontend
def test_deleting_the_picture_on_screen_never_takes_a_newer_one(mock_page: Page, running_server: str):
    """While several saves are queued the picker still shows the old picture although a new one is stored."""
    _open_unset(mock_page, running_server)
    put = """async color => {
        const canvas = Object.assign(document.createElement('canvas'), { width: 320, height: 320 });
        const context = canvas.getContext('2d');
        context.fillStyle = color;
        context.fillRect(0, 0, 320, 320);
        const body = await new Promise(done => canvas.toBlob(done, 'image/png'));
        await saveMyAvatar('/image', { method: 'PUT', headers: { 'Content-Type': 'image/png' }, body });
        return _myAvatar.custom_url;
    }"""
    mock_page.evaluate(put, "red")
    mock_page.wait_for_selector(".master-avatar-edit")
    mock_page.evaluate("() => { _myAvatarPendingSaves += 1; }")
    newer = mock_page.evaluate(put, "blue")
    assert newer not in mock_page.locator(".master-avatar-custom img").get_attribute("src")
    mock_page.locator(".master-avatar-edit").click()
    mock_page.evaluate("() => { _myAvatarPendingSaves -= 1; }")
    mock_page.locator(".modal-overlay .modal-btn-danger").click()
    # Refused, and the picker now shows the newer picture.
    mock_page.wait_for_function(
        "url => document.querySelector('.master-avatar-custom img')?.getAttribute('src') === url", arg=newer)
    # The user is told that nothing changed: an alert with one button, not the question they just answered.
    notice = mock_page.locator(".modal-overlay", has=mock_page.locator(".modal-btn")).filter(
        has_text=mock_page.evaluate("() => t('character.avatarSaveFailed')"))
    notice.wait_for(state="visible")
    assert notice.locator(".modal-btn").count() == 1
    assert mock_page.evaluate("async () => (await (await fetch('/api/characters/master/avatar')).json()).custom_url") == newer


@pytest.mark.frontend
def test_a_small_file_with_enormous_dimensions_is_refused_before_decoding(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    mock_page.evaluate(
        """() => {
            const real = HTMLImageElement.prototype.decode;
            window.__decoded = [];
            HTMLImageElement.prototype.decode = function () {
                __decoded.push(this.naturalWidth);
                return real.call(this);
            };
        }"""
    )

    def choose(width: int, height: int) -> None:
        output = io.BytesIO()
        Image.new("1", (width, height), 1).save(output, format="PNG")
        assert len(output.getvalue()) < 100_000
        with mock_page.expect_file_chooser() as chooser:
            mock_page.locator(".master-avatar-upload").click()
        chooser.value.set_files({"name": "me.png", "mimeType": "image/png", "buffer": output.getvalue()})

    choose(10000, 8000)
    notice = mock_page.locator(".modal-overlay").filter(
        has_text=mock_page.evaluate("() => t('character.avatarTooLarge')"))
    notice.wait_for(state="visible")
    assert mock_page.evaluate("() => __decoded") == []
    assert mock_page.locator(".avatar-cropper-stage").count() == 0
    notice.locator(".modal-btn").click()
    notice.wait_for(state="detached")

    # A 24-megapixel phone photo is an ordinary picture.
    choose(4284, 5712)
    mock_page.locator(".avatar-cropper-stage").wait_for(state="visible")
    assert mock_page.evaluate("() => __decoded") == [4284]


@pytest.mark.frontend
def test_a_failed_later_read_does_not_void_an_earlier_one(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    _save_profile(mock_page, 性别="男")
    _wait_photo(mock_page, "/cartoon-boy.webp")
    mock_page.evaluate(
        """async () => {
            await fetch('/api/characters/master', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ '性别': '女' }) });
            const real = window.fetch;
            let calls = 0, release;
            window.fetch = async (url, options) => {
                if (!String(url).endsWith('/api/characters/master/avatar')) return real(url, options);
                if (++calls === 2) return new Response('{}', { status: 503 });
                const response = await real(url, options);
                await new Promise(open => { release = open; });
                return response;
            };
            try {
                const first = loadMyAvatar();
                await loadMyAvatar();
                while (!release) await new Promise(next => setTimeout(next, 5));
                release();
                await first;
            } finally {
                window.fetch = real;
            }
        }"""
    )
    _wait_photo(mock_page, "/cartoon-girl.webp")


@pytest.mark.frontend
def test_the_last_of_several_quick_choices_wins(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    result = mock_page.evaluate(
        """async () => {
            const real = window.fetch;
            const sent = [], marks = [];
            window.fetch = async (url, options = {}) => {
                if (options.method === 'PUT') {
                    sent.push(JSON.parse(options.body).choice);
                    await new Promise(next => setTimeout(next, 60));
                }
                return real(url, options);
            };
            const pick = id => document.querySelector(`input[name=master-avatar][value=${id}]`).click();
            try {
                for (const id of ['cartoon-girl', 'cartoon-boy', 'cartoon-girl']) pick(id);
                const watch = setInterval(() => marks.push(document.querySelector('input[name=master-avatar]:checked').value), 5);
                await _myAvatarSaves;
                clearInterval(watch);
            } finally {
                window.fetch = real;
            }
            return { sent, marks: [...new Set(marks)], choice: _myAvatar.choice };
        }"""
    )
    assert result["sent"] == ["cartoon-girl", "cartoon-boy", "cartoon-girl"]
    assert result["choice"] == "cartoon-girl"
    # The mark stays on the last choice while the earlier ones are still being saved.
    assert result["marks"] == ["cartoon-girl"]
    _wait_photo(mock_page, "/cartoon-girl.webp")


@pytest.mark.frontend
def test_a_profile_that_could_not_be_saved_says_so_once(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    _save_profile(mock_page, 性别="男", 昵称="阿澄")
    saves = []

    def refuse(route):
        if route.request.method != "POST":
            return route.continue_()
        saves.append(route)
        # The second save fails without any answer, the way a stopped backend does. The fourth waits for the test.
        if len(saves) == 2:
            return route.abort()
        if len(saves) == 4:
            return None
        return route.fulfill(status=503, json={"success": False, "error": "disk full"})

    mock_page.route("**/api/characters/master", refuse)
    field = mock_page.locator("#master-form textarea[name='性别']")
    notices = mock_page.locator(".modal-overlay")

    def leave_field_unsaved() -> None:
        field.fill("没存上的内容")
        field.evaluate("node => node.blur()")
        notices.wait_for(state="visible")

    def close() -> None:
        notices.locator(".modal-btn-primary").click()
        notices.wait_for(state="detached")

    leave_field_unsaved()
    assert "disk full" in notices.inner_text()
    close()
    leave_field_unsaved()
    close()
    assert field.input_value() == "没存上的内容"

    # Clicking save also leaves the field, yet only the save itself goes out.
    field.focus()
    mock_page.locator("#save-master-btn").click()
    notices.first.wait_for(state="visible")
    mock_page.wait_for_timeout(300)
    assert len(saves) == 3
    assert notices.count() == 1
    close()

    # The notice takes the focus from a field still being typed in, which saves that one too.
    with mock_page.expect_request(lambda request: request.method == "POST" and request.url.endswith("/characters/master")):
        field.evaluate("node => { node.focus(); node.blur(); }")
    while len(saves) < 4:
        mock_page.wait_for_timeout(10)
    mock_page.locator("#master-form textarea[name='昵称']").fill("也没存上")
    with mock_page.expect_response(lambda response: len(saves) == 5 and response.url.endswith("/characters/master")):
        saves[3].fulfill(status=503, json={"success": False, "error": "disk full"})
    mock_page.wait_for_timeout(300)
    assert notices.count() == 1


@pytest.mark.frontend
def test_edits_made_while_a_profile_save_is_on_its_way_still_count_as_unsaved(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    _save_profile(mock_page, 性别="男", 昵称="阿澄")
    held = []
    mock_page.route("**/api/characters/master", lambda route: held.append(route)
                    if route.request.method == "POST" else route.continue_())
    gender = mock_page.locator("#master-form textarea[name='性别']")
    nickname = mock_page.locator("#master-form textarea[name='昵称']")
    save_button = mock_page.locator("#save-master-btn")

    def is_save(request) -> bool:
        return request.method == "POST" and request.url.endswith("/api/characters/master")

    def leave(field) -> None:
        with mock_page.expect_request(is_save):
            field.evaluate("node => node.blur()")
        while not held:
            mock_page.wait_for_timeout(10)

    def answer() -> None:
        with mock_page.expect_response(lambda response: is_save(response.request)):
            held.pop().continue_()
        mock_page.wait_for_timeout(200)

    gender.fill("女")
    leave(gender)
    nickname.fill("小澄")
    answer()
    assert save_button.is_visible()
    leave(nickname)
    answer()
    assert save_button.is_hidden()
    profile = mock_page.evaluate("async () => (await (await fetch('/api/characters')).json())['主人']")
    assert (profile["性别"], profile["昵称"]) == ("女", "小澄")

    gender.fill("男")
    leave(gender)
    mock_page.locator("#master-profile-add-actions .btn.add").click()
    mock_page.locator(".modal-input").fill("爱好")
    mock_page.locator(".modal-overlay .modal-btn-primary").click()
    added = mock_page.locator("#master-form textarea[name='爱好']")
    added.fill("看海")
    answer()
    assert save_button.is_visible()
    leave(added)
    answer()
    assert save_button.is_hidden()

    gender.fill("女")
    leave(gender)
    mock_page.locator("#master-form .field-row-wrapper:has(textarea[name='昵称']) .btn.delete").click()
    answer()
    assert save_button.is_visible()


@pytest.mark.frontend
def test_going_back_to_an_earlier_value_is_saved_whatever_became_of_the_saves_between(
    mock_page: Page,
    running_server: str,
):
    """Whenever the backend may hold something else, leaving the field has to save again."""
    _open_unset(mock_page, running_server)
    held = []
    mock_page.route("**/api/characters/master", lambda route: held.append(route)
                    if route.request.method == "POST" else route.continue_())
    field = mock_page.locator("#master-form textarea[name='性别']")

    def save(value: str) -> None:
        before = len(held)
        field.fill(value)
        field.evaluate("node => node.blur()")
        for _ in range(200):
            if len(held) > before:
                return
            mock_page.wait_for_timeout(10)
        raise AssertionError(f"{value} was not saved")

    def answer(route, status: int = 200) -> None:
        with mock_page.expect_response(lambda response: response.url.endswith("/api/characters/master")):
            route.fulfill(status=status, json={"success": status == 200})
        mock_page.wait_for_timeout(200)

    # The answers come back in the wrong order.
    save("甲")
    save("乙")
    answer(held[1])
    answer(held[0])
    save("甲")

    # The save before it has no answer yet.
    save("乙")
    save("甲")
    for route in held[2:]:
        answer(route)

    # The first one is stored and the second is refused, so neither "甲" nor "丙" is what the backend holds.
    save("乙")
    save("丙")
    answer(held[5])
    answer(held[6], status=503)
    notice = mock_page.locator(".modal-overlay")
    notice.locator(".modal-btn-primary").click()
    notice.wait_for(state="detached")
    assert mock_page.locator("#save-master-btn").is_visible()
    save("甲")


@pytest.mark.frontend
def test_cancelling_a_profile_edit_saves_nothing(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    saves = []
    mock_page.on("request", lambda request: saves.append(request.url)
                 if request.method == "POST" and request.url.endswith("/api/characters/master") else None)
    field = mock_page.locator("#master-form textarea[name='性别']")
    field.fill("改了又不想要")
    mock_page.locator("#cancel-master-btn").click()
    mock_page.wait_for_function("() => document.querySelector(\"#master-form textarea[name='性别']\")?.value === '男'")
    mock_page.wait_for_timeout(300)
    assert saves == []
    assert mock_page.evaluate("async () => (await (await fetch('/api/characters')).json())['主人']['性别']") == "男"

    # Leaving the field for anywhere else still saves by itself.
    field.fill("女")
    with mock_page.expect_response(lambda response: response.url.endswith("/api/characters/master")):
        field.evaluate("node => node.blur()")
    assert len(saves) == 1


@pytest.mark.frontend
def test_cancel_unreadable_and_failed_saves_keep_the_current_avatar(mock_page: Page, running_server: str):
    _open_unset(mock_page, running_server)
    mock_page.locator("input[value=cartoon-boy]").check()
    _wait_photo(mock_page, "/cartoon-boy.webp")

    def choose(payload: bytes) -> None:
        with mock_page.expect_file_chooser() as chooser:
            mock_page.locator(".master-avatar-upload").click()
        chooser.value.set_files({"name": "me.png", "mimeType": "image/png", "buffer": payload})

    choose(_picture(300, 500))
    mock_page.locator(".avatar-cropper-stage").wait_for(state="visible")
    mock_page.keyboard.press("Escape")
    mock_page.locator(".avatar-cropper-stage").wait_for(state="detached")
    assert mock_page.evaluate("() => document.activeElement.className") == "master-avatar-upload"

    choose(b"not a picture")
    alert = mock_page.locator(".modal-overlay")
    alert.wait_for(state="visible")
    assert mock_page.locator(".avatar-cropper-stage").count() == 0
    alert.locator(".modal-btn-primary").click()
    alert.wait_for(state="detached")

    # A refused save puts the mark back on the avatar that is really in use.
    mock_page.route("**/api/characters/master/avatar", lambda route: route.fulfill(status=503, json={"success": False})
                    if route.request.method == "PUT" else route.continue_())
    mock_page.locator("input[value=cartoon-girl]").click()
    mock_page.locator(".modal-overlay").wait_for(state="visible")
    assert mock_page.evaluate(CHECKED) == "cartoon-boy"
    assert mock_page.evaluate(PHOTO).endswith("/cartoon-boy.webp")

import pytest
from playwright.sync_api import Page, expect


def _open_screen(page: Page, view: str):
    """Show one screen of the one-screen-per-step page without waiting for the swap animation.

    The page opens on its home screen; the form lives behind it: "key" holds the two
    provider dropdowns and their keys, "plans" the subscriptions, "advanced" the key
    book, the per-feature models, the TTS switch and the plugin link.
    """
    page.wait_for_function("() => !!window.nekoAiServiceHome")
    page.evaluate("view => window.nekoAiServiceHome.show(view, { instant: true })", view)
    page.wait_for_selector(f'#ai-main[data-view="{view}"]', state="attached", timeout=5000)


def _resolve_tokens(page: Page, selector: str, **declarations):
    """Resolve design-token declarations next to ``selector`` and return their computed values.

    The stylesheet takes every colour, radius and stroke from the ``--nk-*`` tokens, which
    differ per theme. Each keyword is ``name=(css_property, css_value)``; the value is put
    on a throwaway sibling of the element and read back through the same property, so a
    test can say "this border is the primary token" without pinning today's rgb().
    """
    return page.evaluate(
        """([selector, declarations]) => {
            const anchor = document.querySelector(selector);
            const probe = document.createElement('span');
            probe.style.cssText = 'position:absolute;visibility:hidden;pointer-events:none;border-style:solid;';
            anchor.parentElement.appendChild(probe);
            const resolved = {};
            for (const [name, [property, value]] of Object.entries(declarations)) {
                probe.style.setProperty(property, value);
                resolved[name] = getComputedStyle(probe).getPropertyValue(property);
                probe.style.removeProperty(property);
            }
            probe.remove();
            return resolved;
        }""",
        [selector, {name: list(pair) for name, pair in declarations.items()}],
    )


@pytest.mark.frontend
def test_api_key_settings(mock_page: Page, running_server: str):
    """Test that the API key settings page loads and can save configurations."""
    # Capture console logs
    mock_page.on("console", lambda msg: print(f"Browser Console: {msg.text}"))
    # This tests API-settings saving, not first-run tutorials; mark the tutorial read so it cannot lock the save button.
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    
    # Go to the settings page (route is /api_key)
    url = f"{running_server}/api_key"
    mock_page.goto(url)
    
    # Wait for loading overlay to disappear
    # The overlay has id "loading-overlay" and initially display: flex
    # We wait for it to be hidden
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)

    # The provider dropdown, the key box and the save bar are on the provider-and-key screen.
    _open_screen(mock_page, "key")

    # Select qwen as core provider (universally available, openai may be filtered by region)
    # Wait for options to populate (use state='attached' since <option> inside <select> 
    # are not considered 'visible' by Playwright until the dropdown is expanded)
    mock_page.wait_for_selector("#coreApiSelect option[value='qwen']", state="attached", timeout=10000)
    mock_page.select_option("#coreApiSelect", "qwen")
    
    # Fill in a fake key
    test_key = "sk-test-1234567890"
    mock_page.evaluate("""
        () => {
            const input = document.getElementById('apiKeyInput');
            if (input) {
                input.value = '';
                input.removeAttribute('data-real-key');
            }
        }
    """)
    mock_page.fill("#apiKeyInput", test_key)
    mock_page.evaluate("""
        () => {
            const currentApiKeyDiv = document.getElementById('current-api-key');
            if (currentApiKeyDiv) {
                currentApiKeyDiv.dataset.hasKey = 'false';
            }
        }
    """)
    
    # Click Save
    save_btn = mock_page.locator("#save-settings-btn")
    
    # Expect a response from /api/config/core_api
    # predicate: url ends with /api/config/core_api and method is POST and status is 200.
    # The page first asks the same address whose voice the save would clear; skip that one.
    with mock_page.expect_response(
        lambda r: r.url.endswith("/api/config/core_api") and r.request.method == "POST" and r.status == 200
        and "previewVoiceChanges" not in (r.request.post_data or "")
    ):
        save_btn.click()
        
    # Check for success message in status div
    # The JS shows status in #status div; message may be i18n-translated
    # Wait for the status div to become visible (it's hidden by default)
    expect(mock_page.locator("#status")).to_be_visible(timeout=5000)

    # The immediate post-save refresh receives only the server-side secret
    # sentinel.  Keep this page's just-entered key as a partial mask instead
    # of degrading it to the generic all-dot placeholder.
    expect(mock_page.locator("#apiKeyInput")).to_have_value(
        "sk-************890", timeout=5000
    )

    # Reload page to verify persistence
    mock_page.reload()
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)

    # A full page reload keeps the server-provided partial mask, never plaintext.
    expect(mock_page.locator("#apiKeyInput")).to_have_value("sk-************890", timeout=5000)
    expect(mock_page.locator("#coreApiSelect")).to_have_value("qwen", timeout=5000)


def _open_page_with_scripted_save(page: Page, running_server: str, preview: dict) -> list[dict]:
    """Open the page with every settings write answered here; returns the bodies it posts."""
    posts: list[dict] = []

    def answer(route):
        if route.request.method != "POST":
            route.continue_()
            return
        body = route.request.post_data_json
        posts.append(body)
        route.fulfill(json=preview if body.get("previewVoiceChanges") else {"success": True, "sessions_ended": 0})

    page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    page.route("**/api/config/core_api", answer)
    page.route("**/api/characters/clear_voice_ids", lambda route: (posts.append({"cleared_all": True}), route.abort()))
    page.goto(f"{running_server}/api_key")
    expect(page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    _open_screen(page, "key")
    page.wait_for_selector("#coreApiSelect option[value='free']", state="attached", timeout=10000)
    page.evaluate("""() => {
        document.getElementById('coreApiSelect').value = 'free';
        document.getElementById('assistApiSelect').value = 'free';
        document.getElementById('current-api-key').dataset.hasKey = 'true';
        window.ConnectivityManager = undefined;
    }""")
    return posts


def _saves(posts: list[dict]) -> list[dict]:
    return [body for body in posts if not body.get("previewVoiceChanges")]


@pytest.mark.frontend
def test_save_lists_the_characters_about_to_lose_their_voice(mock_page: Page, running_server: str):
    posts = _open_page_with_scripted_save(
        mock_page, running_server, {"success": True, "voices_affected": ["Mimi", "<b>Nana</b>"]},
    )
    modal = mock_page.locator("#warning-modal")

    mock_page.locator("#save-settings-btn").click()
    expect(modal).to_be_visible()
    assert mock_page.locator("#warning-modal-names li").all_text_contents() == ["Mimi", "<b>Nana</b>"]
    expect(mock_page.locator("#warning-modal-general")).to_be_hidden()
    assert _saves(posts) == []

    modal.get_by_role("button").first.click()
    expect(modal).to_be_hidden()
    assert _saves(posts) == []

    mock_page.locator("#save-settings-btn").click()
    expect(modal).to_be_visible()
    modal.get_by_role("button").last.click()
    expect(modal).to_be_hidden()
    mock_page.wait_for_function("() => !document.getElementById('main-content').inert")
    assert len(_saves(posts)) == 1


@pytest.mark.frontend
def test_save_that_affects_no_voice_asks_nothing(mock_page: Page, running_server: str):
    posts = _open_page_with_scripted_save(mock_page, running_server, {"success": True, "voices_affected": []})

    mock_page.evaluate("() => save_button_down({ preventDefault() {} })")

    expect(mock_page.locator("#warning-modal")).to_be_hidden()
    assert len(_saves(posts)) == 1
    assert "cleared_all" not in _saves(posts)[0]


@pytest.mark.frontend
def test_save_falls_back_to_the_general_warning_when_the_check_fails(mock_page: Page, running_server: str):
    posts = _open_page_with_scripted_save(mock_page, running_server, {"success": False, "error": "voice_preview_failed"})

    mock_page.locator("#save-settings-btn").click()

    expect(mock_page.locator("#warning-modal-general")).to_be_visible()
    expect(mock_page.locator("#warning-modal-affected")).to_be_hidden()
    assert _saves(posts) == []


@pytest.mark.frontend
def test_api_quick_start_restores_focus_to_its_button(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    _open_screen(mock_page, "key")

    # Was: focus parked on #plugin-api-settings-link. That link now sits on the advanced
    # screen, so park the focus on another control of the screen the button is on.
    other_control = mock_page.locator("#coreApiSelect-dropdown-trigger")
    trigger = mock_page.locator("#api-quick-start-button")
    dialog = mock_page.locator("#api-quick-start-dialog")
    other_control.focus()
    expect(other_control).to_be_focused()

    # Simulate activation in a browser that does not focus buttons on click.
    trigger.evaluate("button => button.click()")
    expect(dialog).to_be_visible()
    mock_page.keyboard.press("Escape")

    expect(dialog).to_be_hidden()
    expect(trigger).to_be_focused()


@pytest.mark.frontend
def test_api_help_tooltips_follow_neko_theme_and_fit_viewport(
    mock_page: Page, running_server: str
):
    """API explanations use the N.E.K.O card language in both themes."""
    mock_page.set_viewport_size({"width": 1280, "height": 720})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # Both help icons are on the provider-and-key screen.
    _open_screen(mock_page, "key")
    icon = mock_page.locator(".tooltip-icon").first
    tooltip = mock_page.locator(".tooltip-content").first
    icon.hover()
    expect(tooltip).to_be_visible()

    def tooltip_tokens():
        return _resolve_tokens(
            mock_page, ".tooltip-content",
            surface=("background-color", "var(--nk-surface-solid)"),
            edge=("border-left-color", "var(--nk-line-strong)"),
            ink=("color", "var(--nk-ink-2)"),
            title=("color", "var(--nk-ink)"),
            radius=("border-top-left-radius", "var(--nk-r-ctl)"),
        )

    light = tooltip.evaluate("""
        element => {
            const style = getComputedStyle(element);
            const decoration = getComputedStyle(element, '::before');
            const rect = element.getBoundingClientRect();
            return {
                backgroundImage: style.backgroundImage,
                backgroundColor: style.backgroundColor,
                borderLeftColor: style.borderLeftColor,
                borderLeftWidth: style.borderLeftWidth,
                color: style.color,
                radius: style.borderTopLeftRadius,
                decoration: decoration.content,
                left: rect.left,
                right: rect.right,
                width: rect.width,
            };
        }
    """)
    light_tokens = tooltip_tokens()
    # Was: a blue-white gradient card (linear-gradient background, 4px rgb(64, 197, 241) left
    # accent, rgb(54, 92, 112) text, 16px radius, a paw_ui.png ::before). The stellar sheet draws
    # it as a plain solid surface from the design tokens: no gradient, a hairline token edge,
    # token ink, the control radius, and no decorative pseudo-element.
    assert light["backgroundImage"] == "none"
    assert light["backgroundColor"] == light_tokens["surface"]
    assert light["borderLeftColor"] == light_tokens["edge"]
    assert light["borderLeftWidth"] == "1px"
    assert light["color"] == light_tokens["ink"]
    assert light["radius"] == light_tokens["radius"]
    assert light["radius"] not in ("", "0px")
    assert light["decoration"] == "none"
    # The tooltip no longer uses the paw picture, but the asset is still shipped (the memory
    # browser sheet references it), so the serving checks stay.
    paw_response = mock_page.request.get(f"{running_server}/static/icons/paw_ui.png")
    assert paw_response.ok
    assert paw_response.headers["content-type"].startswith("image/png")
    assert paw_response.body().startswith(b"\x89PNG\r\n\x1a\n")
    assert light["left"] >= 20
    assert light["right"] <= 1260
    assert light["width"] <= 1240

    mock_page.evaluate("document.documentElement.setAttribute('data-theme', 'dark')")
    dark = tooltip.evaluate("""
        element => {
            const style = getComputedStyle(element);
            const title = getComputedStyle(element.querySelector('strong'));
            return {
                backgroundImage: style.backgroundImage,
                backgroundColor: style.backgroundColor,
                color: style.color,
                titleColor: title.color,
            };
        }
    """)
    dark_tokens = tooltip_tokens()
    # Was: a dark gradient with rgb(217, 239, 248) text and an rgb(117, 220, 255) title. The dark
    # theme now comes from the same tokens resolving to other colours, not from per-theme rules.
    assert dark["backgroundImage"] == "none"
    assert dark["backgroundColor"] == dark_tokens["surface"]
    assert dark["color"] == dark_tokens["ink"]
    assert dark["titleColor"] == dark_tokens["title"]
    assert dark["backgroundColor"] != light["backgroundColor"]
    assert dark["color"] != light["color"]

    mock_page.set_viewport_size({"width": 390, "height": 720})
    icon.hover()
    narrow = tooltip.evaluate("""
        element => {
            const rect = element.getBoundingClientRect();
            return { left: rect.left, right: rect.right, width: rect.width };
        }
    """)
    assert narrow["left"] >= 20
    assert narrow["right"] <= 370
    assert narrow["width"] <= 350

    mock_page.evaluate("window.changeLanguage('es')")
    # Was: checked at 390x720. The stellar sheet sets this text smaller and in a wider column,
    # so at that height the Spanish explanation may fit on one side and never need to scroll.
    # A shorter window keeps the "neither side fits, scroll inside" path exercised.
    mock_page.set_viewport_size({"width": 390, "height": 420})
    # The resize can put the first bubble right under the pointer, where it stays open and covers
    # the second icon. Move away and let it close, as a person would, before going to the second one.
    mock_page.mouse.move(0, 0)
    expect(tooltip).to_be_hidden()
    assist_icon = mock_page.locator(".tooltip-icon").nth(1)
    assist_tooltip = mock_page.locator(".tooltip-content").nth(1)
    assist_icon.scroll_into_view_if_needed()
    assist_icon.hover()
    expect(assist_tooltip).to_be_visible()
    vertical = assist_tooltip.evaluate("""
        element => {
            const rect = element.getBoundingClientRect();
            const scrollRegion = element.querySelector('.tooltip-scroll-content') || element;
            return {
                top: rect.top,
                bottom: rect.bottom,
                overflowY: getComputedStyle(scrollRegion).overflowY,
                clientHeight: scrollRegion.clientHeight,
                scrollHeight: scrollRegion.scrollHeight,
            };
        }
    """)
    assert vertical["top"] >= 20
    assert vertical["bottom"] <= 400
    assert vertical["overflowY"] == "auto"
    assert vertical["scrollHeight"] > vertical["clientHeight"]

    assist_tooltip.hover()
    mock_page.wait_for_timeout(250)
    expect(assist_tooltip).to_be_visible()
    # The fade now lasts --nk-t-base (it was 300ms): let it finish before reading the opacity once.
    expect(assist_tooltip).to_have_css("opacity", "1")
    scroll_state = assist_tooltip.evaluate("""
        element => {
            const scrollRegion = element.querySelector('.tooltip-scroll-content');
            scrollRegion.scrollTop = scrollRegion.scrollHeight;
            return {
                opacity: getComputedStyle(element).opacity,
                pointerEvents: getComputedStyle(element).pointerEvents,
                scrollTop: scrollRegion.scrollTop,
            };
        }
    """)
    assert scroll_state["opacity"] == "1"
    assert scroll_state["pointerEvents"] == "auto"
    assert scroll_state["scrollTop"] > 0


@pytest.mark.frontend
def test_custom_model_headers_own_their_capsule_shape(mock_page: Page, running_server: str):
    """Collapsed custom-model headers must not borrow rounded corners from a wrapper."""
    mock_page.set_viewport_size({"width": 1280, "height": 1200})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # The per-feature model cards are on the advanced screen.
    _open_screen(mock_page, "advanced")

    styles = mock_page.evaluate("""
        () => {
            document.getElementById('custom-api-options').style.display = 'block';
            document.getElementById('custom-api-container').style.display = 'grid';
            const container = document.querySelector('.model-config-container');
            const header = container.querySelector(':scope > .model-header');

            return {
                containerBorderWidth: getComputedStyle(container).borderTopWidth,
                containerOverflow: getComputedStyle(container).overflow,
                headerBorderRadius: getComputedStyle(header).borderTopLeftRadius,
                headerOverflow: getComputedStyle(header).overflow,
                headerBoxSizing: getComputedStyle(header).boxSizing,
                containerWidth: Math.round(container.getBoundingClientRect().width),
                headerWidth: Math.round(header.getBoundingClientRect().width),
            };
        }
    """)

    header_tokens = _resolve_tokens(
        mock_page, ".model-config-container > .model-header",
        radius=("border-top-left-radius", "var(--nk-r-ctl)"),
    )
    # Was: a 999px capsule that clipped its own gradient (overflow: hidden). The stellar header
    # is a rounded row with the control radius and a flat token fill, so it has nothing to clip.
    # What the test protects is unchanged: the radius belongs to the header itself, and the
    # wrapper adds no border and clips nothing.
    assert header_tokens["radius"] not in ("", "0px")
    assert styles == {
        "containerBorderWidth": "0px",
        "containerOverflow": "visible",
        "headerBorderRadius": header_tokens["radius"],
        "headerOverflow": "visible",
        "headerBoxSizing": "border-box",
        "containerWidth": styles["headerWidth"],
        "headerWidth": styles["headerWidth"],
    }

    transition_overflow = mock_page.evaluate("""
        () => {
            toggleModelConfig('conversation');
            return getComputedStyle(
                document.getElementById('conversation-model-content')
            ).overflow;
        }
    """)
    assert transition_overflow == "hidden"
    mock_page.wait_for_timeout(350)

    expanded_styles = mock_page.evaluate("""
        () => {
            const content = document.getElementById('conversation-model-content');
            const style = getComputedStyle(content);

            return {
                borderWidth: style.borderTopWidth,
                borderBottomWidth: style.borderBottomWidth,
                borderRadius: style.borderTopLeftRadius,
                marginTop: style.marginTop,
                overflow: style.overflow,
            };
        }
    """)

    content_tokens = _resolve_tokens(
        mock_page, "#conversation-model-content",
        stroke=("border-top-width", "var(--nk-stroke)"),
        radius=("border-top-left-radius", "var(--nk-r-card)"),
    )
    # Was: a 3px accent on the top edge and a 24px radius. The stellar panel has one token
    # stroke on every side and the card radius.
    assert expanded_styles == {
        "borderWidth": content_tokens["stroke"],
        "borderBottomWidth": content_tokens["stroke"],
        "borderRadius": content_tokens["radius"],
        "marginTop": "8px",
        "overflow": "hidden",
    }

    mock_page.wait_for_selector(
        "#conversationModelProvider-menu "
        ".api-provider-dropdown-option[data-value='qwen']",
        state="attached",
        timeout=10000,
    )
    mock_page.evaluate("""
        () => {
            document.getElementById('custom-api-options').style.display = 'block';
            document.getElementById('custom-api-container').style.display = 'grid';
            document.getElementById('conversation-model-content')
                .closest('.model-config-container').style.display = 'block';
        }
    """)
    provider_trigger = mock_page.locator("#conversationModelProvider-dropdown-trigger")
    provider_menu = mock_page.locator("#conversationModelProvider-menu")
    provider_trigger.click()
    expect(provider_menu).to_be_visible()

    dropdown_geometry = mock_page.evaluate("""
        () => {
            const content = document.getElementById('conversation-model-content');
            const menu = document.getElementById('conversationModelProvider-menu');
            const contentRect = content.getBoundingClientRect();
            const menuRect = menu.getBoundingClientRect();
            const probeXs = [
                menuRect.left + (menuRect.width / 2),
                menuRect.right - 4,
            ];
            const exposedHeight = menuRect.bottom - contentRect.bottom;
            const probeY = contentRect.bottom + (Math.min(4, exposedHeight) / 2);
            const hits = exposedHeight > 0
                ? probeXs.map((probeX) => document.elementFromPoint(probeX, probeY))
                : [];

            return {
                contentBottom: contentRect.bottom,
                menuBottom: menuRect.bottom,
                contentOverflow: getComputedStyle(content).overflow,
                menuExtendsPastContent: exposedHeight > 0,
                exposedMenuCenterIsVisible: !!(hits[0] && menu.contains(hits[0])),
                exposedMenuRightEdgeIsVisible: !!(hits[1] && menu.contains(hits[1])),
            };
        }
    """)

    assert dropdown_geometry["contentOverflow"] == "visible"
    assert dropdown_geometry["menuExtendsPastContent"] is True
    assert dropdown_geometry["exposedMenuCenterIsVisible"] is True
    assert dropdown_geometry["exposedMenuRightEdgeIsVisible"] is True

    provider_trigger.click()
    expect(provider_menu).to_be_hidden()
    expect(mock_page.locator("#conversation-model-content")).to_have_css(
        "overflow", "hidden"
    )


@pytest.mark.frontend
def test_custom_model_grid_uses_two_columns_and_full_width_expansion(
    mock_page: Page, running_server: str
):
    """Cards follow the requested order and retain their paired two-column behavior."""
    mock_page.set_viewport_size({"width": 1280, "height": 1000})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # The per-feature model cards are on the advanced screen; everything below measures them.
    _open_screen(mock_page, "advanced")
    mock_page.evaluate("""() => {
        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        enableCustomApi.dispatchEvent(new Event('change', { bubbles: true }));
        document.getElementById('custom-api-options').style.display = 'block';
    }""")

    desktop = mock_page.evaluate("""() => {
        const grid = document.getElementById('custom-api-container');
        const cards = Array.from(grid.querySelectorAll(':scope > .model-config-container'));
        const rect = element => {
            const box = element.getBoundingClientRect();
            return {
                left: Math.round(box.left),
                top: Math.round(box.top),
                width: Math.round(box.width),
            };
        };

        return {
            display: getComputedStyle(grid).display,
            columns: getComputedStyle(grid).gridTemplateColumns.split(' ').length,
            grid: rect(grid),
            contentIds: cards.map(card => card.querySelector(':scope > .model-content')?.id),
            titleKeys: cards.map(card => card.querySelector(':scope > .model-header [data-i18n]')?.dataset.i18n),
            summaryTypes: Array.from(document.querySelectorAll(
                '#customApiSummaryLights .connectivity-summary-light'
            )).map(light => light.dataset.modelType),
            rowPairs: { ...MODEL_CONFIG_ROW_PAIRS },
            conversation: rect(cards[0]),
            memory: rect(cards[1]),
            recognition: rect(cards[2]),
            decision: rect(cards[3]),
            omni: rect(cards[4]),
            tts: rect(cards[5]),
            asr: rect(cards[6]),
            agentAdvanced: rect(cards[7]),
            agent: rect(cards[8]),
            agentSmall: rect(cards[9]),
            game: rect(cards[10]),
            image: rect(cards[11]),
            cardCount: cards.length,
        };
    }""")

    assert desktop["display"] == "grid"
    assert desktop["columns"] == 2
    assert desktop["contentIds"] == [
        "conversation-model-content",
        "memory-model-content",
        "recognition-model-content",
        "decision-model-content",
        "omni-model-content",
        "tts-model-content",
        "asr-model-content",
        "agent-advanced-model-content",
        "agent-model-content",
        "agent-small-model-content",
        "game-model-content",
        "image-model-content",
    ]
    assert desktop["titleKeys"] == [
        "api.conversationModelConfig",
        "api.summaryModelConfig",
        "api.emotionModelConfig",
        "api.decisionModelConfig",
        "api.realtimeModelConfig",
        "api.ttsModelConfig",
        "api.asrModelConfig",
        "api.agentAdvancedApiConfigTitle",
        "api.agentApiConfigTitle",
        "api.agentSmallApiConfigTitle",
        "api.gameModelsConfig",
        "api.imageModelConfig",
    ]
    assert desktop["summaryTypes"] == [
        "conversation",
        "memory",
        "recognition",
        "omni",
        "agent",
        "agentAdvanced",
        "agentSmall",
        "tts",
        "gameMain",
        "gameSummary",
        "gameRecognition",
        "decision",
    ]
    assert desktop["rowPairs"] == {
        "conversation": "memory",
        "memory": "conversation",
        "recognition": "decision",
        "decision": "recognition",
        "omni": "tts",
        "tts": "omni",
        "asr": "agent-advanced",
        "agent-advanced": "asr",
        "agent": "agent-small",
        "agent-small": "agent",
        "game": "image",
        "image": "game",
    }
    assert desktop["conversation"]["top"] == desktop["memory"]["top"]
    assert desktop["conversation"]["left"] < desktop["memory"]["left"]
    assert abs(desktop["conversation"]["width"] - desktop["memory"]["width"]) <= 1
    assert desktop["recognition"]["top"] == desktop["decision"]["top"]
    assert desktop["recognition"]["left"] < desktop["decision"]["left"]
    assert abs(desktop["recognition"]["width"] - desktop["decision"]["width"]) <= 1
    assert desktop["omni"]["top"] == desktop["tts"]["top"]
    # Speech recognition follows realtime voice and TTS, on the row below them.
    assert desktop["asr"]["top"] > desktop["omni"]["top"]
    assert desktop["asr"]["top"] == desktop["agentAdvanced"]["top"]
    assert desktop["asr"]["left"] < desktop["agentAdvanced"]["left"]
    assert desktop["agent"]["top"] > desktop["asr"]["top"]
    assert desktop["agent"]["top"] == desktop["agentSmall"]["top"]
    assert desktop["agent"]["left"] < desktop["agentSmall"]["left"]
    assert desktop["game"]["top"] > desktop["agent"]["top"]
    assert desktop["game"]["top"] == desktop["image"]["top"]
    assert desktop["game"]["left"] < desktop["image"]["left"]
    # The retired vision slot has no card any more (stored settings are kept); the
    # minigame recognition slot lives inside the minigame card.
    assert desktop["cardCount"] == 12

    mock_page.evaluate("toggleModelConfig('conversation')")
    mock_page.wait_for_timeout(350)

    expanded = mock_page.evaluate("""() => {
        const grid = document.getElementById('custom-api-container').getBoundingClientRect();
        const content = document.getElementById('conversation-model-content');
        const card = content.closest('.model-config-container').getBoundingClientRect();
        const partner = document.getElementById('memory-model-content')
            .closest('.model-config-container').getBoundingClientRect();
        const contentRect = content.getBoundingClientRect();
        const header = content.previousElementSibling;
        const partnerHeader = document.getElementById('memory-model-content').previousElementSibling;
        const unpairedHeader = document.getElementById('recognition-model-content').previousElementSibling;
        const headerStyle = getComputedStyle(header);
        return {
            cardWidth: Math.round(card.width),
            gridWidth: Math.round(grid.width),
            contentLeft: Math.round(contentRect.left),
            contentWidth: Math.round(contentRect.width),
            gridLeft: Math.round(grid.left),
            cardTop: Math.round(card.top),
            partnerTop: Math.round(partner.top),
            labelCount: content.querySelectorAll(':scope > .model-content-label').length,
            headerExpanded: header?.getAttribute('aria-expanded'),
            headerShadow: headerStyle.boxShadow,
            headerOpacity: headerStyle.opacity,
            headerTransform: headerStyle.transform,
            headerBackground: headerStyle.backgroundImage,
            partnerOpacity: getComputedStyle(partnerHeader).opacity,
            unpairedOpacity: getComputedStyle(unpairedHeader).opacity,
            contentBorderTopWidth: getComputedStyle(content).borderTopWidth,
            contentBorderTopColor: getComputedStyle(content).borderTopColor,
        };
    }""")

    selected_tokens = _resolve_tokens(
        mock_page, "#conversation-model-content",
        primary=("border-top-color", "var(--nk-primary)"),
        primary_soft=("background-color", "var(--nk-primary-soft)"),
        stroke=("border-top-width", "var(--nk-stroke)"),
        line=("border-top-color", "var(--nk-line)"),
    )
    assert abs(expanded["cardWidth"] - desktop["conversation"]["width"]) <= 1
    assert abs(expanded["contentWidth"] - expanded["gridWidth"]) <= 1
    assert abs(expanded["contentLeft"] - expanded["gridLeft"]) <= 1
    assert expanded["cardTop"] == expanded["partnerTop"]
    assert expanded["labelCount"] == 0
    assert expanded["headerExpanded"] == "true"
    assert expanded["headerShadow"] != "none"
    assert expanded["headerOpacity"] == "1"
    # Was: the open header lifted (a transform) and kept a brighter gradient. The stellar
    # treatment does not move anything: the open header takes the primary edge, the soft
    # primary fill and a soft ring (the box-shadow checked above). Both colours fade in over
    # --nk-t-base, so poll for them instead of reading once.
    assert expanded["headerTransform"] == "none"
    assert expanded["headerBackground"] == "none"
    conversation_header = mock_page.locator(
        ".model-config-container:has(> #conversation-model-content) > .model-header"
    )
    expect(conversation_header).to_have_css("border-top-color", selected_tokens["primary"])
    expect(conversation_header).to_have_css("background-color", selected_tokens["primary_soft"])
    assert float(expanded["partnerOpacity"]) < 1
    assert expanded["unpairedOpacity"] == "1"
    # Was: a 3px rgb(64, 197, 241) accent on the top edge of the open panel. The stellar panel
    # has one token stroke in the line colour on every side.
    assert expanded["contentBorderTopWidth"] == selected_tokens["stroke"]
    assert expanded["contentBorderTopColor"] == selected_tokens["line"]

    mock_page.evaluate("""() => {
        toggleModelConfig('conversation');
        toggleModelConfig('memory');
    }""")
    mock_page.wait_for_timeout(650)

    right_expanded = mock_page.evaluate("""() => {
        const grid = document.getElementById('custom-api-container').getBoundingClientRect();
        const content = document.getElementById('memory-model-content').getBoundingClientRect();
        return {
            gridLeft: Math.round(grid.left),
            gridWidth: Math.round(grid.width),
            contentLeft: Math.round(content.left),
            contentWidth: Math.round(content.width),
        };
    }""")

    assert abs(right_expanded["contentLeft"] - right_expanded["gridLeft"]) <= 1
    assert abs(right_expanded["contentWidth"] - right_expanded["gridWidth"]) <= 1

    mock_page.evaluate("toggleModelConfig('conversation')")
    mock_page.wait_for_timeout(350)
    paired_expansion = mock_page.evaluate("""() => {
        const left = document.getElementById('conversation-model-content').getBoundingClientRect();
        const right = document.getElementById('memory-model-content').getBoundingClientRect();
        return {
            leftWidth: Math.round(left.width),
            leftRight: Math.round(left.right),
            rightLeft: Math.round(right.left),
            rightWidth: Math.round(right.width),
        };
    }""")

    assert abs(paired_expansion["leftWidth"] - desktop["conversation"]["width"]) <= 1
    assert abs(paired_expansion["rightWidth"] - desktop["memory"]["width"]) <= 1
    assert paired_expansion["leftRight"] < paired_expansion["rightLeft"]

    mock_page.evaluate("toggleModelConfig('conversation')")
    mock_page.wait_for_timeout(80)
    collapsing_pair = mock_page.evaluate("""() => {
        const left = document.getElementById('conversation-model-content');
        const right = document.getElementById('memory-model-content');
        const leftRect = left.getBoundingClientRect();
        const rightRect = right.getBoundingClientRect();
        return {
            leftHeight: Math.round(leftRect.height),
            leftRight: Math.round(leftRect.right),
            rightLeft: Math.round(rightRect.left),
            isCollapsing: left.classList.contains('is-collapsing'),
            rightWidth: Math.round(rightRect.width),
        };
    }""")

    assert collapsing_pair["leftHeight"] > 0
    assert collapsing_pair["isCollapsing"] is True
    assert collapsing_pair["leftRight"] < collapsing_pair["rightLeft"]
    assert abs(collapsing_pair["rightWidth"] - desktop["memory"]["width"]) <= 1

    mock_page.wait_for_timeout(600)
    settled_pair = mock_page.evaluate("""() => {
        const grid = document.getElementById('custom-api-container').getBoundingClientRect();
        const left = document.getElementById('conversation-model-content');
        const right = document.getElementById('memory-model-content');
        const rightRect = right.getBoundingClientRect();
        return {
            gridLeft: Math.round(grid.left),
            gridWidth: Math.round(grid.width),
            leftHeight: Math.round(left.getBoundingClientRect().height),
            isCollapsing: left.classList.contains('is-collapsing'),
            isReflowing: right.classList.contains('is-reflowing'),
            rightLeft: Math.round(rightRect.left),
            rightWidth: Math.round(rightRect.width),
        };
    }""")

    assert settled_pair["leftHeight"] == 0
    assert settled_pair["isCollapsing"] is False
    assert settled_pair["isReflowing"] is False
    assert abs(settled_pair["rightLeft"] - settled_pair["gridLeft"]) <= 1
    assert abs(settled_pair["rightWidth"] - settled_pair["gridWidth"]) <= 1

    mock_page.set_viewport_size({"width": 760, "height": 1000})
    mobile = mock_page.evaluate("""() => {
        const grid = document.getElementById('custom-api-container');
        const cards = Array.from(grid.querySelectorAll(':scope > .model-config-container'));
        const first = cards[0].getBoundingClientRect();
        const second = cards[1].getBoundingClientRect();
        return {
            columns: getComputedStyle(grid).gridTemplateColumns.split(' ').length,
            gridWidth: Math.round(grid.getBoundingClientRect().width),
            firstWidth: Math.round(first.width),
            firstTop: Math.round(first.top),
            secondTop: Math.round(second.top),
        };
    }""")

    assert mobile["columns"] == 1
    assert abs(mobile["firstWidth"] - mobile["gridWidth"]) <= 1
    assert mobile["secondTop"] > mobile["firstTop"]


@pytest.mark.frontend
def test_nested_game_headers_skip_top_level_active_highlight(
    mock_page: Page, running_server: str
):
    """Nested mini-game panels should not inherit the top-level selected treatment."""
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # The per-feature model cards are on the advanced screen.
    _open_screen(mock_page, "advanced")
    mock_page.evaluate("""() => {
        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        enableCustomApi.dispatchEvent(new Event('change', { bubbles: true }));
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('game');
        toggleModelConfig('game-main');
    }""")
    mock_page.wait_for_timeout(350)

    styles = mock_page.evaluate("""() => {
        const topLevel = document.getElementById('game-model-content').previousElementSibling;
        const nested = document.getElementById('game-main-model-content').previousElementSibling;
        const topLevelStyle = getComputedStyle(topLevel);
        const nestedStyle = getComputedStyle(nested);
        return {
            topLevelShadow: topLevelStyle.boxShadow,
            nestedShadow: nestedStyle.boxShadow,
            nestedTransform: nestedStyle.transform,
        };
    }""")

    assert styles["topLevelShadow"] != "none"
    assert styles["nestedShadow"] == "none"
    assert styles["nestedTransform"] == "none"


@pytest.mark.frontend
def test_key_book_shortcut_centers_and_selects_provider_input(
    mock_page: Page, running_server: str
):
    """The shortcut should center, focus, and select the matching provider key field."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # The model card holding the shortcut and the key book it jumps to are both on the advanced screen.
    _open_screen(mock_page, "advanced")
    mock_page.wait_for_selector(
        "#conversationModelProvider option[value='qwen']", state="attached", timeout=10000
    )
    mock_page.wait_for_selector("#keyBookInput_qwen", state="attached", timeout=10000)

    mock_page.evaluate("""() => {
        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        toggleCustomApi();
        document.getElementById('custom-api-options').style.display = 'block';

        const provider = document.getElementById('conversationModelProvider');
        provider.value = 'qwen';
        onCustomModelProviderChange('conversation');
        toggleModelConfig('conversation');

        setMaskedInput(document.getElementById('keyBookInput_qwen'), 'sk-qwen-shortcut-test');
        window.__keyBookScrollTarget = '';
        window.__keyBookScrollOptions = null;
        Element.prototype.scrollIntoView = function (options) {
            window.__keyBookScrollTarget = this.querySelector('input')?.id || this.id;
            window.__keyBookScrollOptions = options;
        };
    }""")
    mock_page.wait_for_timeout(350)

    shortcut = mock_page.locator("#conversation-model-content .key-book-shortcut")
    expect(shortcut).to_have_count(1)
    expect(shortcut).to_have_attribute("data-provider-key", "qwen")
    shortcut.click()

    state = mock_page.evaluate("""() => {
        const input = document.getElementById('keyBookInput_qwen');
        return {
            optionsDisplay: document.getElementById('key-book-options').style.display,
            toggleExpanded: document.getElementById('key-book-toggle-btn').classList.contains('rotated'),
            scrollTarget: window.__keyBookScrollTarget,
            scrollBlock: window.__keyBookScrollOptions?.block,
            activeId: document.activeElement?.id,
            value: input.value,
            selectionStart: input.selectionStart,
            selectionEnd: input.selectionEnd,
        };
    }""")

    assert state == {
        "optionsDisplay": "block",
        "toggleExpanded": True,
        "scrollTarget": "keyBookInput_qwen",
        "scrollBlock": "center",
        "activeId": "keyBookInput_qwen",
        "value": "sk-qwen-shortcut-test",
        "selectionStart": 0,
        "selectionEnd": len("sk-qwen-shortcut-test"),
    }


@pytest.mark.frontend
def test_realtime_key_book_shortcut_stays_in_api_key_row(
    mock_page: Page, running_server: str
):
    """Realtime fields keep their localized label and aligned key-book shortcut."""
    mock_page.set_viewport_size({"width": 1280, "height": 1000})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # The alignment below is measured, so the card has to be on screen: advanced.
    _open_screen(mock_page, "advanced")
    mock_page.evaluate("""() => {
        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        enableCustomApi.dispatchEvent(new Event('change', { bubbles: true }));
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('omni');
    }""")
    mock_page.wait_for_timeout(350)

    state = mock_page.evaluate("""() => {
        const input = document.getElementById('omniModelApiKey');
        const row = input.parentElement;
        const shortcut = document.querySelector(
            '#omni-model-content .key-book-shortcut'
        );
        const inputBox = input.getBoundingClientRect();
        const shortcutBox = shortcut.getBoundingClientRect();

        return {
            rowClass: row.className,
            shortcutSharesRow: shortcut.parentElement === row,
            inputCenter: Math.round(inputBox.top + inputBox.height / 2),
            shortcutCenter: Math.round(shortcutBox.top + shortcutBox.height / 2),
            urlLabelKey: document.querySelector(
                'label[for="omniModelUrl"] [data-i18n]'
            )?.dataset.i18n,
        };
    }""")

    assert state["rowClass"] == "connectivity-input-row"
    assert state["shortcutSharesRow"] is True
    assert abs(state["inputCenter"] - state["shortcutCenter"]) <= 1
    assert state["urlLabelKey"] == "api.apiUrl"


@pytest.mark.frontend
def test_key_book_shortcut_targets_active_mimo_token_plan_key(
    mock_page: Page, running_server: str
):
    """Follow-assist shortcuts must target the Token Plan key while that mode is active."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    # The model card holding the shortcut is on the advanced screen. Its target, the Token Plan
    # key box, is on the provider-and-key screen: the page has to bring that screen up for the
    # focus and selection asserted below to land.
    _open_screen(mock_page, "advanced")
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached")
    mock_page.wait_for_selector(
        "#conversationModelProvider option[value='follow_assist']", state="attached"
    )

    mock_page.evaluate("""() => {
        const assistProvider = document.getElementById('assistApiSelect');
        assistProvider.value = 'mimo';
        assistProvider.dispatchEvent(new Event('change', { bubbles: true }));

        const tokenPlanToggle = document.getElementById('useMimoTokenPlan');
        tokenPlanToggle.checked = true;
        tokenPlanToggle.dispatchEvent(new Event('change', { bubbles: true }));
        setMaskedInput(
            document.getElementById('mimoTokenPlanKeyInput'),
            'tp-shortcut-test'
        );

        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        toggleCustomApi();
        document.getElementById('custom-api-options').style.display = 'block';

        const provider = document.getElementById('conversationModelProvider');
        provider.value = 'follow_assist';
        onCustomModelProviderChange('conversation');
        toggleModelConfig('conversation');

        window.__keyBookScrollTarget = '';
        window.__keyBookScrollOptions = null;
        Element.prototype.scrollIntoView = function (options) {
            window.__keyBookScrollTarget = this.querySelector('input')?.id || this.id;
            window.__keyBookScrollOptions = options;
        };
    }""")
    mock_page.wait_for_timeout(350)

    shortcut = mock_page.locator("#conversation-model-content .key-book-shortcut")
    expect(shortcut).to_have_count(1)
    expect(shortcut).to_have_attribute("data-provider-key", "mimo_token_plan")
    shortcut.click()

    state = mock_page.evaluate("""() => {
        const input = document.getElementById('mimoTokenPlanKeyInput');
        return {
            scrollTarget: window.__keyBookScrollTarget,
            scrollBlock: window.__keyBookScrollOptions?.block,
            activeId: document.activeElement?.id,
            value: input.value,
            selectionStart: input.selectionStart,
            selectionEnd: input.selectionEnd,
        };
    }""")

    assert state == {
        "scrollTarget": "mimoTokenPlanKeyInput",
        "scrollBlock": "center",
        "activeId": "mimoTokenPlanKeyInput",
        "value": "tp-shortcut-test",
        "selectionStart": 0,
        "selectionEnd": len("tp-shortcut-test"),
    }


@pytest.mark.frontend
def test_tts_voice_id_not_rewritten_when_gptsovits_disabled(mock_page: Page, running_server: str):
    """Ordinary HTTP TTS configuration must not become a placeholder string when GPT-SoVITS is disabled."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    url = f"{running_server}/api_key"
    mock_page.goto(url)

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)

    mock_page.evaluate("""
        () => {
            const enableCustomApi = document.getElementById('enableCustomApi');
            enableCustomApi.checked = true;
            toggleCustomApi();

            const ttsContent = document.getElementById('tts-model-content');
            if (ttsContent && !ttsContent.classList.contains('expanded')) {
                toggleModelConfig('tts');
            }

            const provider = document.getElementById('ttsModelProvider');
            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            document.getElementById('ttsModelUrl').value = 'https://example.com/v1/audio/speech';
            document.getElementById('ttsModelId').value = 'tts-1';
            document.getElementById('ttsVoiceId').value = 'alloy';
        }
    """)

    # After moving GSV enablement into ttsModelProvider, it is enabled exactly when gptsovits is selected;
    # custom is selected here, so it is disabled (the separate #gptsovitsEnabled switch was removed).
    assert mock_page.evaluate("document.getElementById('ttsModelProvider').value") == "custom"

    payload = mock_page.evaluate("""
        async () => {
            window.__capturedSavePayload = null;
            window.saveApiKey = async (params) => {
                window.__capturedSavePayload = JSON.parse(JSON.stringify(params));
            };

            const currentApiKeyDiv = document.getElementById('current-api-key');
            if (currentApiKeyDiv) {
                currentApiKeyDiv.dataset.hasKey = 'false';
            }

            await save_button_down({ preventDefault() {} });
            return window.__capturedSavePayload;
        }
    """)

    assert payload["enableCustomApi"] is True
    # gptsovitsEnabled is retired and no longer sent on save; ttsModelProvider expresses enablement, custom here rather than GSV.
    assert "gptsovitsEnabled" not in payload
    assert payload["ttsModelProvider"] == "custom"
    assert payload["ttsModelUrl"] == "https://example.com/v1/audio/speech"
    assert payload["ttsModelId"] == "tts-1"
    assert payload["ttsVoiceId"] == "alloy"
    assert not payload["ttsVoiceId"].startswith("__gptsovits_disabled__|")


@pytest.mark.frontend
def test_assist_free_disables_assist_api_key_input(mock_page: Page, running_server: str):
    """Selecting free auxiliary API should disable the auxiliary API key input."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    url = f"{running_server}/api_key"
    mock_page.goto(url)

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    mock_page.wait_for_selector("#coreApiSelect option[value='free']", state="attached", timeout=10000)
    mock_page.wait_for_selector("#assistApiSelect option[value='free']", state="attached", timeout=10000)
    mock_page.wait_for_selector("#assistApiSelect option[value='qwen']", state="attached", timeout=10000)

    # Both provider dropdowns are on the provider-and-key screen.
    _open_screen(mock_page, "key")
    mock_page.select_option("#coreApiSelect", "free")
    mock_page.select_option("#assistApiSelect", "free")

    expect(mock_page.locator("#assistApiKeyInput")).to_be_disabled(timeout=5000)
    assert mock_page.evaluate(
        "isFreeVersionText(getRealKey(document.getElementById('assistApiKeyInput')))"
    ) is True

    mock_page.select_option("#assistApiSelect", "qwen")

    expect(mock_page.locator("#assistApiKeyInput")).to_be_enabled(timeout=5000)
    assert mock_page.evaluate(
        "isFreeVersionText(getRealKey(document.getElementById('assistApiKeyInput')))"
    ) is False


@pytest.mark.frontend
def test_custom_api_close_preserves_assist_provider(mock_page: Page, running_server: str):
    """Toggling custom API on/off must not rewrite the user's chosen (non-free) assist provider."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    url = f"{running_server}/api_key"
    mock_page.goto(url)

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    mock_page.wait_for_selector("#coreApiSelect option[value='qwen']", state="attached", timeout=10000)
    mock_page.wait_for_selector("#assistApiSelect option[value='free']", state="attached", timeout=10000)
    mock_page.wait_for_selector("#assistApiSelect option[value='qwen']", state="attached", timeout=10000)

    alternate_assist = mock_page.evaluate("""
        () => {
            const options = Array.from(document.querySelectorAll('#assistApiSelect option'));
            const option = options.find(opt => opt.value && opt.value !== 'free' && opt.value !== 'qwen' && !opt.disabled);
            return option ? option.value : '';
        }
    """)
    if not alternate_assist:
        pytest.skip("No alternate non-free assist provider is available")

    result = mock_page.evaluate("""
        (alternateAssist) => {
            const core = document.getElementById('coreApiSelect');
            const assist = document.getElementById('assistApiSelect');
            const enableCustomApi = document.getElementById('enableCustomApi');

            core.value = 'qwen';
            assist.value = alternateAssist;
            updateAssistApiRecommendation();

            enableCustomApi.checked = true;
            toggleCustomApi();
            const afterOpen = assist.value;

            enableCustomApi.checked = false;
            toggleCustomApi();
            const afterClose = assist.value;

            return { afterOpen, afterClose };
        }
    """, alternate_assist)

    assert result["afterOpen"] == alternate_assist
    assert result["afterClose"] == alternate_assist


@pytest.mark.frontend
def test_free_assist_with_paid_core_is_preserved(mock_page: Page, running_server: str):
    """assist=free with a paid core is a valid combination: neither the recommendation
    logic nor the custom API toggle may move it away; the free option must stay enabled
    and the assist key input must be locked with the free-version text."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    url = f"{running_server}/api_key"
    mock_page.goto(url)

    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=10000)
    mock_page.wait_for_selector("#coreApiSelect option[value='qwen']", state="attached", timeout=10000)
    mock_page.wait_for_selector("#assistApiSelect option[value='free']", state="attached", timeout=10000)
    mock_page.wait_for_selector("#assistApiSelect option[value='qwen']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        () => {
            const core = document.getElementById('coreApiSelect');
            const assist = document.getElementById('assistApiSelect');
            const enableCustomApi = document.getElementById('enableCustomApi');

            core.value = 'qwen';
            core.dispatchEvent(new Event('change', { bubbles: true }));
            assist.value = 'free';
            assist.dispatchEvent(new Event('change', { bubbles: true }));
            const afterExplicitSelect = assist.value;
            const freeOption = assist.querySelector('option[value="free"]');
            const freeOptionDisabled = freeOption ? freeOption.disabled : null;

            enableCustomApi.checked = true;
            toggleCustomApi();
            const afterOpen = assist.value;

            enableCustomApi.checked = false;
            toggleCustomApi();
            const afterClose = assist.value;

            const assistKeyInput = document.getElementById('assistApiKeyInput');
            return {
                afterExplicitSelect, afterOpen, afterClose, freeOptionDisabled,
                assistKeyDisabled: assistKeyInput.disabled,
                assistKeyIsFreeText: isFreeVersionText(getRealKey(assistKeyInput)),
            };
        }
    """)

    assert result["afterExplicitSelect"] == "free"
    assert result["afterOpen"] == "free"
    assert result["afterClose"] == "free"
    assert result["freeOptionDisabled"] is False
    assert result["assistKeyDisabled"] is True
    assert result["assistKeyIsFreeText"] is True


@pytest.mark.frontend
def test_paid_core_key_not_overwritten_by_free_assist_on_save(mock_page: Page, running_server: str):
    """Saving core=qwen + assist=free: the paid core still requires a key (assist=free
    must not waive the check), and coreApiKey persists the real key, not free-access."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    url = f"{running_server}/api_key"
    mock_page.goto(url)
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)

    # Establish a clean baseline: free-service configuration plus cleared qwen auxiliary key, isolating residual session-server state.
    baseline = mock_page.evaluate("""
        async () => {
            const cfg = await (await fetch('/api/config/page_config', { cache: 'no-store' })).json();
            const r = await fetch('/api/config/core_api', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': cfg.autostart_csrf_token || '',
                },
                body: JSON.stringify({
                    coreApiKey: 'free-access', coreApi: 'free',
                    assistApi: 'free', assistApiKeyQwen: '', enableCustomApi: false,
                }),
            });
            return await r.json();
        }
    """)
    assert baseline.get("success"), f"建立免费版基线失败: {baseline}"

    mock_page.reload()
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    # The key box filled further down is on the provider-and-key screen.
    _open_screen(mock_page, "key")
    mock_page.wait_for_selector("#coreApiSelect option[value='qwen']", state="attached", timeout=10000)
    expect(mock_page.locator("#coreApiSelect")).to_have_value("free", timeout=5000)

    # Switch core to paid while assist remains free.
    mock_page.evaluate("""
        () => {
            const core = document.getElementById('coreApiSelect');
            core.value = 'qwen';
            core.dispatchEvent(new Event('change', { bubbles: true }));
        }
    """)
    expect(mock_page.locator("#assistApiSelect")).to_have_value("free", timeout=5000)

    # Block saving an empty key: assist=free does not exempt paid core's key requirement.
    blocked = mock_page.evaluate("""
        async () => {
            window.__captured = null;
            window.saveApiKey = async (p) => { window.__captured = JSON.parse(JSON.stringify(p)); };
            const div = document.getElementById('current-api-key');
            if (div) div.dataset.hasKey = 'false';
            await save_button_down({ preventDefault() {} });
            return window.__captured === null;
        }
    """)
    assert blocked, "付费 core 空 Key 被 assist=free 放行保存了"

    # Save with a real key: coreApiKey must remain that key, never be replaced with free-access.
    test_key = "sk-test-paid-core-with-free-assist"
    mock_page.fill("#apiKeyInput", test_key)
    payload = mock_page.evaluate("""
        async () => {
            window.__captured = null;
            window.saveApiKey = async (p) => { window.__captured = JSON.parse(JSON.stringify(p)); };
            const div = document.getElementById('current-api-key');
            if (div) div.dataset.hasKey = 'false';
            await save_button_down({ preventDefault() {} });
            return window.__captured;
        }
    """)
    assert payload is not None, "填好 Key 的正常保存不应被拦截"
    assert payload["coreApi"] == "qwen"
    assert payload["assistApi"] == "free"
    assert payload["apiKey"] == test_key, f"付费 core Key 被改写: {payload['apiKey']!r}"


@pytest.mark.frontend
def test_mimo_token_plan_locks_regular_mimo_key(mock_page: Page, running_server: str):
    """MiMo Token Plan is a MiMo-only mode and must not overwrite the normal MiMo key."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        async () => {
            const core = document.getElementById('coreApiSelect');
            core.value = 'qwen';
            core.dispatchEvent(new Event('change', { bubbles: true }));
            setMaskedInput(document.getElementById('apiKeyInput'), 'sk-core-test');

            syncKeyToBook('mimo', 'sk-regular-mimo');
            const assist = document.getElementById('assistApiSelect');
            assist.value = 'mimo';
            assist.dispatchEvent(new Event('change', { bubbles: true }));

            const tokenToggle = document.getElementById('useMimoTokenPlan');
            tokenToggle.checked = true;
            tokenToggle.dispatchEvent(new Event('change', { bubbles: true }));
            const tokenInput = document.getElementById('mimoTokenPlanKeyInput');
            setMaskedInput(tokenInput, 'tp-token-plan-key');

            window.__captured = null;
            window.saveApiKey = async (p) => { window.__captured = JSON.parse(JSON.stringify(p)); };
            const div = document.getElementById('current-api-key');
            if (div) div.dataset.hasKey = 'false';
            await save_button_down({ preventDefault() {} });
            const payload = window.__captured;

            const resolved = ConnectivityManager.resolveEffectiveKey({ type: 'assist' });
            return {
                payload,
                assistDisabled: document.getElementById('assistApiKeyInput').disabled,
                tokenRowVisible: document.getElementById('mimoTokenPlanKeyRow').style.display !== 'none',
                resolved,
            };
        }
    """)

    payload = result["payload"]
    assert payload["assistApi"] == "mimo"
    assert payload["useMimoTokenPlan"] is True
    assert payload["assistApiKeyMimo"] == "sk-regular-mimo"
    assert payload["assistApiKeyMimoTokenPlan"] == "tp-token-plan-key"
    assert result["assistDisabled"] is True
    assert result["tokenRowVisible"] is True
    assert result["resolved"]["providerKey"] == "mimo"
    assert result["resolved"]["key"] == "tp-token-plan-key"
    assert "token-plan-cn.xiaomimimo.com" in result["resolved"]["url"]


@pytest.mark.frontend
def test_mimo_token_plan_toggle_wraps_below_assist_provider(mock_page: Page, running_server: str):
    """The Assist API provider dropdown should keep the Core API width when MiMo controls appear."""
    mock_page.set_viewport_size({"width": 1280, "height": 900})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached", timeout=10000)

    _open_screen(mock_page, "key")
    mock_page.select_option("#assistApiSelect", "mimo")
    expect(mock_page.locator("#mimoTokenPlanToggleRow")).to_be_visible(timeout=5000)

    metrics = mock_page.evaluate("""
        () => {
            const getRect = (selector) => {
                const el = document.querySelector(selector);
                const rect = el.getBoundingClientRect();
                return {
                    top: rect.top,
                    bottom: rect.bottom,
                    width: rect.width,
                };
            };

            return {
                core: getRect("#coreApiSelect-dropdown-trigger"),
                assist: getRect("#assistApiSelect-dropdown-trigger"),
                row: getRect(".mimo-assist-select-row"),
                toggle: getRect("#mimoTokenPlanToggleRow"),
            };
        }
    """)

    assert abs(metrics["assist"]["width"] - metrics["core"]["width"]) <= 1
    # Was: assist width <= 600 (both dropdowns were capped at 600px on the single-column page).
    # The stellar sheet lets them span their card, so the cap became "fills its own row".
    assert metrics["assist"]["width"] > 0
    assert abs(metrics["assist"]["width"] - metrics["row"]["width"]) <= 1
    assert metrics["row"]["width"] <= metrics["core"]["width"] + 1
    assert metrics["toggle"]["top"] >= metrics["assist"]["bottom"] - 1


@pytest.mark.frontend
def test_mimo_token_plan_keeps_settings_scroll_container_stable(mock_page: Page, running_server: str):
    """Expanding Token Plan at the bottom should not leave the page at the old scroll limit."""
    # Was: 1816x1376, where the old single long page still had to scroll. The provider-and-key
    # screen holds only the two provider blocks, so it needs a short window to overflow.
    mock_page.set_viewport_size({"width": 1280, "height": 700})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached", timeout=10000)

    _open_screen(mock_page, "key")
    mock_page.select_option("#assistApiSelect", "mimo")
    expect(mock_page.locator("#mimoTokenPlanToggleRow")).to_be_visible(timeout=5000)

    metrics = mock_page.evaluate("""
        async () => {
            const content = document.querySelector('.container-content');
            content.scrollTop = content.scrollHeight;
            await new Promise(resolve => requestAnimationFrame(resolve));

            const toggle = document.getElementById('useMimoTokenPlan');
            const beforeMaxScroll = content.scrollHeight - content.clientHeight;
            const beforeScrollTop = content.scrollTop;
            toggle.checked = true;
            toggle.dispatchEvent(new Event('change', { bubbles: true }));
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));

            const rect = content.getBoundingClientRect();
            const saveBarRect = document.querySelector('.save-button-box').getBoundingClientRect();
            const keyRow = document.getElementById('mimoTokenPlanKeyRow');
            const keyRowRect = keyRow.getBoundingClientRect();
            const afterMaxScroll = content.scrollHeight - content.clientHeight;
            return {
                beforeMaxScroll,
                beforeScrollTop,
                afterMaxScroll,
                afterScrollTop: content.scrollTop,
                contentTop: rect.top,
                contentBottom: rect.bottom,
                saveBarTop: saveBarRect.top,
                saveBarBottom: saveBarRect.bottom,
                documentScrollHeight: document.documentElement.scrollHeight,
                viewportHeight: window.innerHeight,
                keyRowTop: keyRowRect.top,
                keyRowBottom: keyRowRect.bottom,
                keyRowDisplay: getComputedStyle(keyRow).display,
            };
        }
    """)

    # Precondition: content must require scrolling at this viewport, or before/after both equal 0 and the assertion is meaningless.
    assert metrics["beforeMaxScroll"] > 0
    assert abs(metrics["beforeScrollTop"] - metrics["beforeMaxScroll"]) <= 2
    assert metrics["afterMaxScroll"] > metrics["beforeMaxScroll"]
    assert abs(metrics["afterScrollTop"] - metrics["afterMaxScroll"]) <= 2
    # Was: the scroll container reached the bottom of the window (the save bar floated over it).
    # The save bar is now a row of its own under the scroll container, down to the window edge.
    assert abs(metrics["contentBottom"] - metrics["saveBarTop"]) <= 2
    assert abs(metrics["saveBarBottom"] - metrics["viewportHeight"]) <= 2
    assert metrics["documentScrollHeight"] <= metrics["viewportHeight"] + 2
    # Was: #custom-api-section still displayed and its top inside the window. That section lives
    # on the advanced screen now; on this screen the thing that must end up in view after the
    # container follows the new bottom is the Token Plan key row the switch just revealed.
    assert metrics["keyRowDisplay"] != "none"
    assert metrics["keyRowTop"] >= metrics["contentTop"]
    assert metrics["keyRowBottom"] <= metrics["contentBottom"] + 1


@pytest.mark.frontend
def test_mimo_token_plan_does_not_force_scroll_when_not_scrollable(mock_page: Page, running_server: str):
    """When the settings fit without scrolling, enabling Token Plan must not yank the user to the bottom."""
    mock_page.set_viewport_size({"width": 1816, "height": 1376})
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached", timeout=10000)

    _open_screen(mock_page, "key")
    mock_page.select_option("#assistApiSelect", "mimo")
    expect(mock_page.locator("#mimoTokenPlanToggleRow")).to_be_visible(timeout=5000)

    # Grow the viewport past the content height so the scroll container is no longer
    # scrollable, exercising the "not scrollable before expansion" boundary.
    content_height = mock_page.evaluate(
        "() => document.querySelector('.container-content').scrollHeight"
    )
    mock_page.set_viewport_size({"width": 1816, "height": int(content_height) + 400})

    metrics = mock_page.evaluate("""
        async () => {
            const content = document.querySelector('.container-content');
            content.scrollTop = 0;
            await new Promise(resolve => requestAnimationFrame(resolve));

            const toggle = document.getElementById('useMimoTokenPlan');
            const beforeMaxScroll = content.scrollHeight - content.clientHeight;
            toggle.checked = true;
            toggle.dispatchEvent(new Event('change', { bubbles: true }));
            await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));

            return {
                beforeMaxScroll,
                afterMaxScroll: content.scrollHeight - content.clientHeight,
                afterScrollTop: content.scrollTop,
                keyRowDisplay: getComputedStyle(document.getElementById('mimoTokenPlanKeyRow')).display,
            };
        }
    """)

    # Precondition: before expansion, the container cannot scroll (maxScroll approximately 0), covering isApiSettingsScrolledToBottom's bottom-stick guard.
    assert metrics["beforeMaxScroll"] <= 4
    # Fix target: users initially at the top without scrolling must not be forced to the bottom after enabling Token Plan.
    assert metrics["afterScrollTop"] <= 2
    # Was: #custom-api-section still displayed. That section lives on the advanced screen now;
    # what this screen must still show is the Token Plan key row the switch revealed.
    assert metrics["keyRowDisplay"] != "none"


@pytest.mark.frontend
def test_mimo_token_plan_connectivity_tries_endpoint_candidates(mock_page: Page, running_server: str):
    """Token Plan connectivity should try regional MiMo endpoints until one succeeds."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        async () => {
            const cnUrl = 'https://token-plan-cn.xiaomimimo.com/v1';
            const sgpUrl = 'https://token-plan-sgp.xiaomimimo.com/v1';
            const originalFetch = window.fetch.bind(window);
            const calls = [];

            _resolvedProviderUrls = {};
            _assistApiProviders.mimo.token_plan_openrouter_url = '';
            _assistApiProviders.mimo.token_plan_openrouter_urls = [cnUrl, sgpUrl];

            const assist = document.getElementById('assistApiSelect');
            assist.value = 'mimo';
            assist.dispatchEvent(new Event('change', { bubbles: true }));

            const tokenToggle = document.getElementById('useMimoTokenPlan');
            tokenToggle.checked = true;
            tokenToggle.dispatchEvent(new Event('change', { bubbles: true }));
            setMaskedInput(document.getElementById('mimoTokenPlanKeyInput'), 'tp-token-plan-key');

            window.fetch = async (input, init = {}) => {
                const requestUrl = typeof input === 'string' ? input : input.url;
                if (requestUrl.endsWith('/api/config/test_connectivity')) {
                    const body = JSON.parse(init.body || '{}');
                    calls.push(body.url || '');
                    if (body.url === cnUrl) {
                        return new Response(JSON.stringify({
                            success: false,
                            error: 'cn failed',
                            error_code: 'upstream_error'
                        }), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' }
                        });
                    }
                    if (body.url === sgpUrl) {
                        return new Response(JSON.stringify({
                            success: true,
                            resolved_url: sgpUrl
                        }), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' }
                        });
                    }
                    return new Response(JSON.stringify({
                        success: false,
                        error: 'unexpected endpoint',
                        error_code: 'unexpected_endpoint'
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            try {
                const resolved = ConnectivityManager.resolveEffectiveKey({ type: 'assist' });
                const connectivity = await ConnectivityManager.testKey({
                    provider_key: resolved.providerKey,
                    provider_scope: resolved.providerScope,
                    url: resolved.url,
                    api_key: resolved.key || '',
                    provider_type: resolved.providerType,
                    cache_id: resolved.cacheId
                });
                return {
                    calls,
                    connectivity,
                    remembered: _resolvedProviderUrls['assist:mimo_token_plan'] || ''
                };
            } finally {
                window.fetch = originalFetch;
            }
        }
    """)

    assert result["calls"] == [
        "https://token-plan-cn.xiaomimimo.com/v1",
        "https://token-plan-sgp.xiaomimimo.com/v1",
    ]
    assert result["connectivity"]["success"] is True
    assert result["connectivity"]["resolved_url"] == "https://token-plan-sgp.xiaomimimo.com/v1"
    assert result["remembered"] == "https://token-plan-sgp.xiaomimimo.com/v1"


@pytest.mark.frontend
def test_mimo_token_plan_hidden_when_assist_api_is_not_mimo(mock_page: Page, running_server: str):
    """Leaving MiMo must hide Token Plan controls and use the selected assist provider normally."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='qwen']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        () => {
            syncKeyToBook('qwen', 'sk-qwen-assist');
            const assist = document.getElementById('assistApiSelect');
            assist.value = 'qwen';
            assist.dispatchEvent(new Event('change', { bubbles: true }));
            const toggle = document.getElementById('useMimoTokenPlan');
            toggle.checked = true;
            toggle.dispatchEvent(new Event('change', { bubbles: true }));
            const resolved = ConnectivityManager.resolveEffectiveKey({ type: 'assist' });
            return {
                toggleVisible: document.getElementById('mimoTokenPlanToggleRow').style.display !== 'none',
                tokenRowVisible: document.getElementById('mimoTokenPlanKeyRow').style.display !== 'none',
                resolved,
            };
        }
    """)

    assert result["toggleVisible"] is False
    assert result["tokenRowVisible"] is False
    assert result["resolved"]["providerKey"] == "qwen"
    assert result["resolved"]["key"] == "sk-qwen-assist"
    assert "dashscope.aliyuncs.com" in result["resolved"]["url"]


@pytest.mark.frontend
def test_explicit_mimo_provider_ignores_assist_token_plan(mock_page: Page, running_server: str):
    """Explicit MiMo model providers should keep normal MiMo even when assist follows Token Plan."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='mimo']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        () => {
            syncKeyToBook('mimo', 'sk-regular-mimo');
            const assist = document.getElementById('assistApiSelect');
            assist.value = 'mimo';
            assist.dispatchEvent(new Event('change', { bubbles: true }));

            const tokenToggle = document.getElementById('useMimoTokenPlan');
            tokenToggle.checked = true;
            tokenToggle.dispatchEvent(new Event('change', { bubbles: true }));
            setMaskedInput(document.getElementById('mimoTokenPlanKeyInput'), 'tp-token-plan-key');

            const provider = document.getElementById('conversationModelProvider');
            provider.value = 'mimo';
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            const explicit = ConnectivityManager.resolveEffectiveKey({
                type: 'custom',
                modelType: 'conversation'
            });
            const followAssist = (() => {
                provider.value = 'follow_assist';
                provider.dispatchEvent(new Event('change', { bubbles: true }));
                return ConnectivityManager.resolveEffectiveKey({
                    type: 'custom',
                    modelType: 'conversation'
                });
            })();
            return { explicit, followAssist };
        }
    """)

    assert result["explicit"]["providerKey"] == "mimo"
    assert result["explicit"]["key"] == "sk-regular-mimo"
    assert "api.xiaomimimo.com" in result["explicit"]["url"]
    assert "token-plan" not in result["explicit"]["url"]
    assert result["followAssist"]["providerKey"] == "mimo"
    assert result["followAssist"]["key"] == "tp-token-plan-key"
    assert "token-plan-cn.xiaomimimo.com" in result["followAssist"]["url"]


@pytest.mark.frontend
@pytest.mark.parametrize("provider_key", ["mimo", "deepseek"])
def test_explicit_hosted_tts_provider_is_saved_for_runtime_routing(mock_page: Page, running_server: str, provider_key):
    """Saving an explicit hosted TTS choice must preserve its runtime routing."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='qwen']", state="attached", timeout=10000)
    mock_page.wait_for_selector(f"#ttsModelProvider option[value='{provider_key}']", state="attached", timeout=10000)

    payload = mock_page.evaluate("""
        async (providerKey) => {
            document.getElementById('enableCustomApi').checked = true;
            toggleCustomApi();

            const assist = document.getElementById('assistApiSelect');
            assist.value = 'qwen';
            assist.dispatchEvent(new Event('change', { bubbles: true }));

            const provider = document.getElementById('ttsModelProvider');
            provider.value = providerKey;
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            window.__capturedSavePayload = null;
            window.saveApiKey = async (params) => {
                window.__capturedSavePayload = JSON.parse(JSON.stringify(params));
            };

            const currentApiKeyDiv = document.getElementById('current-api-key');
            if (currentApiKeyDiv) {
                currentApiKeyDiv.dataset.hasKey = 'false';
            }

            await save_button_down({ preventDefault() {} });
            return window.__capturedSavePayload;
        }
    """, provider_key)

    assert payload["assistApi"] == "qwen"
    assert payload["ttsModelProvider"] == provider_key
    assert payload["ttsProvider"] == provider_key
    if provider_key == "deepseek":
        assert "ttsModelApiKey" not in payload
        assert "ttsModelId" not in payload
        assert "ttsModelUrl" not in payload
        expect(mock_page.locator("#ttsModelUrl")).to_have_value("wss://api.deepseek.com/v1/tools/tts")


@pytest.mark.frontend
def test_qwen_token_plan_tts_key_comes_from_key_book(mock_page: Page, running_server: str):
    """The Token Plan TTS slot mirrors its Key Book entry, so saving never clears the key."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='qwen_token_plan']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        async () => {
            document.getElementById('enableCustomApi').checked = true;
            toggleCustomApi();
            const provider = document.getElementById('ttsModelProvider');
            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            setMaskedInput(document.getElementById('ttsModelApiKey'), 'sk-openai-custom');
            document.getElementById('ttsModelUrl').value = 'https://my-custom.example/v1';

            syncKeyToBook('qwen_token_plan', 'sk-sp-old-key');
            provider.value = 'qwen_token_plan';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            // A Key Book edit after selecting the provider still reaches the probe and the save.
            syncKeyToBook('qwen_token_plan', 'sk-sp-book-key');
            const probe = ConnectivityManager.resolveEffectiveKey({ type: 'custom', modelType: 'tts' });
            const keyInput = document.getElementById('ttsModelApiKey');
            const defaultUrl = document.getElementById('ttsModelUrl').value;
            // A re-render that is not a provider switch (the locale-change handler calls
            // onCustomModelProviderChange without userInitiated) keeps an edited URL.
            document.getElementById('ttsModelUrl').value = 'https://token-plan.maas.qianwenaiapi.com';
            document.getElementById('ttsModelId').value = 'qwen-audio-3.0-tts-plus-edited';
            document.getElementById('ttsVoiceId').value = 'longanlufeng';
            onCustomModelProviderChange('tts');
            const urlAfterRerender = document.getElementById('ttsModelUrl').value;
            const modelAfterRerender = document.getElementById('ttsModelId').value;
            const voiceAfterRerender = document.getElementById('ttsVoiceId').value;
            document.getElementById('ttsModelUrl').value = defaultUrl;
            document.getElementById('ttsModelId').value = 'qwen-audio-3.0-tts-plus';
            document.getElementById('ttsVoiceId').value = 'longanlingxin';
            const selected = {
                urlAfterRerender,
                modelAfterRerender,
                voiceAfterRerender,
                probe: { key: probe.key, url: probe.url, subType: probe.subType },
                key: getRealKey(keyInput),
                readonly: keyInput.hasAttribute('readonly'),
                url: document.getElementById('ttsModelUrl').value,
                model: document.getElementById('ttsModelId').value,
                voice: document.getElementById('ttsVoiceId').value,
            };

            window.__captured = null;
            window.saveApiKey = async (p) => { window.__captured = JSON.parse(JSON.stringify(p)); };
            const div = document.getElementById('current-api-key');
            if (div) div.dataset.hasKey = 'false';
            await save_button_down({ preventDefault() {} });
            const payload = window.__captured;

            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            return {
                selected, payload,
                keyAfterLeaving: getRealKey(document.getElementById('ttsModelApiKey')),
                urlAfterLeaving: document.getElementById('ttsModelUrl').value,
            };
        }
    """)

    # The re-render refreshed the read-only copy from the Key Book.
    assert result["selected"]["key"] == "sk-sp-book-key"
    assert result["selected"]["readonly"] is True
    assert result["selected"]["urlAfterRerender"] == "https://token-plan.maas.qianwenaiapi.com"
    assert result["selected"]["modelAfterRerender"] == "qwen-audio-3.0-tts-plus-edited"
    assert result["selected"]["voiceAfterRerender"] == "longanlufeng"
    # Another provider's URL is not kept for the Token Plan key.
    assert result["selected"]["url"] == "https://token-plan.cn-beijing.maas.aliyuncs.com"
    assert result["selected"]["probe"] == {
        "key": "sk-sp-book-key",
        "url": "https://token-plan.cn-beijing.maas.aliyuncs.com",
        "subType": "qwen_token_plan",
    }
    assert result["selected"]["model"] == "qwen-audio-3.0-tts-plus"
    assert result["selected"]["voice"] == "longanlingxin"
    payload = result["payload"]
    assert payload["ttsModelProvider"] == "qwen_token_plan"
    assert payload["assistApiKeyQwenTokenPlan"] == "sk-sp-book-key"
    # The backend mirrors the Key Book entry into the slot (see update_core_config).
    assert "ttsModelApiKey" not in payload
    # The Token Plan key must not stay in the slot once another provider is chosen.
    assert result["keyAfterLeaving"] not in ("sk-sp-book-key", "sk-sp-old-key")
    # Back on custom: the user's own address comes back, not the Token Plan default.
    assert result["urlAfterLeaving"] == "https://my-custom.example/v1"


@pytest.mark.frontend
@pytest.mark.parametrize("saved_url, replaced", [
    ("https://token-plan.cn-beijing.maas.aliyuncs.com", True),   # the default, as autofilled before saving
    ("https://token-plan.maas.qianwenaiapi.com", False),        # a host the user chose
])
def test_saved_token_plan_url_after_reopen_follows_autofill_rules(
    mock_page: Page, running_server: str, saved_url, replaced,
):
    """Reopening the page loads the saved URL; a saved default still counts as autofilled."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")

    def seed_core_config(route):
        response = route.fetch()
        data = response.json()
        data.update(
            enableCustomApi=True,
            ttsModelProvider="qwen_token_plan",
            ttsModelUrl=saved_url,
            ttsModelId="qwen-audio-3.0-tts-plus",
            ttsVoiceId="longanlingxin",
        )
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", seed_core_config)
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)

    provider = mock_page.locator("#ttsModelProvider")
    url = mock_page.locator("#ttsModelUrl")
    expect(provider).to_have_value("qwen_token_plan")
    expect(url).to_have_value(saved_url)
    provider.select_option("vllm_omni", force=True, timeout=5000)
    if replaced:
        vllm_default = mock_page.evaluate("getTtsProviderMeta('vllm_omni').default_url")
        assert vllm_default and "token-plan" not in vllm_default
        expect(url).to_have_value(vllm_default)
    else:
        expect(url).to_have_value(saved_url)


@pytest.mark.frontend
@pytest.mark.parametrize("edit_url", [False, True])
def test_tts_url_autofilled_by_token_plan_is_replaced_on_switch(mock_page: Page, running_server: str, edit_url):
    """An endpoint another provider filled in is replaced on switch; a user edit is kept."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='qwen_token_plan']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        async (editUrl) => {
            document.getElementById('enableCustomApi').checked = true;
            toggleCustomApi();
            const provider = document.getElementById('ttsModelProvider');
            const url = document.getElementById('ttsModelUrl');
            provider.value = 'qwen_token_plan';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            const tokenPlanUrl = url.value;
            if (editUrl) url.value = 'http://127.0.0.1:8091/v1';
            provider.value = 'vllm_omni';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            return { tokenPlanUrl, vllmUrl: url.value, vllmDefault: getTtsProviderMeta('vllm_omni').default_url };
        }
    """, edit_url)

    assert result["tokenPlanUrl"] == "https://token-plan.cn-beijing.maas.aliyuncs.com"
    if edit_url:
        assert result["vllmUrl"] == "http://127.0.0.1:8091/v1"
    else:
        assert "token-plan" not in result["vllmUrl"]
        assert result["vllmUrl"] == result["vllmDefault"]


@pytest.mark.frontend
@pytest.mark.parametrize("previous_provider", ["qwen_token_plan", "vllm_omni"])
def test_editable_tts_defaults_are_cleared_when_switching_to_custom(
    mock_page: Page, running_server: str, previous_provider,
):
    """Another provider's default URL / model / voice are not carried over to a custom service."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='qwen_token_plan']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        async (previousProvider) => {
            document.getElementById('enableCustomApi').checked = true;
            toggleCustomApi();
            const provider = document.getElementById('ttsModelProvider');
            const fields = ['ttsModelUrl', 'ttsModelId', 'ttsVoiceId'].map(id => document.getElementById(id));
            provider.value = previousProvider;
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            const filled = fields.map(f => f.value);
            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            return { filled, custom: fields.map(f => f.value) };
        }
    """, previous_provider)

    if previous_provider == "qwen_token_plan":
        assert result["filled"] == [
            "https://token-plan.cn-beijing.maas.aliyuncs.com", "qwen-audio-3.0-tts-plus", "longanlingxin",
        ]
    assert result["filled"][0] and result["filled"][1]
    assert result["custom"] == ["", "", ""]


@pytest.mark.frontend
@pytest.mark.parametrize("intermediate_provider", ["qwen_token_plan", "vllm_omni"])
def test_custom_tts_voice_survives_round_trip_through_another_provider(
    mock_page: Page, running_server: str, intermediate_provider,
):
    """custom -> another provider -> custom restores the custom voice with URL / model."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='qwen_token_plan']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        async (intermediate) => {
            document.getElementById('enableCustomApi').checked = true;
            toggleCustomApi();
            const provider = document.getElementById('ttsModelProvider');
            const fields = ['ttsModelUrl', 'ttsModelId', 'ttsVoiceId'].map(id => document.getElementById(id));
            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            fields[0].value = 'https://tts.example.com/v1';
            fields[1].value = 'my-model';
            fields[2].value = 'my-voice';
            provider.value = intermediate;
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            return fields.map(f => f.value);
        }
    """, intermediate_provider)

    assert result == ["https://tts.example.com/v1", "my-model", "my-voice"]


@pytest.mark.frontend
@pytest.mark.parametrize("intermediate_provider", [None, "gptsovits"])
def test_deepseek_tts_preserves_saved_custom_slot_in_ui(
    mock_page: Page, running_server: str, intermediate_provider,
):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    custom_url = "https://custom.example.com/v1/audio/speech"

    def seed_core_config(route):
        response = route.fetch()
        data = response.json()
        data.update(
            enableCustomApi=True,
            ttsModelProvider="deepseek",
            ttsProvider="deepseek",
            ttsModelUrl=custom_url,
            ttsModelId="custom-voice-model",
            ttsModelApiKey="__NEKO_SECRET_MASKED__",
        )
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", seed_core_config)
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)

    provider = mock_page.locator("#ttsModelProvider")
    url = mock_page.locator("#ttsModelUrl")
    model = mock_page.locator("#ttsModelId")
    expect(provider).to_have_value("deepseek")
    expect(url).to_have_value("wss://api.deepseek.com/v1/tools/tts")
    provider.select_option("custom", force=True, timeout=5000)
    expect(url).to_have_value(custom_url)
    expect(model).to_have_value("custom-voice-model")
    assert mock_page.evaluate("getRealKey(document.getElementById('ttsModelApiKey'))") == "__NEKO_SECRET_MASKED__"

    draft_url = "https://draft.example.com/v1/audio/speech"
    url.evaluate("(input, value) => { input.value = value; }", draft_url)
    model.evaluate("(input) => { input.value = 'draft-model'; }")
    mock_page.evaluate("setMaskedInput(document.getElementById('ttsModelApiKey'), 'draft-key')")
    provider.select_option("deepseek", force=True, timeout=5000)
    if intermediate_provider:
        provider.select_option(intermediate_provider, force=True, timeout=5000)
    provider.select_option("custom", force=True, timeout=5000)

    payload = mock_page.evaluate("""async () => {
        window.saveApiKey = async (params) => { window.__capturedSavePayload = params; };
        document.getElementById('current-api-key').dataset.hasKey = 'false';
        await save_button_down({ preventDefault() {} });
        return window.__capturedSavePayload;
    }""")
    assert payload["ttsModelProvider"] == "custom"
    assert payload["ttsModelUrl"] == draft_url
    assert payload["ttsModelId"] == "draft-model"
    assert payload["ttsModelApiKey"] == "draft-key"


@pytest.mark.frontend
def test_deepseek_tts_voice_placeholder_follows_provider_and_locale(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key?lang=zh-CN")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)

    provider = mock_page.locator("#ttsModelProvider")
    voice = mock_page.locator("#ttsVoiceId")
    provider.select_option("deepseek", force=True, timeout=5000)
    expect(voice).to_have_attribute("placeholder", "如：stella / tide")
    voice.evaluate("(input) => { input.value = 'tide'; }")

    mock_page.evaluate("window.changeLanguage('en')")
    expect(voice).to_have_attribute("placeholder", "e.g., stella / tide")
    expect(provider).to_have_value("deepseek")
    expect(voice).to_have_value("tide")

    provider.select_option("follow_assist", force=True, timeout=5000)
    expect(voice).to_have_attribute("placeholder", "e.g., Chinese Female, alloy")
    expect(voice).to_have_value("tide")


@pytest.mark.frontend
def test_custom_tts_uses_openai_speech_probe_and_protocol_hint(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='custom']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        () => {
            const provider = document.getElementById('ttsModelProvider');
            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            document.getElementById('ttsModelUrl').value = 'https://speech.example.com/v1';
            document.getElementById('ttsModelId').value = 'vendor-tts';
            setMaskedInput(document.getElementById('ttsModelApiKey'), 'sk-speech');
            document.getElementById('ttsVoiceId').value = 'vendor-voice';
            const resolved = ConnectivityManager.resolveEffectiveKey({
                type: 'custom',
                modelType: 'tts'
            });
            const hint = document.getElementById('tts-protocol-hint');
            return {
                resolved,
                customOptionCount: provider.querySelectorAll("option[value='custom']").length,
                hintVisible: hint.style.display !== 'none',
                hintKey: hint.getAttribute('data-i18n'),
                hintText: hint.textContent,
            };
        }
    """)

    assert result["customOptionCount"] == 1
    assert result["resolved"]["url"] == "https://speech.example.com/v1"
    assert result["resolved"]["key"] == "sk-speech"
    assert result["resolved"]["model"] == "vendor-tts"
    assert result["resolved"]["voiceId"] == "vendor-voice"
    assert result["resolved"]["providerType"] == "tts"
    assert result["resolved"]["subType"] == "openai_tts"
    assert result["hintVisible"] is True
    assert result["hintKey"] == "api.ttsProtocolHintOpenAI"
    assert "/v1/audio/speech" in result["hintText"]


@pytest.mark.frontend
def test_custom_tts_without_voice_explains_core_voice_fallback(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key?lang=zh-CN")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='custom']", state="attached", timeout=10000)

    provider = mock_page.locator("#ttsModelProvider")
    hint = mock_page.locator("#tts-voice-fallback-hint")

    def type_voice(value):
        # The settings section may be collapsed; fire the same input event a user edit does.
        mock_page.evaluate(
            """(value) => {
                const input = document.getElementById('ttsVoiceId');
                input.value = value;
                input.dispatchEvent(new Event('input', { bubbles: true }));
            }""",
            value,
        )

    type_voice("")
    provider.select_option("custom", force=True, timeout=5000)
    expect(hint).to_have_css("display", "block")
    expect(hint).to_have_text("Voice ID 未填写时，没有设置音色的角色将使用语音模型自带的声音。")

    # Switching language rebuilds the provider dropdowns asynchronously (the option
    # text itself is retranslated at once, so it is no signal). Wait until the old
    # option node is replaced so the rebuild cannot race with the edits below.
    old_custom_option = mock_page.locator("#ttsModelProvider option[value='custom']").element_handle()
    mock_page.evaluate("window.changeLanguage('en')")
    expect(hint).to_contain_text("Voice Model's built-in voice")
    mock_page.wait_for_function("(el) => !el.isConnected", arg=old_custom_option, timeout=10000)

    type_voice("af_heart")
    expect(hint).to_have_css("display", "none")
    type_voice("")
    expect(hint).to_have_css("display", "block")

    provider.select_option("follow_assist", force=True, timeout=5000)
    expect(hint).to_have_css("display", "none")


@pytest.mark.frontend
def test_doubao_tts_is_keybook_only_and_hidden_from_tts_config(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#keyBookInput_doubao_tts", state="attached", timeout=10000)

    assert mock_page.locator("#assistApiSelect option[value='doubao_tts']").count() == 0
    assert mock_page.locator("#ttsModelProvider option[value='doubao_tts']").count() == 0
    expect(mock_page.locator("#assistApiSelect option[value='doubao']")).to_be_attached()


@pytest.mark.frontend
def test_doubao_tts_keybook_saves_independent_speech_key(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#keyBookInput_doubao_tts", state="attached", timeout=10000)
    expect(mock_page.locator("label[data-i18n='api.keyBook.doubao_tts']")).not_to_have_text("api.keyBook.doubao_tts")
    assert mock_page.locator("#assistApiSelect option[value='doubao_tts']").count() == 0
    expect(mock_page.locator("#assistApiSelect option[value='doubao']")).to_be_attached()
    expect(mock_page.locator("#coreApiSelect option[value='free']")).to_be_attached()

    payload = mock_page.evaluate("""
        async () => {
            setMaskedInput(document.getElementById('keyBookInput_vllm_omni'), '');
            setMaskedInput(document.getElementById('keyBookInput_doubao_tts'), 'doubao-speech-key');
            // The free core provider needs no key, so saving does not depend on
            // an earlier test having saved one to the shared server.
            document.getElementById('coreApiSelect').value = 'free';

            window.__capturedSavePayload = null;
            window.saveApiKey = async (params) => {
                window.__capturedSavePayload = JSON.parse(JSON.stringify(params));
            };

            const currentApiKeyDiv = document.getElementById('current-api-key');
            if (currentApiKeyDiv) {
                currentApiKeyDiv.dataset.hasKey = 'false';
            }

            await save_button_down({ preventDefault() {} });
            return window.__capturedSavePayload;
        }
    """)

    assert payload is not None, "save_button_down returned before calling saveApiKey"
    assert payload["assistApiKeyDoubaoTts"] == "doubao-speech-key"


@pytest.mark.frontend
def test_gptsovits_dropdown_shows_gsv_fields_and_saves_enabled(mock_page: Page, running_server: str):
    """GPT-SoVITS moved to the ttsModelProvider dropdown:

    - the registry-only provider 'gptsovits' shows up in the TTS dropdown (Codex #3);
    - selecting it shows the GSV-specific fields (URL + voice grid) and hides the
      standard url/model/key/voice fields;
    - on save ttsModelProvider/ttsProvider=='gptsovits' and gptsovitsEnabled is no
      longer emitted (retired single source of truth — backend derives
      GPTSOVITS_ENABLED from ttsModelProvider), ttsModelUrl is the GSV URL,
      ttsVoiceId is the GSV voice, and no __gptsovits_disabled__| placeholder is written.
    """
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    # Registry-only providers must appear in the TTS dropdown.
    mock_page.wait_for_selector("#ttsModelProvider option[value='gptsovits']", state="attached", timeout=10000)

    visibility = mock_page.evaluate("""
        () => {
            document.getElementById('enableCustomApi').checked = true;
            toggleCustomApi();

            const ttsContent = document.getElementById('tts-model-content');
            if (ttsContent && !ttsContent.classList.contains('expanded')) {
                toggleModelConfig('tts');
            }

            const provider = document.getElementById('ttsModelProvider');
            provider.value = 'gptsovits';
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            document.getElementById('gptsovitsApiUrl').value = 'http://127.0.0.1:9881';
            document.getElementById('gptsovitsVoiceId').value = 'my_voice';

            const std = document.getElementById('tts-standard-fields');
            const gsv = document.getElementById('gptsovits-config-fields');
            return {
                stdHidden: std ? getComputedStyle(std).display === 'none' : null,
                gsvShown: gsv ? getComputedStyle(gsv).display !== 'none' : null,
            };
        }
    """)
    assert visibility["stdHidden"] is True
    assert visibility["gsvShown"] is True

    payload = mock_page.evaluate("""
        async () => {
            window.__capturedSavePayload = null;
            window.saveApiKey = async (params) => {
                window.__capturedSavePayload = JSON.parse(JSON.stringify(params));
            };
            const currentApiKeyDiv = document.getElementById('current-api-key');
            if (currentApiKeyDiv) {
                currentApiKeyDiv.dataset.hasKey = 'false';
            }
            await save_button_down({ preventDefault() {} });
            return window.__capturedSavePayload;
        }
    """)

    assert payload["ttsModelProvider"] == "gptsovits"
    assert payload["ttsProvider"] == "gptsovits"
    # Retired gptsovitsEnabled is no longer sent; ttsModelProvider=='gptsovits' is the sole enablement source,
    # from which the backend snapshot derives GPTSOVITS_ENABLED (see utils/config_manager.py).
    assert "gptsovitsEnabled" not in payload
    assert payload["ttsModelUrl"] == "http://127.0.0.1:9881"
    assert payload["ttsVoiceId"] == "my_voice"
    assert not payload["ttsVoiceId"].startswith("__gptsovits_disabled__|")


@pytest.mark.frontend
def test_load_gptsovits_enabled_by_dropdown_with_remote_url(mock_page: Page, running_server: str):
    """Reload path after gptsovitsEnabled was retired: a dropdown-only user with a
    REMOTE GSV URL (which the localhost legacy heuristic does not recognize) and no
    stored gptsovitsEnabled (response returns null) must still load as enabled — the
    GSV URL/voice fields are repopulated, mirroring the backend snapshot derivation.
    The negative case (provider switched away while a stale URL lingers) must NOT
    re-enable GSV.
    """
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='gptsovits']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        () => {
            const remoteUrl = 'http://192.168.1.50:9881';
            // 下拉为准：provider=gptsovits + gptsovitsEnabled=null（未存）+ 远程 URL
            document.getElementById('gptsovitsApiUrl').value = '';
            loadGptSovitsConfig(remoteUrl, 'gsv:remote_voice', '', '', null, 'gptsovits');
            const enabled = {
                state: _loadedGptSovitsState,
                url: document.getElementById('gptsovitsApiUrl').value,
            };
            // 切走下拉：provider=vllm_omni + 残留 gptsovitsEnabled=true 不得把 GSV 兜回来
            document.getElementById('gptsovitsApiUrl').value = '';
            loadGptSovitsConfig(remoteUrl, 'gsv:remote_voice', '', '', true, 'vllm_omni');
            const switchedAway = {
                state: _loadedGptSovitsState,
                url: document.getElementById('gptsovitsApiUrl').value,
            };
            return { enabled, switchedAway };
        }
    """)

    assert result["enabled"]["state"] == "enabled"
    assert result["enabled"]["url"] == "http://192.168.1.50:9881"
    assert result["switchedAway"]["state"] == "none"
    assert result["switchedAway"]["url"] == ""


@pytest.mark.frontend
def test_load_gptsovits_legacy_follow_default_and_sentinel(mock_page: Page, running_server: str):
    """⚠️ Codex/CodeRabbit PR#1850 regressions on the load path:

    1. A pre-#1830 GSV user has gptsovitsEnabled=true with the TTS dropdown left at its
       default 'follow_assist' (the old save path submitted every provider dropdown).
       follow_* is a 'follow assist/core' sentinel — NOT an explicit provider — so the
       frontend must fall back to the legacy flag and load GSV as enabled, matching the
       backend snapshot (otherwise the frontend mirror loads it off and diverges).
    2. The legacy `__gptsovits_disabled__|` sentinel must NOT force 'disabled' when the
       dropdown explicitly selects gptsovits — the explicit provider wins, and the
       URL/voice are recovered from the sentinel for migration.
    """
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='gptsovits']", state="attached", timeout=10000)

    result = mock_page.evaluate("""
        () => {
            // 1) 存量：gptsovitsEnabled=true + 默认 follow_assist 哨兵 + 远程 URL → 回落旧 flag 启用
            document.getElementById('gptsovitsApiUrl').value = '';
            document.getElementById('gptsovitsVoiceId').value = '';
            loadGptSovitsConfig('http://192.168.1.50:9881', 'gsv:legacy_voice', '', '', true, 'follow_assist');
            const legacyFollow = {
                state: _loadedGptSovitsState,
                url: document.getElementById('gptsovitsApiUrl').value,
                voice: document.getElementById('gptsovitsVoiceId').value,
            };
            // 2) disabled sentinel（在 ttsVoiceId 位）+ 显式 provider=gptsovits → 显式胜出，
            //    从 sentinel 解 URL/voice
            document.getElementById('gptsovitsApiUrl').value = '';
            document.getElementById('gptsovitsVoiceId').value = '';
            loadGptSovitsConfig('', '__gptsovits_disabled__|http://10.0.0.9:9881|gsv:kept', '', '', null, 'gptsovits');
            const sentinelButSelected = {
                state: _loadedGptSovitsState,
                url: document.getElementById('gptsovitsApiUrl').value,
                voice: document.getElementById('gptsovitsVoiceId').value,
            };
            return { legacyFollow, sentinelButSelected };
        }
    """)

    assert result["legacyFollow"]["state"] == "enabled"
    assert result["legacyFollow"]["url"] == "http://192.168.1.50:9881"
    assert result["legacyFollow"]["voice"] == "gsv:legacy_voice"
    assert result["sentinelButSelected"]["state"] == "enabled"
    assert result["sentinelButSelected"]["url"] == "http://10.0.0.9:9881"
    assert result["sentinelButSelected"]["voice"] == "gsv:kept"


@pytest.mark.frontend
def test_switching_tts_provider_to_vllm_resets_stale_model(mock_page: Page, running_server: str):
    """Switching from another TTS provider to vLLM should not keep stale model IDs."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='vllm_omni']", state="attached", timeout=10000)

    values = mock_page.evaluate("""
        () => {
            const provider = document.getElementById('ttsModelProvider');
            const model = document.getElementById('ttsModelId');
            const voice = document.getElementById('ttsVoiceId');

            model.value = 'tts-1-hd';
            voice.value = 'alloy';
            provider.value = 'vllm_omni';
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            return {
                model: model.value,
                voice: voice.value,
            };
        }
    """)

    assert values == {"model": "Qwen3-TTS", "voice": "default"}


@pytest.mark.frontend
def test_switching_tts_provider_to_vllm_replaces_readonly_url(mock_page: Page, running_server: str):
    """Provider-derived readonly URLs must not be carried into vLLM TTS."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='vllm_omni']", state="attached", timeout=10000)

    value = mock_page.evaluate("""
        () => {
            const provider = document.getElementById('ttsModelProvider');
            const url = document.getElementById('ttsModelUrl');

            url.value = 'wss://old-provider.example.com/v1';
            url.setAttribute('readonly', 'readonly');
            provider.value = 'vllm_omni';
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            return {
                url: url.value,
                readonly: url.hasAttribute('readonly'),
            };
        }
    """)

    assert value == {"url": "ws://localhost:8091/v1", "readonly": False}


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("model_type", "follow_provider"),
    [
        ("gameMain", "follow_conversation"),
        ("gameSummary", "follow_memory"),
    ],
)
def test_switching_game_model_away_from_follow_clears_model_readonly(
    mock_page: Page,
    running_server: str,
    model_type: str,
    follow_provider: str,
):
    """Game model IDs must be editable again after leaving follow-conversation/summary modes."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector(f"#{model_type}ModelProvider option[value='{follow_provider}']", state="attached", timeout=10000)
    mock_page.wait_for_selector(f"#{model_type}ModelProvider option[value='custom']", state="attached", timeout=10000)
    mock_page.wait_for_selector(f"#{model_type}ModelProvider option[value='qwen']", state="attached", timeout=10000)

    value = mock_page.evaluate("""
        ({ modelType, followProvider }) => {
            const provider = document.getElementById(`${modelType}ModelProvider`);
            const model = document.getElementById(`${modelType}ModelId`);

            provider.value = followProvider;
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            const followReadonly = model.hasAttribute('readonly');

            provider.value = 'custom';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            const customReadonly = model.hasAttribute('readonly');

            model.setAttribute('readonly', 'readonly');
            provider.value = 'qwen';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            const namedReadonly = model.hasAttribute('readonly');

            return { followReadonly, customReadonly, namedReadonly };
        }
    """, {"modelType": model_type, "followProvider": follow_provider})

    assert value == {
        "followReadonly": True,
        "customReadonly": False,
        "namedReadonly": False,
    }


@pytest.mark.frontend
def test_switching_tts_provider_away_from_vllm_clears_fallback_voice(mock_page: Page, running_server: str):
    """The vLLM fallback voice is provider-specific and must not leak into follow_* TTS."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='vllm_omni']", state="attached", timeout=10000)

    values = mock_page.evaluate("""
        () => {
            const enableCustomApi = document.getElementById('enableCustomApi');
            const provider = document.getElementById('ttsModelProvider');
            const voice = document.getElementById('ttsVoiceId');

            if (enableCustomApi && !enableCustomApi.checked) {
                enableCustomApi.checked = true;
                toggleCustomApi();
            }

            provider.value = 'vllm_omni';
            provider.dispatchEvent(new Event('change', { bubbles: true }));
            const vllmVoice = voice.value;

            provider.value = 'follow_assist';
            provider.dispatchEvent(new Event('change', { bubbles: true }));

            return {
                vllmVoice,
                followVoice: voice.value,
            };
        }
    """)

    assert values == {"vllmVoice": "default", "followVoice": ""}


@pytest.mark.frontend
def test_capability_dropdowns_hide_providers_with_no_implementation(
    mock_page: Page, running_server: str
):
    """TTS / realtime dropdowns must only offer providers the backend implements.

    Both dropdowns used to be filled from the assist (text-LLM) table, so they
    listed providers that own no TTS worker / no realtime endpoint at all.
    Picking one was silently ignored downstream while its auto-filled URL and
    key polluted that slot's credentials.
    """
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='vllm_omni']", state="attached", timeout=10000)

    options = mock_page.evaluate("""
        () => {
            const read = id => Array.from(
                document.getElementById(id).options
            ).map(o => o.value);
            return { tts: read('ttsModelProvider'), omni: read('omniModelProvider') };
        }
    """)

    # Text-only LLM providers and clone-only hosted TTS providers must not appear in the TTS dropdown.
    for pk in ('kimi', 'kimi_code', 'claude', 'openrouter', 'silicon',
               'elevenlabs', 'cosyvoice', 'minimax', 'minimax_intl', 'doubao_tts', 'glm_tts'):
        assert pk not in options['tts'], f"TTS dropdown must omit incapable/clone-only provider {pk}"

    # The realtime omni dropdown offers no named providers. This slot becomes the process-wide
    # core API type, which also controls TTS workers, native voices, and audio credentials;
    # all follow core API identity. Selecting a different provider splits the audio chain,
    # e.g. a Qwen TTS worker receives an OpenAI key. Thus even qwen / glm,
    # which genuinely have realtime endpoints, are omitted.
    for pk in ('deepseek', 'kimi', 'claude', 'minimax', 'elevenlabs', 'openrouter',
               'gemini', 'qwen', 'glm', 'step', 'grok', 'openai'):
        assert pk not in options['omni'], f"实时全模态下拉不该暴露具名服务商 {pk}"

    # Negative assertion: retain genuinely capable choices, preventing removal of everything from passing the checks above.
    assert 'deepseek' in options['tts'], "DeepSeek 被误过滤"
    assert 'gptsovits' in options['tts'], "GPT-SoVITS 被误过滤"
    assert 'vllm_omni' in options['tts'], "vLLM-Omni 被误过滤"
    assert 'custom' in options['tts'], "自定义 TTS 被误过滤"
    assert 'custom' in options['omni'], "自定义实时端点被误过滤"
    for sel in ('tts', 'omni'):
        assert 'follow_core' in options[sel] and 'follow_assist' in options[sel], (
            f"{sel} 下拉丢了跟随项"
        )


@pytest.mark.frontend
def test_saved_incapable_provider_falls_back_and_clears_stale_credentials(
    mock_page: Page, running_server: str
):
    """A saved pick the backend never honoured must not survive as 'custom'.

    The dropdowns used to offer providers with no TTS / realtime implementation.
    Those picks did nothing downstream, but the URL and key the page auto-filled
    for them polluted the slot. On load they now fall back to the slot default —
    NOT to 'custom', which would promote an LLM chat endpoint into a real
    self-hosted TTS endpoint and start actually calling it.
    """
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")

    def _seed(route):
        response = route.fetch()
        data = response.json()
        data['enableCustomApi'] = True
        # Legacy state: TTS / omni each select a provider with no backend implementation,
        # automatically filling that provider's LLM endpoint and credentials too.
        data['ttsModelProvider'] = 'kimi'
        data['ttsModelUrl'] = 'https://api.moonshot.cn/v1'
        data['ttsModelApiKey'] = 'sk-stale-kimi'
        data['omniModelProvider'] = 'claude'
        data['omniModelUrl'] = 'https://api.anthropic.com/v1'
        data['omniModelApiKey'] = 'sk-stale-claude'
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", _seed)
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='vllm_omni']", state="attached", timeout=10000)

    state = mock_page.evaluate("""
        () => {
            const read = id => {
                const el = document.getElementById(id);
                return el ? (el.dataset.realKey ?? el.value) : null;
            };
            return {
                ttsProvider: document.getElementById('ttsModelProvider').value,
                omniProvider: document.getElementById('omniModelProvider').value,
                ttsUrl: read('ttsModelUrl'),
                ttsKey: read('ttsModelApiKey'),
                omniUrl: read('omniModelUrl'),
                omniKey: read('omniModelApiKey'),
            };
        }
    """)

    assert state['ttsProvider'] == 'follow_assist', (
        f"无能力的 TTS 选择应回落该槽默认值，实际={state['ttsProvider']!r}"
    )
    assert state['omniProvider'] == 'follow_core', (
        f"无能力的 omni 选择应回落该槽默认值，实际={state['omniProvider']!r}"
    )
    # Never fall back to 'custom', which would legitimize an LLM endpoint as a configured TTS/realtime endpoint.
    assert state['ttsProvider'] != 'custom' and state['omniProvider'] != 'custom'
    assert 'moonshot' not in (state['ttsUrl'] or ''), (
        f"残留的 LLM 端点应被跟随方的值覆盖，实际 ttsUrl={state['ttsUrl']!r}"
    )
    assert 'sk-stale-kimi' not in (state['ttsKey'] or ''), (
        f"残留凭证应被覆盖，实际 ttsKey={state['ttsKey']!r}"
    )
    assert 'anthropic' not in (state['omniUrl'] or ''), (
        f"残留的 Anthropic 端点应被覆盖，实际 omniUrl={state['omniUrl']!r}"
    )
    assert 'sk-stale-claude' not in (state['omniKey'] or ''), (
        f"残留凭证应被覆盖，实际 omniKey={state['omniKey']!r}"
    )


@pytest.mark.frontend
@pytest.mark.parametrize(
    "legacy_provider,stale_url,stale_key",
    [
        ("elevenlabs", "https://api.elevenlabs.io/v1", "sk-stale-eleven"),
        ("cosyvoice", "https://dashscope.aliyuncs.com/api/v1", "sk-stale-cosy"),
        ("minimax", "https://api.minimaxi.com/v1", "sk-stale-minimax"),
        ("minimax_intl", "https://api.minimax.io/v1", "sk-stale-minimax-intl"),
        ("doubao_tts", "https://openspeech.bytedance.com", "sk-stale-doubao"),
        ("glm_tts", "https://open.bigmodel.cn/api/paas/v4", "sk-stale-glm"),
    ],
)
def test_saved_hidden_clone_tts_provider_falls_back_to_follow_assist(
    mock_page: Page, running_server: str, legacy_provider: str, stale_url: str, stale_key: str
):
    """Legacy saved clone-only TTS providers must fall back to follow_assist, never custom."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")

    def _seed(route):
        response = route.fetch()
        data = response.json()
        data["enableCustomApi"] = True
        data["assistApi"] = "free"
        data["ttsModelProvider"] = legacy_provider
        data["ttsModelUrl"] = stale_url
        data["ttsModelApiKey"] = stale_key
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", _seed)
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#ttsModelProvider option[value='vllm_omni']", state="attached", timeout=10000)

    state = mock_page.evaluate("""
        () => {
            const read = id => {
                const el = document.getElementById(id);
                return el ? (el.dataset.realKey ?? el.value) : null;
            };
            return {
                ttsProvider: document.getElementById('ttsModelProvider').value,
                ttsUrl: read('ttsModelUrl'),
                ttsKey: read('ttsModelApiKey'),
            };
        }
    """)
    assert state["ttsProvider"] == "follow_assist"
    assert state["ttsProvider"] != "custom"
    assert stale_url not in (state["ttsUrl"] or "")
    assert stale_key not in (state["ttsKey"] or "")


@pytest.mark.frontend
def test_tts_clone_providers_hint_and_keybook_provider_deeplink(
    mock_page: Page, running_server: str
):
    """Region-aware TTS clone hint and ?focus=key_book&provider=... deep-linking work end to end."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.route(
        "**/api/config/steam_language",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body='{"success": true, "steam_language": "english", "i18n_language": "en", "ip_country": "US", "is_mainland_china": false}',
        ),
    )
    mock_page.goto(f"{running_server}/api_key?focus=key_book&provider=elevenlabs")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector('#ai-main[data-view="advanced"]', timeout=10000)
    mock_page.wait_for_function("() => document.activeElement && document.activeElement.id === 'keyBookInput_elevenlabs'", timeout=5000)
    assert mock_page.evaluate("() => document.getElementById('key-book-options').style.display") == "block"

    # postMessage with providerKey focuses the requested Key Book input on an already-open window.
    mock_page.evaluate("() => window.postMessage({ type: 'focus_api_key_book', providerKey: 'qwen' }, window.location.origin)")
    mock_page.wait_for_function("() => document.activeElement && document.activeElement.id === 'keyBookInput_qwen'", timeout=5000)

    # Global hint mentions ElevenLabs; clicking its shortcut button expands and scrolls to Key Book.
    hint_key = mock_page.locator("#tts-clone-providers-hint-text").get_attribute("data-i18n")
    assert hint_key == "api.ttsCloneProvidersHintGlobal"
    assert "ElevenLabs" in mock_page.locator("#tts-clone-providers-hint-text").inner_text()

    mock_page.evaluate("() => { document.getElementById('key-book-options').style.display = 'none'; }")
    mock_page.evaluate("() => document.getElementById('tts-clone-providers-keybook-btn').click()")
    assert mock_page.evaluate("() => document.getElementById('key-book-options').style.display") == "block"


@pytest.mark.frontend
def test_model_id_picker_named_provider_switch_clears_only_user_switches(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.route(
        "**/api/config/steam_language",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body='{"success": true, "steam_language": "english", "i18n_language": "en", "ip_country": "US", "is_mainland_china": false}',
        ),
    )
    mock_page.goto(f'{running_server}/api_key')
    expect(mock_page.locator('#loading-overlay')).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector('#conversationModelProvider option[value="openai"]', state='attached')
    # The chat-model card is on the advanced screen.
    _open_screen(mock_page, "advanced")
    mock_page.evaluate("""() => {
        document.getElementById('enableCustomApi').checked = true;
        toggleCustomApi();
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('conversation');
    }""")
    model = mock_page.locator('#conversationModelId')
    mock_page.select_option('#conversationModelProvider', 'openai')
    model.fill('gpt-user-choice')
    mock_page.evaluate("onCustomModelProviderChange('conversation')")
    expect(model).to_have_value('gpt-user-choice')
    mock_page.select_option('#conversationModelProvider', 'deepseek')
    expect(model).to_have_value('')
    expect(model).not_to_have_attribute('placeholder', 'gpt-user-choice')
    model.fill('deepseek-user-choice')
    mock_page.select_option('#conversationModelProvider', 'custom')
    expect(model).to_have_value('')
    mock_page.select_option('#conversationModelProvider', 'kimi_code')
    mock_page.select_option('#conversationModelProvider', 'custom')
    expect(model).to_have_value('')

    mock_page.select_option('#conversationModelProvider', 'follow_assist')
    mock_page.select_option('#conversationModelProvider', 'openai')
    expect(model).to_have_value('')
    for follow_mode in ['follow_core', 'follow_assist']:
        model.fill('gpt-user-choice')
        mock_page.select_option('#conversationModelProvider', follow_mode)
        expect(model).to_have_value('')
        mock_page.select_option('#conversationModelProvider', 'openai')
    mock_page.evaluate("""() => {
        for (const type of ['tts']) {
            const select = document.getElementById(`${type}ModelProvider`);
            const target = Array.from(select.options).find(option =>
                option.value === 'mimo');
            select.dataset.currentProvider = 'follow_core';
            select.value = target.value;
            document.getElementById(`${type}ModelId`).value = 'user-runtime-model';
            onCustomModelProviderChange(type, true);
        }
    }""")
    expect(mock_page.locator('#ttsModelId')).to_have_value('user-runtime-model')
    model.fill('deepseek-user-choice')
    mock_page.evaluate("""() => {
        _isLoadingSavedConfig = true;
        const select = document.getElementById('conversationModelProvider');
        select.dataset.currentProvider = 'openai';
        select.value = 'deepseek';
        onCustomModelProviderChange('conversation', true);
        _isLoadingSavedConfig = false;
    }""")
    expect(model).to_have_value('deepseek-user-choice')


@pytest.mark.frontend
@pytest.mark.parametrize('api_select,follow_mode', [
    ('assistApiSelect', 'follow_assist'), ('coreApiSelect', 'follow_core'),
])
def test_model_id_picker_api_switch_clears_followed_models(mock_page: Page, running_server: str, api_select, follow_mode):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f'{running_server}/api_key')
    expect(mock_page.locator('#loading-overlay')).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector(f'#{api_select} option[value="openai"]', state='attached')
    mock_page.evaluate("""() => {
        document.getElementById('enableCustomApi').checked = true;
        toggleCustomApi();
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('conversation');
    }""")
    # The core / assist dropdown is on the provider-and-key screen and the chat-model card on
    # the advanced screen, so the test moves between the two the way a user has to.
    _open_screen(mock_page, "key")
    mock_page.select_option(f'#{api_select}', 'qwen')
    _open_screen(mock_page, "advanced")
    mock_page.select_option('#conversationModelProvider', follow_mode)
    model = mock_page.locator('#conversationModelId')
    mock_page.evaluate("document.getElementById('conversationModelId').value = 'qwen-user-model'")
    _open_screen(mock_page, "key")
    mock_page.select_option(f'#{api_select}', 'openai')
    expect(model).to_have_value('')
    mock_page.evaluate("document.getElementById('conversationModelId').value = 'gpt-user-model'")
    mock_page.dispatch_event(f'#{api_select}', 'change')
    expect(model).to_have_value('gpt-user-model')
    mock_page.evaluate("onCustomModelProviderChange('conversation')")
    expect(model).to_have_value('gpt-user-model')
    mock_page.select_option(f'#{api_select}', 'qwen')
    expect(model).to_have_value('')


@pytest.mark.frontend
def test_model_id_picker_filters_keywords_typed_while_loading(mock_page: Page, running_server: str):
    """Keywords typed before the upstream model list arrives still filter it."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    pending = []
    mock_page.route("**/api/config/list_models", lambda route: pending.append(route))
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector("#assistApiSelect option[value='qwen']", state="attached", timeout=10000)
    # The assist dropdown is on the provider-and-key screen, the chat-model card on the advanced one.
    _open_screen(mock_page, "key")
    mock_page.select_option("#assistApiSelect", "qwen")
    _open_screen(mock_page, "advanced")
    mock_page.evaluate("""() => {
        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        toggleCustomApi();
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('conversation');
    }""")

    menu = mock_page.locator("#conversationModelId-model-menu")
    mock_page.locator("#conversationModelId ~ button").click()
    expect(menu.locator(".api-provider-dropdown-empty")).to_be_visible()
    mock_page.fill("#conversationModelId", "qwen3.8")
    assert len(pending) == 1
    assert pending[0].request.post_data_json["provider_key"] == "qwen"

    pending[0].fulfill(json={"success": True, "models": [
        {"id": "deepseek-v4-flash", "name": "DeepSeek V4 Flash"},
        {"id": "qwen3.8-flash", "name": "Qwen3.8 Flash"},
        {"id": "qwen3.8-plus", "name": "Qwen3.8 Plus"},
    ]})
    options = menu.locator(".api-provider-dropdown-option")
    expect(options).to_have_count(2)
    expect(options.nth(0)).to_have_attribute("data-value", "qwen3.8-flash")
    expect(options.nth(1)).to_have_attribute("data-value", "qwen3.8-plus")


@pytest.mark.frontend
def test_model_id_picker_closes_when_another_picker_input_is_clicked(mock_page: Page, running_server: str):
    """Clicking another picker input closes the previous menu."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.route('**/api/config/list_models', lambda route: route.fulfill(
        json={'success': True, 'models': [{'id': 'qwen-test'}]},
    ))
    mock_page.goto(f'{running_server}/api_key')
    expect(mock_page.locator('#loading-overlay')).to_be_hidden(timeout=15000)
    mock_page.wait_for_selector('#assistApiSelect option[value="qwen"]', state='attached')
    # The assist dropdown is on the provider-and-key screen, the chat-model card on the advanced one.
    _open_screen(mock_page, "key")
    mock_page.select_option('#assistApiSelect', 'qwen')
    _open_screen(mock_page, "advanced")
    mock_page.evaluate("""() => {
        const enableCustomApi = document.getElementById('enableCustomApi');
        enableCustomApi.checked = true;
        toggleCustomApi();
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('conversation');
    }""")
    mock_page.locator('#conversationModelId ~ button').click()
    menu = mock_page.locator('#conversationModelId-model-menu')
    expect(menu.locator('.api-provider-dropdown-option')).to_be_visible()
    mock_page.evaluate("""() => document.getElementById('recognitionModelId')
        .dispatchEvent(new MouseEvent('click', {bubbles: true}))""")
    expect(menu).to_be_hidden()


@pytest.mark.frontend
def test_hidden_vision_slot_is_kept_on_save_and_cleared_only_on_clear(mock_page: Page, running_server: str):
    """The vision card is gone; a stored vision config survives saves until the user clears custom models."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")

    def seed_core_config(route):
        response = route.fetch()
        data = response.json()
        data.update(
            enableCustomApi=True,
            visionModelProvider="custom",
            visionModelUrl="http://127.0.0.1:11434/v1",
            visionModelId="llava",
            visionModelApiKey="",
        )
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", seed_core_config)
    mock_page.goto(f"{running_server}/api_key")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    assert mock_page.locator("#vision-model-content").count() == 0
    assert mock_page.locator("#visionModelProvider").count() == 0

    capture = """async () => {
        window.__capturedSavePayload = null;
        window.saveApiKey = async (params) => { window.__capturedSavePayload = params; };
        document.getElementById('current-api-key').dataset.hasKey = 'false';
        await save_button_down({ preventDefault() {} });
        return window.__capturedSavePayload
            || { __status: document.getElementById('status')?.textContent || '' };
    }"""
    payload = mock_page.evaluate(capture)
    assert "__status" not in payload, payload
    assert not any(key.startswith("visionModel") for key in payload)

    # A clear whose save failed is dropped when the saved settings reload.
    mock_page.evaluate("confirmClearCustomApi()")
    mock_page.evaluate("loadCurrentApiKey()")
    payload = mock_page.evaluate(capture)
    assert "__status" not in payload, payload
    assert not any(key.startswith("visionModel") for key in payload)

    mock_page.evaluate("confirmClearCustomApi()")
    # Without custom models the page asks for the provider key before saving.
    mock_page.evaluate("document.getElementById('apiKeyInput').value = 'test-key'")
    payload = mock_page.evaluate(capture)
    assert "__status" not in payload, payload
    assert payload["visionModelProvider"] == "follow_assist"
    assert payload["visionModelUrl"] == ""
    assert payload["visionModelId"] == ""
    assert payload["visionModelApiKey"] == ""


@pytest.mark.frontend
def test_chat_model_card_says_it_must_read_images(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    mock_page.goto(f"{running_server}/api_key?lang=zh-CN")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    title = mock_page.locator('#conversation-model-content').locator('xpath=..').locator('[data-i18n="api.conversationModelConfig"]')
    expect(title).to_have_text("聊天模型")
    expect(mock_page.locator('[data-i18n="api.conversationModelVisionHint"]')).to_contain_text("需要能看图")


@pytest.mark.frontend
@pytest.mark.parametrize("provider, shown", [("custom", True), ("follow_assist", False)])
def test_legacy_vision_destination_is_visible_and_can_be_stopped(mock_page: Page, running_server: str, provider, shown):
    """Images still going to a separately configured vision model are shown, with a way to stop it."""
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")

    def seed_core_config(route):
        response = route.fetch()
        data = response.json()
        data.update(
            enableCustomApi=True,
            visionModelProvider=provider,
            visionModelUrl="http://127.0.0.1:11434/v1",
            visionModelId="llava",
            visionModelApiKey="",
        )
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", seed_core_config)
    mock_page.goto(f"{running_server}/api_key?lang=zh-CN")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    # The checks below are about real visibility; the chat-model card is on the advanced screen.
    _open_screen(mock_page, "advanced")
    notice = mock_page.locator("#legacyVisionNotice")
    mock_page.evaluate("document.getElementById('custom-api-options').style.display = 'block'; toggleModelConfig('conversation')")
    expect(mock_page.locator("#conversationModelUrl")).to_be_visible()
    # Real visibility, not just the hidden attribute (.field-row sets display:flex).
    if not shown:
        expect(notice).not_to_be_visible()
        return
    expect(notice).to_be_visible()
    # Turning custom models off hides it; turning them on again shows it.
    mock_page.evaluate("document.getElementById('enableCustomApi').checked = false; toggleCustomApi(true)")
    assert mock_page.evaluate("getComputedStyle(document.getElementById('legacyVisionNotice')).display") == "none"
    mock_page.evaluate("""() => {
        document.getElementById('enableCustomApi').checked = true;
        toggleCustomApi(true);
        document.getElementById('custom-api-options').style.display = 'block';
    }""")
    expect(notice).to_be_visible()
    expect(mock_page.locator("#legacyVisionNoticeText")).to_contain_text("llava")
    expect(mock_page.locator("#legacyVisionNoticeText")).to_contain_text("127.0.0.1:11434")

    mock_page.locator("#legacyVisionStopBtn").click()
    expect(mock_page.locator("#legacyVisionNoticeText")).to_contain_text("保存后")
    payload = mock_page.evaluate("""async () => {
        window.__capturedSavePayload = null;
        window.saveApiKey = async (params) => { window.__capturedSavePayload = params; };
        document.getElementById('current-api-key').dataset.hasKey = 'false';
        await save_button_down({ preventDefault() {} });
        return window.__capturedSavePayload;
    }""")
    assert payload["visionModelId"] == "" and payload["visionModelUrl"] == ""
    assert payload["enableCustomApi"] is True



@pytest.mark.frontend
def test_legacy_vision_notice_appears_when_custom_models_are_turned_on(mock_page: Page, running_server: str):
    mock_page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")

    def seed_core_config(route):
        response = route.fetch()
        data = response.json()
        data.update(
            enableCustomApi=False,
            visionModelProvider="custom",
            visionModelUrl="http://127.0.0.1:11434/v1",
            visionModelId="llava",
        )
        route.fulfill(response=response, json=data)

    mock_page.route("**/api/config/core_api", seed_core_config)
    mock_page.goto(f"{running_server}/api_key?lang=zh-CN")
    expect(mock_page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    # The notice has to become really visible below; the chat-model card is on the advanced screen.
    _open_screen(mock_page, "advanced")
    assert mock_page.evaluate("getComputedStyle(document.getElementById('legacyVisionNotice')).display") == "none"
    mock_page.evaluate("""() => {
        document.getElementById('enableCustomApi').checked = true;
        toggleCustomApi(true);
        document.getElementById('custom-api-options').style.display = 'block';
        toggleModelConfig('conversation');
    }""")
    expect(mock_page.locator("#legacyVisionNotice")).to_be_visible()
    expect(mock_page.locator("#legacyVisionNoticeText")).to_contain_text("llava")


def _establish_free_baseline(page: Page):
    result = page.evaluate(
        """async () => {
            const cfg = await (await fetch('/api/config/page_config', { cache: 'no-store' })).json();
            const r = await fetch('/api/config/core_api', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRF-Token': cfg.autostart_csrf_token || '',
                },
                body: JSON.stringify({
                    coreApiKey: 'free-access', coreApi: 'free',
                    assistApi: 'free', enableCustomApi: false,
                }),
            });
            return await r.json();
        }"""
    )
    assert result.get("success"), f"Failed to establish free baseline: {result}"


def _open_free_advanced_settings(page: Page, server: str):
    page.add_init_script("window.localStorage.setItem('neko_tutorial_settings', 'true')")
    page.goto(f"{server}/api_key")
    expect(page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    _establish_free_baseline(page)
    page.reload()
    expect(page.locator("#loading-overlay")).to_be_hidden(timeout=15000)
    _open_screen(page, "advanced")
    page.wait_for_selector("#coreApiSelect option[value='free']", state="attached", timeout=10000)
    expect(page.locator("#coreApiSelect")).to_have_value("free", timeout=5000)


@pytest.mark.frontend
def test_pure_free_toggle_preserves_free(mock_page: Page, running_server: str):
    """Enabling then disabling custom API in a free setup leaves coreApi/assistApi as free."""
    _open_free_advanced_settings(mock_page, running_server)
    mock_page.evaluate(
        """() => {
            const cb = document.getElementById('enableCustomApi');
            cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true}));
            cb.checked = false; cb.dispatchEvent(new Event('change', {bubbles: true}));
        }"""
    )
    payload = mock_page.evaluate(
        """async () => {
            window.__captured = null;
            window.saveApiKey = async (p) => { window.__captured = JSON.parse(JSON.stringify(p)); };
            const div = document.getElementById('current-api-key');
            if (div) div.dataset.hasKey = 'false';
            await save_button_down({ preventDefault() {} });
            return window.__captured;
        }"""
    )
    assert payload is not None, "Normal free-tier toggle must not be blocked"
    assert payload["coreApi"] == "free", f"core drifted: {payload['coreApi']!r}"
    assert payload["assistApi"] == "free", f"assist drifted: {payload['assistApi']!r}"


@pytest.mark.frontend
def test_empty_dropdown_save_is_blocked(mock_page: Page, running_server: str):
    """Saving with custom API enabled while provider dropdowns are empty must be blocked."""
    _open_free_advanced_settings(mock_page, running_server)
    blocked = mock_page.evaluate(
        """async () => {
            const core = document.getElementById('coreApiSelect');
            const assist = document.getElementById('assistApiSelect');
            core.innerHTML = ''; assist.innerHTML = '';
            core.value = ''; assist.value = '';
            const cb = document.getElementById('enableCustomApi');
            cb.checked = true; cb.dispatchEvent(new Event('change', {bubbles: true}));
            window.__captured = null;
            window.saveApiKey = async (p) => { window.__captured = JSON.parse(JSON.stringify(p)); };
            const div = document.getElementById('current-api-key');
            if (div) div.dataset.hasKey = 'false';
            await save_button_down({ preventDefault() {} });
            return window.__captured === null;
        }"""
    )
    assert blocked is True, "Empty coreApi with custom API enabled must be blocked on save"

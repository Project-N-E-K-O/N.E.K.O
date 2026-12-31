import copy
from pathlib import Path
from urllib.parse import unquote

import pytest
from playwright.sync_api import Page, expect


def _open_character_card_manager(page: Page, running_server: str) -> None:
    page.goto(f"{running_server}/character_card_manager")
    page.wait_for_load_state("networkidle")
    page.wait_for_selector("body")


@pytest.mark.frontend
def test_character_card_manager_hides_pngtuber_fields_without_filtering_workshop_payloads(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        () => {
            const host = document.createElement('div');
            document.body.appendChild(host);
            buildCatgirlDetailForm('PNGTuber角色', {
                '性格': '开朗',
                'pngtuber': {
                    idle_image: '/user_pngtuber/avatar/idle.png',
                    talking_image: '/user_pngtuber/avatar/talking.png'
                },
                'pngtuber_idle_image': '/user_pngtuber/avatar/idle.png',
                'pngtuber_talking_image': '/user_pngtuber/avatar/talking.png',
                'pngtuber_happy_image': '/user_pngtuber/avatar/happy.png',
                'pngtuber_sad_image': '/user_pngtuber/avatar/sad.png',
                'pngtuber_angry_image': '/user_pngtuber/avatar/angry.png',
                'pngtuber_surprised_image': '/user_pngtuber/avatar/surprised.png'
            }, false, host);
            const pngtuberFields = [
                'pngtuber',
                'pngtuber_idle_image',
                'pngtuber_talking_image',
                'pngtuber_happy_image',
                'pngtuber_sad_image',
                'pngtuber_angry_image',
                'pngtuber_surprised_image'
            ];
            return {
                renderedFields: [...host.querySelectorAll('textarea[name]')].map(field => field.name),
                hiddenFields: pngtuberFields.filter(field => getWorkshopHiddenFields().includes(field)),
                workshopReservedFields: pngtuberFields.filter(field => getWorkshopReservedFields().includes(field))
            };
        }
        """
    )

    assert state["renderedFields"] == ['性格']
    assert state["hiddenFields"] == [
        'pngtuber',
        'pngtuber_idle_image',
        'pngtuber_talking_image',
        'pngtuber_happy_image',
        'pngtuber_sad_image',
        'pngtuber_angry_image',
        'pngtuber_surprised_image',
    ]
    assert state["workshopReservedFields"] == []


def _mount_steam_preview_dom(page: Page) -> None:
    page.evaluate(
        """
        () => {
            const existing = document.getElementById('regression-steam-host');
            if (existing) {
                existing.remove();
            }

            const host = document.createElement('div');
            host.id = 'regression-steam-host';
            host.style.width = '960px';
            host.style.margin = '0 auto';
            document.body.appendChild(host);

            window.__messages = [];
            window.__consoleErrors = [];
            window.__consoleWarnings = [];
            window.showMessage = (message, type) => {
                window.__messages.push({
                    message: String(message || ''),
                    type: String(type || '')
                });
            };
            console.error = (...args) => {
                window.__consoleErrors.push(args.map(arg => String(arg)).join(' '));
            };
            console.warn = (...args) => {
                window.__consoleWarnings.push(args.map(arg => String(arg)).join(' '));
            };

            buildSteamTabContent('RegressionCard', {}, null, host);

            const previewContainer = document.getElementById('live2d-preview-container');
            const previewContent = document.getElementById('live2d-preview-content');
            const previewCanvas = document.getElementById('live2d-preview-canvas');

            if (previewContainer) {
                previewContainer.style.height = '360px';
            }
            if (previewContent) {
                previewContent.style.width = '360px';
                previewContent.style.height = '360px';
                Object.defineProperty(previewContent, 'clientWidth', {
                    configurable: true,
                    get: () => 360
                });
                Object.defineProperty(previewContent, 'clientHeight', {
                    configurable: true,
                    get: () => 360
                });
            }
            if (previewCanvas) {
                Object.defineProperty(previewCanvas, 'clientWidth', {
                    configurable: true,
                    get: () => 360
                });
                Object.defineProperty(previewCanvas, 'clientHeight', {
                    configurable: true,
                    get: () => 360
                });
            }
        }
        """
    )


def _install_preview_stubs(page: Page, load_delay_ms: int = 0) -> None:
    page.evaluate(
        """
        (loadDelayMs) => {
            const originalFetch = window.fetch.bind(window);
            live2dPreviewManager = null;
            currentPreviewModel = null;
            window._previewMotionFiles = [];

            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;

                if (url.includes('/api/live2d/model_files_by_id/steam123')) {
                    return new Response(JSON.stringify({
                        success: true,
                        motion_files: ['motions/idle.motion3.json', 'motions/cry.motion3.json'],
                        expression_files: ['expressions/smile.exp3.json', 'expressions/hide_tail.exp3.json']
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/workshop/steam123/ATLS/ATLS.model3.json')) {
                    return new Response(JSON.stringify({
                        FileReferences: {
                            Motions: {},
                            Expressions: []
                        }
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                return originalFetch(input, init);
            };

            class FakeLive2DManager {
                constructor() {
                    window.__managerSequence = (window.__managerSequence || 0) + 1;
                    this.instanceId = window.__managerSequence;
                    this.currentModel = null;
                    this.pixi_app = this._createPixiApp('live2d-preview-canvas');
                }

                _createPixiApp(canvasId) {
                    return {
                        view: document.getElementById(canvasId),
                        stage: {},
                        renderer: {
                            screen: { width: 360, height: 360 },
                            resize(width, height) {
                                this.screen = { width, height };
                            },
                            render() {}
                        },
                        destroy() {
                            this.destroyed = true;
                        }
                    };
                }

                async initPIXI(canvasId) {
                    this.pixi_app = this._createPixiApp(canvasId);
                }

                async ensurePIXIReady(canvasId) {
                    if (!this.pixi_app) {
                        this.pixi_app = this._createPixiApp(canvasId);
                        return;
                    }
                    this.pixi_app.view = document.getElementById(canvasId);
                }

                async rebuildPIXI(canvasId) {
                    this.pixi_app = this._createPixiApp(canvasId);
                }

                async removeModel() {
                    this.currentModel = null;
                }

                async loadModel() {
                    await new Promise(resolve => setTimeout(resolve, loadDelayMs));
                    const model = {
                        anchor: { set() {} },
                        scale: {
                            x: 1,
                            y: 1,
                            set(nextX, nextY) {
                                if (typeof nextY === 'number') {
                                    this.x = nextX;
                                    this.y = nextY;
                                    return;
                                }
                                this.x = nextX;
                                this.y = nextX;
                            }
                        },
                        x: 0,
                        y: 0,
                        motionCalls: [],
                        expressionCalls: [],
                        parent: {},
                        getBounds() {
                            return { x: 0, y: 0, width: 120, height: 220 };
                        },
                        motion(group, index, priority) {
                            this.motionCalls.push({ group, index, priority });
                        },
                        expression(name) {
                            this.expressionCalls.push(name);
                        }
                    };
                    this.currentModel = model;
                    return model;
                }

                applyModelSettings() {}
            }

            window.Live2DManager = FakeLive2DManager;
            Live2DManager = FakeLive2DManager;
            window.ensureVrmModulesLoaded = async () => true;
            window.ensureMmdModulesLoaded = async () => true;
            window.VRMManager = class FakeVrmManager {
                constructor() {
                    this.renderer = {
                        setSize() {}
                    };
                    this.camera = {
                        aspect: 1,
                        updateProjectionMatrix() {}
                    };
                }

                async initThreeJS() {}

                async loadModel() {
                    return { name: 'fake-vrm-model' };
                }

                async dispose() {}
            };
            window.MMDManager = class FakeMmdManager {
                constructor() {
                    this.renderer = {
                        setSize() {}
                    };
                    this.camera = {
                        aspect: 1,
                        updateProjectionMatrix() {}
                    };
                }

                async init() {}

                async loadModel() {
                    return { name: 'fake-mmd-model' };
                }

                async loadAnimation() {}

                playAnimation() {}

                async dispose() {}
            };
        }
        """,
        load_delay_ms,
    )


@pytest.mark.frontend
def test_character_card_manager_renders_subscribed_preview_image_url_fallback(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        () => {
            const subscriptionsList = document.getElementById('subscriptions-list')
                || (() => {
                    const element = document.createElement('div');
                    element.id = 'subscriptions-list';
                    document.body.appendChild(element);
                    return element;
                })();

            allSubscriptions = [{
                publishedFileId: '42',
                title: 'Workshop Asset',
                authorName: 'Alice',
                previewUrl: '',
                previewImageUrl: '/api/steam/proxy-image?image_path=preview.png',
                timeAdded: 1710000000,
                timeUpdated: 1710001000,
                fileSizeOnDisk: 2048,
                state: { installed: true }
            }];
            currentPage = 1;
            itemsPerPage = 10;
            totalPages = 1;

            renderSubscriptionsPage();

            const cardImage = subscriptionsList.querySelector('.workshop-card .card-image');
            const cardTitle = subscriptionsList.querySelector('.workshop-card .card-title');

            return {
                imageSrc: cardImage ? cardImage.getAttribute('src') : '',
                titleText: cardTitle ? cardTitle.textContent : ''
            };
        }
        """
    )

    assert state["imageSrc"] == "/api/steam/proxy-image?image_path=preview.png"
    assert "Workshop Asset" in state["titleText"]


@pytest.mark.frontend
def test_workshop_author_avatar_in_list_and_details(mock_page: Page, running_server: str):
    owner = "76561198000000001"
    item = {"publishedFileId": "42", "title": "Card", "authorName": "Alice", "steamIDOwner": owner}
    missing = {**item, "publishedFileId": "43", "authorName": "白猫", "steamIDOwner": "76561198000000002"}
    avatar_path = f"/api/steam/workshop/author/{owner}/avatar"
    icon = Path(__file__).resolve().parents[2] / "static/icons/Steam_icon_logo.png"
    mock_page.route("**/api/steam/workshop/subscribed-items", lambda route: route.fulfill(
        json={"success": True, "items": [item, missing]},
    ))
    mock_page.route("**/api/steam/workshop/item/42", lambda route: route.fulfill(
        json={"success": True, "item": item},
    ))
    mock_page.route("**/api/steam/workshop/author/*/avatar", lambda route: (
        route.fulfill(path=icon) if route.request.url.endswith(avatar_path) else route.fulfill(status=204)
    ))
    _open_character_card_manager(mock_page, running_server)

    avatars = mock_page.locator("#subscriptions-list .author-avatar")
    expect(avatars.locator("img")).to_have_attribute("src", avatar_path)
    expect(avatars.filter(has_text="白")).to_have_text("白")
    mock_page.evaluate("viewItemDetails('42')")
    expect(mock_page.locator("#itemDetailContent .author-avatar img")).to_have_attribute("src", avatar_path)


@pytest.mark.frontend
def test_character_card_manager_voice_dropdown_prefers_clone_prefix(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const originalFetch = window.fetch.bind(window);
            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;
                const path = new URL(url, window.location.origin).pathname;

                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({
                        voices: {
                            customabc123: {
                                voice_id: 'customabc123',
                                prefix: 'Sweet01',
                                name: 'customabc123',
                                provider: 'minimax'
                            },
                            customnameonly: {
                                voice_id: 'customnameonly',
                                name: 'Readable Name',
                                provider: 'cosyvoice'
                            }
                        },
                        free_voices: {},
                        native_voices: {},
                        voice_owners: {
                            customabc123: ['缓存猫娘']
                        }
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                return originalFetch(input, init);
            };

            const select = document.createElement('select');
            document.body.appendChild(select);
            const ui = _panelCreateVoiceSelectUi(select);
            document.body.appendChild(ui.container);

            await _loadPanelVoices(select, 'customabc123');
            ui.refresh();

            const optionTexts = Array.from(select.options).map(option => ({
                value: option.value,
                text: option.textContent
            }));

            return {
                selectedText: ui.container.querySelector('.voice-select-selected')?.textContent || '',
                optionTexts
            };
        }
        """
    )

    assert state["selectedText"] == "Sweet01"
    assert {"value": "customabc123", "text": "Sweet01"} in state["optionTexts"]
    assert {"value": "customnameonly", "text": "Readable Name"} in state["optionTexts"]


@pytest.mark.frontend
def test_character_card_manager_open_voice_dropdown_stays_above_adjacent_rows(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const wrapper = document.createElement('div');
            wrapper.className = 'catgirl-panel-wrapper phase-expand';
            wrapper.style.cssText = [
                'position: fixed',
                'left: 120px',
                'top: calc(100vh - 380px)',
                'width: 720px',
                'height: 400px',
                'max-height: none',
                'z-index: 2147483647',
                'overflow: hidden',
                'opacity: 1',
                'transform: scale(0.95)',
                'transform-origin: top left',
                'transition: none'
            ].join(';');

            const host = document.createElement('div');
            host.className = 'catgirl-panel-right';
            host.style.cssText = [
                'width: 720px',
                'height: 400px',
                'max-height: none',
                'overflow: visible',
                'opacity: 1',
                'transform: none'
            ].join(';');
            wrapper.appendChild(host);

            const scrollport = document.createElement('div');
            scrollport.className = 'panel-tab-content active';
            scrollport.style.cssText = 'height: 400px; overflow-y: auto; padding: 0;';
            host.appendChild(scrollport);

            const form = document.createElement('form');
            form.className = 'settings-form-layout panel-tab-settings';
            scrollport.appendChild(form);
            document.body.appendChild(wrapper);

            const topSpacer = document.createElement('div');
            topSpacer.style.height = '320px';
            form.appendChild(topSpacer);

            function appendSelectRow(wrapperClass, values) {
                const wrapper = document.createElement('div');
                wrapper.className = `field-row-wrapper ${wrapperClass}`;

                const label = document.createElement('label');
                label.textContent = wrapperClass;
                wrapper.appendChild(label);

                const row = document.createElement('div');
                row.className = 'field-row';
                const select = document.createElement('select');
                select.className = 'voice-native-select';
                values.forEach((value, index) => {
                    const option = document.createElement('option');
                    option.value = value;
                    option.textContent = `Option ${index + 1}`;
                    select.appendChild(option);
                });
                row.appendChild(select);
                const ui = _panelCreateVoiceSelectUi(select);
                row.appendChild(ui.container);
                wrapper.appendChild(row);
                form.appendChild(wrapper);
                return { wrapper, ui };
            }

            const voice = appendSelectRow(
                'voice-row',
                Array.from({ length: 12 }, (_, index) => `voice-${index}`)
            );
            const language = appendSelectRow('language-preference-row', ['zh-CN']);

            const bottomSpacer = document.createElement('div');
            bottomSpacer.style.height = '320px';
            form.appendChild(bottomSpacer);

            const header = voice.ui.container.querySelector('.voice-select-header');
            const scrollportBefore = scrollport.getBoundingClientRect();
            const headerBefore = header.getBoundingClientRect();
            scrollport.scrollTop += (
                headerBefore.top - (scrollportBefore.top + 140 * 0.95)
            ) / 0.95;

            header.click();

            const options = voice.ui.container.querySelector('.voice-select-options');
            const languageRect = language.wrapper.getBoundingClientRect();
            const optionsRect = options.getBoundingClientRect();
            const scrollportRect = scrollport.getBoundingClientRect();
            const overlapTop = Math.max(languageRect.top, optionsRect.top);
            const overlapBottom = Math.min(languageRect.bottom, optionsRect.bottom);
            const overlapLeft = Math.max(languageRect.left, optionsRect.left);
            const overlapRight = Math.min(languageRect.right, optionsRect.right);
            const hasOverlap = overlapTop < overlapBottom && overlapLeft < overlapRight;
            const topmost = hasOverlap
                ? document.elementFromPoint(
                    (overlapLeft + overlapRight) / 2,
                    (overlapTop + overlapBottom) / 2
                )
                : null;
            const opensDown = voice.ui.container.classList.contains('open-down');
            const optionsOwnsOverlap = Boolean(topmost && options.contains(topmost));
            const optionsStayInsideScrollport = optionsRect.top >= scrollportRect.top - 1
                && optionsRect.bottom <= Math.min(scrollportRect.bottom, window.innerHeight) + 1;
            const maxHeightBeforeScale = Number.parseFloat(options.style.maxHeight);

            wrapper.getBoundingClientRect();
            wrapper.style.transition = 'transform 80ms linear';
            wrapper.style.transform = 'scale(1)';
            const transformTransition = wrapper.getAnimations().find(
                animation => animation.transitionProperty === 'transform'
            );
            if (!transformTransition) throw new Error('Expected wrapper transform transition');
            await transformTransition.finished;
            await new Promise(resolve => requestAnimationFrame(resolve));

            const optionsAfterScale = options.getBoundingClientRect();
            const scrollportAfterScale = scrollport.getBoundingClientRect();
            const maxHeightAfterScale = Number.parseFloat(options.style.maxHeight);
            const staysInsideAfterScaleEnd = optionsAfterScale.top >= scrollportAfterScale.top - 1
                && optionsAfterScale.bottom
                    <= Math.min(scrollportAfterScale.bottom, window.innerHeight) + 1;

            const headerAfterScale = header.getBoundingClientRect();
            scrollport.scrollTop += headerAfterScale.top
                - (Math.min(scrollportAfterScale.bottom, window.innerHeight) - 60);
            scrollport.dispatchEvent(new Event('scroll'));
            const optionsAfterScroll = options.getBoundingClientRect();

            return {
                opensDown,
                hasOverlap,
                optionsOwnsOverlap,
                optionsStayInsideScrollport,
                staysInsideAfterScaleEnd,
                maxHeightBeforeScale,
                maxHeightAfterScale,
                repositionsUpAfterScroll: voice.ui.container.classList.contains('open-up'),
                staysInsideScrollportAfterScroll: optionsAfterScroll.top >= scrollportRect.top - 1
                    && optionsAfterScroll.bottom
                        <= Math.min(scrollportAfterScale.bottom, window.innerHeight) + 1,
                activeRowZIndex: Number.parseInt(getComputedStyle(voice.wrapper).zIndex, 10),
                languageRowZIndex: Number.parseInt(getComputedStyle(language.wrapper).zIndex, 10)
            };
        }
        """
    )

    assert state["opensDown"] is True, state
    assert state["hasOverlap"] is True, state
    assert state["activeRowZIndex"] > state["languageRowZIndex"], state
    assert state["optionsOwnsOverlap"] is True, state
    assert state["optionsStayInsideScrollport"] is True, state
    assert state["staysInsideAfterScaleEnd"] is True, state
    assert state["maxHeightAfterScale"] < state["maxHeightBeforeScale"], state
    assert state["repositionsUpAfterScroll"] is True, state
    assert state["staysInsideScrollportAfterScroll"] is True, state


@pytest.mark.frontend
@pytest.mark.parametrize(("cleanup_warning", "retryable"), [(False, False), (True, True), (True, False)])
def test_character_language_reselect_pins_a_fallback_or_retries_cleanup(
    mock_page: Page,
    running_server: str,
    cleanup_warning: bool,
    retryable: bool,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async ({cleanupWarning, retryable}) => {
            const originalFetch = window.fetch.bind(window);
            const saves = [];
            const alerts = [];
            window.showAlert = async text => alerts.push(text);
            window.getConversationLanguagePreference = () => '';
            window.getExplicitConversationLanguagePreference = () => '';
            window.clearConversationLanguagePreference = () => {};
            window.setConversationLanguagePreference = () => {};
            window.nekoLocalMutationSecurity = {
                getMutationHeaders: async () => ({ 'X-CSRF-Token': 'test-token' })
            };
            window.fetch = async (input, init = {}) => {
                const url = typeof input === 'string' ? input : input.url;
                const path = new URL(url, window.location.origin).pathname;
                if (path === '/api/characters/character/Mimi/language-preference') {
                    if ((init.method || 'GET').toUpperCase() === 'PUT') {
                        saves.push(JSON.parse(init.body));
                        const failed = cleanupWarning && saves.length === 1;
                        return new Response(JSON.stringify({
                            success: !failed,
                            partial_success: failed,
                            recovery_backup_cleanup_failed: failed,
                            recovery_backup_cleanup_pending: failed && retryable,
                            recent_history_cleared: failed,
                            language: 'ja'
                        }), {
                            status: 200,
                            headers: { 'Content-Type': 'application/json' }
                        });
                    }
                    return new Response(JSON.stringify({
                        success: true,
                        language: cleanupWarning ? 'en' : '',
                        effective_language: 'ja'
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({
                        voices: {}, free_voices: {}, native_voices: {}
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            const host = document.createElement('div');
            document.body.appendChild(host);
            buildCatgirlDetailForm('Mimi', {}, false, host);

            const select = host.querySelector('[data-testid="character-language-preference"]');
            const customSelect = host.querySelector('.language-preference-custom-select');
            for (let attempt = 0; attempt < 50; attempt += 1) {
                if (!select.disabled && select.dataset.durableLanguagePreference !== undefined) break;
                await new Promise(resolve => setTimeout(resolve, 10));
            }

            const optionValues = Array.from(select.options).map(option => option.value);
            const before = {
                value: select.value,
                durable: select.dataset.durableLanguagePreference,
                saves: saves.length,
                disabled: select.disabled
            };
            customSelect.querySelector('.voice-select-header').click();
            customSelect.querySelector('.voice-select-option[data-value="ja"]').click();
            for (let attempt = 0; attempt < 50 && saves.length < 1; attempt += 1) {
                await new Promise(resolve => setTimeout(resolve, 10));
            }
            for (let attempt = 0; attempt < 50 && select.disabled; attempt += 1) {
                await new Promise(resolve => setTimeout(resolve, 10));
            }

            // A failed scan warns too, but has no selection to retry.
            if (cleanupWarning) {
                customSelect.querySelector('.voice-select-header').click();
                customSelect.querySelector('.voice-select-option.selected').click();
                for (let attempt = 0; attempt < 50 && select.disabled; attempt += 1) {
                    await new Promise(resolve => setTimeout(resolve, 10));
                }
            }
            // No further reselect should write after success.
            customSelect.querySelector('.voice-select-header').click();
            customSelect.querySelector('.voice-select-option.selected').click();
            await new Promise(resolve => setTimeout(resolve, 20));

            return {
                before,
                after: {
                    value: select.value,
                    durable: select.dataset.durableLanguagePreference,
                    saves,
                    disabled: select.disabled
                },
                optionValues, alerts
            };
        }
        """,
        {"cleanupWarning": cleanup_warning, "retryable": retryable},
    )

    assert state["optionValues"] == [
        "zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"
    ]
    assert len(state["alerts"]) == int(cleanup_warning)
    assert state["before"] == {
        "value": "en" if cleanup_warning else "ja", "durable": "en" if cleanup_warning else "",
        "saves": 0, "disabled": False,
    }
    expected = [{"language": "ja"}]
    if retryable:
        expected.append({"language": "ja", "retry_cleanup_only": True})
    assert state["after"] == {
        "value": "ja",
        "durable": "ja",
        "saves": expected,
        "disabled": False,
    }


@pytest.mark.frontend
def test_character_card_manager_voice_dropdown_groups_by_provider_source(
    mock_page: Page,
    running_server: str,
):
    """source-first voice picking (§5): voices grouped by "<Provider> · source".

    - registered clones grouped per provider (MiniMax / ElevenLabs clones do not mix);
    - free presets -> "Free · preset"; native -> "<Provider> · preset";
    - each source group carries data-voice-source-group and a label containing "·".
    """
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const originalFetch = window.fetch.bind(window);
            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;
                const path = new URL(url, window.location.origin).pathname;
                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({
                        voices: {
                            mm1: { voice_id: 'mm1', prefix: 'MM Voice', provider: 'minimax' },
                            el1: { voice_id: 'el1', prefix: 'EL Voice', provider: 'elevenlabs' }
                        },
                        free_voices: { playfulGirl: 'voice-tone-FREE1' },
                        native_voices: {
                            nativePuck: { prefix: 'Puck', provider: 'gemini', provider_label: 'Gemini' }
                        }
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200, headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            const select = document.createElement('select');
            document.body.appendChild(select);
            await _loadPanelVoices(select, '');

            const groups = Array.from(select.querySelectorAll('optgroup')).map(g => ({
                label: g.label,
                source: g.dataset.voiceSourceGroup || '',
                values: Array.from(g.querySelectorAll('option')).map(o => o.value)
            }));
            return { groups };
        }
        """
    )

    groups = state["groups"]
    # Separate clones into two provider groups without mixing.
    mm = next((g for g in groups if "MiniMax" in g["label"]), None)
    el = next((g for g in groups if "ElevenLabs" in g["label"]), None)
    assert mm and mm["source"] == "clone" and mm["values"] == ["mm1"]
    assert el and el["source"] == "clone" and el["values"] == ["el1"]
    assert "·" in mm["label"] and "·" in el["label"]
    # Free preset group (values are free voice_ids).
    free = next((g for g in groups if "voice-tone-FREE1" in g["values"]), None)
    assert free and free["source"] == "preset" and "·" in free["label"]
    # Native preset group (Gemini presets).
    native = next((g for g in groups if "Gemini" in g["label"]), None)
    assert native and native["source"] == "preset" and "·" in native["label"]


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("provider", "voice_id"),
    [
        ("vllm_omni", "default"),
        ("custom", "vendor-voice"),
    ],
)
def test_character_card_manager_shows_configured_custom_api_voice(
    mock_page: Page,
    running_server: str,
    provider: str,
    voice_id: str,
):
    """Configured HTTPS/WSS voices replace the unspecified placeholder when selected."""
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async ({ provider, voiceId }) => {
            window.t = (key) => ({
                'api.customModelProviderCustom': 'Custom API',
                'voice.sourcePreset': 'Preset',
                'voice.providerUnknown': 'Other',
                'character.voiceNotSet': 'Unspecified voice'
            }[key] || key);

            const originalFetch = window.fetch.bind(window);
            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;
                const path = new URL(url, window.location.origin).pathname;
                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({
                        voices: {},
                        free_voices: {},
                        native_voices: {
                            [voiceId]: {
                                prefix: voiceId,
                                provider,
                                provider_label: 'custom'
                            }
                        }
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200, headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            const select = document.createElement('select');
            document.body.appendChild(select);
            await _loadPanelVoices(select, voiceId);

            const selected = select.options[select.selectedIndex];
            const group = Array.from(select.querySelectorAll('optgroup'))
                .find(item => Array.from(item.querySelectorAll('option'))
                    .some(option => option.value === voiceId));
            return {
                value: select.value,
                selectedText: selected ? selected.textContent : '',
                groupLabel: group ? group.label : '',
                unspecifiedSelected: select.options[0] ? select.options[0].selected : true
            };
        }
        """,
        {"provider": provider, "voiceId": voice_id},
    )

    assert state == {
        "value": voice_id,
        "selectedText": voice_id,
        "groupLabel": "Custom API · Preset",
        "unspecifiedSelected": False,
    }


@pytest.mark.frontend
def test_character_card_manager_localizes_free_api_native_voice_provider_label(
    mock_page: Page,
    running_server: str,
):
    """Backend catalog labels can be Chinese; the character voice picker localizes the provider name."""
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            window.t = (key) => ({
                'voice.providerFreeApi': 'Free API',
                'voice.providerFree': 'Free',
                'voice.providerUnknown': 'Other',
                'voice.sourcePreset': 'Preset',
                'voice.sourceClone': 'Clone',
                'voice.sourceDesign': 'Voice Design',
                'voice.nativeVoice.qingchunshaonv': 'Youthful Girl',
                'voice.nativeVoice.wenrounansheng': 'Gentle Male Voice'
            }[key] || key);

            const originalFetch = window.fetch.bind(window);
            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;
                const path = new URL(url, window.location.origin).pathname;
                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({
                        voices: {},
                        free_voices: {},
                        native_voices: {
                            qingchunshaonv: {
                                prefix: '青春少女',
                                provider: 'free',
                                provider_label: '免费 API'
                            },
                            wenrounansheng: {
                                prefix: '温柔男声',
                                provider: 'free',
                                provider_label: '免费 API'
                            }
                        }
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200, headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            const select = document.createElement('select');
            document.body.appendChild(select);
            await _loadPanelVoices(select, '');
            const labels = Array.from(select.querySelectorAll('optgroup')).map(group => group.label);
            const optionTexts = Array.from(select.querySelectorAll('option')).map(option => option.textContent);
            return { labels, optionTexts };
        }
        """
    )

    assert "Free API · Preset" in state["labels"]
    assert all("免费 API" not in label for label in state["labels"])
    assert "Youthful Girl" in state["optionTexts"]
    assert "Gentle Male Voice" in state["optionTexts"]
    assert "青春少女" not in state["optionTexts"]
    assert "温柔男声" not in state["optionTexts"]


@pytest.mark.frontend
def test_character_card_manager_creates_tag_scroll_buttons_for_dynamic_wrapper(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    _mount_steam_preview_dom(mock_page)

    state = mock_page.evaluate(
        """
        async () => {
            const wrapper = document.getElementById('character-card-tags-wrapper');
            const tagsContainer = document.getElementById('character-card-tags-container');
            const maxScrollLeft = 240;
            let scrollLeftValue = 0;

            Object.defineProperty(wrapper, 'clientWidth', {
                configurable: true,
                get: () => 180
            });
            Object.defineProperty(wrapper, 'scrollWidth', {
                configurable: true,
                get: () => 420
            });
            Object.defineProperty(wrapper, 'scrollLeft', {
                configurable: true,
                get: () => scrollLeftValue,
                set: value => {
                    scrollLeftValue = value;
                }
            });

            wrapper.scrollBy = ({ left }) => {
                scrollLeftValue = Math.max(0, Math.min(maxScrollLeft, scrollLeftValue + left));
            };

            ['tag-one', 'tag-two', 'tag-three', 'tag-four'].forEach(tag => {
                addCharacterCardTag('character-card', tag);
            });

            updateCharacterCardTagScrollControls();

            const leftButton = document.getElementById('character-card-tags-scroll-left');
            const rightButton = document.getElementById('character-card-tags-scroll-right');

            const snapshot = () => ({
                leftDisabled: !!leftButton.disabled,
                rightDisabled: !!rightButton.disabled,
                leftHidden: leftButton.classList.contains('is-hidden'),
                rightHidden: rightButton.classList.contains('is-hidden'),
                scrollLeft: scrollLeftValue
            });

            const start = snapshot();
            rightButton.click();
            await new Promise(resolve => setTimeout(resolve, 260));
            const afterFirstScroll = snapshot();
            rightButton.click();
            await new Promise(resolve => setTimeout(resolve, 260));
            const afterSecondScroll = snapshot();

            return {
                tagCount: tagsContainer.querySelectorAll('.tag').length,
                start,
                afterFirstScroll,
                afterSecondScroll
            };
        }
        """
    )

    assert state["tagCount"] == 4
    assert state["start"]["leftDisabled"] is True
    assert state["start"]["rightDisabled"] is False
    assert state["start"]["leftHidden"] is False
    assert state["start"]["rightHidden"] is False
    assert state["afterFirstScroll"]["scrollLeft"] > 0
    assert state["afterFirstScroll"]["leftDisabled"] is False
    assert state["afterSecondScroll"]["rightDisabled"] is True


@pytest.mark.frontend
def test_character_card_tag_scroll_buttons_leave_once_the_row_is_wide_enough(
    mock_page: Page,
    running_server: str,
):
    """The buttons take room themselves: widths between the two must not keep them on screen."""
    _open_character_card_manager(mock_page, running_server)
    _mount_steam_preview_dom(mock_page)

    state = mock_page.evaluate(
        """
        async () => {
            const settle = () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            addCharacterCardTag('character-card', 'W'.repeat(30));
            const wrapper = document.getElementById('character-card-tags-wrapper');
            const shell = wrapper.parentElement;
            const buttons = [...shell.querySelectorAll('.tag-scroll-button')];
            const shown = () => buttons.map(button => getComputedStyle(button).display !== 'none');
            const tagWidth = Math.ceil(wrapper.querySelector('.tag').getBoundingClientRect().width);

            shell.style.width = (tagWidth - 40) + 'px';
            await settle();
            const narrow = shown();
            // Wide enough for the tag alone, not for the tag plus both buttons.
            shell.style.width = (tagWidth + 10) + 'px';
            await settle();
            return { narrow, wide: shown(), fits: wrapper.scrollWidth <= wrapper.clientWidth };
        }
        """
    )

    assert state == {"narrow": [True, True], "wide": [False, False], "fits": True}


@pytest.mark.frontend
def test_character_card_manager_renders_and_opens_cards_when_model_scan_never_resolves(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const originalFetch = window.fetch.bind(window);
            let live2dModelScanRequests = 0;

            window.fetch = async (input, init) => {
                const url = typeof input === 'string' ? input : input.url;

                if (url.endsWith('/api/live2d/models')) {
                    live2dModelScanRequests += 1;
                    return new Promise(() => {});
                }

                if (url.endsWith('/api/model/vrm/models')) {
                    return new Response(JSON.stringify({ success: true, models: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/api/model/mmd/models')) {
                    return new Response(JSON.stringify({ success: true, models: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/api/characters/') || url.endsWith('/api/characters')) {
                    return new Response(JSON.stringify({
                        '主人': {},
                        '当前猫娘': '模拟猫娘',
                        '猫娘': {
                            '模拟猫娘': {
                                '档案名': '模拟猫娘',
                                'description': '迁移后角色管理应能直接显示',
                                '关键词': ['迁移', '回归']
                            }
                        }
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/api/characters/character-card/list')) {
                    return new Response(JSON.stringify({ success: true, character_cards: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/api/characters/current_catgirl')) {
                    return new Response(JSON.stringify({ current_catgirl: '模拟猫娘' }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/api/characters/card-faces')) {
                    return new Response(JSON.stringify({ success: true, names: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                if (url.endsWith('/api/characters/card-metas')) {
                    return new Response(JSON.stringify({ success: true, metas: {} }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }

                return originalFetch(input, init);
            };

            const startedAt = performance.now();
            const loadResult = await Promise.race([
                loadCharacterCards().then(() => 'resolved'),
                new Promise(resolve => setTimeout(() => resolve('timeout'), 900))
            ]);
            const elapsedMs = performance.now() - startedAt;

            const card = document.querySelector('.chara-card-item');
            card?.click();
            await new Promise(resolve => setTimeout(resolve, 80));

            return {
                loadResult,
                elapsedMs,
                live2dModelScanRequests,
                cardCount: document.querySelectorAll('.chara-card-item').length,
                cardName: card?.querySelector('.card-name')?.textContent || '',
                selectExists: !!document.querySelector('#character-card-select'),
                selectOptions: Array.from(document.querySelectorAll('#character-card-select option'))
                    .map(option => option.textContent),
                panelOpen: !!document.querySelector('.catgirl-panel-overlay'),
                profileName: document.querySelector('.catgirl-panel-overlay input[name="档案名"]')?.value || '',
                saveButtonExists: !!document.querySelector('.catgirl-panel-overlay #save-button')
            };
        }
        """
    )

    assert state["loadResult"] == "resolved"
    assert state["elapsedMs"] < 900
    assert state["live2dModelScanRequests"] >= 1
    assert state["cardCount"] == 1
    assert state["cardName"] == "模拟猫娘"
    if state["selectExists"]:
        assert "模拟猫娘" in state["selectOptions"]
    assert state["panelOpen"] is True
    assert state["profileName"] == "模拟猫娘"
    assert state["saveButtonExists"] is True


@pytest.mark.frontend
def test_character_card_manager_localizes_master_profile_builtin_field_labels(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        () => {
            window.t = (key) => {
                const translations = {
                    'character.profileName': 'Profile Name',
                    'character.required': '*',
                    'character.rename': 'Rename',
                    'character.renameMasterTitle': 'Rename My Profile',
                    'character.deleteField': 'Delete Field',
                    'character.addMasterField': 'Add Field',
                    'character.saveMaster': 'Save My Profile',
                    'character.cancel': 'Cancel',
                    'characterProfile.labels.昵称': 'Nickname',
                    'characterProfile.labels.性别': 'Gender'
                };
                return Object.prototype.hasOwnProperty.call(translations, key) ? translations[key] : key;
            };

            renderMasterForm({
                '档案名': 'Master',
                '昵称': 'Yuki',
                '性别': 'Female',
                '喜欢的食物': 'cookies'
            });

            const rows = Array.from(document.querySelectorAll('#master-form .field-row-wrapper'));
            return rows.map(row => ({
                label: row.querySelector('label')?.textContent || '',
                name: row.querySelector('input, textarea')?.getAttribute('name') || '',
                value: row.querySelector('input, textarea')?.value || ''
            }));
        }
        """
    )

    by_name = {row["name"]: row for row in state}
    assert by_name["档案名"]["label"].startswith("Profile Name")
    assert by_name["昵称"]["label"] == "Nickname"
    assert by_name["性别"]["label"] == "Gender"
    assert by_name["喜欢的食物"]["label"] == "喜欢的食物"
    assert by_name["昵称"]["value"] == "Yuki"
    assert by_name["喜欢的食物"]["value"] == "cookies"


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("viewport", "floats"),
    [
        ({"width": 1440, "height": 900}, False),
        ({"width": 720, "height": 560}, True),
        ({"width": 560, "height": 900}, True),
    ],
    ids=["sidebar", "smallest-window", "phone-width"],
)
def test_master_profile_unfolds_under_the_avatar_without_moving_the_cards(
    mock_page: Page,
    running_server: str,
    viewport: dict[str, int],
    floats: bool,
):
    """A wide window unfolds it inside the sidebar; a narrow one drops a sheet from the top row."""
    mock_page.set_viewport_size(viewport)
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const wait = (ms) => new Promise(resolve => setTimeout(resolve, ms));
            const master = { '档案名': 'Master Profile' };
            for (let index = 1; index <= 14; index += 1) {
                master['需要完整显示的设定名称 ' + index] = '第 ' + index + ' 项完整内容';
            }
            renderMasterForm(master);
            const section = document.getElementById('master-profile-section');
            const trigger = document.getElementById('master-profile-header');
            const content = document.getElementById('master-profile-content');
            const rect = (element) => {
                const { left, top, width } = element.getBoundingClientRect();
                return [left, top, width].map(Math.round).join(' ');
            };
            const around = () => [
                document.querySelector('.main-content'), document.getElementById('workshop-tabs'),
                document.getElementById('open-cloudsave-manager-btn'), trigger,
            ].map(rect).join(' | ');

            const before = around();
            const closed = {
                expanded: trigger.getAttribute('aria-expanded'),
                inert: content.hasAttribute('inert'),
                visibility: getComputedStyle(content).visibility,
            };
            trigger.click();
            const snapshots = [around()];
            await wait(100);
            snapshots.push(around());
            await wait(500);
            snapshots.push(around());

            const rows = Array.from(content.querySelectorAll('.setting-field-row'));
            const scroller = getComputedStyle(content).position === 'absolute' ? content : document.getElementById('sidebar');
            const addButton = content.querySelector('#master-profile-add-actions button');
            addButton.scrollIntoView({ block: 'nearest' });
            await wait(50);
            const scrollRect = scroller.getBoundingClientRect();
            const addRect = addButton.getBoundingClientRect();
            const open = {
                expanded: trigger.getAttribute('aria-expanded'),
                inert: content.hasAttribute('inert'),
                position: getComputedStyle(content).position,
                stable: snapshots.every(snapshot => snapshot === before),
                rowCount: rows.length,
                rowsComplete: rows.every(row => {
                    const label = row.querySelector('label');
                    return row.querySelector('textarea')?.dataset.autoResizeAttached === 'true'
                        && row.querySelector('.setting-field-delete')?.getAttribute('aria-label')
                        && label.scrollWidth <= label.clientWidth + 1
                        && row.getBoundingClientRect().right <= section.getBoundingClientRect().right + window.innerWidth * Number(
                            getComputedStyle(content).position === 'absolute');
                }),
                lastActionReachable: addRect.bottom <= scrollRect.bottom + 1 && addRect.top >= scrollRect.top - 1,
                insideWindow: scrollRect.right <= window.innerWidth && scrollRect.bottom <= window.innerHeight + 1,
                pageOverflowsX: document.documentElement.scrollWidth > window.innerWidth + 1,
                litPrimaries: Array.from(document.querySelectorAll('#sidebar .nk-btn--primary')).length,
            };
            trigger.click();
            await wait(600);
            return { closed, open, after: {
                stable: around() === before,
                inert: content.hasAttribute('inert'),
                visibility: getComputedStyle(content).visibility,
            } };
        }
        """
    )

    assert state["closed"] == {"expanded": "false", "inert": True, "visibility": "hidden"}
    opened = state["open"]
    assert opened["expanded"] == "true" and opened["inert"] is False
    assert (opened["position"] == "absolute") is floats
    assert opened["stable"] is True
    assert opened["rowCount"] == 14 and opened["rowsComplete"] is True
    assert opened["lastActionReachable"] is True
    assert opened["insideWindow"] is True and opened["pageOverflowsX"] is False
    # The page already has one lit button (new character), so saving here stays unlit.
    assert opened["litPrimaries"] == 0
    assert state["after"] == {"stable": True, "inert": True, "visibility": "hidden"}


@pytest.mark.frontend
def test_master_profile_keyboard_path_and_focus(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    active = "() => document.activeElement?.id || document.activeElement?.name || document.activeElement?.tagName"
    inside = "() => Boolean(document.activeElement?.closest('#master-profile-content'))"
    mock_page.evaluate("() => renderMasterForm({ '档案名': 'Master', '昵称': 'Yuki' })")

    mock_page.locator("#master-profile-header").focus()
    mock_page.keyboard.press("Tab")
    assert mock_page.evaluate(inside) is False
    assert mock_page.evaluate(active) != "master-profile-rename"

    mock_page.locator("#master-profile-header").focus()
    mock_page.keyboard.press("Enter")
    mock_page.wait_for_timeout(500)
    assert mock_page.evaluate(active) == "master-profile-header"
    mock_page.keyboard.press("Tab")
    assert mock_page.evaluate(active) == "master-profile-rename"
    mock_page.keyboard.press("Tab")
    assert mock_page.evaluate(active) == "master-avatar"

    # A prompt opened from inside keeps the focus to itself.
    mock_page.locator("#master-profile-add-actions .btn.add").click()
    common_overlay = mock_page.locator(".modal-overlay")
    common_overlay.wait_for(state="visible")
    mock_page.wait_for_timeout(120)
    assert mock_page.evaluate("() => Boolean(document.activeElement?.closest('.modal-overlay'))")
    common_overlay.locator(".modal-btn-secondary").click()
    common_overlay.wait_for(state="detached")

    # Folding it while the focus is inside hands the focus back to the header.
    mock_page.locator("#master-form textarea[name='昵称']").focus()
    mock_page.evaluate("() => toggleMasterSection()")
    assert mock_page.evaluate(active) == "master-profile-header"


@pytest.mark.frontend
def test_master_profile_says_so_when_it_cannot_be_saved(
    mock_page: Page,
    running_server: str,
):
    """The page's own toast drops ordinary errors, which used to make a refused save look like nothing happened."""
    _open_character_card_manager(mock_page, running_server)
    mock_page.evaluate("() => { renderMasterForm({}); toggleMasterSection(true); }")
    mock_page.locator("#save-master-btn").click()
    alert = mock_page.locator(".modal-overlay")
    alert.wait_for(state="visible")
    assert alert.locator(".modal-body").inner_text().strip()
    alert.locator(".modal-btn-primary").click()
    alert.wait_for(state="detached")

    mock_page.route("**/api/characters/master", lambda route: route.fulfill(status=503, json={"error": "disk is full"}))
    mock_page.evaluate("() => renderMasterForm({ '档案名': 'Master', '昵称': 'Yuki' })")
    mock_page.locator("#master-form textarea[name='昵称']").fill("Yuki2")
    mock_page.evaluate("() => saveMasterForm()")
    alert.wait_for(state="visible")
    assert "disk is full" in alert.locator(".modal-body").inner_text()


@pytest.mark.frontend
def test_master_profile_sheet_closes_on_escape_and_outside_press_but_the_sidebar_stays_open(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    expanded = "() => document.getElementById('master-profile-header').getAttribute('aria-expanded')"

    mock_page.set_viewport_size({"width": 720, "height": 560})
    mock_page.locator("#master-profile-header").click()
    mock_page.wait_for_timeout(500)
    mock_page.keyboard.press("Escape")
    assert mock_page.evaluate(expanded) == "false"
    mock_page.locator("#master-profile-header").click()
    mock_page.wait_for_timeout(500)
    mock_page.mouse.click(360, 545)
    assert mock_page.evaluate(expanded) == "false"

    mock_page.set_viewport_size({"width": 1240, "height": 940})
    mock_page.locator("#master-profile-header").click()
    mock_page.wait_for_timeout(500)
    mock_page.keyboard.press("Escape")
    mock_page.mouse.click(1100, 900)
    assert mock_page.evaluate(expanded) == "true"


@pytest.mark.frontend
def test_master_add_field_prompt_keeps_fade_out_final_frame_until_removal(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const originalSetTimeout = window.setTimeout;
            const nativeSetTimeout = originalSetTimeout.bind(window);
            const wait = (ms) => new Promise(resolve => nativeSetTimeout(resolve, ms));

            renderMasterForm({ '档案名': 'Master' });
            document.querySelector('#master-profile-add-actions .btn.add').click();
            const overlay = document.querySelector('.modal-overlay');
            overlay.querySelector('.modal-input').value = 'Stable Field';

            let delayedRemoval = false;
            let resolveCloseScheduled;
            const closeScheduled = new Promise(resolve => { resolveCloseScheduled = resolve; });
            window.setTimeout = (callback, delay, ...args) => {
                if (!delayedRemoval && delay === 200) {
                    delayedRemoval = true;
                    resolveCloseScheduled();
                    return nativeSetTimeout(callback, 420, ...args);
                }
                return nativeSetTimeout(callback, delay, ...args);
            };

            let opacityAfterFadeOut;
            let connectedAfterFadeOut;
            let closingFillMode;
            try {
                overlay.querySelector('.modal-btn-primary').click();
                await Promise.race([
                    closeScheduled,
                    new Promise((_, reject) => nativeSetTimeout(
                        () => reject(new Error('Expected 200ms close cleanup timer was not scheduled within 1500ms')),
                        1500,
                    )),
                ]);
                await wait(280);
                opacityAfterFadeOut = getComputedStyle(overlay).opacity;
                connectedAfterFadeOut = overlay.isConnected;
                closingFillMode = getComputedStyle(overlay).animationFillMode;
            } finally {
                window.setTimeout = originalSetTimeout;
            }
            await wait(200);

            return {
                opacityAfterFadeOut,
                connectedAfterFadeOut,
                closingFillMode,
                removedAfterCleanup: !overlay.isConnected,
                fieldCount: document.querySelectorAll('#master-form textarea[name="Stable Field"]').length,
            };
        }
        """
    )

    assert state == {
        "opacityAfterFadeOut": "0",
        "connectedAfterFadeOut": True,
        "closingFillMode": "forwards",
        "removedAfterCleanup": True,
        "fieldCount": 1,
    }


@pytest.mark.frontend
def test_character_card_manager_saved_new_field_survives_immediate_reopen_with_stale_reload(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
            const waitFor = async (predicate, timeout = 2500) => {
                const startedAt = Date.now();
                while (Date.now() - startedAt < timeout) {
                    if (predicate()) return true;
                    await sleep(25);
                }
                return false;
            };

            const originalFetch = window.fetch.bind(window);
            const staleCharacters = {
                '主人': {},
                '当前猫娘': '缓存猫娘',
                '猫娘': {
                    '缓存猫娘': {
                        '描述': '旧描述'
                    }
                }
            };
            const savedBodies = [];
            const characterFetchCaches = [];

            window.showMessage = () => {};
            window.showAutoSaveToast = () => {};
            window.showPrompt = async () => '追加设定';
            window.showAlert = async () => {};
            window.showAlertDialog = async () => {};
            window.fetch = async (input, init = {}) => {
                const rawUrl = typeof input === 'string' ? input : input.url;
                const url = new URL(rawUrl, window.location.origin);
                const path = decodeURIComponent(url.pathname);
                const method = String(init.method || 'GET').toUpperCase();

                if (path === '/api/characters/catgirl/缓存猫娘' && method === 'PUT') {
                    savedBodies.push(JSON.parse(init.body || '{}'));
                    return new Response(JSON.stringify({ success: true }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters' && method === 'GET') {
                    characterFetchCaches.push(init.cache || '');
                    return new Response(JSON.stringify(staleCharacters), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/character-card/list') {
                    return new Response(JSON.stringify({ success: true, character_cards: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/current_catgirl') {
                    return new Response(JSON.stringify({ current_catgirl: '缓存猫娘' }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/card-faces') {
                    return new Response(JSON.stringify({ success: true, names: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/card-metas') {
                    return new Response(JSON.stringify({ success: true, metas: {} }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({ voices: {}, free_voices: {}, voice_owners: {} }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/live2d/models') {
                    return new Response(JSON.stringify([]), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/model/vrm/models' || path === '/api/model/mmd/models') {
                    return new Response(JSON.stringify({ success: true, models: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            window.characterCards = [{
                id: 1,
                name: '缓存猫娘',
                originalName: '缓存猫娘',
                description: '旧描述',
                tags: [],
                rawData: { '描述': '旧描述' }
            }];
            window._workshopCurrentCatgirl = '缓存猫娘';
            window._cardFaceNames = new Set();
            window._cardMetas = {};
            renderCharaCardsView();

            document.querySelector('.chara-card-item')?.click();
            await waitFor(() => !!document.querySelector('.catgirl-panel-overlay #panel-add-catgirl-field-btn'));

            document.querySelector('.catgirl-panel-overlay #panel-add-catgirl-field-btn').click();
            await waitFor(() => !!document.querySelector('.catgirl-panel-overlay textarea[name="追加设定"]'));
            const newField = document.querySelector('.catgirl-panel-overlay textarea[name="追加设定"]');
            newField.value = '保存后的内容';
            newField.dispatchEvent(new Event('input', { bubbles: true }));
            newField.dispatchEvent(new Event('change', { bubbles: true }));

            document.querySelector('.catgirl-panel-overlay #save-button').click();
            await waitFor(() => savedBodies.length > 0);
            await waitFor(() => {
                return !document.querySelector('.catgirl-panel-overlay form[data-submitting="true"]');
            });

            const valueAfterSave = document.querySelector('.catgirl-panel-overlay textarea[name="追加设定"]')?.value || '';
            await closeCatgirlPanel();
            await sleep(850);

            document.querySelector('.chara-card-item')?.click();
            await waitFor(() => !!document.querySelector('.catgirl-panel-overlay textarea[name="追加设定"]'));
            const valueAfterReopen = document.querySelector('.catgirl-panel-overlay textarea[name="追加设定"]')?.value || '';
            const cachedRawData = (window.characterCards || [])[0]?.rawData || {};

            return {
                savedBodies,
                characterFetchCaches,
                valueAfterSave,
                valueAfterReopen,
                cachedRawData
            };
        }
        """
    )

    assert state["savedBodies"][0]["追加设定"] == "保存后的内容"
    assert "no-store" in state["characterFetchCaches"]
    assert state["valueAfterSave"] == "保存后的内容"
    assert state["valueAfterReopen"] == "保存后的内容"
    assert state["cachedRawData"]["追加设定"] == "保存后的内容"


@pytest.mark.frontend
def test_character_card_manager_keeps_numeric_field_creation_order(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
            const waitFor = async (predicate, timeout = 2500) => {
                const startedAt = Date.now();
                while (Date.now() - startedAt < timeout) {
                    if (predicate()) return true;
                    await sleep(25);
                }
                return false;
            };

            const originalFetch = window.fetch.bind(window);
            const savedBodies = [];
            window.showMessage = () => {};
            window.showAutoSaveToast = () => {};
            window.showAlertDialog = async () => {};

            window.fetch = async (input, init = {}) => {
                const rawUrl = typeof input === 'string' ? input : input.url;
                const url = new URL(rawUrl, window.location.origin);
                const path = decodeURIComponent(url.pathname);
                const method = String(init.method || 'GET').toUpperCase();

                if (path === '/api/characters/catgirl/顺序猫' && method === 'PUT') {
                    savedBodies.push(JSON.parse(init.body || '{}'));
                    return new Response(JSON.stringify({ success: true }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters' && method === 'GET') {
                    return new Response(JSON.stringify({
                        '主人': {},
                        '当前猫娘': '顺序猫',
                        '猫娘': {
                            '顺序猫': {
                                '1': '数字字段',
                                '喵喵喵': '文字字段',
                                '_reserved': { field_order: ['喵喵喵', '1'] }
                            }
                        }
                    }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/current_catgirl') {
                    return new Response(JSON.stringify({ current_catgirl: '顺序猫' }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/character-card/list') {
                    return new Response(JSON.stringify({ success: true, character_cards: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/card-faces') {
                    return new Response(JSON.stringify({ success: true, names: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/card-metas') {
                    return new Response(JSON.stringify({ success: true, metas: {} }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/voices') {
                    return new Response(JSON.stringify({ voices: {}, free_voices: {}, voice_owners: {} }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/custom_tts_voices') {
                    return new Response(JSON.stringify({ success: true, voices: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/live2d/models') {
                    return new Response(JSON.stringify([]), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/model/vrm/models' || path === '/api/model/mmd/models') {
                    return new Response(JSON.stringify({ success: true, models: [] }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            window.characterCards = [{
                id: 1,
                name: '顺序猫',
                originalName: '顺序猫',
                description: '',
                tags: [],
                rawData: {
                    '1': '数字字段',
                    '喵喵喵': '文字字段',
                    _reserved: { field_order: ['喵喵喵', '1'] }
                }
            }];
            window._workshopCurrentCatgirl = '顺序猫';
            window._cardFaceNames = new Set();
            window._cardMetas = {};
            renderCharaCardsView();

            document.querySelector('.chara-card-item')?.click();
            await waitFor(() => document.querySelectorAll('.catgirl-panel-overlay textarea[name]').length >= 2);
            const targetFieldNames = new Set(['喵喵喵', '1']);
            const beforeSaveOrder = Array.from(document.querySelectorAll('.catgirl-panel-overlay textarea[name]'))
                .map(el => el.getAttribute('name'))
                .filter(name => targetFieldNames.has(name));

            document.querySelector('.catgirl-panel-overlay #save-button').click();
            await waitFor(() => savedBodies.length > 0);

            return {
                beforeSaveOrder,
                savedOrder: savedBodies[0]._field_order || []
            };
        }
        """
    )

    assert state["beforeSaveOrder"] == ["喵喵喵", "1"]
    assert state["savedOrder"] == ["喵喵喵", "1"]


@pytest.mark.frontend
def test_character_card_manager_workshop_upload_preserves_field_order(
    mock_page: Page,
    running_server: str,
):
    """Workshop uploads strip reserved system fields, including _reserved carrying order; ensure creation order
    survives in top-level _field_order, or numeric keys reorder when downloaders enumerate object keys."""
    _open_character_card_manager(mock_page, running_server)

    uploaded = mock_page.evaluate(
        """
        async () => {
            const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
            const waitFor = async (predicate, timeout = 2500) => {
                const startedAt = Date.now();
                while (Date.now() - startedAt < timeout) {
                    if (predicate()) return true;
                    await sleep(25);
                }
                return false;
            };

            const originalFetch = window.fetch.bind(window);
            const uploadBodies = [];
            window.showMessage = () => {};
            window.showAutoSaveToast = () => {};
            window.showAlertDialog = async () => {};
            // 模型判定走真实逻辑会牵扯大量全局状态，这里直接放行，把断言聚焦在字段顺序上。
            window.isDefaultModel = () => false;
            window.isStaticDefaultLive2DModel = () => false;

            window.fetch = async (input, init = {}) => {
                const rawUrl = typeof input === 'string' ? input : input.url;
                const url = new URL(rawUrl, window.location.origin);
                const path = decodeURIComponent(url.pathname);
                const method = String(init.method || 'GET').toUpperCase();

                if (path === '/api/steam/workshop/prepare-upload' && method === 'POST') {
                    uploadBodies.push(JSON.parse(init.body || '{}'));
                    return new Response(JSON.stringify({ success: true }), {
                        status: 200,
                        headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            // handleUploadToWorkshop 会读页面上的描述输入框；测试页面未必挂载它，按需补一个。
            if (!document.getElementById('character-card-description')) {
                const descInput = document.createElement('textarea');
                descInput.id = 'character-card-description';
                document.body.appendChild(descInput);
            }

            const card = {
                id: 9301,
                name: '顺序猫',
                originalName: '顺序猫',
                description: '用于工坊上传顺序回归',
                tags: [],
                rawData: {
                    '1': '数字字段',
                    '喵喵喵': '文字字段',
                    '描述': '用于工坊上传顺序回归',
                    _reserved: { field_order: ['喵喵喵', '1'] }
                }
            };
            window.characterCards = [card];
            // expandCharacterCardSection 第一行即设置 currentCharacterCardId；后续填表副作用与本用例无关，吞掉即可。
            try { expandCharacterCardSection(card); } catch (_) {}
            // 放在 expand 之后，避免被其填充逻辑覆盖，保证模型校验直接通过。
            window.currentCharacterCardModelType = 'live2d';
            window.currentCharacterCardModel = '顺序猫模型';

            await handleUploadToWorkshop();
            await waitFor(() => uploadBodies.length > 0);

            const charaData = uploadBodies.length ? uploadBodies[0].charaData : null;
            return {
                fieldOrder: (charaData && charaData._field_order) || null,
                hasReserved: !!(charaData && charaData._reserved)
            };
        }
        """
    )

    assert uploaded["fieldOrder"] == ["喵喵喵", "1"]
    assert uploaded["hasReserved"] is False


@pytest.mark.frontend
def test_character_card_manager_scan_import_keeps_model_fields_and_order(
    mock_page: Page,
    running_server: str,
):
    """Workshop character-card imports (scanCharaFile) must preserve model fields such as live2d/model_type,
    while sorting custom fields by explicit _field_order. Applying render-time reserved-name filtering would lose model bindings."""
    _open_character_card_manager(mock_page, running_server)

    added = mock_page.evaluate(
        """
        async () => {
            const sleep = (ms) => new Promise(resolve => setTimeout(resolve, ms));
            const waitFor = async (predicate, timeout = 2500) => {
                const startedAt = Date.now();
                while (Date.now() - startedAt < timeout) {
                    if (predicate()) return true;
                    await sleep(25);
                }
                return false;
            };

            const originalFetch = window.fetch.bind(window);
            const addBodies = [];
            window.showMessage = () => {};
            window.showAlert = () => {};

            const charaJson = {
                '档案名': '顺序猫',
                'live2d': '测试模型',
                'model_type': 'live2d',
                '1': '数字字段',
                '喵喵喵': '文字字段',
                '_field_order': ['喵喵喵', '1']
            };

            window.fetch = async (input, init = {}) => {
                const rawUrl = typeof input === 'string' ? input : input.url;
                const url = new URL(rawUrl, window.location.origin);
                const path = decodeURIComponent(url.pathname);
                const method = String(init.method || 'GET').toUpperCase();

                if (path === '/api/steam/workshop/read-file') {
                    return new Response(JSON.stringify({ success: true, content: JSON.stringify(charaJson) }), {
                        status: 200, headers: { 'Content-Type': 'application/json' }
                    });
                }
                if (path === '/api/characters/catgirl' && method === 'POST') {
                    addBodies.push(JSON.parse(init.body || '{}'));
                    return new Response(JSON.stringify({ success: true }), {
                        status: 200, headers: { 'Content-Type': 'application/json' }
                    });
                }
                return originalFetch(input, init);
            };

            await scanCharaFile('顺序猫.chara.json', '99887', '顺序猫');
            await waitFor(() => addBodies.length > 0);
            return addBodies[0] || null;
        }
        """
    )

    assert added is not None
    # P1: preserve model fields; filtering them loses model bindings and opens the wrong model or none.
    assert added["live2d"] == "测试模型"
    assert added["model_type"] == "live2d"
    assert added["live2d_item_id"] == "99887"
    # Preserve custom fields and their explicit creation order together.
    assert added["1"] == "数字字段"
    assert added["喵喵喵"] == "文字字段"
    assert added["_field_order"] == ["喵喵喵", "1"]


@pytest.mark.frontend
def test_character_card_manager_live2d_preview_loads_after_regression_fixes(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    _mount_steam_preview_dom(mock_page)
    _install_preview_stubs(mock_page, load_delay_ms=30)

    state = mock_page.evaluate(
        """
        async () => {
            window._currentCardRawData = {
                _reserved: {
                    avatar: {
                        live2d: {
                            idle_animation: 'cry.motion3.json'
                        }
                    }
                }
            };

            await loadLive2DModelByName('ATLS', {
                name: 'ATLS',
                path: '/workshop/steam123/ATLS/ATLS.model3.json',
                item_id: 'steam123'
            });

            await new Promise(resolve => setTimeout(resolve, 180));

            const motionOptions = Array.from(
                document.querySelectorAll('#preview-motion-select option')
            ).map(option => option.value).filter(Boolean);
            const expressionOptions = Array.from(
                document.querySelectorAll('#preview-expression-select option')
            ).map(option => option.value).filter(Boolean);

            return {
                title: document.getElementById('model-preview-title')?.textContent || '',
                canvasDisplay: document.getElementById('live2d-preview-canvas')?.style.display || '',
                placeholderDisplay: document.querySelector('#live2d-preview-content .preview-placeholder')?.style.display || '',
                controlsDisplay: document.getElementById('live2d-preview-controls')?.style.display || '',
                hasCurrentModel: !!live2dPreviewManager?.currentModel,
                selectedModelName: selectedModelInfo?.name || '',
                refreshButtonDisplay: document.getElementById('live2d-refresh-btn')?.style.display || '',
                selectedMotion: document.getElementById('preview-motion-select')?.value || '',
                configuredIdleAnimations: live2dPreviewManager?._userIdleAnimations || [],
                motionCalls: currentPreviewModel?.motionCalls || [],
                motionOptions,
                expressionOptions,
                messages: window.__messages,
                consoleErrors: window.__consoleErrors
            };
        }
        """
    )

    assert state["title"] == "Live2D"
    assert state["canvasDisplay"] != "none"
    assert state["placeholderDisplay"] == "none"
    assert state["hasCurrentModel"] is True
    assert state["selectedModelName"] == "ATLS"
    assert state["refreshButtonDisplay"] == "flex"
    assert "motions/idle.motion3.json" in state["motionOptions"]
    assert "hide_tail" in state["expressionOptions"]
    assert state["selectedMotion"] == "motions/cry.motion3.json"
    assert state["configuredIdleAnimations"] == ["cry.motion3.json"]
    assert state["motionCalls"] == [{"group": "PreviewAll", "index": 1, "priority": 3}]
    assert not any(
        "Failed to load Live2D model by name" in entry
        or "Live2D preview is not ready" in entry
        for entry in state["consoleErrors"]
    )
    assert not [entry for entry in state["messages"] if entry["type"] == "error"]


@pytest.mark.frontend
def test_character_card_manager_preview_play_buttons_trigger_live2d_actions(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    _mount_steam_preview_dom(mock_page)
    _install_preview_stubs(mock_page, load_delay_ms=30)

    state = mock_page.evaluate(
        """
        async () => {
            await loadLive2DModelByName('ATLS', {
                name: 'ATLS',
                path: '/workshop/steam123/ATLS/ATLS.model3.json',
                item_id: 'steam123'
            });

            await new Promise(resolve => setTimeout(resolve, 180));

            window.__previewMotionCalls = [];
            window.__previewExpressionCalls = [];

            currentPreviewModel.motion = (group, index, priority) => {
                window.__previewMotionCalls.push({ group, index, priority });
            };
            currentPreviewModel.expression = (name) => {
                window.__previewExpressionCalls.push(name);
            };

            document.getElementById('preview-motion-select').value = 'motions/cry.motion3.json';
            document.getElementById('preview-expression-select').value = 'hide_tail';
            document.getElementById('preview-play-motion-btn').click();
            document.getElementById('preview-play-expression-btn').click();

            return {
                motionCalls: window.__previewMotionCalls || [],
                expressionCalls: window.__previewExpressionCalls || [],
                messages: window.__messages,
                consoleErrors: window.__consoleErrors
            };
        }
        """
    )

    assert state["motionCalls"] == [{"group": "PreviewAll", "index": 1, "priority": 3}]
    assert state["expressionCalls"] == ["hide_tail"]
    assert not any(
        "Failed to play motion:" in entry
        or "Failed to play expression:" in entry
        for entry in state["consoleErrors"]
    )
    assert not [entry for entry in state["messages"] if entry["type"] == "error"]


@pytest.mark.frontend
@pytest.mark.parametrize(
    ("switch_target", "model_path", "expected_title", "expected_visible_container"),
    (
        ("vrm", "/static/vrm/Fake/Fake.vrm", "VRM", "vrm-preview-container"),
        ("mmd", "/static/mmd/Fake/Fake.pmx", "MMD", "mmd-preview-container"),
    ),
)
def test_character_card_manager_cancels_stale_live2d_when_switching_to_3d_preview(
    mock_page: Page,
    running_server: str,
    switch_target: str,
    model_path: str,
    expected_title: str,
    expected_visible_container: str,
):
    _open_character_card_manager(mock_page, running_server)
    _mount_steam_preview_dom(mock_page)
    _install_preview_stubs(mock_page, load_delay_ms=180)

    state = mock_page.evaluate(
        """
        async ({ switchTarget, modelPath }) => {
            const live2dPromise = loadLive2DModelByName('ATLS', {
                name: 'ATLS',
                path: '/workshop/steam123/ATLS/ATLS.model3.json',
                item_id: 'steam123'
            });

            const switchPromise = switchTarget === 'vrm'
                ? loadVrmPreview(modelPath, {})
                : loadMmdPreview(modelPath, {});

            await Promise.allSettled([live2dPromise, switchPromise]);
            await new Promise(resolve => setTimeout(resolve, 260));

            return {
                title: document.getElementById('model-preview-title')?.textContent || '',
                live2dCanvasDisplay: document.getElementById('live2d-preview-canvas')?.style.display || '',
                refreshButtonDisplay: document.getElementById('live2d-refresh-btn')?.style.display || '',
                vrmDisplay: document.getElementById('vrm-preview-container')?.style.display || '',
                mmdDisplay: document.getElementById('mmd-preview-container')?.style.display || '',
                hasCurrentLive2dModel: !!live2dPreviewManager?.currentModel,
                hasCurrentPreviewModel: !!currentPreviewModel,
                selectedModelName: selectedModelInfo?.name || '',
                messages: window.__messages,
                consoleErrors: window.__consoleErrors
            };
        }
        """,
        {
            "switchTarget": switch_target,
            "modelPath": model_path,
        },
    )

    assert state["title"] == expected_title
    assert state["live2dCanvasDisplay"] == "none"
    assert state["refreshButtonDisplay"] == "none"
    assert state["hasCurrentLive2dModel"] is False
    assert state["hasCurrentPreviewModel"] is False
    assert state["selectedModelName"] == ""
    assert state["vrmDisplay"] == ("block" if expected_visible_container == "vrm-preview-container" else "none")
    assert state["mmdDisplay"] == ("block" if expected_visible_container == "mmd-preview-container" else "none")
    assert not any(
        "Failed to load Live2D model by name" in entry
        or "[Workshop VRM] 加载预览失败:" in entry
        or "[Workshop MMD] 加载预览失败:" in entry
        for entry in state["consoleErrors"]
    )


@pytest.mark.frontend
def test_character_card_manager_clear_preview_resets_refresh_state(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    _mount_steam_preview_dom(mock_page)
    _install_preview_stubs(mock_page, load_delay_ms=30)

    state = mock_page.evaluate(
        """
        async () => {
            await loadLive2DModelByName('ATLS', {
                name: 'ATLS',
                path: '/workshop/steam123/ATLS/ATLS.model3.json',
                item_id: 'steam123'
            });

            await new Promise(resolve => setTimeout(resolve, 180));
            await clearAllModelPreviews(true);

            return {
                canvasDisplay: document.getElementById('live2d-preview-canvas')?.style.display || '',
                placeholderDisplay: document.querySelector('#live2d-preview-content .preview-placeholder')?.style.display || '',
                refreshButtonDisplay: document.getElementById('live2d-refresh-btn')?.style.display || '',
                selectedModelName: selectedModelInfo?.name || '',
                hasCurrentPreviewModel: !!currentPreviewModel,
                messages: window.__messages,
                consoleErrors: window.__consoleErrors
            };
        }
        """
    )

    assert state["canvasDisplay"] == "none"
    assert state["placeholderDisplay"] == "flex"
    assert state["refreshButtonDisplay"] == "none"
    assert state["selectedModelName"] == ""
    assert state["hasCurrentPreviewModel"] is False
    assert not any(
        "清除Live2D预览失败:" in entry
        for entry in state["consoleErrors"]
    )
    assert not [entry for entry in state["messages"] if entry["type"] == "error"]


@pytest.mark.frontend
def test_character_card_manager_panel_close_recreates_live2d_preview_context(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)
    _install_preview_stubs(mock_page, load_delay_ms=0)

    state = mock_page.evaluate(
        """
        async () => {
            window.__messages = [];
            window.__consoleErrors = [];
            window.__consoleWarnings = [];
            window.showMessage = (message, type) => {
                window.__messages.push({
                    message: String(message || ''),
                    type: String(type || '')
                });
            };
            console.error = (...args) => {
                window.__consoleErrors.push(args.map(arg => String(arg)).join(' '));
            };
            console.warn = (...args) => {
                window.__consoleWarnings.push(args.map(arg => String(arg)).join(' '));
            };

            const mountPanelPreview = () => {
                const existing = document.querySelector('.catgirl-panel-overlay');
                if (existing) {
                    existing.remove();
                }

                const overlay = document.createElement('div');
                overlay.className = 'catgirl-panel-overlay active';
                const wrapper = document.createElement('div');
                wrapper.className = 'catgirl-panel-wrapper phase-expand';
                overlay.appendChild(wrapper);

                const host = document.createElement('div');
                host.id = 'regression-steam-host';
                host.style.width = '960px';
                host.style.margin = '0 auto';
                wrapper.appendChild(host);
                document.body.appendChild(overlay);

                buildSteamTabContent('RegressionCard', {}, null, host);

                const previewContainer = document.getElementById('live2d-preview-container');
                const previewContent = document.getElementById('live2d-preview-content');
                const previewCanvas = document.getElementById('live2d-preview-canvas');

                if (previewContainer) {
                    previewContainer.style.height = '360px';
                }
                if (previewContent) {
                    previewContent.style.width = '360px';
                    previewContent.style.height = '360px';
                    Object.defineProperty(previewContent, 'clientWidth', {
                        configurable: true,
                        get: () => 360
                    });
                    Object.defineProperty(previewContent, 'clientHeight', {
                        configurable: true,
                        get: () => 360
                    });
                }
                if (previewCanvas) {
                    Object.defineProperty(previewCanvas, 'clientWidth', {
                        configurable: true,
                        get: () => 360
                    });
                    Object.defineProperty(previewCanvas, 'clientHeight', {
                        configurable: true,
                        get: () => 360
                    });
                }
            };

            mountPanelPreview();
            await loadLive2DModelByName('ATLS', {
                name: 'ATLS',
                path: '/workshop/steam123/ATLS/ATLS.model3.json',
                item_id: 'steam123'
            });
            await new Promise(resolve => setTimeout(resolve, 120));

            const firstManagerId = live2dPreviewManager?.instanceId || null;
            const firstCanvas = document.getElementById('live2d-preview-canvas');
            const firstPixiApp = live2dPreviewManager?.pixi_app || null;

            await closeCatgirlPanel();

            const managerAfterClose = live2dPreviewManager;
            const firstCanvasConnectedAfterClose = firstCanvas ? firstCanvas.isConnected : null;
            const firstPixiAppDestroyed = firstPixiApp ? firstPixiApp.destroyed === true : null;

            mountPanelPreview();
            await loadLive2DModelByName('ATLS', {
                name: 'ATLS',
                path: '/workshop/steam123/ATLS/ATLS.model3.json',
                item_id: 'steam123'
            });
            await new Promise(resolve => setTimeout(resolve, 120));

            return {
                firstManagerId,
                secondManagerId: live2dPreviewManager?.instanceId || null,
                managerClearedOnClose: managerAfterClose === null,
                firstCanvasConnectedAfterClose,
                firstPixiAppDestroyed,
                hasCurrentModelAfterReopen: !!live2dPreviewManager?.currentModel,
                hasCurrentPreviewModelAfterReopen: !!currentPreviewModel,
                canvasDisplayAfterReopen: document.getElementById('live2d-preview-canvas')?.style.display || '',
                refreshButtonDisplayAfterReopen: document.getElementById('live2d-refresh-btn')?.style.display || '',
                consoleErrors: window.__consoleErrors,
                messages: window.__messages
            };
        }
        """
    )

    assert state["firstManagerId"] is not None
    assert state["secondManagerId"] is not None
    assert state["firstManagerId"] != state["secondManagerId"]
    assert state["managerClearedOnClose"] is True
    assert state["firstCanvasConnectedAfterClose"] is False
    assert state["firstPixiAppDestroyed"] is True
    assert state["hasCurrentModelAfterReopen"] is True
    assert state["hasCurrentPreviewModelAfterReopen"] is True
    assert state["canvasDisplayAfterReopen"] != "none"
    assert state["refreshButtonDisplayAfterReopen"] == "flex"
    assert not any(
        "清除Live2D预览失败:" in entry
        or "Failed to initialize Live2D preview:" in entry
        or "Failed to load Live2D model by name:" in entry
        for entry in state["consoleErrors"]
    )
    assert not [entry for entry in state["messages"] if entry["type"] == "error"]


@pytest.mark.frontend
def test_character_card_manager_card_assist_avatar_toggles_companion(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            if (window._cardCompanion) {
                _companionTeardown(window._cardCompanion);
                _companionDestroy(window._cardCompanion);
                window._cardCompanion = null;
            }

            const form = document.createElement('form');
            form.id = 'catgirl-form-card-assist-regression';
            const field = document.createElement('textarea');
            field.name = 'Personality';
            form.appendChild(field);
            document.body.appendChild(form);

            openCardAssistCompanion(form, 'RegressionCard', false);
            const panel = document.querySelector('.card-companion-panel');
            const avatar = panel ? panel.querySelector('.card-companion-avatar') : null;
            const avatarImg = avatar ? avatar.querySelector('img') : null;
            const minimize = panel ? panel.querySelector('.card-companion-minimize') : null;
            const avatarImgStyle = avatarImg ? window.getComputedStyle(avatarImg) : null;
            const avatarImgObjectPosition = avatarImgStyle ? avatarImgStyle.objectPosition : null;
            const avatarImgTransform = avatarImgStyle ? avatarImgStyle.transform : null;
            const panelTransitionBeforeCollapse = panel ? window.getComputedStyle(panel).transitionProperty : null;
            if (panel) panel.classList.add('card-companion-dragging');
            const draggingTransition = panel ? window.getComputedStyle(panel).transitionProperty : null;
            if (panel) panel.classList.remove('card-companion-dragging');

            const before = panel ? panel.classList.contains('card-companion-minimized') : null;
            const avatarRectBefore = avatar ? avatar.getBoundingClientRect() : null;
            if (avatar) avatar.click();
            const collapsingRightAfterClick = panel
                ? panel.classList.contains('card-companion-collapsing')
                : null;
            const collapsingTransition = panel ? window.getComputedStyle(panel).transitionProperty : null;
            const avatarRectDuringCollapse = avatar ? avatar.getBoundingClientRect() : null;
            await new Promise(resolve => setTimeout(resolve, 420));
            const afterFirstClick = panel ? panel.classList.contains('card-companion-minimized') : null;
            const ariaAfterFirstClick = avatar ? avatar.getAttribute('aria-expanded') : null;
            const minimizedRect = panel ? panel.getBoundingClientRect() : null;
            const minimizedBorderRadius = panel ? window.getComputedStyle(panel).borderRadius : null;
            const minimizedAnimationName = panel ? window.getComputedStyle(panel).animationName : null;
            const titleDisplayWhenMinimized = panel
                ? window.getComputedStyle(panel.querySelector('.card-companion-title')).display
                : null;
            const closeDisplayWhenMinimized = panel
                ? window.getComputedStyle(panel.querySelector('.card-companion-close')).display
                : null;
            const dragStartX = minimizedRect ? minimizedRect.left + minimizedRect.width / 2 : 0;
            const dragStartY = minimizedRect ? minimizedRect.top + minimizedRect.height / 2 : 0;
            if (avatar) {
                avatar.dispatchEvent(new PointerEvent('pointerdown', {
                    bubbles: true,
                    cancelable: true,
                    pointerId: 17,
                    button: 0,
                    clientX: dragStartX,
                    clientY: dragStartY
                }));
                window.dispatchEvent(new PointerEvent('pointermove', {
                    bubbles: true,
                    cancelable: true,
                    pointerId: 17,
                    clientX: dragStartX - 34,
                    clientY: dragStartY + 22
                }));
                await new Promise(resolve => setTimeout(resolve, 260));
                window.dispatchEvent(new PointerEvent('pointerup', {
                    bubbles: true,
                    cancelable: true,
                    pointerId: 17,
                    clientX: dragStartX - 34,
                    clientY: dragStartY + 22
                }));
                avatar.click();
            }
            await new Promise(resolve => setTimeout(resolve, 40));
            const afterMinimizedDrag = panel ? panel.classList.contains('card-companion-minimized') : null;
            const minimizedRectAfterDrag = panel ? panel.getBoundingClientRect() : null;
            const transformAfterMinimizedDrag = panel ? window.getComputedStyle(panel).transform : null;
            if (window._cardCompanion) {
                _companionSetMinimized(window._cardCompanion, false);
            }
            await new Promise(resolve => setTimeout(resolve, 420));
            const afterSecondClick = panel ? panel.classList.contains('card-companion-minimized') : null;
            const ariaAfterSecondClick = avatar ? avatar.getAttribute('aria-expanded') : null;

            if (window._cardCompanion) {
                _companionTeardown(window._cardCompanion);
                _companionDestroy(window._cardCompanion);
                window._cardCompanion = null;
            }
            form.remove();

            return {
                hasPanel: !!panel,
                hasAvatar: !!avatar,
                hasMinimize: !!minimize,
                panelTransitionBeforeCollapse,
                draggingTransition,
                collapsingTransition,
                before,
                afterFirstClick,
                afterSecondClick,
                collapsingRightAfterClick,
                avatarLeftBefore: avatarRectBefore ? Math.round(avatarRectBefore.left) : null,
                avatarTopBefore: avatarRectBefore ? Math.round(avatarRectBefore.top) : null,
                avatarWidthBefore: avatarRectBefore ? Math.round(avatarRectBefore.width) : null,
                avatarHeightBefore: avatarRectBefore ? Math.round(avatarRectBefore.height) : null,
                avatarWidthDuringCollapse: avatarRectDuringCollapse ? Math.round(avatarRectDuringCollapse.width) : null,
                avatarHeightDuringCollapse: avatarRectDuringCollapse ? Math.round(avatarRectDuringCollapse.height) : null,
                minimizedLeft: minimizedRect ? Math.round(minimizedRect.left) : null,
                minimizedTop: minimizedRect ? Math.round(minimizedRect.top) : null,
                minimizedWidth: minimizedRect ? Math.round(minimizedRect.width) : null,
                minimizedHeight: minimizedRect ? Math.round(minimizedRect.height) : null,
                minimizedBorderRadius,
                minimizedAnimationName,
                afterMinimizedDrag,
                transformAfterMinimizedDrag,
                minimizedTopAfterDrag: minimizedRectAfterDrag ? Math.round(minimizedRectAfterDrag.top) : null,
                titleDisplayWhenMinimized,
                closeDisplayWhenMinimized,
                avatarSrc: avatarImg ? avatarImg.getAttribute('src') : null,
                avatarImgObjectPosition,
                avatarImgTransform,
                avatarRole: avatar ? avatar.getAttribute('role') : null,
                avatarTabIndex: avatar ? avatar.getAttribute('tabindex') : null,
                ariaAfterFirstClick,
                ariaAfterSecondClick
            };
        }
        """
    )

    assert state["hasPanel"] is True
    assert state["hasAvatar"] is True
    assert state["hasMinimize"] is False
    assert "width" not in state["panelTransitionBeforeCollapse"].split(", ")
    assert "height" not in state["panelTransitionBeforeCollapse"].split(", ")
    assert state["draggingTransition"] == "none"
    assert "width" in state["collapsingTransition"].split(", ")
    assert "height" in state["collapsingTransition"].split(", ")
    assert state["before"] is False
    assert state["collapsingRightAfterClick"] is True
    assert state["afterFirstClick"] is True
    assert state["afterSecondClick"] is False
    assert abs(state["avatarWidthDuringCollapse"] - state["avatarWidthBefore"]) <= 1
    assert abs(state["avatarHeightDuringCollapse"] - state["avatarHeightBefore"]) <= 1
    assert abs(state["minimizedLeft"] - state["avatarLeftBefore"]) <= 1
    assert abs(state["minimizedTop"] - state["avatarTopBefore"]) <= 1
    assert abs(state["minimizedWidth"] - state["avatarWidthBefore"]) <= 1
    assert abs(state["minimizedHeight"] - state["avatarHeightBefore"]) <= 1
    assert state["minimizedBorderRadius"] == "50%"
    assert state["minimizedAnimationName"] == "cardCompanionBallGlow"
    assert state["afterMinimizedDrag"] is True
    assert state["transformAfterMinimizedDrag"] == "none"
    assert state["titleDisplayWhenMinimized"] == "none"
    assert state["closeDisplayWhenMinimized"] == "none"
    assert state["avatarSrc"].endswith("/api/characters/catgirl/YUI/card-face")
    assert state["avatarImgObjectPosition"] == "50% 8%"
    assert state["avatarImgTransform"] == "matrix(1.02, 0, 0, 1.02, 0, 3)"
    assert state["avatarRole"] == "button"
    assert state["avatarTabIndex"] == "0"
    assert state["ariaAfterFirstClick"] == "false"
    assert state["ariaAfterSecondClick"] == "true"


@pytest.mark.frontend
def test_character_card_manager_builtin_name_follows_saved_model_binding(
    mock_page: Page,
    running_server: str,
):
    # A user-imported model may share a built-in name; the scan keeps the static one under
    # the plain name and suffixes the user copy, so the saved binding decides.
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        () => {
            const staticEntry = { name: 'yui-sister', path: '/static/yui-sister/yui-sister.model3.json', source: 'static' };
            const userEntry = {
                name: 'yui-sister_documents',
                path: '/user_live2d/yui-sister/yui-sister.model3.json',
                source: 'documents'
            };
            const card = (assetSource, modelPath) => ({
                _reserved: { avatar: { asset_source: assetSource, live2d: { model_path: modelPath } } }
            });
            const relative = 'yui-sister/yui-sister.model3.json';
            const check = (models, data) => {
                window.allModels = models;
                window.currentCharacterCardModel = 'yui-sister';
                window.currentCharacterCardModelSource = 'static';
                return isStaticDefaultLive2DModel('yui-sister', data);
            };
            return {
                localWithUserCopy: check([staticEntry, userEntry], card('local_imported', relative)),
                localWithoutUserCopy: check([staticEntry], card('local', relative)),
                builtinWithUserCopy: check([staticEntry, userEntry], card('builtin', relative)),
                legacyUserPrefix: check([staticEntry, userEntry], card('', '/user_live2d/yui-sister/yui-sister.model3.json')),
                legacyRelative: check([staticEntry, userEntry], card('', relative)),
                uploadLookupLocal: (findCardLive2DModelInfo([userEntry], 'yui-sister', card('local_imported', relative)) || {}).name,
                uploadLookupBuiltin: findCardLive2DModelInfo([userEntry], 'yui-sister', card('builtin', relative)) || null,
                previewLookupLocal: findCardLive2DModelInfo([staticEntry, userEntry], 'yui-sister', card('local_imported', relative)).path,
                previewLookupBuiltin: findCardLive2DModelInfo([staticEntry, userEntry], 'yui-sister', card('builtin', relative)).path,
            };
        }
        """
    )

    assert state == {
        "localWithUserCopy": False,
        "localWithoutUserCopy": True,
        "builtinWithUserCopy": True,
        "legacyUserPrefix": False,
        "legacyRelative": True,
        "uploadLookupLocal": "yui-sister_documents",
        "uploadLookupBuiltin": None,
        "previewLookupLocal": "/user_live2d/yui-sister/yui-sister.model3.json",
        "previewLookupBuiltin": "/static/yui-sister/yui-sister.model3.json",
    }


@pytest.mark.frontend
def test_character_card_manager_ignores_older_switch_response_after_newer_commit(
    mock_page: Page,
    running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            let resolveB;
            let resolveC;
            const bResponse = new Promise(resolve => { resolveB = resolve; });
            const cResponse = new Promise(resolve => { resolveC = resolve; });
            const originalFetch = window.fetch.bind(window);
            const broadcasts = [];
            // The page opens its shared channel at startup. Observe successful
            // native sends on that channel, including an already-open instance.
            const postMessage = BroadcastChannel.prototype.postMessage;
            const originalSwitch = window.handleCatgirlSwitch;
            BroadcastChannel.prototype.postMessage = function (message) {
                const result = postMessage.call(this, message);
                if (this.name === 'neko_page_channel' && message.action === 'catgirl_switched') {
                    broadcasts.push(message);
                }
                return result;
            };
            try {
                window.handleCatgirlSwitch = async () => {};
                window._workshopCurrentCatgirl = 'A';
                window._workshopCurrentCatgirlRevision = 0;

                window.fetch = async (input, init = {}) => {
                    const raw = typeof input === 'string' ? input : input.url;
                    const url = new URL(raw, window.location.origin);
                    if (url.pathname === '/api/characters/current_catgirl'
                        && String(init.method || 'GET').toUpperCase() === 'POST') {
                        const body = JSON.parse(init.body || '{}');
                        if (body.catgirl_name === 'B') return bResponse;
                        if (body.catgirl_name === 'C') return cResponse;
                    }
                    return originalFetch(input, init);
                };

                const first = window.applyCurrentCatgirlSelection('B', { oldCatgirl: 'A' });
                const second = window.applyCurrentCatgirlSelection('C', { oldCatgirl: 'B' });
                resolveC(new Response(JSON.stringify({ success: true, switch_revision: 802 }), {
                    status: 200, headers: { 'Content-Type': 'application/json' }
                }));
                const committed = await second;
                const afterC = {
                    name: window._workshopCurrentCatgirl,
                    revision: window._workshopCurrentCatgirlRevision
                };

                resolveB(new Response(JSON.stringify({ success: true, switch_revision: 801 }), {
                    status: 200, headers: { 'Content-Type': 'application/json' }
                }));
                const stale = await first;
                const finalState = {
                    name: window._workshopCurrentCatgirl,
                    revision: window._workshopCurrentCatgirlRevision,
                    broadcasts: broadcasts.map(item => ({
                        new_catgirl: item.new_catgirl,
                        switch_revision: item.switch_revision
                    }))
                };
                return { afterC, finalState, committed, stale };
            } finally {
                window.fetch = originalFetch;
                window.handleCatgirlSwitch = originalSwitch;
                BroadcastChannel.prototype.postMessage = postMessage;
            }
        }
        """
    )

    assert state['committed'] is True
    assert state['stale'] is False
    assert state['afterC'] == {'name': 'C', 'revision': 802}
    assert state['finalState']['name'] == 'C'
    assert state['finalState']['revision'] == 802
    assert state['finalState']['broadcasts'] == [
        {'new_catgirl': 'C', 'switch_revision': 802},
    ]


@pytest.mark.frontend
@pytest.mark.parametrize("late_snapshot", ["older", "failed", "preflight"])
def test_cards_refresh_cannot_erase_newer_switch_receipt(
    mock_page: Page, running_server: str, late_snapshot: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async lateSnapshot => {
            const originalFetch = window.fetch.bind(window);
            const response = data => new Response(JSON.stringify(data), {
                status: 200, headers: { 'Content-Type': 'application/json' }
            });
            let signalGet, releaseSnapshot;
            const getStarted = new Promise(resolve => { signalGet = resolve; });
            const oldSnapshot = new Promise(resolve => { releaseSnapshot = resolve; });
            // The stale preflight case starts with A selectable in the visible UI.
            window._workshopCurrentCatgirl = lateSnapshot === 'preflight' ? 'D' : 'A';
            window._workshopCurrentCatgirlRevision = lateSnapshot === 'preflight' ? 799 : 800;
            window.fetch = async (input, init = {}) => {
                const url = new URL(typeof input === 'string' ? input : input.url, location.origin);
                if (url.pathname === '/api/characters') return response({ '猫娘': { A: {}, C: {} } });
                if (url.pathname.endsWith('/voice_mode_status')) return response({ is_voice_mode: false });
                if (url.pathname !== '/api/characters/current_catgirl') return originalFetch(input, init);
                if (String(init.method || 'GET').toUpperCase() === 'POST') {
                    return response({ success: true, switch_revision: 802 });
                }
                signalGet();
                await oldSnapshot;
                if (lateSnapshot === 'failed') throw new Error('late refresh unavailable');
                return response({ current_catgirl: 'A', switch_revision: 800 });
            };
            try {
                const refresh = lateSnapshot === 'preflight' ? workshopSwitchCatgirl('A') : loadCharacterCards();
                await Promise.race([getStarted, new Promise((_, reject) =>
                    setTimeout(() => reject(new Error('current-character read did not start')), 5000))]);
                await applyCurrentCatgirlSelection('C', { oldCatgirl: 'A' });
                const afterSwitch = [window._workshopCurrentCatgirl, window._workshopCurrentCatgirlRevision];
                releaseSnapshot();
                await refresh;
                return { afterSwitch, afterRefresh: [window._workshopCurrentCatgirl, window._workshopCurrentCatgirlRevision] };
            } finally {
                window.fetch = originalFetch;
            }
        }
        """,
        late_snapshot,
    )
    assert state["afterSwitch"] == ["C", 802]
    assert state["afterRefresh"] == ["C", 802]

@pytest.mark.frontend
def test_rescue_preflight_keeps_current_switch_revision(
    mock_page: Page, running_server: str,
):
    _open_character_card_manager(mock_page, running_server)

    state = mock_page.evaluate(
        """
        async () => {
            const originalFetch = window.fetch.bind(window);
            window.fetch = async input => {
                const url = new URL(typeof input === 'string' ? input : input.url, location.origin);
                if (url.pathname === '/api/characters/current_catgirl') {
                    return new Response(JSON.stringify({
                        current_catgirl: '../legacy-name',
                        switch_revision: 901
                    }), { status: 200, headers: { 'Content-Type': 'application/json' } });
                }
                return originalFetch(input);
            };
            try {
                return await ensureCanModifyCardsOutsideVoiceMode();
            } finally {
                window.fetch = originalFetch;
            }
        }
        """
    )

    assert state["ok"] is True
    assert state["currentCatgirl"] == "../legacy-name"
    assert state["switchRevision"] == 901
    assert state["skippedVoiceCheckForInvalidName"] is True


CARD_SAVE = "/api/characters/catgirl/缓存猫娘"


class _HeldSaves(list):
    """Saves of one card that wait for the test to answer, next to the card the backend has on disk."""

    def __init__(self):
        self.card = {"性格": "安静", "爱好": "看书"}
        self.other_cards = {}
        self.reads = 0
        self.readable = True

    def write(self, route) -> None:
        """What the backend does with a save before it answers."""
        data = route.request.post_data_json
        self.card = {key: value for key, value in data.items() if key not in ("档案名", "_field_order")}
        self.card["_reserved"] = {"field_order": data["_field_order"]}

    def store(self, route) -> None:
        self.write(route)
        route.fulfill(json={"success": True})

    def read(self, route) -> None:
        self.reads += 1
        if not self.readable:
            route.fulfill(status=500, json={})
            return
        route.fulfill(json={"主人": {}, "当前猫娘": "缓存猫娘", "猫娘": {"缓存猫娘": self.card, **self.other_cards}})


def _open_card(page: Page, name: str = "缓存猫娘") -> None:
    page.locator(".chara-card-item").filter(has_text=name).locator(".card-name").click()
    page.wait_for_selector("#catgirl-panel-wrapper textarea[name='爱好'][data-auto-save-attached='true']")


def _open_card_and_hold_its_saves(page: Page, running_server: str, other_cards: dict | None = None) -> _HeldSaves:
    """Open one card. Every save of it waits in the returned list until the test answers."""
    held = _HeldSaves()
    held.other_cards = other_cards or {}
    page.route("**/api/characters", lambda route: held.read(route)
               if route.request.method == "GET" else route.continue_())
    page.route("**/api/characters/catgirl/*", lambda route: held.append(route)
               if _is_card_save(route.request) else route.continue_())
    # The first-visit guide would cover parts of the panel.
    page.add_init_script("localStorage.setItem('neko_tutorial_chara_manager', 'true')")
    _open_character_card_manager(page, running_server)
    _open_card(page)
    held.reads = 0
    return held


def _is_card_save(request) -> bool:
    return request.method == "PUT" and unquote(request.url).endswith(CARD_SAVE)


def _wait_for_save(page: Page, held: list, count: int) -> None:
    for _ in range(200):
        if len(held) >= count:
            return
        page.wait_for_timeout(10)
    raise AssertionError("leaving the field did not save it")


def _leave_field(page: Page, held: list, field) -> None:
    before = len(held)
    field.evaluate("node => { node.focus(); node.blur(); }")
    _wait_for_save(page, held, before + 1)


@pytest.mark.frontend
def test_card_edits_made_while_a_save_is_on_its_way_still_count_as_unsaved(mock_page: Page, running_server: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    hobby = panel.locator("textarea[name='爱好']")
    save_button = panel.locator("#save-button")

    def answer() -> None:
        with mock_page.expect_response(lambda response: _is_card_save(response.request)):
            held[-1].fulfill(json={"success": True})
        mock_page.wait_for_timeout(200)

    trait.fill("活泼")
    _leave_field(mock_page, held, trait)
    hobby.fill("画画")
    answer()
    assert save_button.is_visible()
    _leave_field(mock_page, held, hobby)
    assert held[-1].request.post_data_json == {
        "档案名": "缓存猫娘", "性格": "活泼", "爱好": "画画", "_field_order": ["性格", "爱好"],
    }
    answer()
    assert save_button.is_hidden()

    trait.fill("傲娇")
    _leave_field(mock_page, held, trait)
    panel.locator(".field-row-wrapper:has(textarea[name='爱好']) .btn.delete").click()
    answer()
    assert save_button.is_visible()
    trait.fill("温柔")
    _leave_field(mock_page, held, trait)
    assert "爱好" not in held[-1].request.post_data_json
    answer()
    assert save_button.is_hidden()

    # A setting added to the open panel brings the buttons back too, every time it is edited.
    panel.locator("#panel-add-catgirl-field-btn").click()
    mock_page.locator(".modal-input").fill("口头禅")
    mock_page.locator(".modal-overlay .modal-btn-primary").click()
    phrase = panel.locator("textarea[name='口头禅']")
    phrase.fill("喵")
    _leave_field(mock_page, held, phrase)
    answer()
    assert save_button.is_hidden()
    phrase.fill("喵呜")
    assert save_button.is_visible()


@pytest.mark.frontend
@pytest.mark.parametrize("choice", ["select[name='voice_id']", "input[name='chat_sync_enabled']"])
def test_card_save_button_stays_for_a_choice_that_only_the_button_saves(
    mock_page: Page,
    running_server: str,
    choice: str,
):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    panel.locator(choice).evaluate("node => node.dispatchEvent(new Event('change', { bubbles: true }))")
    trait.fill("活泼")
    _leave_field(mock_page, held, trait)
    with mock_page.expect_response(lambda response: _is_card_save(response.request)):
        held[0].fulfill(json={"success": True})
    mock_page.wait_for_function("node => !hasInputChanged(node)", arg=trait.element_handle())
    mock_page.wait_for_timeout(200)
    assert panel.locator("#save-button").is_visible()


@pytest.mark.frontend
@pytest.mark.parametrize("status", [503, 200, None], ids=["refused", "unsuccessful", "unreachable"])
def test_a_card_that_could_not_be_saved_says_so_once_and_keeps_what_was_typed(
    mock_page: Page,
    running_server: str,
    status: int | None,
):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    hobby = panel.locator("textarea[name='爱好']")
    notices = mock_page.locator(".modal-overlay")

    def refuse() -> None:
        # Without a status there is no answer at all, the way a stopped backend behaves.
        if status is None:
            held[-1].abort()
        else:
            held[-1].fulfill(status=status, json={"success": False, "error": "disk full"})

    def notice_is(key: str) -> None:
        notices.wait_for(state="visible")
        expected = mock_page.evaluate("key => t(key)", key) + ("" if status is None else "\ndisk full")
        assert notices.locator(".modal-body").inner_text() == expected

    trait.fill("没存上的性格")
    _leave_field(mock_page, held, trait)
    hobby.fill("没存上的爱好")
    refuse()
    notice_is("character.autoSaveFailed")

    # The notice takes the focus from the field still being typed in, which saves that one too.
    _wait_for_save(mock_page, held, 2)
    refuse()
    mock_page.wait_for_timeout(300)
    assert notices.count() == 1
    notices.locator(".modal-btn-primary").click()
    notices.wait_for(state="detached")
    assert (trait.input_value(), hobby.input_value()) == ("没存上的性格", "没存上的爱好")
    assert panel.locator("#save-button").is_visible()

    # Both are still unsaved, so leaving a field without another edit saves again.
    _leave_field(mock_page, held, hobby)
    assert held[-1].request.post_data_json["性格"] == "没存上的性格"

    # Closing the panel or cancelling before the answer leaves nothing to save by hand, so the notice does not ask for it.
    panel.locator("#cancel-button" if status is None else ".panel-close-btn").click()
    refuse()
    notice_is("character.saveFailed")


def _pick_another_voice(panel) -> None:
    panel.locator("select[name='voice_id']").evaluate("""select => {
        select.append(new Option('voice-b', 'voice-b'));
        select.value = 'voice-b';
        select.dispatchEvent(new Event('change', { bubbles: true }));
    }""")


@pytest.mark.frontend
@pytest.mark.parametrize("answers", ["before", "after", "answers_swapped", "writes_swapped", "refused", "lost", "unreadable"])
def test_cancel_goes_back_to_what_the_card_really_stores(mock_page: Page, running_server: str, answers: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    attached = "[data-auto-save-attached='true']"
    trait = panel.locator(f"textarea[name='性格']{attached}")
    hobby = panel.locator(f"textarea[name='爱好']{attached}")
    voice = panel.locator("select[name='voice_id']")
    sync = panel.locator("input[name='chat_sync_enabled']")
    saved_voice = voice.input_value()

    trait.fill("活泼")
    _leave_field(mock_page, held, trait)
    stored = "活泼"
    if answers == "before":
        with mock_page.expect_response(lambda response: _is_card_save(response.request)):
            held.store(held[0])
        mock_page.wait_for_timeout(200)
    elif answers.endswith("swapped"):
        trait.fill("傲娇")
        _leave_field(mock_page, held, trait)
        stored = "傲娇" if answers == "answers_swapped" else "活泼"
    elif answers == "refused":
        stored = "安静"
    hobby.fill("画画")
    _pick_another_voice(panel)
    sync.evaluate("node => { node.checked = true; }")
    old_form = panel.locator("form").element_handle()
    panel.locator("#cancel-button").click()

    # The answers that are still missing decide what the card stores, so the form waits for them.
    if answers != "before":
        mock_page.wait_for_timeout(100)
        assert old_form.evaluate("form => form.isConnected && form.inert")
        held.readable = answers != "unreadable"
        if answers == "refused":
            held[0].fulfill(status=503, json={"success": False, "error": "disk full"})
        elif answers == "lost":
            # The card was stored, only the answer never arrived.
            held.write(held[0])
            held[0].abort()
        elif answers == "answers_swapped":
            for route in list(held):
                held.write(route)
            for route in reversed(held):
                route.fulfill(json={"success": True})
        else:
            # With two saves this one also lets the earlier one reach the disk last.
            for route in reversed(held):
                held.store(route)
    mock_page.wait_for_function("form => !form.isConnected", arg=old_form)
    assert held.reads == 1
    if answers in ("refused", "lost"):
        notice = mock_page.locator(".modal-overlay")
        notice.wait_for(state="visible")
        reason = "\ndisk full" if answers == "refused" else ""
        assert notice.locator(".modal-body").inner_text() == mock_page.evaluate("t('character.saveFailed')") + reason
        notice.locator(".modal-btn-primary").click()
        notice.wait_for(state="detached")

    hobby.wait_for(state="visible")
    assert (trait.input_value(), hobby.input_value()) == (stored, "看书")
    assert voice.input_value() == saved_voice
    assert not sync.is_checked()
    assert panel.locator("#save-button").is_hidden()

    # A later save sends the whole card, so it must not bring the replaced text back.
    hobby.fill("唱歌")
    _leave_field(mock_page, held, hobby)
    assert held[-1].request.post_data_json == {
        "档案名": "缓存猫娘", "性格": stored, "爱好": "唱歌", "_field_order": ["性格", "爱好"],
    }


@pytest.mark.frontend
def test_an_earlier_autosave_that_fails_after_a_later_one_was_stored_says_nothing(mock_page: Page, running_server: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    save_button = panel.locator("#save-button")
    for value in ("活泼", "傲娇"):
        trait.fill(value)
        _leave_field(mock_page, held, trait)
    held[1].fulfill(json={"success": True})
    save_button.wait_for(state="hidden")

    with mock_page.expect_response(lambda response: _is_card_save(response.request)):
        held[0].fulfill(status=503, json={"success": False, "error": "disk full"})
    mock_page.wait_for_timeout(300)
    assert mock_page.locator(".modal-overlay").count() == 0
    assert save_button.is_hidden()
    assert not trait.evaluate("node => hasInputChanged(node)")


@pytest.mark.frontend
def test_cancel_does_not_save_the_field_it_takes_the_focus_from(mock_page: Page, running_server: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    hobby = panel.locator("textarea[name='爱好']")
    trait.fill("活泼")
    _leave_field(mock_page, held, trait)
    hobby.fill("画画")
    old_form = panel.locator("form").element_handle()
    # Not every press moves the focus to the button, and locking the form then blurs the field.
    panel.locator("#cancel-button").evaluate("button => button.click()")
    mock_page.wait_for_timeout(300)
    assert len(held) == 1
    held.store(held[0])
    mock_page.wait_for_function("form => !form.isConnected", arg=old_form)
    assert (trait.input_value(), hobby.input_value()) == ("活泼", "看书")


@pytest.mark.frontend
@pytest.mark.parametrize("save", ["autosave", "button"])
@pytest.mark.parametrize("stored", ["活泼", "安静"], ids=["stored", "refused"])
def test_a_card_reopened_before_its_save_is_answered_follows_what_was_stored(
    mock_page: Page,
    running_server: str,
    save: str,
    stored: str,
):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    hobby = panel.locator("textarea[name='爱好'][data-auto-save-attached='true']")
    trait.fill("活泼")
    if save == "button":
        panel.locator("#save-button").click()
        _wait_for_save(mock_page, held, 1)
    else:
        _leave_field(mock_page, held, trait)
    panel.locator(".panel-close-btn").click()
    panel.wait_for(state="detached")
    _open_card(mock_page)
    old_form = panel.locator("form").element_handle()
    assert old_form.evaluate("form => form.inert")

    if stored == "活泼":
        held.store(held[0])
    else:
        held[0].fulfill(status=503, json={"success": False, "error": "disk full"})
    mock_page.wait_for_function("form => !form.isConnected", arg=old_form)
    if stored == "安静":
        mock_page.locator(".modal-overlay .modal-btn-primary").click()
    assert trait.input_value() == stored
    hobby.fill("画画")
    _leave_field(mock_page, held, hobby)
    assert held[-1].request.post_data_json["性格"] == stored
    held.store(held[-1])


@pytest.mark.frontend
@pytest.mark.parametrize("readable", [True, False])
def test_panel_rebuilt_for_a_new_card_shows_what_is_stored(mock_page: Page, running_server: str, readable: bool):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    panel.locator(".panel-close-btn").click()
    panel.wait_for(state="detached")
    held.card["昵称"] = "花花"
    held.readable = readable
    listed = {**held.card, "昵称": "列表里的旧名"}
    # Creating a card leaves it in the list, and the panel turns into that card when the card maker is blocked.
    mock_page.evaluate("""async card => {
        syncCharacterCardCache('缓存猫娘', card);
        openNewCatgirlPanel();
        await rebuildSavedCatgirlPanel(document.querySelector('#catgirl-panel-wrapper form'), '缓存猫娘');
    }""", listed)
    fields = [panel.locator(f"textarea[name='{name}']").input_value() for name in ("性格", "爱好", "昵称")]
    assert fields == ["安静", "看书", "花花" if readable else "列表里的旧名"]


@pytest.mark.frontend
def test_editing_one_field_keeps_the_original_nickname_and_gender_on_a_foreign_system(
    mock_page: Page,
    running_server: str,
):
    """Both forms save the whole profile, so whatever the backend gives them is what gets stored."""
    from utils.config_manager import get_config_manager

    api = f"{running_server}/api/characters"
    request = mock_page.request
    mock_page.set_extra_http_headers({"Accept-Language": "en-US,en;q=0.9"})
    mock_page.add_init_script("localStorage.setItem('neko_tutorial_chara_manager', 'true')")
    manager = get_config_manager()
    before = copy.deepcopy(manager.load_characters())
    name = before["当前猫娘"]
    try:
        assert request.put(f"{api}/catgirl/{name}", data={
            "档案名": name, "昵称": "花花", "性别": "女", "爱好": "看书"}).ok
        assert request.post(f"{api}/master", data={"昵称": "阿澄", "性别": "女", "爱好": "看书"}).ok
        _open_character_card_manager(mock_page, running_server)

        mock_page.locator("#master-profile-header").click(position={"x": 8, "y": 8})
        hobby = mock_page.locator("#master-form textarea[name='爱好']")
        hobby.fill("画画")
        with mock_page.expect_response(lambda r: r.request.method == "POST" and r.url == f"{api}/master") as saved:
            hobby.evaluate("node => { node.focus(); node.blur(); }")
        assert saved.value.ok

        _open_card(mock_page, name)
        hobby = mock_page.locator("#catgirl-panel-wrapper textarea[name='爱好']")
        hobby.fill("画画")
        with mock_page.expect_response(lambda r: r.request.method == "PUT"
                                       and unquote(r.url).endswith(f"/catgirl/{name}")) as saved:
            hobby.evaluate("node => { node.focus(); node.blur(); }")
        assert saved.value.ok

        stored = manager.load_characters()
        expected = {"昵称": "阿澄", "性别": "女", "爱好": "画画"}
        assert expected.items() <= stored["主人"].items()
        assert {**expected, "昵称": "花花"}.items() <= stored["猫娘"][name].items()
    finally:
        # The backend is shared by the whole session.
        manager.save_characters(before)


@pytest.mark.frontend
@pytest.mark.parametrize("last_on_disk", ["活泼", "傲娇"])
def test_a_saved_card_opens_with_what_is_stored_whatever_the_list_says(
    mock_page: Page,
    running_server: str,
    last_on_disk: str,
):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    for value in ("活泼", "傲娇"):
        trait.fill(value)
        _leave_field(mock_page, held, trait)
    for route in held if last_on_disk == "傲娇" else reversed(held):
        held.write(route)
    # Either way the earlier save is answered last, so the list guesses wrong for one of them.
    for route in reversed(held):
        with mock_page.expect_response(lambda response: _is_card_save(response.request)):
            route.fulfill(json={"success": True})
    panel.locator(".panel-close-btn").click()
    panel.wait_for(state="detached")
    _open_card(mock_page)
    expect(panel.locator("form:not([inert]) textarea[name='性格']")).to_have_value(last_on_disk)
    assert held.reads == 1


@pytest.mark.frontend
@pytest.mark.parametrize("meanwhile", ["nothing", "chat_closed", "another_card_opened"])
def test_companion_edit_survives_a_button_save_that_takes_long(mock_page: Page, running_server: str, meanwhile: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server, {"另一张卡": {"性格": "开朗", "爱好": "唱歌"}})
    writes = []
    mock_page.on("request", lambda request: writes.append(unquote(request.url)) if request.method == "PUT" else None)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    hobby = panel.locator("textarea[name='爱好']")
    trait.fill("活泼")
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 1)
    panel.locator("#panel-ai-assist-catgirl-btn").evaluate("button => button.click()")
    mock_page.evaluate("""() => {
        // The companion looks every 100 ms. Make its eight seconds pass at once.
        const wait = window.setTimeout;
        window.setTimeout = (run, ms, ...args) => wait(run, ms === 100 ? 1 : ms, ...args);
        const state = window._cardCompanion;
        _companionApplyActions(state, [{ type: 'refine_field', field_key: '爱好', value: '画画' }]);
        _companionRefreshFormSnapshot(state);
        _companionTryAutoSave(state).then(() => { window.companionSaved = true; });
    }""")
    expect(mock_page.locator(".card-companion-bubble-system").last).to_have_text(
        mock_page.evaluate("t('character.aiCompanionWaitingForSave')"))
    if meanwhile == "chat_closed":
        mock_page.evaluate("() => { _companionTeardown(_cardCompanion); _companionDestroy(_cardCompanion); }")
    elif meanwhile == "another_card_opened":
        panel.locator(".panel-close-btn").click()
        panel.wait_for(state="detached")
        _open_card(mock_page, "另一张卡")
    # Writing into the field also moves the focus, so the field may save itself too.
    stored = 0
    for _ in range(100):
        for route in held[stored:]:
            held.store(route)
            stored += 1
        if mock_page.evaluate("window.companionSaved === true"):
            break
        mock_page.wait_for_timeout(50)
    assert mock_page.evaluate("window.companionSaved === true")
    if meanwhile == "another_card_opened":
        assert (trait.input_value(), hobby.input_value()) == ("开朗", "唱歌")
        assert not [url for url in writes if "另一张卡" in url]
        return
    assert (held.card["性格"], held.card["爱好"]) == ("活泼", "画画")
    assert (trait.input_value(), hobby.input_value()) == ("活泼", "画画")


@pytest.mark.frontend
def test_companion_keeps_what_the_user_changed_while_it_waited(mock_page: Page, running_server: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格'][data-auto-save-attached='true']")
    hobby = panel.locator("textarea[name='爱好']")
    trait.fill("活泼")
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 1)
    # The button save ends with a refresh of the list. By then the new form can already be edited.
    mock_page.evaluate("""() => {
        const load = window.loadCharacterCards;
        window.loadCharacterCards = async () => { await new Promise(go => { window.refreshList = go; }); return load(); };
    }""")
    panel.locator("#panel-ai-assist-catgirl-btn").evaluate("button => button.click()")
    mock_page.evaluate("""() => {
        const state = window._cardCompanion;
        _companionApplyActions(state, [{ type: 'refine_field', field_key: '爱好', value: '画画' }]);
        _companionRefreshFormSnapshot(state);
        _companionTryAutoSave(state).then(() => { window.companionSaved = true; });
    }""")
    old_form = panel.locator("form").element_handle()
    held.store(held[0])
    mock_page.wait_for_function("form => !form.isConnected && !!window.refreshList", arg=old_form)
    trait.fill("傲娇")
    stored = 1
    trait.evaluate("node => { node.focus(); node.blur(); }")
    mock_page.wait_for_timeout(100)
    mock_page.evaluate("() => window.refreshList()")
    for _ in range(100):
        for route in held[stored:]:
            held.store(route)
            stored += 1
        # Saving the companion's edit refreshes the list once more.
        mock_page.evaluate("() => window.refreshList()")
        if mock_page.evaluate("window.companionSaved === true"):
            break
        mock_page.wait_for_timeout(50)
    assert mock_page.evaluate("window.companionSaved === true")
    assert (held.card["性格"], held.card["爱好"]) == ("傲娇", "画画")
    assert (trait.input_value(), hobby.input_value()) == ("傲娇", "画画")


@pytest.mark.frontend
@pytest.mark.parametrize("chosen_again", [True, False])
def test_idle_motion_counts_as_saved_only_if_it_is_still_the_chosen_one(
    mock_page: Page,
    running_server: str,
    chosen_again: bool,
):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    motions = []
    mock_page.route("**/api/characters/catgirl/l2d/*", lambda route: motions.append(route))
    mock_page.wait_for_selector("#preview-motion-select", state="attached")
    panel.locator("form").evaluate("""form => {
        Object.assign(form, { _modelType: 'live2d', _live2dModel: 'Synthetic' });
        const select = document.getElementById('preview-motion-select');
        select.replaceChildren(new Option('A', 'a.motion3.json', true, true), new Option('B', 'b.motion3.json'));
        select.disabled = false;
        select.dataset.userChanged = 'true';
    }""")
    panel.locator("textarea[name='性格']").fill("活泼")
    old_form = panel.locator("form").element_handle()
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 1)
    held.store(held[0])
    _wait_for_save(mock_page, motions, 1)
    if chosen_again:
        mock_page.evaluate("() => { document.getElementById('preview-motion-select').value = 'b.motion3.json'; }")
    motions[0].fulfill(json={"success": True})
    mock_page.wait_for_function("form => form.dataset.submitting === 'false'", arg=old_form)
    assert mock_page.evaluate("document.getElementById('preview-motion-select').dataset.userChanged") == str(chosen_again).lower()


@pytest.mark.frontend
@pytest.mark.parametrize("changed", ["motion", "motion_and_voice", "nothing"])
def test_save_button_says_when_the_idle_motion_was_not_saved(mock_page: Page, running_server: str, changed: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    refusal = {"success": False, "error": "disk full"}
    motions = []
    mock_page.route("**/api/characters/catgirl/voice_id/*", lambda route: route.fulfill(status=500, json=refusal))
    mock_page.route("**/api/characters/catgirl/l2d/*", lambda route: (
        motions.append(route.request.post_data_json), route.fulfill(status=500, json=refusal)))
    mock_page.wait_for_selector("#preview-motion-select", state="attached")
    # The motion list belongs to the model preview. This card has no real model to load one from.
    panel.locator("form").evaluate("""(form, changed) => {
        Object.assign(form, { _modelType: 'live2d', _live2dModel: 'Synthetic' });
        const select = document.getElementById('preview-motion-select');
        select.replaceChildren(new Option('Idle', 'idle.motion3.json', true, true));
        select.disabled = false;
        select.dataset.userChanged = String(changed !== 'nothing');
    }""", changed)
    if changed == "motion_and_voice":
        _pick_another_voice(panel)
    panel.locator("textarea[name='性格']").fill("活泼")
    old_form = panel.locator("form").element_handle()
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 1)
    held.store(held[0])
    mock_page.wait_for_function("form => form.dataset.submitting === 'false'", arg=old_form)

    assert motions == [{"live2d_idle_animation": "idle.motion3.json"}]
    keys = ["character.partialSaveVoiceFailed"] * (changed == "motion_and_voice") + ["character.partialSaveMotionFailed"]
    notices = mock_page.locator(".modal-overlay .modal-body")
    if changed == "nothing":
        assert notices.count() == 0
    else:
        assert notices.all_inner_texts() == ["\n".join(
            mock_page.evaluate("key => t(key, { error: 'disk full' })", key) for key in keys)]


@pytest.mark.frontend
def test_cancel_leaves_a_save_made_by_the_button_to_finish(mock_page: Page, running_server: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    trait.fill("活泼")
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 1)
    old_form = panel.locator("form").element_handle()
    panel.locator("#cancel-button").click()
    assert trait.input_value() == "活泼"
    held[0].fulfill(json={"success": True})
    mock_page.wait_for_function("form => form.dataset.submitting === 'false'", arg=old_form)
    assert trait.input_value() == "活泼"
    assert panel.locator("#save-button").is_hidden()
    assert mock_page.locator(".modal-overlay").count() == 0


@pytest.mark.frontend
@pytest.mark.parametrize("failure", ["refused", "unsuccessful", "unreachable", "voice"])
def test_save_button_says_when_the_card_was_not_saved(mock_page: Page, running_server: str, failure: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    notices = mock_page.locator(".modal-overlay")
    refusal = {"success": False, "error": "disk full"}
    mock_page.route("**/api/characters/catgirl/voice_id/*", lambda route: route.fulfill(status=500, json=refusal))

    trait.fill("活泼")
    _pick_another_voice(panel)
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 1)
    key, reason = "character.saveFailedWithError", "disk full"
    if failure == "unreachable":
        key, reason = "character.saveError", "Failed to fetch"
        held[0].abort()
    elif failure == "voice":
        key = "character.partialSaveVoiceFailed"
        held[0].fulfill(json={"success": True})
    else:
        held[0].fulfill(status=503 if failure == "refused" else 200, json=refusal)

    notices.wait_for(state="visible")
    assert notices.locator(".modal-title").inner_text() == "缓存猫娘"
    assert notices.locator(".modal-body").inner_text() == mock_page.evaluate(
        "([key, error]) => t(key, { error })", [key, reason])
    notices.locator(".modal-btn-primary").click()
    notices.wait_for(state="detached")
    if failure != "voice":
        # What was typed is still there, and the same button tries again.
        assert trait.input_value() == "活泼"
        panel.locator("#save-button").click()
        _wait_for_save(mock_page, held, 2)


@pytest.mark.frontend
def test_a_failed_autosave_and_a_failed_button_save_show_one_notice(mock_page: Page, running_server: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    notices = mock_page.locator(".modal-overlay, .ccm-modal-overlay")
    trait.fill("活泼")
    _leave_field(mock_page, held, trait)
    panel.locator("#save-button").click()
    _wait_for_save(mock_page, held, 2)
    for route in held:
        route.fulfill(status=503, json={"success": False, "error": "disk full"})
    mock_page.wait_for_function("form => form.dataset.submitting === 'false'",
                                arg=panel.locator("form").element_handle())
    notices.first.wait_for(state="visible")
    mock_page.wait_for_timeout(300)
    assert notices.count() == 1
    notices.locator(".modal-btn-primary").click()
    notices.wait_for(state="detached")


@pytest.mark.frontend
def test_each_card_that_was_not_saved_gets_its_own_notice_in_turn(mock_page: Page, running_server: str):
    _open_character_card_manager(mock_page, running_server)
    notices = mock_page.locator(".modal-overlay")
    mock_page.evaluate("() => [['A', 'first'], ['B', 'second'], ['A', 'again']].forEach(([name, message]) => tellCardSaveProblem(name, message))")
    for name, message in (("A", "first"), ("B", "second")):
        expect(notices.locator(".modal-title")).to_have_text(name)
        expect(notices.locator(".modal-body")).to_have_text(message)
        expect(notices).to_have_count(1)
        notices.locator(".modal-btn-primary").click()
    expect(notices).to_have_count(0)


@pytest.mark.frontend
@pytest.mark.parametrize("chat", ["open", "minimized", "closed"])
def test_companion_says_a_failed_save_in_the_chat_instead_of_a_notice(mock_page: Page, running_server: str, chat: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    panel = mock_page.locator("#catgirl-panel-wrapper")
    panel.locator("#panel-ai-assist-catgirl-btn").click()
    mock_page.evaluate("""() => {
        const state = window._cardCompanion;
        _companionApplyActions(state, [{ type: 'refine_field', field_key: '性格', value: '活泼' }]);
        _companionRefreshFormSnapshot(state);
        window.companionSaving = _companionTryAutoSave(state);
    }""")
    _wait_for_save(mock_page, held, 1)
    if chat == "closed":
        mock_page.evaluate("() => { _companionTeardown(_cardCompanion); _companionDestroy(_cardCompanion); }")
    elif chat == "minimized":
        mock_page.evaluate("() => _companionSetMinimized(_cardCompanion, true)")
    held[0].fulfill(status=503, json={"success": False, "error": "disk full"})
    mock_page.evaluate("() => window.companionSaving")
    reason, retry = mock_page.evaluate(
        "() => [t('character.saveFailedWithError', { error: 'disk full' }), t('character.aiCompanionAutoSaveFailed')]")
    if chat != "open":
        # Nobody can read the chat, so the notice takes over.
        assert mock_page.locator(".modal-overlay .modal-body").inner_text() == reason
    else:
        assert mock_page.locator(".card-companion-bubble-system").all_inner_texts()[-2:] == [reason, retry]
        assert mock_page.locator(".modal-overlay").count() == 0
    assert panel.locator("textarea[name='性格']").input_value() == "活泼"


@pytest.mark.frontend
@pytest.mark.parametrize("step", ["generate", "chat"])
def test_companion_answer_during_a_cancel_goes_into_the_new_form(mock_page: Page, running_server: str, step: str):
    held = _open_card_and_hold_its_saves(mock_page, running_server)
    asked = []
    mock_page.route(f"**/api/card-assist/{step}", lambda route: asked.append(route))
    panel = mock_page.locator("#catgirl-panel-wrapper")
    trait = panel.locator("textarea[name='性格']")
    hobby = panel.locator("textarea[name='爱好']")
    panel.locator("#panel-ai-assist-catgirl-btn").click()
    mock_page.evaluate("""step => {
        const run = step === 'generate' ? _companionRunGenerate : _companionRunChat;
        window.companionAnswering = run(window._cardCompanion);
        // The open chat covers the cancel button at this size.
        _companionSetMinimized(window._cardCompanion, true);
    }""", step)
    _wait_for_save(mock_page, asked, 1)

    trait.fill("活泼")
    _leave_field(mock_page, held, trait)
    hobby.fill("没保存的爱好")
    panel.locator("#cancel-button").click()
    asked[0].fulfill(json={"fields": {"爱好": "画画"}, "reply": "好",
                           "actions": [{"type": "refine_field", "field_key": "爱好", "value": "画画"}]})
    mock_page.wait_for_timeout(300)
    assert len(held) == 1
    if step == "chat":
        # The reply itself does not need the form, so it is already there.
        expect(mock_page.locator(".card-companion-bubble-assistant").last).to_have_text("好")
    held.store(held[0])

    _wait_for_save(mock_page, held, 2)
    assert held[1].request.post_data_json == {
        "档案名": "缓存猫娘", "性格": "活泼", "爱好": "画画", "_field_order": ["性格", "爱好"],
    }
    held[1].fulfill(json={"success": True})
    mock_page.evaluate("() => window.companionAnswering")
    assert (trait.input_value(), hobby.input_value()) == ("活泼", "画画")


@pytest.mark.frontend
def test_character_card_manager_loads_and_creates_and_deletes_card(mock_page: Page, running_server: str):
    """Smoke check that /character_card_manager loads, creates a new card, and cleans it up."""
    import re
    import time

    test_name = f"TestCatgirl_Auto_{int(time.time())}"
    mock_page.goto(f"{running_server}/character_card_manager")
    mock_page.wait_for_load_state("networkidle")
    expect(mock_page).to_have_title(re.compile("角色卡管理|Character Card Manager"))
    mock_page.wait_for_selector("#chara-cards-container")

    try:
        mock_page.locator(".chara-add-btn").click()
        mock_page.wait_for_selector("#catgirl-form-new")
        mock_page.fill("#catgirl-form-new input[name='档案名']", test_name)
        mock_page.locator("#save-button").click()

        new_card = mock_page.locator(f".card-name:text-is('{test_name}')")
        try:
            expect(new_card).to_be_visible(timeout=7000)
        except AssertionError:
            mock_page.reload()
            mock_page.wait_for_load_state("networkidle")
            new_card = mock_page.locator(f".card-name:text-is('{test_name}')")
            expect(new_card).to_be_visible(timeout=5000)
    finally:
        new_card = mock_page.locator(f".card-name:text-is('{test_name}')")
        card_item = mock_page.locator(
            ".chara-card-item",
            has=mock_page.locator(f".card-name:text-is('{test_name}')"),
        )
        delete_btn = card_item.locator(".delete-btn")
        if delete_btn.count() > 0 and delete_btn.is_visible():
            delete_btn.click()
            mock_page.wait_for_selector(".modal-dialog", timeout=3000)
            danger_btn = mock_page.locator(".modal-footer .modal-btn-danger")
            if danger_btn.count() > 0 and danger_btn.is_visible():
                danger_btn.click()
            else:
                mock_page.locator(".modal-footer button").last.click()
            expect(new_card).not_to_be_visible(timeout=5000)

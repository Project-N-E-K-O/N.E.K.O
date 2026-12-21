(function () {
    'use strict';

    const STYLE_ID = 'character-personality-onboarding-style';
    // 复用本脚本 src 上的 ?v= 版本参数，让动态注入的样式表一起走统一缓存失效。
    // IIFE 同步执行期间 document.currentScript 即本脚本，querySelector 作为兜底。
    const ASSET_VERSION_QUERY = (function () {
        try {
            let src = document.currentScript && document.currentScript.src;
            if (!src) {
                const el = document.querySelector('script[src*="character_personality_onboarding.js"]');
                src = el ? el.src : '';
            }
            const queryIndex = src ? src.indexOf('?') : -1;
            return queryIndex >= 0 ? src.slice(queryIndex) : '';
        } catch (err) {
            return '';
        }
    })();
    const TUTORIAL_FLOW_POLL_INTERVAL_MS = 120;
    const TYPEWRITER_BASE_DELAY_MS = 18;
    const TYPEWRITER_PUNCTUATION_DELAY_MS = 110;
    const CHARACTER_LANGUAGE_HYDRATION_TIMEOUT_MS = 2500;
    const HOME_TUTORIAL_RESET_EVENT = 'neko:home-tutorial-reset';
    const HOME_TUTORIAL_RESET_STORAGE_EVENT_KEY = 'neko_home_tutorial_reset_event';
    const HOME_TUTORIAL_RESET_CHANNEL = 'neko_tutorial_events';
    // 与 universal-manager.js / app-websocket.js 同名：教程派发的「启动问候放行」事件。
    const STARTUP_GREETING_RELEASE_EVENT = 'neko:startup-greeting-release';

    function interpolateTemplate(template, options) {
        return String(template || '').replace(/{{\s*(\w+)\s*}}/g, (_, name) => {
            if (options && Object.prototype.hasOwnProperty.call(options, name)) {
                return String(options[name]);
            }
            return '';
        });
    }

    function translate(key, fallback, options) {
        if (typeof window.t === 'function') {
            const translated = options && typeof options === 'object'
                ? window.t(key, {
                    ...options,
                    defaultValue: fallback,
                })
                : window.t(key, fallback);
            if (typeof translated === 'string' && translated.trim() && translated !== key) {
                return options && typeof options === 'object'
                    ? interpolateTemplate(translated, options)
                    : translated;
            }
        }
        const template = typeof fallback === 'string' && fallback ? fallback : key;
        return options && typeof options === 'object'
            ? interpolateTemplate(template, options)
            : template;
    }

    async function requestJson(url, options) {
        const response = await fetch(url, options);
        const payload = await response.json();
        if (!response.ok) {
            throw new Error(payload && payload.error ? payload.error : `Request failed: ${response.status}`);
        }
        return payload;
    }

    function getTrustedCharacterLanguage(characterName) {
        try {
            if (typeof window.getExplicitConversationLanguagePreference === 'function') {
                const preferred = window.getExplicitConversationLanguagePreference(characterName);
                if (preferred) return preferred;
            }
        } catch (_) {
            return '';
        }
        return '';
    }

    function getLiveUiLanguage() {
        try {
            if (window.i18next && typeof window.i18next.language === 'string' && window.i18next.language) {
                return window.i18next.language;
            }
            if (window.i18n && typeof window.i18n.language === 'string' && window.i18n.language) {
                return window.i18n.language;
            }
            if (typeof localStorage !== 'undefined') {
                const cached = localStorage.getItem('i18nextLng');
                if (cached) {
                    return cached;
                }
            }
            if (typeof navigator !== 'undefined' && navigator.language) {
                return navigator.language;
            }
        } catch (_) {
            return '';
        }
        return '';
    }

    function getCurrentLanguage(characterName) {
        return getTrustedCharacterLanguage(characterName) || getLiveUiLanguage();
    }

    function getCharacterLanguageRevision(characterName) {
        try {
            if (typeof window.getConversationLanguagePreferenceRevision === 'function') {
                const revision = Number(
                    window.getConversationLanguagePreferenceRevision(characterName)
                );
                return Number.isFinite(revision) ? revision : 0;
            }
        } catch (_) {
            return 0;
        }
        return 0;
    }

    async function resolveCurrentLanguage(characterName) {
        const name = String(characterName || '').trim();
        const trustedLanguage = getTrustedCharacterLanguage(name);
        if (trustedLanguage || !name) {
            return trustedLanguage || getLiveUiLanguage();
        }

        const languageRevision = getCharacterLanguageRevision(name);
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        let timeoutId = null;
        try {
            const payload = await Promise.race([
                requestJson(
                    `/api/characters/character/${encodeURIComponent(name)}/language-preference`,
                    {
                        cache: 'no-store',
                        signal: controller ? controller.signal : undefined,
                    }
                ),
                new Promise((_, reject) => {
                    timeoutId = window.setTimeout(() => {
                        if (controller) controller.abort();
                        reject(new Error('character language hydration timed out'));
                    }, CHARACTER_LANGUAGE_HYDRATION_TIMEOUT_MS);
                }),
            ]);

            if (!payload || payload.success !== true) {
                throw new Error('invalid character language preference response');
            }

            // A websocket or sibling window may have published newer durable
            // evidence while this request was in flight. Never overwrite it
            // with the older response.
            if (getCharacterLanguageRevision(name) !== languageRevision) {
                return getCurrentLanguage(name);
            }
            const currentTrustedLanguage = getTrustedCharacterLanguage(name);
            if (currentTrustedLanguage) {
                return currentTrustedLanguage;
            }

            const durableLanguage = typeof payload.language === 'string'
                ? payload.language.trim()
                : '';
            if (durableLanguage) {
                if (typeof window.setConversationLanguagePreference === 'function') {
                    window.setConversationLanguagePreference(
                        durableLanguage,
                        name,
                        { dispatch: false, source: 'server' }
                    );
                }
                return durableLanguage;
            }
        } catch (error) {
            console.warn(
                '[CharacterPersonalityOnboarding] language hydration failed, using UI fallback:',
                error
            );
        } finally {
            if (timeoutId !== null) window.clearTimeout(timeoutId);
        }
        return getCurrentLanguage(name);
    }

    function ensureStyles() {
        if (document.getElementById(STYLE_ID)) {
            return;
        }

        const styleLink = document.createElement('link');
        styleLink.id = STYLE_ID;
        styleLink.rel = 'stylesheet';
        styleLink.href = '/static/css/character_personality_onboarding.css' + ASSET_VERSION_QUERY;
        document.head.appendChild(styleLink);
    }

    function splitHighlightText(value) {
        return String(value || '')
            .split(/[、,，/]/)
            .map((item) => item.trim())
            .filter(Boolean);
    }

    function createElement(tagName, className, textContent) {
        const element = document.createElement(tagName);
        if (className) {
            element.className = className;
        }
        if (typeof textContent === 'string') {
            element.textContent = textContent;
        }
        return element;
    }

    class CharacterPersonalityOnboardingManager {
        constructor() {
            this.overlay = null;
            this.currentCharacterName = '';
            this.presets = [];
            this.selectedPresetId = '';
            this.bootstrapStarted = false;
            this.pendingResumeAfterTutorial = false;
            this.pendingResumeAfterTutorialReason = '';
            this.restoreBodyPointerEventsNeeded = false;
            this.originalBodyPointerEvents = '';
            this.openReason = 'onboarding';
            this.currentLanguage = '';
            this.localeRefreshRunId = 0;
            this.openRunId = 0;
            this.typewriterRunId = 0;
            this.typewriterTimer = null;
            this.homeTutorialCompletedInSession = false;
            this.resetBroadcastChannel = null;
            // bootstrap 超时 fallthrough 时拉这个旗子，让教程门控轮询退出。
            this._tutorialFlowAborted = false;
            // bootstrap 启动闭环 Promise：所有出口（不需要 / confirm / skip / 异常）都会 resolve；
            // 供 app.js / app-autostart-prompt.js 在显示低优先级通知前 await，避免与 onboarding overlay 争焦点。
            let settledResolveFn = null;
            this._settledPromise = new Promise((resolve) => { settledResolveFn = resolve; });
            this._settledResolve = () => {
                if (settledResolveFn) {
                    const fn = settledResolveFn;
                    settledResolveFn = null;
                    fn();
                }
            };
            this.bindTutorialLifecycleEvents();
        }

        markSettled() {
            if (typeof this._settledResolve === 'function') {
                this._settledResolve();
            }
        }

        whenSettled() {
            return this._settledPromise || Promise.resolve();
        }

        async bootstrap() {
            if (this.bootstrapStarted) {
                return;
            }
            this.bootstrapStarted = true;
            // 教程启动链异常时允许超时放行；仍处于明确占屏锁时继续等待。
            const TUTORIAL_FLOW_TIMEOUT_MS = 15000;
            try {
                await this.waitForStartupBarrier();
                const tutorialSettled = await Promise.race([
                    this.waitForTutorialFlowToSettle().then(() => true),
                    new Promise((resolve) => {
                        window.setTimeout(() => resolve(false), TUTORIAL_FLOW_TIMEOUT_MS);
                    }),
                ]);
                if (!tutorialSettled) {
                    if (this.isHomeTutorialInteractionLocked()) {
                        console.warn('[CharacterPersonalityOnboarding] tutorial flow settle timed out while home tutorial is locked, keep waiting');
                        await this.waitForTutorialFlowToSettle();
                    } else {
                        this._tutorialFlowAborted = true;
                        console.warn('[CharacterPersonalityOnboarding] tutorial flow settle timed out, fallthrough');
                    }
                }
                if (await this.openIfManualReselectPending()) {
                    return;
                }
                await this.openIfPending();
            } catch (error) {
                console.warn('[CharacterPersonalityOnboarding] bootstrap failed:', error);
            } finally {
                // 没显示 overlay（不需要 onboarding / 抛错 fallthrough）→ 立即 settle；
                // 显示 overlay 时由 confirm/skip 各自 markSettled。
                if (!this.overlay || this.overlay.hidden) {
                    this.markSettled();
                }
            }
        }

        async openFromSettings(characterName) {
            // _tutorialFlowAborted 是 manager 上的持久标志，handleHomeTutorialStartupRelease 在教程正常完成/夭折
            // (released:true) 时也会置位它。设置里的人格重选是独立的一次等待：仅当此刻确有教程占屏(locked)时才清掉
            // 遗留的 abort 去重新等待（治 Codex 指出的「遗留 abort 让重选越过运行中教程」）；若当前无锁则保留 abort，
            // 否则清掉后 settle 会在新用户 observing/new 上无限轮询且不会再有 release（Greptile 指出的反向死锁）。
            // 用可靠的 isHomeTutorialInteractionLocked 判定，而非会被 app-websocket 消费删除的 __NEKO_STARTUP_GREETING_RELEASED__。
            if (this.isHomeTutorialInteractionLocked()) {
                this._tutorialFlowAborted = false;
            }
            const runId = ++this.openRunId;
            await this.waitForTutorialFlowToSettle();
            const name = String(characterName || '').trim() || await this.fetchCurrentCharacterName();
            const language = await resolveCurrentLanguage(name);
            const presets = await this.fetchPresets(language, true, name);
            // 打开途中又点了一次（可能是另一张卡）：只认后点的那次。确认时按 currentCharacterName 写回，
            // 所以先点的晚到时什么都不能改
            if (runId !== this.openRunId) return;
            this.openReason = 'settings';
            this.currentCharacterName = name;
            this.currentLanguage = language;
            this.presets = presets;
            this.morePresetsExpanded = false;
            this.ensureOverlay();
            this.renderStageOne();
            this.showOverlay();
        }

        async waitForStartupBarrier() {
            if (typeof window.waitForStorageLocationStartupBarrier === 'function') {
                await window.waitForStorageLocationStartupBarrier();
            }
        }

        shouldRespectHomeTutorialGate() {
            const manager = window.universalTutorialManager || null;
            if (manager && typeof manager.currentPage === 'string' && manager.currentPage) {
                return manager.currentPage === 'home';
            }

            const pathname = String(window.location && window.location.pathname || '').replace(/\/+$/, '') || '/';
            return pathname === '/' || pathname === '/index';
        }

        async waitForTutorialManagerReady() {
            if (window.universalTutorialManager) {
                return;
            }

            await new Promise((resolve) => {
                let settled = false;
                const finish = () => {
                    if (settled) {
                        return;
                    }
                    settled = true;
                    clearInterval(intervalId);
                    clearTimeout(timeoutId);
                    window.removeEventListener('neko:tutorial-started', finish);
                    resolve();
                };
                const intervalId = window.setInterval(() => {
                    if (window.universalTutorialManager) {
                        finish();
                    }
                }, 50);
                const timeoutId = window.setTimeout(finish, 3000);
                window.addEventListener('neko:tutorial-started', finish, { once: true });
            });
        }

        async waitForTutorialCompletion() {
            await this.waitForTutorialManagerReady();
            if (!window.universalTutorialManager || !window.universalTutorialManager.isTutorialRunning) {
                return;
            }
            await new Promise((resolve) => {
                let settled = false;
                const cleanup = () => {
                    window.removeEventListener('neko:tutorial-completed', handleCompleted);
                    window.removeEventListener('neko:tutorial-skipped', handleSkipped);
                    window.removeEventListener('neko:tutorial-ended-without-completion', handleEndedWithoutCompletion);
                };
                const finish = () => {
                    if (settled) {
                        return;
                    }
                    settled = true;
                    cleanup();
                    resolve();
                };
                const handleCompleted = () => finish();
                const handleSkipped = () => finish();
                const handleEndedWithoutCompletion = () => finish();
                window.addEventListener('neko:tutorial-completed', handleCompleted, { once: true });
                window.addEventListener('neko:tutorial-skipped', handleSkipped, { once: true });
                window.addEventListener('neko:tutorial-ended-without-completion', handleEndedWithoutCompletion, { once: true });
            });
        }

        isHomeTutorialInteractionLocked() {
            if (!this.shouldRespectHomeTutorialGate()) {
                return false;
            }

            const manager = window.universalTutorialManager || null;
            if (window.isNekoClickGuideActive === true || window.isInTutorial === true
                || window.isNekoHomeTutorialPending === true
                || (manager && manager.currentPage === 'home' && manager.isTutorialRunning)) {
                return true;
            }

            const lockReaders = [
                window.isNekoHomeTutorialInteractionLocked,
                window.isNekoHomeTutorialBlockingGreeting,
            ];
            return lockReaders.some((reader) => {
                if (typeof reader !== 'function') {
                    return false;
                }
                try {
                    return reader() === true;
                } catch (_) {
                    return false;
                }
            });
        }

        async waitForHomeTutorialInteractionUnlock() {
            while (this.isHomeTutorialInteractionLocked()) {
                await new Promise((resolve) => {
                    window.setTimeout(resolve, TUTORIAL_FLOW_POLL_INTERVAL_MS);
                });
            }
        }

        async waitForTutorialFlowToSettle() {
            if (!this.shouldRespectHomeTutorialGate()) {
                return;
            }

            await this.waitForTutorialCompletion();
            const stateApi = window.NekoSevenDayTutorialState || null;
            if (!stateApi) {
                return;
            }
            if (typeof stateApi.ready === 'function') {
                await stateApi.ready();
            }

            while (true) {
                if (this._tutorialFlowAborted) {
                    return;
                }
                if (this.isHomeTutorialInteractionLocked()) {
                    await this.waitForHomeTutorialInteractionUnlock();
                    continue;
                }
                if (window.universalTutorialManager && window.universalTutorialManager.isTutorialRunning) {
                    await this.waitForTutorialCompletion();
                    continue;
                }

                const tutorialState = stateApi.loadState();
                if (stateApi.isRoundSettled(tutorialState, 1)) {
                    return;
                }
                if (stateApi.getNextAutoRound(tutorialState) !== 1) {
                    return;
                }

                await new Promise((resolve) => {
                    window.setTimeout(resolve, TUTORIAL_FLOW_POLL_INTERVAL_MS);
                });
            }
        }

        async fetchOnboardingState() {
            return requestJson('/api/characters/persona-onboarding-state', {
                cache: 'no-store',
            });
        }

        async openIfManualReselectPending() {
            const statePayload = await this.fetchOnboardingState();
            const state = statePayload && statePayload.state ? statePayload.state : null;
            const manualCharacterName = String(state && state.manual_reselect_character_name || '').trim();
            if (!manualCharacterName) {
                return false;
            }

            this.currentCharacterName = await this.fetchCurrentCharacterName();
            if (!this.currentCharacterName || this.currentCharacterName !== manualCharacterName) {
                return false;
            }

            this.openReason = 'manual_reselect';
            this.currentLanguage = await resolveCurrentLanguage(this.currentCharacterName);
            this.presets = await this.fetchPresets(this.currentLanguage);
            if (!this.presets.length) {
                return false;
            }

            this.morePresetsExpanded = false;
            this.ensureOverlay();
            this.renderStageOne();
            this.showOverlay();
            return true;
        }

        async openIfPending() {
            const statePayload = await this.fetchOnboardingState();
            if (!statePayload || !statePayload.state || statePayload.state.status !== 'pending') {
                return;
            }

            this.openReason = 'onboarding';
            this.currentCharacterName = await this.fetchCurrentCharacterName();
            this.currentLanguage = await resolveCurrentLanguage(this.currentCharacterName);
            this.presets = await this.fetchPresets(this.currentLanguage);
            if (!this.currentCharacterName || !this.presets.length) {
                return;
            }

            this.morePresetsExpanded = false;
            this.ensureOverlay();
            this.renderStageOne();
            this.showOverlay();
        }

        async fetchCurrentCharacterName() {
            const payload = await requestJson('/api/characters/current_catgirl');
            return String(payload.current_catgirl || '').trim();
        }

        async fetchPresets(language, includeLegacy = false, characterName = this.currentCharacterName) {
            const requestLanguage = String(language || '').trim();
            const query = new URLSearchParams();
            if (characterName) {
                query.set('character', characterName);
            }
            if (requestLanguage) {
                query.set('language', requestLanguage);
            }
            if (includeLegacy) {
                query.set('include_legacy', 'true');
            }
            const queryString = query.toString();
            const url = '/api/characters/persona-presets' + (queryString ? `?${queryString}` : '');
            const payload = await requestJson(url);
            // 性别跟着这一批预设走：晚到的旧响应连同它的性别一起作废
            return Array.isArray(payload.presets)
                ? payload.presets.map(preset => ({ ...preset, gender: payload.gender }))
                : [];
        }

        async refreshForLocaleChange() {
            const nextLanguage = getCurrentLanguage(this.currentCharacterName);
            const overlay = this.overlay;
            if (!overlay || overlay.hidden) {
                return;
            }

            const runId = ++this.localeRefreshRunId;
            const presets = await this.fetchPresets(nextLanguage, this.openReason === 'settings');
            if (
                runId !== this.localeRefreshRunId
                || this.overlay !== overlay
                || !document.body.contains(overlay)
                || overlay.hidden
                || !presets.length
            ) {
                return;
            }

            this.currentLanguage = nextLanguage;
            this.presets = presets;
            const stageTwo = overlay.querySelector('.character-personality-stage-two');
            const selectedPresetId = this.selectedPresetId;
            const stillOnStageTwo = !!(stageTwo && !stageTwo.hidden && selectedPresetId);
            if (stillOnStageTwo) {
                const selectedPreset = presets.find((preset) => preset.preset_id === selectedPresetId);
                if (selectedPreset) {
                    this.renderStageTwo(selectedPreset, nextLanguage);
                    return;
                }
            }
            this.renderStageOne();
        }

        ensureOverlay() {
            ensureStyles();
            if (this.overlay && document.body.contains(this.overlay)) {
                return;
            }

            const overlay = createElement('div', 'character-personality-overlay nk');
            overlay.className = 'character-personality-overlay nk';
            overlay.dataset.testid = 'character-personality-overlay';
            overlay.hidden = true;

            const shell = createElement('div', 'character-personality-shell');
            shell.className = 'character-personality-shell';
            shell.id = 'modalShell';
            shell.setAttribute('role', 'dialog');
            shell.setAttribute('aria-modal', 'true');
            overlay.appendChild(shell);

            const decoBar = createElement('div', 'shell-deco-bar');
            shell.appendChild(decoBar);

            const body = createElement('div', 'character-personality-body');
            shell.appendChild(body);

            const stageOne = createElement(
                'div',
                'character-personality-stage character-personality-stage-one'
            );
            stageOne.className = 'character-personality-stage character-personality-stage-one';
            body.appendChild(stageOne);

            const stageTwo = createElement(
                'div',
                'character-personality-stage character-personality-stage-two'
            );
            stageTwo.className = 'character-personality-stage character-personality-stage-two';
            stageTwo.hidden = true;
            body.appendChild(stageTwo);

            document.body.appendChild(overlay);
            this.overlay = overlay;
        }

        bindTutorialLifecycleEvents() {
            const resetHomeTutorialCompleted = (event) => {
                const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
                const page = String(detail.page || '').trim();
                if (page && page !== 'home' && page !== 'all') {
                    return;
                }
                this.homeTutorialCompletedInSession = false;
            };

            const markHomeTutorialCompleted = (event) => {
                if (
                    !event
                    || !event.detail
                    || event.detail.page !== 'home'
                    || (event.detail.day != null && Number(event.detail.day) !== 1)
                ) {
                    return;
                }
                this.homeTutorialCompletedInSession = true;
            };

            const queueResume = (event) => {
                if (!event || !event.detail || event.detail.page !== 'home') {
                    return;
                }
                if (!this.overlay || this.overlay.hidden) {
                    return;
                }
                const source = String(event.detail.source || '').trim().toLowerCase();
                const tutorialActuallyRunning = !!(window.universalTutorialManager
                    && window.universalTutorialManager.isTutorialRunning);
                if (source === 'auto' && !tutorialActuallyRunning) {
                    return;
                }
                this.pendingResumeAfterTutorial = true;
                this.pendingResumeAfterTutorialReason = this.openReason || 'onboarding';
                if (this.overlay && !this.overlay.hidden) {
                    this.hideOverlay();
                }
            };

            const resumeIfNeeded = (event) => {
                if (!event || !event.detail || event.detail.page !== 'home') {
                    return;
                }
                if (!this.pendingResumeAfterTutorial) {
                    return;
                }
                const resumeReason = this.pendingResumeAfterTutorialReason || this.openReason || 'onboarding';
                this.pendingResumeAfterTutorial = false;
                this.pendingResumeAfterTutorialReason = '';
                if (resumeReason === 'manual_reselect') {
                    void this.openIfManualReselectPending();
                    return;
                }
                if (resumeReason === 'settings') {
                    this.showOverlay();
                    return;
                }
                void this.openIfPending();
            };

            const handleHomeTutorialStartupRelease = (event) => {
                const detail = event && event.detail;
                // released:true = 教程已决定不启动（夭折）或已结束（dispatchStartupGreetingRelease），不会再占屏；
                // released:false 是教程正在启动（clearStartupGreetingRelease），由 isTutorialRunning 接管，跳过。
                if (!detail || detail.released !== true) {
                    return;
                }
                if (!this.shouldRespectHomeTutorialGate()) {
                    return;
                }
                // 停止等待新手教程、放行选人格；教程夭折可能没有 completed/skipped 事件。
                this._tutorialFlowAborted = true;
            };

            const resetHomeTutorialCompletedFromStorage = (event) => {
                if (!event || event.key !== HOME_TUTORIAL_RESET_STORAGE_EVENT_KEY || !event.newValue) {
                    return;
                }
                try {
                    resetHomeTutorialCompleted({ detail: JSON.parse(event.newValue) });
                } catch (error) {
                    console.warn('[CharacterPersonalityOnboarding] failed to parse home tutorial reset storage event:', error);
                }
            };

            const refreshForLocaleChange = () => {
                void this.refreshForLocaleChange().catch((error) => {
                    console.warn('[CharacterPersonalityOnboarding] failed to refresh locale:', error);
                });
            };

            window.addEventListener(HOME_TUTORIAL_RESET_EVENT, resetHomeTutorialCompleted);
            window.addEventListener('storage', resetHomeTutorialCompletedFromStorage);
            window.addEventListener('localechange', refreshForLocaleChange);
            window.addEventListener(STARTUP_GREETING_RELEASE_EVENT, handleHomeTutorialStartupRelease);
            window.addEventListener('neko:tutorial-started', queueResume);
            window.addEventListener('neko:tutorial-completed', markHomeTutorialCompleted);
            window.addEventListener('neko:tutorial-skipped', markHomeTutorialCompleted);
            window.addEventListener('neko:tutorial-completed', resumeIfNeeded);
            window.addEventListener('neko:tutorial-skipped', resumeIfNeeded);
            window.addEventListener('neko:tutorial-ended-without-completion', resumeIfNeeded);

            if (typeof BroadcastChannel === 'function') {
                try {
                    this.resetBroadcastChannel = new BroadcastChannel(HOME_TUTORIAL_RESET_CHANNEL);
                    this.resetBroadcastChannel.addEventListener('message', (event) => {
                        const message = event && event.data ? event.data : {};
                        if (!message || message.type !== HOME_TUTORIAL_RESET_EVENT) {
                            return;
                        }
                        resetHomeTutorialCompleted({ detail: message.detail || {} });
                    });
                } catch (error) {
                    console.warn('[CharacterPersonalityOnboarding] failed to listen for home tutorial reset broadcasts:', error);
                }
            }

            window.addEventListener('beforeunload', () => {
                window.removeEventListener('localechange', refreshForLocaleChange);
                if (this.resetBroadcastChannel) {
                    try {
                        this.resetBroadcastChannel.close();
                    } catch (_) {}
                    this.resetBroadcastChannel = null;
                }
            });
        }

        getEyebrowText() {
            if (this.openReason === 'manual_reselect') {
                return translate('memory.characterSelection.manualEyebrow', '当前角色风格重选');
            }
            if (this.openReason === 'settings') {
                return translate('memory.characterSelection.settingsEyebrow', '角色风格设置');
            }
            return translate('memory.characterSelection.onboardingEyebrow', '初始风格选择');
        }

        getTitleText() {
            if (this.openReason === 'manual_reselect') {
                return translate('memory.characterSelection.manualTitle', '这一次，想让我用哪种风格陪着你呀喵？');
            }
            if (this.openReason === 'settings') {
                return translate('memory.characterSelection.settingsTitle', '来帮我换一种陪着你的语气吧喵');
            }
            return translate('memory.characterSelection.chooseTitle', '你想让我变成哪种陪着你的样子喵？');
        }

        getHintText() {
            if (this.openReason === 'manual_reselect') {
                return translate(
                    'memory.characterSelection.manualHint',
                    '这是当前角色的风格重选喵，确认后会立刻写回这只角色现在生效的风格。'
                );
            }
            if (this.openReason === 'settings') {
                return translate(
                    'memory.characterSelection.settingsHint',
                    '不用担心喵，这里不会改坏角色卡原本设定，只会覆盖当前角色现在生效的风格。'
                );
            }
            return translate('memory.characterSelection.chooseHint', '先挑现在最喜欢的感觉就好喵，之后也能在设置里再改。');
        }

        shouldShowContextWarning() {
            return this.openReason === 'settings' || this.openReason === 'manual_reselect';
        }

        getContextWarningText() {
            return translate(
                'memory.characterSelection.contextWarning',
                '切换风格不会改动角色卡原本设定，但会清空当前角色近期聊天上下文。'
            );
        }

        createContextWarning(extraClassName) {
            const className = extraClassName
                ? `character-personality-warning ${extraClassName}`
                : 'character-personality-warning';
            const warning = createElement('div', className, this.getContextWarningText());
            warning.dataset.testid = 'character-personality-warning';
            return warning;
        }

        updateHeaderCopy() {
            if (!this.overlay) {
                return;
            }

            const eyebrow = this.overlay.querySelector("[data-role='eyebrow']");
            const title = this.overlay.querySelector("[data-role='title']");
            const hint = this.overlay.querySelector("[data-role='hint']");
            const currentCharacter = this.overlay.querySelector("[data-role='current-character']");

            if (eyebrow) eyebrow.textContent = this.getEyebrowText();
            if (title) title.textContent = this.getTitleText();
            if (hint) hint.textContent = this.getHintText();
            if (currentCharacter) {
                currentCharacter.textContent = this.currentCharacterName
                    ? this.currentCharacterName
                    : translate('memory.characterSelection.currentCharacterEmpty', '当前角色');
            }
        }

        prepareOverlayPointerEvents() {
            this.originalBodyPointerEvents = document.body.style.pointerEvents;
            this.restoreBodyPointerEventsNeeded = getComputedStyle(document.body).pointerEvents === 'none';
            if (this.restoreBodyPointerEventsNeeded) {
                document.body.style.pointerEvents = 'auto';
            }
        }

        restoreOverlayPointerEvents() {
            if (!this.restoreBodyPointerEventsNeeded) {
                return;
            }
            document.body.style.pointerEvents = this.originalBodyPointerEvents;
            this.restoreBodyPointerEventsNeeded = false;
            this.originalBodyPointerEvents = '';
        }

        stopTypewriter() {
            this.typewriterRunId += 1;
            if (this.typewriterTimer) {
                clearTimeout(this.typewriterTimer);
                this.typewriterTimer = null;
            }
        }

        scheduleNextTypeCharacter(target, text, index, runId) {
            if (runId !== this.typewriterRunId) {
                return;
            }

            target.textContent = text.slice(0, index);
            if (index >= text.length) {
                target.classList.add('is-complete');
                target.dataset.typing = 'done';
                this.typewriterTimer = null;
                return;
            }

            target.dataset.typing = 'active';
            const currentCharacter = text.charAt(index - 1);
            const extraDelay = /[,.!?;:，。！？；：]/.test(currentCharacter) ? TYPEWRITER_PUNCTUATION_DELAY_MS : 0;
            this.typewriterTimer = window.setTimeout(() => {
                this.scheduleNextTypeCharacter(target, text, index + 1, runId);
            }, TYPEWRITER_BASE_DELAY_MS + extraDelay);
        }

        playTypewriter(target, text) {
            this.stopTypewriter();
            const runId = this.typewriterRunId;
            target.textContent = '';
            target.classList.remove('is-complete');
            this.scheduleNextTypeCharacter(target, text, 1, runId);
        }

        /** 预设自己的文案。男卡读带 _male 的那条，没有单独写的就是原来那条（i18next 的 context） */
        translatePreset(preset, key, fallback) {
            return translate(key, fallback, preset?.gender === 'male' ? { context: 'male' } : undefined);
        }

        getPresetHighlights(preset) {
            const highlightMap = {
                natural_chat: ['自然口语', '嘴快灵动', '不当管家婆'],
                caring_assistant: ['温和淡定', '话少靠谱', '偶闪小傲娇'],
                chaotic_online_friend: ['正经胡说', '玩梗装傻', '事实可靠'],
                empathetic_older_sister: ['温柔接管', '从容坚定', '可靠承诺'],
                classic_genki: ['阳光直球', '灵动带喵', '情绪充电'],
                frail_younger_sister: ['主动留人', '黏人迟疑', '拒绝不纠缠'],
                tsundere_helper: ['软傲娇', '一夸破防', '护短兜底'],
                sharp_tongued_junior: ['强势毒舌', '行动偏爱', '嘴硬不认'],
                elegant_butler: ['从容优雅', '细节周全', '专属纵容'],
            };
            const presetId = preset && preset.preset_id;
            const fallbacks = highlightMap[presetId] || [];
            return fallbacks.map((fallback, index) => this.translatePreset(
                preset,
                `memory.characterSelection.${presetId}.tag${index + 1}`,
                fallback
            ));
        }

        getPresetTranslationBase(preset) {
            return preset && preset.preset_id
                ? `memory.characterSelection.${preset.preset_id}`
                : '';
        }

        getPresetName(preset) {
            const baseKey = this.getPresetTranslationBase(preset);
            const fallback = preset?.display_name || preset?.profile?.['性格原型'] || preset?.preset_id || '';
            return baseKey ? this.translatePreset(preset, `${baseKey}.name`, fallback) : fallback;
        }

        getPresetSummary(preset) {
            const fallback = preset?.summary_fallback || '';
            const key = preset?.summary_key || `${this.getPresetTranslationBase(preset)}.desc`;
            return key ? this.translatePreset(preset, key, fallback) : fallback;
        }

        getPresetPreviewLine(preset) {
            const baseKey = this.getPresetTranslationBase(preset);
            const fallback = preset?.preview_line || preset?.profile?.['一句话台词'] || '';
            return baseKey ? this.translatePreset(preset, `${baseKey}.previewLine`, fallback) : fallback;
        }

        getPresetDetailItems(preset, keySuffix, fallback) {
            return splitHighlightText(this.getPresetProfileValue(preset, keySuffix, fallback));
        }

        getPresetProfileValue(preset, keySuffix, fallback) {
            const baseKey = this.getPresetTranslationBase(preset);
            return baseKey ? this.translatePreset(preset, `${baseKey}.${keySuffix}`, fallback) : fallback;
        }

        buildPreviewCopy(preset) {
            const profile = preset && preset.profile && typeof preset.profile === 'object' ? preset.profile : {};
            const presetName = this.getPresetName(preset);
            const profileSummary = this.getPresetProfileValue(
                preset,
                'profileSummary',
                String(profile['性格'] || '').trim()
            );
            const profileVoice = this.getPresetPreviewLine(preset);
            const hiddenRule = this.getPresetProfileValue(
                preset,
                'hiddenRule',
                String(profile['隐藏设定'] || '').trim()
            );

            return [
                translate(
                    'memory.characterSelection.previewLead',
                    '如果把现在的我调成「{{name}}」，我大概会这样陪着你喵。',
                    { name: presetName }
                ),
                profileSummary,
                profileVoice,
                hiddenRule,
            ].filter(Boolean).join('\n\n');
        }

        createPresetCard(preset, extraClassName) {
            const cardClass = extraClassName
                ? `character-personality-card ${extraClassName}`
                : 'character-personality-card';
            const card = createElement('button', cardClass);
            card.type = 'button';
            card.dataset.testid = `character-personality-preset-${preset.preset_id}`;
            card.dataset.presetId = preset.preset_id;
            if (preset.display_tier) {
                card.dataset.tier = preset.display_tier;
            }

            const watermark = createElement('div', 'card-watermark', this.currentCharacterName || '');
            card.appendChild(watermark);

            const presetBadge = createElement('span', 'cpc-pill', this.getPresetName(preset));
            card.appendChild(presetBadge);

            const name = createElement(
                'h3',
                'cpc-title character-personality-card-name',
                this.getPresetName(preset)
            );
            card.appendChild(name);

            const desc = createElement(
                'p',
                'cpc-desc character-personality-card-desc',
                this.getPresetSummary(preset)
            );
            card.appendChild(desc);

            const quote = createElement(
                'div',
                'cpc-quote character-personality-card-quote nk-voice',
                this.getPresetPreviewLine(preset)
            );
            card.appendChild(quote);

            card.addEventListener('click', () => this.renderStageTwo(preset, this.currentLanguage));
            return card;
        }

        renderStageOne() {
            if (!this.overlay) {
                return;
            }

            this.stopTypewriter();
            this.selectedPresetId = '';

            const stageOne = this.overlay.querySelector('.character-personality-stage-one');
            const stageTwo = this.overlay.querySelector('.character-personality-stage-two');
            stageOne.replaceChildren();

            const header = createElement('div', 'character-personality-header');
            const headerTop = createElement('div', 'character-personality-header-top');
            const eyebrow = createElement('div', 'character-personality-eyebrow', this.getEyebrowText());
            eyebrow.dataset.role = 'eyebrow';
            headerTop.appendChild(eyebrow);

            const badge = createElement(
                'div',
                'cph-badge character-personality-current-character',
                this.currentCharacterName || translate('memory.characterSelection.currentCharacterEmpty', '当前角色')
            );
            badge.dataset.role = 'current-character';
            headerTop.appendChild(badge);
            header.appendChild(headerTop);

            const title = createElement('h2', 'cph-title character-personality-title', this.getTitleText());
            title.dataset.role = 'title';
            header.appendChild(title);
            stageOne.appendChild(header);

            if (this.shouldShowContextWarning()) {
                stageOne.appendChild(this.createContextWarning());
            }

            const featuredPresets = this.presets.filter((preset) => preset && preset.display_tier === 'featured');
            const collapsedPresets = this.presets.filter((preset) => preset && preset.display_tier === 'collapsed');
            const standardPresets = this.presets.filter(
                (preset) => preset && preset.display_tier !== 'featured' && preset.display_tier !== 'collapsed'
            );
            const hasTieredLayout = featuredPresets.length > 0 || collapsedPresets.length > 0;

            if (!hasTieredLayout) {
                const grid = createElement('div', 'character-personality-grid');
                stageOne.appendChild(grid);
                this.presets.forEach((preset) => {
                    grid.appendChild(this.createPresetCard(preset));
                });
            } else {
                if (featuredPresets.length > 0) {
                    const featuredSection = createElement('section', 'character-personality-tier character-personality-tier-featured');
                    featuredSection.dataset.tier = 'featured';
                    const tierLabel = createElement(
                        'div',
                        'character-personality-tier-label character-personality-tier-label-featured',
                        translate('memory.characterSelection.tierFeaturedLabel', '推荐上手')
                    );
                    featuredSection.appendChild(tierLabel);

                    const featuredGrid = createElement('div', 'character-personality-grid character-personality-grid-featured');
                    featuredPresets.forEach((preset) => {
                        featuredGrid.appendChild(this.createPresetCard(preset, 'character-personality-card-featured'));
                    });
                    featuredSection.appendChild(featuredGrid);
                    stageOne.appendChild(featuredSection);
                }

                if (standardPresets.length > 0) {
                    const standardSection = createElement('section', 'character-personality-tier character-personality-tier-standard');
                    standardSection.dataset.tier = 'standard';
                    const tierLabel = createElement(
                        'div',
                        'character-personality-tier-label',
                        translate('memory.characterSelection.tierStandardLabel', '特色风格')
                    );
                    standardSection.appendChild(tierLabel);

                    const standardGrid = createElement('div', 'character-personality-grid');
                    standardPresets.forEach((preset) => {
                        standardGrid.appendChild(this.createPresetCard(preset));
                    });
                    standardSection.appendChild(standardGrid);
                    stageOne.appendChild(standardSection);
                }

                if (collapsedPresets.length > 0) {
                    const collapsedSection = createElement('section', 'character-personality-tier character-personality-tier-collapsed');
                    collapsedSection.dataset.tier = 'collapsed';
                    const isExpanded = Boolean(this.morePresetsExpanded);

                    const toggleButton = createElement('button', 'character-personality-more-toggle nk-btn nk-btn--secondary');
                    toggleButton.type = 'button';
                    toggleButton.dataset.testid = 'character-personality-more-toggle';
                    toggleButton.setAttribute('aria-expanded', isExpanded ? 'true' : 'false');

                    const collapsedGrid = createElement('div', 'character-personality-grid character-personality-collapsed-grid');
                    collapsedGrid.dataset.testid = 'character-personality-collapsed-grid';
                    collapsedGrid.hidden = !isExpanded;
                    collapsedPresets.forEach((preset) => {
                        collapsedGrid.appendChild(this.createPresetCard(preset));
                    });

                    const updateToggleCopy = (expanded) => {
                        toggleButton.setAttribute('aria-expanded', expanded ? 'true' : 'false');
                        toggleButton.classList.toggle('is-expanded', expanded);
                        toggleButton.textContent = expanded
                            ? translate('memory.characterSelection.tierMoreToggleCollapse', '收起更多风格')
                            : translate(
                                'memory.characterSelection.tierMoreToggleExpand',
                                '展开更多风格 ({{count}})',
                                { count: collapsedPresets.length }
                            );
                    };
                    updateToggleCopy(isExpanded);

                    toggleButton.addEventListener('click', () => {
                        this.morePresetsExpanded = !this.morePresetsExpanded;
                        collapsedGrid.hidden = !this.morePresetsExpanded;
                        updateToggleCopy(this.morePresetsExpanded);
                    });

                    collapsedSection.appendChild(toggleButton);
                    collapsedSection.appendChild(collapsedGrid);
                    stageOne.appendChild(collapsedSection);
                }
            }

            const actions = createElement('div', 'character-personality-actions');
            const skipButton = createElement(
                'button',
                'character-personality-button btn-ghost-jelly nk-btn nk-btn--ghost',
                translate('memory.characterSelection.skip', '先跳过喵')
            );
            skipButton.type = 'button';
            skipButton.dataset.testid = 'character-personality-skip';
            skipButton.setAttribute('data-nk-ghost-exit', 'true');
            skipButton.addEventListener('click', async () => {
                if (this.openReason === 'manual_reselect') {
                    await requestJson('/api/characters/persona-reselect-current', {
                        method: 'DELETE',
                    });
                } else if (this.openReason === 'onboarding') {
                    await requestJson('/api/characters/persona-onboarding-state', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ status: 'skipped' }),
                    });
                }
                this.markSettled();
                this.hideOverlay();
            });
            actions.appendChild(skipButton);
            stageOne.appendChild(actions);

            stageOne.hidden = false;
            stageTwo.hidden = true;
        }

        renderStageTwo(preset, language) {
            if (!this.overlay || !preset) {
                return;
            }

            const requestLanguage = String(language || '').trim();
            this.selectedPresetId = preset.preset_id;

            const stageOne = this.overlay.querySelector('.character-personality-stage-one');
            const stageTwo = this.overlay.querySelector('.character-personality-stage-two');
            stageTwo.replaceChildren();

            const header = createElement('div', 'stage-two-header');
            const iconBack = createElement('button', 'btn-back-icon nk-btn nk-btn--ghost');
            iconBack.type = 'button';
            iconBack.setAttribute('data-nk-ghost-exit', 'true');
            iconBack.setAttribute('aria-label', translate('memory.characterSelection.back', '返回重选'));
            // 登记表 chev-left（static/avatar/avatar-ui-icons.js，首页和角色卡页都先加载它）；
            // 没加载到时退回同形的手写箭头（线宽 1.5、圆头圆角），不出空图
            if (window.NekoIcons && typeof window.NekoIcons.create === 'function') {
                iconBack.appendChild(window.NekoIcons.create('chev-left'));
            } else {
                iconBack.innerHTML = (
                    '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" '
                    + 'stroke="currentColor" stroke-width="1.5" stroke-linecap="round" '
                    + 'stroke-linejoin="round" aria-hidden="true"><path d="M15 18L9 12L15 6"/></svg>'
                );
            }
            iconBack.addEventListener('click', () => this.renderStageOne());
            header.appendChild(iconBack);

            const stageTitle = createElement(
                'h2',
                'stage-two-title',
                translate('memory.characterSelection.previewLabel', '开口预览喵')
            );
            stageTitle.dataset.role = 'stage-two-title';
            header.appendChild(stageTitle);

            const titleBadge = createElement('div', 'stage-two-subtitle', this.getPresetName(preset));
            titleBadge.id = 'previewTitleBadge';
            header.appendChild(titleBadge);
            stageTwo.appendChild(header);

            const content = createElement('div', 'stage-two-content');
            stageTwo.appendChild(content);

            const previewSection = createElement('div', 'preview-section');
            const previewLabel = createElement(
                'div',
                'preview-label character-personality-preview-label',
                translate('memory.characterSelection.previewLabel', '开口预览喵')
            );
            previewSection.appendChild(previewLabel);

            const bubbleWrapper = createElement('div', 'preview-bubble-wrapper');
            const avatar = createElement(
                'div',
                'preview-avatar',
                this.currentCharacterName || translate('memory.characterSelection.currentCharacterEmpty', '当前角色')
            );
            bubbleWrapper.appendChild(avatar);

            const bubble = createElement('div', 'preview-bubble');
            const stream = createElement('span', 'character-personality-preview-stream nk-voice');
            stream.dataset.testid = 'character-personality-preview-stream';
            bubble.appendChild(stream);
            bubbleWrapper.appendChild(bubble);
            previewSection.appendChild(bubbleWrapper);
            content.appendChild(previewSection);

            const detailsSection = createElement('div', 'details-section');
            content.appendChild(detailsSection);

            const profile = preset.profile && typeof preset.profile === 'object' ? preset.profile : {};
            [
                {
                    containerId: 'detailSpeechHabits',
                    groupClassName: 'detail-group',
                    label: translate('memory.characterSelection.detailSpeechHabits', '说话习惯喵'),
                    items: this.getPresetDetailItems(
                        preset,
                        'speechHabits',
                        String(profile['口癖'] || '')
                    ),
                },
                {
                    containerId: 'detailAtmosphere',
                    groupClassName: 'detail-group',
                    label: translate('memory.characterSelection.detailHobbies', '最喜欢的气氛喵'),
                    items: this.getPresetDetailItems(
                        preset,
                        'hobbies',
                        String(profile['爱好'] || '')
                    ),
                },
                {
                    containerId: 'detailBottomLines',
                    groupClassName: 'detail-group danger',
                    label: translate('memory.characterSelection.detailBoundaries', '不能踩的尾巴喵'),
                    items: this.getPresetDetailItems(
                        preset,
                        'boundaries',
                        String(profile['雷点'] || '')
                    ),
                },
            ].forEach((groupConfig) => {
                if (!groupConfig.items.length) {
                    return;
                }

                const group = createElement('div', groupConfig.groupClassName);
                const label = createElement('div', 'detail-group-title', groupConfig.label);
                group.appendChild(label);

                const pills = createElement('div', 'detail-pills');
                pills.id = groupConfig.containerId;
                groupConfig.items.forEach((itemText) => {
                    const pill = createElement('span', 'detail-pill', itemText);
                    pills.appendChild(pill);
                });
                group.appendChild(pills);
                detailsSection.appendChild(group);
            });

            if (this.shouldShowContextWarning()) {
                stageTwo.appendChild(this.createContextWarning('character-personality-warning-stage-two'));
            }

            const actions = createElement('div', 'character-personality-actions');
            const backButton = createElement(
                'button',
                'character-personality-button btn-ghost-jelly nk-btn nk-btn--ghost',
                translate('memory.characterSelection.back', '再挑挑看喵')
            );
            backButton.type = 'button';
            backButton.dataset.testid = 'character-personality-back';
            backButton.setAttribute('data-nk-ghost-exit', 'true');
            backButton.addEventListener('click', () => this.renderStageOne());
            actions.appendChild(backButton);

            const confirmButton = createElement(
                'button',
                'character-personality-button btn-primary-jelly nk-btn nk-btn--primary',
                translate('memory.characterSelection.confirmGreeting', '就用这个喵')
            );
            confirmButton.type = 'button';
            confirmButton.id = 'confirmBtn';
            confirmButton.dataset.testid = 'character-personality-confirm';
            confirmButton.addEventListener('click', async () => {
                if (!this.currentCharacterName || !this.selectedPresetId || confirmButton.disabled) {
                    return;
                }
                const selectedPresetId = this.selectedPresetId;
                const currentCharacterName = this.currentCharacterName;
                const openReason = this.openReason;
                confirmButton.disabled = true;
                confirmButton.setAttribute('aria-busy', 'true');
                confirmButton.classList.add('success');
                try {
                    await requestJson(
                        `/api/characters/character/${encodeURIComponent(currentCharacterName)}/persona-selection`,
                        {
                            method: 'PUT',
                            headers: { 'Content-Type': 'application/json' },
                            body: JSON.stringify({
                                preset_id: selectedPresetId,
                                source: openReason,
                                i18n_language: requestLanguage,
                            }),
                        }
                    );
                    window.dispatchEvent(new CustomEvent('neko:character-personality-updated', {
                        detail: {
                            characterName: currentCharacterName,
                            presetId: selectedPresetId,
                        },
                    }));
                    this.markSettled();
                    this.hideOverlay();
                    // Preset saves have their own persistence endpoint and need
                    // the same explicit upload choice as ordinary card edits.
                    if (window.nekoCharacterProfileSync) await window.nekoCharacterProfileSync.afterSave(currentCharacterName);
                } catch (error) {
                    confirmButton.disabled = false;
                    confirmButton.classList.remove('success');
                    throw error;
                } finally {
                    confirmButton.removeAttribute('aria-busy');
                }
            });
            actions.appendChild(confirmButton);
            stageTwo.appendChild(actions);

            stageOne.hidden = true;
            stageTwo.hidden = false;
            this.playTypewriter(stream, this.buildPreviewCopy(preset));
        }

        showOverlay() {
            if (!this.overlay) {
                return;
            }
            ++this.localeRefreshRunId;
            this.prepareOverlayPointerEvents();
            this.updateHeaderCopy();
            this.overlay.hidden = false;
            if (
                this.currentLanguage
                && this.currentLanguage !== getCurrentLanguage(this.currentCharacterName)
            ) {
                void this.refreshForLocaleChange().catch((error) => {
                    console.warn('[CharacterPersonalityOnboarding] failed to refresh reopened overlay:', error);
                });
            }
        }

        hideOverlay() {
            ++this.localeRefreshRunId;
            if (this.overlay) {
                this.overlay.hidden = true;
            }
            this.stopTypewriter();
            this.restoreOverlayPointerEvents();
        }
    }

    window.CharacterPersonalityOnboarding = new CharacterPersonalityOnboardingManager();
})();

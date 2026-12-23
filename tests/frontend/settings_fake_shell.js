/**
 * A stand-in for the desktop shell, for browser tests and screenshots ONLY.
 *
 * The real thing lives in two places this checkout does not have: the shell's preload
 * script (which exposes window.nekoDesktopSettings to the standalone settings window)
 * and frontend/app-shell/src/settings/app-settings-shell-provider.ts (the source of values built on it).
 * Never load this file from a template.
 *
 * How to inject
 *   Load it after app-settings-store.js and app-settings-desktop-keys.ts, before the
 *   settings window is opened (page.add_script_tag(path=...) or inline content). If the
 *   store is not there yet (add_init_script), it installs itself on DOMContentLoaded;
 *   call window.__nekoFakeShell.install() to do it by hand.
 *
 * What it puts on the page
 *   window.nekoDesktopSettings   the bridge of the contract: getSnapshot, applyPatch,
 *                                invoke, onChanged, onNotice, ready, importStartupMedia.
 *                                Every answer is asynchronous. applyPatch follows the
 *                                shell's own rules (see the comments at each key).
 *   a minimal source             looks a key up in window.NekoSettingsDesktopKeys first,
 *                                then in snapshot.petPrefs, and is swapped into
 *                                NekoSettingsStore.use() unless a real source (any
 *                                provider not named "page") is already in place.
 *
 * window.__nekoFakeShell
 *   state                  the live snapshot (plain data). Edit it or use patchSnapshot.
 *   patchSnapshot(partial) deep-merges into state. The UI does not know until pushChange().
 *   pushChange()           what the shell does when anything changed: sends the snapshot.
 *   pushNotice(notice)     a one-off message, e.g. { type: 'portProbeFailed', url, error }. The
 *                          minimal source passes it on to NekoSettingsStore.notifyNotice when the
 *                          store has it.
 *   calls                  every bridge call, in order: { type: 'applyPatch', key, value },
 *                          { type: 'invoke', action, payload }, { type: 'ready' },
 *                          { type: 'importStartupMedia', name, size, width, height },
 *                          { type: 'openWindow', section }.
 *   answers                { confirm: true, openWindow: true } - what the user "clicks" in
 *                          the shell's own confirm boxes (restart, reset model, rotate key,
 *                          log out, change language), and whether the window opens.
 *   remoteAccess           { hosts, managedKey, available } - lives in the backend, not in
 *                          the snapshot; this is what remoteAccess.get answers from. Saving
 *                          checks the hosts the way the backend does and answers invalid_hosts
 *                          for anything that is not a hostname, an IP address or their address.
 *   session                { active, recording, section } - what hotkeys.setSession,
 *                          hotkeys.setRecording and window.setSection last said.
 *   hold() / release()     hold() keeps every answer back until release(): for checking
 *                          what a row shows while its write is still on the way.
 *   reset()                back to the initial snapshot, calls cleared.
 *   install() / uninstall()   swap the minimal source in / go back to the page's own.
 *   installPetPageOpener() defines window.nekoDesktopSettingsWindow.open(section), the one
 *                          thing the pet page gets. Opt-in: once it exists, the "settings"
 *                          tile hands over to it instead of opening in the page.
 *   provider               the minimal source itself.
 */
(function () {
    'use strict';

    const clone = (value) => (value === undefined ? undefined : JSON.parse(JSON.stringify(value)));
    const isRecord = (value) => !!value && typeof value === 'object' && !Array.isArray(value);
    const own = (object, key) => !!object && Object.prototype.hasOwnProperty.call(object, key);

    const DEFAULT_PORTS = { MAIN_SERVER_PORT: 48911, MEMORY_SERVER_PORT: 48912, TOOL_SERVER_PORT: 48915, USER_PLUGIN_SERVER_PORT: 48916 };
    const DEFAULT_HOTKEYS = {
        vrmGuidedMovement: 'F',
        toggleVoiceSession: 'F2',
        toggleScreenShare: 'F3',
        triggerScreenshot: 'F4',
        toggleMute: 'F5',
        toggleReactChatWindow: 'F6',
        toggleJukeboxWindow: '',
        focusReactChatInput: 'F7',
        selectGalgameChoiceA: '',
        selectGalgameChoiceB: '',
        selectGalgameChoiceC: '',
        toggleAllUI: 'F8'
    };
    const DEFAULT_LAYOUT = { screenPercent: 40, aspectRatio: 'source', customWidth: 16, customHeight: 9 };
    const ASPECT_RATIOS = ['source', '16:9', '4:3', '1:1', '9:16', 'custom'];
    const PLAYBACK_MODES = ['freeze', 'black', 'loop'];
    const MEDIA_EXTENSIONS = ['png', 'jpg', 'jpeg', 'gif', 'webp', 'mp4', 'webm'];
    const PET_PAGES = ['feedbackDevices', 'apiKeys', 'character', 'modelManager', 'voiceClone', 'voiceIdentity', 'memory', 'knowledge', 'auth', 'storage', 'emoteMaker'];
    const OFFICIAL_MEDIA = { preset: 'official', kind: 'sequence', width: 1920, height: 1080, url: 'file:///fake/startup/appear.mp4' };

    // What the shell's getSnapshot() returns, plus the blocks the contract adds (startup, section).
    function initialState() {
        return {
            language: 'zh-CN',
            languageLabels: {
                'zh-CN': '简体中文', 'zh-TW': '繁體中文', en: 'English', ja: '日本語',
                ko: '한국어', ru: 'Русский', es: 'Español', pt: 'Português'
            },
            changingInterfaceLanguage: false,
            chatSurfaceMode: 'compact',
            chatFontPreset: 'handwritten',
            chatAutoCollapseOnEnter: false,
            globalAlwaysOnTop: true,
            isMobileMode: false,
            streamerMode: false,
            appearanceMode: 'light',
            darkMode: false,
            uiOpacity: { chat: 100, floatingMenu: 100 },
            voiceAutoScreen: false,
            goodbyeIdleAppearance: 'cat',
            startupDefaultForm: 'model',
            catResourceGroup: 'dev_neko',
            autoLaunch: { enabled: false, supported: true },
            preventSystemSleep: { active: false, supported: true },
            // 完整节能模式已归档默认关闭（入口已移除），由「节能探身」替代。
            petPowerSaveMode: { enabled: false, supported: false },
            petPeekPowerSaveMode: { enabled: false, supported: true },
            widgetMode: {
                enabled: false, stealthEnabled: false, edgePeekLockEnabled: false,
                loaded: true, refreshing: false, toggling: false, statusLabel: ''
            },
            useSystemProxy: true,
            compatibilityMode: false,
            windowsDisableWgcCapture: false,
            startupSandboxFallback: { supported: true, level: 0, activeLevel: 0, activeReason: '', externalLevel: 0, reason: '' },
            linuxForceX11: false,
            linuxUseNativeNotify: true,
            platform: 'win32',
            ports: clone(DEFAULT_PORTS),
            defaultPorts: clone(DEFAULT_PORTS),
            customUrls: {},
            hotkeys: clone(DEFAULT_HOTKEYS),
            defaultHotkeys: clone(DEFAULT_HOTKEYS),
            hotkeysEnabled: true,
            version: '0.0.0-test',
            desktopAccount: { loggedIn: false, email: '', phone: '', displayName: '', avatarUrl: '', busy: false },
            // The values that live in her page. Flat, with two flags; once the shell reads them
            // through the page's NekoSettingsStore every key of that store is here.
            petPrefs: {
                available: true,
                loaded: true,
                avatarKind: 'live2d',
                proactiveChatEnabled: true,
                proactiveChatInterval: 15,
                proactiveVisionChatEnabled: true,
                proactiveNewsChatEnabled: false,
                proactiveCommunityChatEnabled: false,
                proactiveVideoChatEnabled: true,
                proactivePersonalChatEnabled: false,
                proactiveMusicEnabled: true,
                proactiveMemeEnabled: true,
                proactiveTheaterInviteEnabled: true,
                mergeMessagesEnabled: false,
                allowInterrupt: true,
                textGuardMaxLength: 300,
                focusCognitionEnabled: true,
                autoMemoryRecallEnabled: true,
                slopFilterEnabled: true,
                activityContextPromptEnabled: true,
                proactiveVisionEnabled: true,
                privacyMode: false,
                proactiveVisionInterval: 15,
                captureSelfUiMaskEnabled: true,
                rememberScreenWindow: false,
                avatarReactionBubbleEnabled: true,
                avatarBubbleTextEnabled: true,
                mouseTrackingEnabled: true,
                live2dFullscreenTrackingEnabled: false,
                humanoidLocalTrackingEnabled: false,
                lockedHoverFadeEnabled: true,
                modelClickShakeEnabled: true,
                renderQuality: 'medium',
                targetFrameRate: 60,
                autoCatEnabled: true,
                gravityCatEnabled: false,
                catAudioEnabled: true,
                speakerVolume: 100,
                speakerMuted: false,
                sfxVolume: 100,
                sfxMuted: false,
                spatialAudioEnabled: true,
                microphoneGainDb: 0,
                selectedMicrophoneId: '',
                selectedSpeakerId: '',
                microphoneDevices: [
                    { id: 'mic-built-in', label: 'Built-in Microphone' },
                    { id: 'mic-usb', label: 'USB Microphone' }
                ],
                speakerDevices: [
                    { id: 'spk-built-in', label: 'Built-in Speakers' },
                    { id: 'spk-headset', label: 'Headset' }
                ],
                noiseReductionEnabled: true,
                independentAsrEnabled: false,
                voiceInputResourceOptimizationEnabled: true,
                independentAsrProviderPreference: 'auto',
                supportsIndependentAsr: true,
                asrState: {
                    supported: true, slotActive: false, slotUnavailable: false, callActive: false,
                    pendingNextCall: false, blockedThisCall: false, localAsrAvailable: false
                },
                subtitleEnabled: false,
                userLanguage: 'zh',
                subtitleOpacity: 95,
                subtitleFontSize: 26,
                subtitleColorScheme: 'default',
                subtitleDanmakuMode: false,
                menuOpacity: 100,
                chatOpacity: 100,
                powerEntryHidden: false,
                communityEntryHidden: false,
                forgeDropEffectsEnabled: true,
                visitEnabled: false,
                visitVoiceEnabled: true,
                disableTts: false,
                memoryAutoReview: true,
                memoryStrong: false
            },
            startup: {
                media: clone(OFFICIAL_MEDIA),
                selection: { source: 'preset', preset: 'official' },
                layout: clone(DEFAULT_LAYOUT),
                playbackMode: 'freeze',
                waitingEffects: false,
                alwaysOnTop: true,
                previewActive: false,
                screen: { width: 1920, height: 1040 }
            },
            section: 'chat'
        };
    }

    const fake = {
        state: initialState(),
        calls: [],
        answers: { confirm: true, openWindow: true },
        remoteAccess: { hosts: 'neko.example.test', managedKey: false, available: true },
        session: { active: false, recording: false, section: '' },
        provider: null
    };

    // A custom file the user imported earlier; kept across switches between preset and custom.
    let customMedia = null;
    let systemPrefersDark = false;
    let micTestRunning = false;
    let micTicks = 0;

    const changeListeners = new Set();
    const noticeListeners = new Set();

    // ── asynchronous answers, optionally held back ──

    let gate = null;
    let openGate = null;
    function answer(compute) {
        const wait = gate || Promise.resolve();
        return wait.then(() => new Promise((resolve) => setTimeout(() => resolve(compute()), 0)));
    }
    fake.hold = () => { if (!gate) gate = new Promise((resolve) => { openGate = resolve; }); };
    fake.release = () => { const open = openGate; gate = null; openGate = null; if (open) open(); };

    function deliver(listeners, payload) {
        Array.from(listeners).forEach((listener) => { try { listener(clone(payload)); } catch (_) {} });
    }
    fake.pushChange = () => deliver(changeListeners, fake.state);
    fake.pushNotice = (notice) => deliver(noticeListeners, notice);

    function merge(target, partial) {
        Object.keys(partial).forEach((key) => {
            if (isRecord(partial[key]) && isRecord(target[key])) merge(target[key], partial[key]);
            else target[key] = clone(partial[key]);
        });
    }
    fake.patchSnapshot = (partial) => { if (isRecord(partial)) merge(fake.state, partial); return fake; };

    fake.reset = () => {
        fake.state = initialState();
        fake.calls.length = 0;
        fake.answers.confirm = true;
        fake.answers.openWindow = true;
        Object.assign(fake.remoteAccess, { hosts: 'neko.example.test', managedKey: false, available: true });
        Object.assign(fake.session, { active: false, recording: false, section: '' });
        customMedia = null;
        micTestRunning = false;
        micTicks = 0;
        fake.pushChange();
    };

    // ── applyPatch: the shell's rules, key by key (desktop-settings-actions.js) ──

    function effectiveDark(mode) {
        if (mode === 'system') return systemPrefersDark;
        return mode === 'dark';
    }

    function setAppearance(mode) {
        const state = fake.state;
        // Anything else falls back to whichever of light / dark is in effect now.
        state.appearanceMode = (mode === 'light' || mode === 'dark' || mode === 'system') ? mode : (state.darkMode ? 'dark' : 'light');
        state.darkMode = effectiveDark(state.appearanceMode);
    }

    function currentMedia() {
        const selection = fake.state.startup.selection;
        if (selection.source === 'custom') return clone(customMedia);
        return selection.preset === 'official' ? clone(OFFICIAL_MEDIA) : null;
    }

    function setStartupMedia(value) {
        const startup = fake.state.startup;
        if (value === null) {
            // "Restore default": drops the custom file, the layout and the playback choices.
            customMedia = null;
            startup.selection = { source: 'preset', preset: 'official' };
            startup.layout = clone(DEFAULT_LAYOUT);
            startup.playbackMode = 'freeze';
            startup.waitingEffects = false;
            startup.media = currentMedia();
            return true;
        }
        if (!isRecord(value)) return false;
        // Importing by local path is not open to a web page: that goes through importStartupMedia.
        if (own(value, 'sourcePath')) return false;
        if (own(value, 'source')) {
            if (value.source !== 'preset' && value.source !== 'custom') return false;
            if (value.source === 'custom' && own(value, 'preset')) return false;
            startup.selection.source = value.source;
        }
        if (own(value, 'preset')) {
            if (value.preset !== 'static' && value.preset !== 'official') return false;
            startup.selection.preset = value.preset;
        }
        if (!own(value, 'source') && !own(value, 'preset')) return false;
        startup.media = currentMedia();
        return true;
    }

    function validLayout(layout) {
        const whole = (value, min, max) => Number.isInteger(value) && value >= min && value <= max;
        return isRecord(layout)
            && whole(layout.screenPercent, 10, 100)
            && ASPECT_RATIOS.indexOf(layout.aspectRatio) >= 0
            && whole(layout.customWidth, 1, 10000)
            && whole(layout.customHeight, 1, 10000);
    }

    function setPetPreference(value) {
        const prefs = fake.state.petPrefs;
        if (!isRecord(value) || typeof value.key !== 'string') return false;
        if (prefs.available !== true) return false;
        const key = value.key;
        if (key === 'available' || key === 'loaded' || !own(prefs, key)) return false;
        const before = prefs[key];
        // Generic check by the kind of value: a switch stays a switch, a number stays a number.
        if (before !== null && before !== undefined && typeof before !== typeof value.value) return false;
        if (typeof value.value === 'string' && value.value.length > 512) return false;
        prefs[key] = clone(value.value);
        return true;
    }

    function patch(key, value) {
        const state = fake.state;
        const platform = state.platform;
        switch (key) {
            case 'chatSurfaceMode':
                if (value !== 'full' && value !== 'compact') return false;
                state.chatSurfaceMode = value;
                return true;
            case 'chatFontPreset':
                state.chatFontPreset = value === 'system' ? 'system' : 'handwritten';
                return true;
            case 'chatAutoCollapseOnEnter':
                state.chatAutoCollapseOnEnter = !!value;
                return true;
            case 'interfaceLanguage':
                if (typeof value !== 'string' || !own(state.languageLabels, value)) return false;
                // The shell asks first. Cancelling still answers true; the language just stays.
                if (fake.answers.confirm !== false) state.language = value;
                return true;
            case 'globalAlwaysOnTop':
                state.globalAlwaysOnTop = !!value;
                return true;
            case 'mobileMode':
                // She is put away: her page is replaced by a blank one, so its values are out of reach.
                state.isMobileMode = !!value;
                state.petPrefs.available = !state.isMobileMode;
                return true;
            case 'streamerMode':
                state.streamerMode = !!value;
                return true;
            case 'darkMode':
                if (value === 'system' || value === 'light' || value === 'dark') setAppearance(value);
                else setAppearance(value ? 'dark' : 'light');
                return true;
            case 'appearanceMode':
                setAppearance(value);
                return true;
            case 'startupMedia':
                return setStartupMedia(value);
            case 'startupMediaLayout':
                if (!validLayout(value)) return false;
                state.startup.layout = {
                    screenPercent: value.screenPercent, aspectRatio: value.aspectRatio,
                    customWidth: value.customWidth, customHeight: value.customHeight
                };
                return true;
            case 'startupMediaPlaybackMode':
                if (PLAYBACK_MODES.indexOf(value) < 0) return false;
                state.startup.playbackMode = value;
                return true;
            case 'startupMediaWaitingEffects':
                if (typeof value !== 'boolean') return false;
                state.startup.waitingEffects = value;
                return true;
            case 'startupMediaAlwaysOnTop':
                if (typeof value !== 'boolean') return false;
                state.startup.alwaysOnTop = value;
                return true;
            case 'voiceAutoScreen':
                state.voiceAutoScreen = !!value;
                return true;
            case 'goodbyeIdleAppearance': {
                const next = value === 'ball' ? 'ball' : 'cat';
                // Starting as a cat locks this to the cat: choosing the ball is ignored, and still answers true.
                if (!(state.startupDefaultForm === 'cat' && next === 'ball')) state.goodbyeIdleAppearance = next;
                return true;
            }
            case 'startupDefaultForm':
                state.startupDefaultForm = value === 'cat' ? 'cat' : 'model';
                if (state.startupDefaultForm === 'cat') state.goodbyeIdleAppearance = 'cat';
                return true;
            case 'catResourceGroup':
                state.catResourceGroup = value === 'yui_neko' ? 'yui_neko' : 'dev_neko';
                return true;
            case 'autoLaunch':
                if (state.autoLaunch.supported !== false) state.autoLaunch.enabled = !!value;
                return true;
            case 'preventSystemSleep':
                state.preventSystemSleep.active = !!value;
                return true;
            case 'petPowerSaveMode':
                // 已归档移除网页设置白名单：恒拒绝写入。
                return false;
            case 'petPeekPowerSaveMode':
                if (state.petPeekPowerSaveMode.supported !== true) return false;
                state.petPeekPowerSaveMode.enabled = !!value;
                return true;
            case 'widgetModeEnabled':
                if (state.widgetMode.toggling) return false;
                state.widgetMode.enabled = !!value;
                return true;
            case 'widgetModeStealthEnabled':
                if (state.widgetMode.toggling || state.widgetMode.enabled !== true) return false;
                state.widgetMode.stealthEnabled = !!value;
                return true;
            case 'edgePeekLockEnabled':
                if (state.widgetMode.toggling) return false;
                state.widgetMode.edgePeekLockEnabled = value === true;
                return true;
            case 'disableProxy':
                state.useSystemProxy = !value;
                return true;
            case 'compatibilityMode':
                if (platform !== 'win32' && platform !== 'linux') return false;
                state.compatibilityMode = !!value;
                return true;
            case 'windowsDisableWgcCapture':
                if (platform !== 'win32') return false;
                state.windowsDisableWgcCapture = !!value;
                return true;
            case 'resetStartupSandboxFallback':
                if (platform !== 'win32') return false;
                state.startupSandboxFallback.level = 0;
                state.startupSandboxFallback.reason = '';
                return true;
            case 'linuxForceX11':
                if (platform !== 'linux') return false;
                state.linuxForceX11 = !!value;
                return true;
            case 'linuxUseNativeNotify':
                if (platform !== 'linux') return false;
                state.linuxUseNativeNotify = !!value;
                return true;
            case 'resetToDefaultModel':
                // The shell asks first; cancelling counts as not done.
                return fake.answers.confirm !== false;
            case 'openFeedback':
                return true;
            case 'desktopAccountLogin':
                // The real one opens the system browser and the login lands later; here it lands at once.
                Object.assign(state.desktopAccount, {
                    loggedIn: true, displayName: 'Neko Tester', email: 'tester@example.test', avatarUrl: 'hue:200'
                });
                return true;
            case 'desktopAccountLogout':
                if (fake.answers.confirm !== false) {
                    Object.assign(state.desktopAccount, { loggedIn: false, displayName: '', email: '', phone: '', avatarUrl: '' });
                }
                return true;
            case 'refreshPetPreferences':
                return true;
            case 'petPreference':
                return setPetPreference(value);
            case 'openPetPage':
                return state.petPrefs.available === true && PET_PAGES.indexOf(value) >= 0;
            default:
                // Not on the whitelist (settingsWindowBackground included).
                return false;
        }
    }

    // ── invoke: hotkeys, ports, remote access, mic test ──

    const MOVEMENT_KEY_NAMES = {
        Space: 'Space', Tab: 'Tab', Enter: 'Enter', Escape: 'Esc', Backspace: 'Backspace',
        Delete: 'Delete', Insert: 'Insert', Home: 'Home', End: 'End', PageUp: 'PageUp', PageDown: 'PageDown',
        ArrowUp: 'Up', ArrowDown: 'Down', ArrowLeft: 'Left', ArrowRight: 'Right',
        Minus: '-', Equal: '=', BracketLeft: '[', BracketRight: ']', Backslash: '\\',
        Semicolon: ';', Quote: "'", Comma: ',', Period: '.', Slash: '/', Backquote: '`'
    };

    function parseModifiers(parts, allowDuplicates) {
        const shortcut = { ctrlKey: false, altKey: false, shiftKey: false, metaKey: false };
        const mac = fake.state.platform === 'darwin';
        const fields = {
            ctrl: 'ctrlKey', control: 'ctrlKey', alt: 'altKey', option: 'altKey', shift: 'shiftKey',
            meta: 'metaKey', super: 'metaKey', cmd: 'metaKey', command: 'metaKey',
            commandorcontrol: mac ? 'metaKey' : 'ctrlKey', cmdorctrl: mac ? 'metaKey' : 'ctrlKey'
        };
        for (const part of parts) {
            const field = own(fields, part.toLowerCase()) ? fields[part.toLowerCase()] : null;
            if (!field || (shortcut[field] && !allowDuplicates)) return undefined;
            shortcut[field] = true;
        }
        return shortcut;
    }

    const namedCode = (key) => Object.keys(MOVEMENT_KEY_NAMES).find((name) => MOVEMENT_KEY_NAMES[name].toLowerCase() === key.toLowerCase());

    // The shell's parseMovementShortcut: undefined is invalid, null is an explicitly cleared key.
    function parseMovementShortcut(value) {
        if (value === '') return null;
        if (typeof value !== 'string') return undefined;
        const parts = value.split('+');
        const key = parts.pop();
        let code = namedCode(key);
        if (/^[a-z]$/i.test(key)) code = 'Key' + key.toUpperCase();
        else if (/^[0-9]$/.test(key)) code = 'Digit' + key;
        else if (/^F([1-9]|1[0-9]|2[0-4])$/i.test(key)) code = key.toUpperCase();
        if (!code) return undefined;
        const modifiers = parseModifiers(parts, false);
        if (!modifiers) return undefined;
        const shortcut = Object.assign({ code }, modifiers);
        if (code === 'Tab' && !shortcut.ctrlKey && !shortcut.altKey && !shortcut.metaKey) return undefined;
        return shortcut;
    }

    // The shell's movementShortcutConflictsWithGlobal: same modifiers, and either the same named key,
    // or any single-character key against a letter / digit / punctuation (the layout is unknown).
    function conflictsWithGuided(value, guided) {
        if (!guided || typeof value !== 'string') return false;
        const accelerator = value.trim();
        const parts = accelerator.split('+').map((part) => part.trim()).filter(Boolean);
        if (accelerator.endsWith('++') || accelerator === '+') parts.push('+');
        const key = parts.pop();
        if (!key) return false;
        const modifiers = parseModifiers(parts, true);
        if (!modifiers || Object.keys(modifiers).some((field) => modifiers[field] !== guided[field])) return false;
        if (key.length === 1) {
            return /^Key[A-Z]$|^Digit[0-9]$/.test(guided.code)
                || (MOVEMENT_KEY_NAMES[guided.code] || '').length === 1;
        }
        let code = namedCode(key);
        if (/^F([1-9]|1[0-9]|2[0-4])$/i.test(key)) code = key.toUpperCase();
        return !!code && code === guided.code;
    }

    function saveHotkeys(payload) {
        const hotkeys = isRecord(payload) ? payload.hotkeys : null;
        if (!isRecord(hotkeys)) return { ok: false, error: '请选择有效的按键或组合键。' };
        const next = Object.assign({}, hotkeys);
        if (!own(next, 'vrmGuidedMovement')) next.vrmGuidedMovement = 'F';
        const guided = parseMovementShortcut(next.vrmGuidedMovement);
        if (guided === undefined) return { ok: false, error: '请选择有效的按键或组合键。' };
        const conflict = Object.keys(next).find((action) => action !== 'vrmGuidedMovement' && conflictsWithGuided(next[action], guided));
        if (conflict) {
            return { ok: false, error: '选点快捷键与全局快捷键 ' + next[conflict] + ' 重复或可能因键盘布局而冲突，请选择其他按键或修饰键。' };
        }
        // Nothing else is checked: two ordinary actions on the same key are saved as they are.
        fake.state.hotkeys = clone(next);
        return { ok: true };
    }

    function savePorts(payload) {
        const input = isRecord(payload) ? payload : {};
        const ports = isRecord(input.ports) ? input.ports : {};
        const urls = isRecord(input.urls) ? input.urls : {};
        const seen = [];
        for (const key of Object.keys(DEFAULT_PORTS)) {
            const value = ports[key];
            if (!Number.isInteger(value) || value < 1 || value > 65535) return { ok: false, error: 'Invalid port: ' + key + ' = ' + value };
            if (seen.indexOf(value) >= 0) return { ok: false, error: 'Duplicate ports' };
            seen.push(value);
        }
        const cleaned = {};
        for (const key of Object.keys(urls)) {
            const text = String(urls[key] || '').trim();
            if (!text) continue;
            let parsed = null;
            try { parsed = new URL(text); } catch (_) { return { ok: false, error: 'URL 格式非法: ' + text }; }
            if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return { ok: false, error: 'URL 协议必须是 http:// 或 https://: ' + text };
            cleaned[key] = text;
        }
        const ordered = {};
        Object.keys(DEFAULT_PORTS).forEach((key) => { ordered[key] = ports[key]; });
        fake.state.ports = ordered;
        fake.state.customUrls = cleaned;
        return { ok: true };
    }

    // What the backend accepts as trusted hosts (utils/host_origin_guard.py: save_trusted_hosts). Entries are
    // separated by commas; a full http(s) address is cut down to its host[:port]; "*.name" is a wildcard for
    // subdomains. One entry that is not a hostname or an IP address makes the whole input invalid: a bare "*",
    // spaces inside an entry, credentials, a path without a scheme, a port out of range. Duplicates are dropped
    // and the rest is joined by ", ". This is a close approximation, not the backend's code: names with
    // non-ASCII letters are refused here, the backend may accept them after converting them.
    function parseAuthority(value) {
        if (!value || /[\s\\/@?#]/.test(value)) return null;
        const validPort = (text) => /^\d{1,5}$/.test(text) && Number(text) >= 1 && Number(text) <= 65535;
        if (value.charAt(0) === '[') {
            const end = value.indexOf(']');
            if (end < 0) return null;
            const address = value.slice(1, end);
            const rest = value.slice(end + 1);
            if (rest && !(rest.charAt(0) === ':' && validPort(rest.slice(1)))) return null;
            if (!/^[0-9a-f:.]+$/i.test(address) || address.indexOf(':') < 0) return null;
            return { hostname: address.toLowerCase(), port: rest ? Number(rest.slice(1)) : null, ip: true };
        }
        const parts = value.split(':');
        if (parts.length > 2 || (parts.length === 2 && !validPort(parts[1]))) return null;
        const host = parts[0];
        const port = parts.length === 2 ? Number(parts[1]) : null;
        if (/^\d{1,3}(\.\d{1,3}){3}$/.test(host)) {
            return host.split('.').some((part) => Number(part) > 255) ? null : { hostname: host, port, ip: true };
        }
        const labels = host.replace(/\.$/, '').split('.');
        if (host.length > 253 || labels.some((label) => !/^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))) return null;
        if (/^\d+$/.test(labels[labels.length - 1])) return null;
        return { hostname: labels.join('.').toLowerCase(), port, ip: false };
    }

    // Returns the text as the backend would store it, or null when it would refuse it.
    function normalizeHosts(text) {
        const kept = [];
        const seen = [];
        for (const raw of text.split(',')) {
            let entry = raw.trim();
            if (!entry) continue;
            if (/^https?:\/\//i.test(entry)) {
                let url = null;
                try { url = new URL(entry); } catch (_) { return null; }
                if (!url.host || url.username || url.password) return null;
                entry = url.host;
            }
            const wildcard = entry.indexOf('*.') === 0;
            const authority = parseAuthority(wildcard ? entry.slice(2) : entry);
            if (!authority || (wildcard && authority.ip)) return null;
            const id = (wildcard ? '*.' : '') + authority.hostname + ':' + (authority.port === null ? '' : authority.port);
            if (seen.indexOf(id) >= 0) continue;
            seen.push(id);
            kept.push(entry);
        }
        return kept.join(', ');
    }

    function remoteAccess(action, payload) {
        const remote = fake.remoteAccess;
        if (remote.available === false) return { ok: false, error_code: 'unavailable' };
        const current = () => ({ ok: true, hosts: remote.hosts, managedKey: remote.managedKey === true });
        if (action === 'get') return current();
        if (action === 'save') {
            const hosts = isRecord(payload) ? payload.hosts : undefined;
            if (typeof hosts !== 'string' || hosts.length > 2048) return { ok: false, error_code: 'invalid_hosts' };
            const normalized = normalizeHosts(hosts);
            if (normalized === null) return { ok: false, error_code: 'invalid_hosts' };
            // The answer carries the text as it was stored (tidied up), not as it was typed.
            remote.hosts = normalized;
            return current();
        }
        // The key itself only goes to the clipboard, never back to the page.
        if (action === 'copy') return { ok: true };
        if (remote.managedKey === true) return { ok: false, error_code: 'managed_key' };
        if (fake.answers.confirm === false) return { ok: false, error_code: 'cancelled' };
        return current();
    }

    function micSample() {
        if (!micTestRunning) return { ok: true, recording: false, percent: 0, tone: 'idle', unavailable: true };
        micTicks += 1;
        const percent = Math.max(0, Math.min(100, Math.round(45 + 40 * Math.sin(micTicks / 3))));
        const tone = percent < 15 ? 'low' : (percent > 80 ? 'high' : 'normal');
        return { ok: true, recording: true, percent, tone };
    }

    // Returns [answer, whether the snapshot changed].
    function act(action, payload) {
        const input = isRecord(payload) ? payload : {};
        switch (action) {
            case 'hotkeys.save': {
                const result = saveHotkeys(payload);
                return [result, result.ok];
            }
            case 'hotkeys.setEnabled':
                fake.state.hotkeysEnabled = input.enabled === true;
                return [{ ok: true, enabled: fake.state.hotkeysEnabled }, true];
            case 'hotkeys.setSession':
                fake.session.active = input.active === true;
                return [{ ok: true }, false];
            case 'hotkeys.setRecording':
                fake.session.recording = input.active === true;
                return [{ ok: true }, false];
            case 'ports.save': {
                const result = savePorts(payload);
                return [result, result.ok];
            }
            case 'app.restart':
                return [{ ok: fake.answers.confirm !== false }, false];
            case 'remoteAccess.get':
            case 'remoteAccess.save':
            case 'remoteAccess.copy':
            case 'remoteAccess.rotate':
                return [remoteAccess(action.slice('remoteAccess.'.length), payload), false];
            case 'micTest.start':
                if (fake.state.petPrefs.available !== true) return [{ ok: false }, false];
                micTestRunning = true;
                micTicks = 0;
                return [{ ok: true, mode: 'fake' }, false];
            case 'micTest.sample':
                return [micSample(), false];
            case 'micTest.stop':
                micTestRunning = false;
                return [{ ok: true }, false];
            case 'startupPreview.open':
                fake.state.startup.previewActive = true;
                return [{ ok: true }, true];
            case 'window.setSection':
                if (typeof input.section !== 'string') return [{ ok: false }, false];
                fake.session.section = input.section;
                fake.state.section = input.section;
                return [{ ok: true }, false];
            default:
                // Anything not listed in the contract is refused.
                return [{ ok: false }, false];
        }
    }

    function importMedia(file, size) {
        const name = file && typeof file.name === 'string' ? file.name : '';
        const bytes = file && Number.isFinite(file.size) ? file.size : 0;
        const width = isRecord(size) ? size.width : undefined;
        const height = isRecord(size) ? size.height : undefined;
        fake.calls.push({ type: 'importStartupMedia', name, size: bytes, width, height });
        const extension = name.indexOf('.') >= 0 ? name.split('.').pop().toLowerCase() : '';
        const whole = (value) => Number.isInteger(value) && value >= 1 && value <= 8192;
        if (MEDIA_EXTENSIONS.indexOf(extension) < 0 || !whole(width) || !whole(height)
            || width * height > 40000000 || bytes > 50 * 1024 * 1024) return false;
        const video = extension === 'mp4' || extension === 'webm';
        customMedia = {
            asset: '0123456789abcdef0123456789abcdef.' + extension,
            kind: video ? 'video' : 'image', width, height,
            // The shell flags images that move (GIF, animated webp / png). A video is told by its kind.
            animated: extension === 'gif',
            url: 'file:///fake/startup-media/0123456789abcdef0123456789abcdef.' + extension
        };
        fake.state.startup.selection.source = 'custom';
        fake.state.startup.media = currentMedia();
        return true;
    }

    const bridge = {
        version: 1,
        getSnapshot: () => answer(() => clone(fake.state)),
        applyPatch: (key, value) => {
            fake.calls.push({ type: 'applyPatch', key, value: clone(value) });
            return answer(() => {
                let ok = false;
                try { ok = patch(key, value) === true; } catch (_) { ok = false; }
                // Changed or refused, the shell sends the snapshot again so the page shows what is true.
                fake.pushChange();
                return ok;
            });
        },
        invoke: (action, payload) => {
            fake.calls.push({ type: 'invoke', action, payload: clone(payload) });
            return answer(() => {
                const [result, changed] = act(action, payload);
                if (changed) fake.pushChange();
                return result;
            });
        },
        onChanged: (listener) => { changeListeners.add(listener); return () => changeListeners.delete(listener); },
        onNotice: (listener) => { noticeListeners.add(listener); return () => noticeListeners.delete(listener); },
        ready: () => { fake.calls.push({ type: 'ready' }); },
        importStartupMedia: (file, size) => answer(() => {
            const ok = importMedia(file, size);
            fake.pushChange();
            return { ok };
        })
    };
    window.nekoDesktopSettings = bridge;

    // ── the minimal source ──

    function createProvider() {
        // Seeded straight from the fake so that it can be used at once; after that it only
        // learns what the bridge tells it, like the real one.
        let snapshot = clone(fake.state);
        const table = () => {
            const declared = window.NekoSettingsDesktopKeys;
            return { keys: (declared && declared.keys) || {}, actions: (declared && declared.actions) || {} };
        };
        const keyDef = (key) => (own(table().keys, key) ? table().keys[key] : null);
        const actionDef = (name) => (own(table().actions, name) ? table().actions[name] : null);
        const prefs = () => (isRecord(snapshot.petPrefs) ? snapshot.petPrefs : {});
        const isPetKey = (key) => key !== 'available' && key !== 'loaded' && own(prefs(), key);
        const usable = (def) => {
            if (typeof def.available !== 'function') return true;
            try { return def.available(snapshot) !== false; } catch (_) { return false; }
        };
        const read = (key) => {
            const def = keyDef(key);
            if (def) { try { return def.read(snapshot); } catch (_) { return undefined; } }
            return isPetKey(key) ? clone(prefs()[key]) : undefined;
        };
        const succeeded = (outcome) => (outcome && typeof outcome === 'object' ? outcome.ok !== false : outcome === true);
        const keys = () => Object.keys(table().keys).concat(Object.keys(prefs()).filter((key) => isPetKey(key) && !keyDef(key)));

        const installed = () => !!window.NekoSettingsStore && fake.provider === provider && window.NekoSettingsStore.provider === provider.name;
        bridge.onChanged((next) => {
            snapshot = next;
            if (installed()) window.NekoSettingsStore.notifyExternalChange(null);
        });
        // One-off messages (pushNotice) are handed to the store as they are, like the real source does.
        bridge.onNotice((notice) => {
            if (installed() && typeof window.NekoSettingsStore.notifyNotice === 'function') window.NekoSettingsStore.notifyNotice(notice);
        });

        const provider = {
            name: 'fake-shell',
            keys,
            has: (key) => !!keyDef(key) || isPetKey(key),
            isAvailable: (key) => {
                const def = keyDef(key);
                if (def) return usable(def);
                // Her page out of reach (server mode): none of its values can be read or changed.
                return isPetKey(key) && prefs().available === true;
            },
            settlesLater: () => true,
            get: read,
            preview: () => {},
            set: (key, value) => {
                const def = keyDef(key);
                try {
                    if (def && typeof def.set === 'function') return Promise.resolve(def.set(bridge, value, snapshot)).then(succeeded, () => false);
                    if (def && typeof def.write === 'function') {
                        const [patchKey, patchValue] = def.write(value);
                        return bridge.applyPatch(patchKey, patchValue).then((ok) => ok === true, () => false);
                    }
                    if (!def && isPetKey(key)) return bridge.applyPatch('petPreference', { key, value }).then((ok) => ok === true, () => false);
                } catch (_) {}
                return Promise.resolve(false);
            },
            canRun: (name) => { const def = actionDef(name); return !!def && usable(def); },
            run: (name, payload) => {
                const def = actionDef(name);
                if (!def || !usable(def)) return Promise.resolve({ ok: false });
                try { return Promise.resolve(def.run(bridge, payload, snapshot)); } catch (_) { return Promise.resolve({ ok: false }); }
            },
            read: () => {
                const values = { provider: 'fake-shell', available: true };
                keys().forEach((key) => { values[key] = read(key); });
                return Promise.resolve(values);
            }
        };
        return provider;
    }

    fake.provider = createProvider();

    fake.install = () => {
        const store = window.NekoSettingsStore;
        if (!store) return false;
        // A real source is already in place: leave it alone.
        if (store.provider !== 'page' && store.provider !== fake.provider.name) return false;
        if (store.provider !== fake.provider.name) store.use(fake.provider);
        return true;
    };
    fake.uninstall = () => {
        const store = window.NekoSettingsStore;
        if (store && store.provider === fake.provider.name) store.use(null);
    };

    fake.installPetPageOpener = () => {
        window.nekoDesktopSettingsWindow = {
            open: (section) => {
                fake.calls.push({ type: 'openWindow', section });
                return answer(() => fake.answers.openWindow !== false);
            }
        };
        return fake;
    };

    // For tests of "follow the system" only.
    fake.setSystemPrefersDark = (dark) => {
        systemPrefersDark = dark === true;
        fake.state.darkMode = effectiveDark(fake.state.appearanceMode);
        return fake;
    };

    window.__nekoFakeShell = fake;

    if (!fake.install() && typeof document !== 'undefined' && document.addEventListener) {
        document.addEventListener('DOMContentLoaded', () => { fake.install(); });
    }
})();

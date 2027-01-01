((page) => {
    'use strict';

    const labels = /* LABELS */ {};
    const i18next = {language:labels.practice.lang};
    const t = (key, params = {}) => {
        const word = key.split('.').reduce((node, name) => node?.[name], labels);
        if (typeof word !== 'string') return typeof params === 'string' ? params : params?.defaultValue ?? key;
        return word.replace(/\{\{(\w+)\}\}/g, (all, k) => params?.[k] ?? all);
    };
    // Shared NekoUI controls (tracks, switches, sliders and search) resolve
    // labels against the containing page, outside the menu's local context.
    page.t ??= t;

    // Isolate the real floating-button factory from any open N.E.K.O session.
    // Its IDs, shortcut events, scheduler and focus state are local to this mount.
    function makeButtons(parent, day, onStar, onRest, onLock, onSocial, onMicArrow) {
        const document = page.document.implementation.createHTMLDocument('');
        document.documentElement.lang = i18next.language;
        document.body.innerHTML = '<canvas id="live2d-canvas"></canvas><div id="react-chat-window-root"></div>';
        const pending = new Set();
        function setTimeout(fn, ms, ...args) {
            const id = page.setTimeout(() => { pending.delete(id); fn(...args); }, ms);
            pending.add(id);
            return id;
        }
        const isMobileWidth = () => false;
        const fetch = async () => Response.error();
        // Simulate this lesson day, leaving the app’s real three-calendar-day check in charge.
        const firstSeen = new Date();
        firstSeen.setDate(firstSeen.getDate() - Math.max(0, day - 1));
        const firstSeenDate = [firstSeen.getFullYear(), firstSeen.getMonth()+1, firstSeen.getDate()]
            .map(value => String(value).padStart(2,'0')).join('-');
        const window = Object.assign(new EventTarget(), {
            NekoSevenDayTutorialState: {loadState: () => ({firstSeenDate})},
            document, CustomEvent, NekoIcons: page.NekoIcons, fetch, t, i18next,
            isMobileWidth, innerWidth: 1600, innerHeight: 900,
            getComputedStyle: page.getComputedStyle.bind(page),
            matchMedia: page.matchMedia.bind(page),
            setTimeout, clearTimeout, setInterval, clearInterval
        });
        /* BUTTONS */
        window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base');
        const { AvatarButtonMixin } = window;
        class Live2DManager {}
        /* LIVE2D */

        const manager = new Live2DManager();
        Object.assign(manager, {
            pixi_app: {ticker: {add() {}, remove() {}}},
            isFocusing: true, isLocked: false,
            createPopup: () => document.createElement('div'),
            createReturnButton: () => null,
            createVoiceSessionQuickControls: () => null,
            closePopupById() {},
            _syncButtonStatesWithGlobalState() {},
            setLocked: onLock,
            showPopup(id) { if (id === 'settings') onStar(); else if (id === 'mic') onMicArrow(); }
        });
        window.addEventListener('live2d-goodbye-click', onRest);
        window.addEventListener('live2d-social-click', onSocial);
        manager.setupFloatingButtons(null);
        manager.setupHTMLLockIcon(null);
        const bar = manager._floatingButtonsContainer;
        const lock = manager._lockIconElement;
        const {settings: {button: star}, goodbye: {button: rest}, social: {button: social}, mic: {button: mic, triggerButton: micArrow}} = manager._floatingButtons;
        const style = document.getElementById('neko-floating-buttons-animation-styles');
        if (style) parent.appendChild(style);
        parent.append(bar, lock);
        Object.assign(bar.style, {position:'absolute', left:'1346px', top:'266px', zIndex:'3', display:'flex'});
        Object.assign(lock.style, {position:'absolute', left:'1354px', top:'506px', zIndex:'3', display:'block', pointerEvents:'auto'});
        star.setAttribute('aria-expanded','false');
        lock.setAttribute('role','button');
        lock.setAttribute('aria-pressed','false');
        micArrow.setAttribute('role','button');
        micArrow.setAttribute('aria-expanded','false');
        micArrow.setAttribute('aria-label',t('buttons.voiceControl'));
        micArrow.style.pointerEvents = 'auto';
        mic.inert = true;
        micArrow.inert = day !== 3;
        for (const button of [star, rest, lock, social, micArrow]) {
            button.tabIndex = 0;
            button.addEventListener('keydown', event => {
                if (!['Enter',' '].includes(event.key)) return;
                event.stopImmediatePropagation();
                event.preventDefault();
                if (!event.repeat) button.click();
            }, true);
        }
        for (const wrap of bar.querySelectorAll('[data-nk-orb-wrap]')) {
            if (!wrap.contains(star) && !wrap.contains(rest) && !wrap.contains(social) && !wrap.contains(micArrow)) wrap.inert = true;
        }
        bar.addEventListener('click', event => {
            if (star.contains(event.target) || rest.contains(event.target) || social.contains(event.target) || micArrow.contains(event.target)) return;
            event.stopImmediatePropagation();
            event.preventDefault();
        }, true);
        function setLocked(locked) {
            manager.isLocked = locked;
            lock.dataset.nkLocked = String(locked);
            lock.setAttribute('aria-pressed', String(locked));
            const action = t(locked ? 'subtitle.settings.unlockPosition' : 'subtitle.settings.lockPosition');
            lock.setAttribute('aria-label', action);
            lock.title = action;
            bar.dataset.nkLeave = 'to-lock';
            bar.style.display = locked ? 'none' : 'flex';
            bar.inert = locked;
        }
        setLocked(false);
        return {star, rest, lock, bar, mic, micArrow, social, setLocked, destroy() {
            manager.cleanupUI();
            window._cleanupNekoFloatingButtonsEntrance(bar);
            for (const timeout of pending) clearTimeout(timeout);
            pending.clear();
            bar.remove();
            lock.remove();
            style?.remove();
        }};
    }

    function makeMic(parent, arrow, bar, mic, notify) {
        const window = Object.assign(new EventTarget(), {
            NekoUI:page.NekoUI, NekoIcons:page.NekoIcons, t, i18next,
            innerWidth:1600, innerHeight:900,
            matchMedia:page.matchMedia.bind(page)
        });
        const navigator = Object.freeze({});
        const fetch = async () => Response.error();
        const C = {
            DEFAULT_SPEAKER_DEVICE_ID:'default', MAX_SPEAKER_VOLUME:200,
            DEFAULT_SPEAKER_VOLUME:100, SPEAKER_VOLUME_KNEE_RATIO:0.75,
            MIN_MIC_GAIN_DB:-5, MAX_MIC_GAIN_DB:25
        };
        const S = {
            selectedMicrophoneId:null, selectedSpeakerId:'default', effectiveSpeakerId:'default',
            microphoneGainDb:0, speakerVolume:100, speakerMuted:false, spatialAudioEnabled:false
        };
        // Static host data satisfies the renderer without any platform bridge.
        const cachedMicDevices = [{deviceId:'default', label:t('microphone.defaultDevice')}];
        const cachedSpeakerDevices = [];
        const micPermissionGranted = true;
        const ensureMicrophonePermission = async () => cachedMicDevices;
        const enumerateAndCacheMediaDevices = async () => ({devices:[]});
        const startMicVolumeVisualization = () => {};
        const isScreenShareActive = () => false;
        const screenButton = () => null;
        let voiceRecognitionPopoverRenderGeneration = 0, disposeVoiceRecognitionPopover = null;
        /* VOICE */

        let popup;
        const active = () => !!popup;
        function show() {
            if (popup) return;
            const panel = popup = createPopup(null,'live2d','mic');
            parent.appendChild(panel);
            // The menu is an illustration. No item is allowed to enumerate or
            // select a real screen or device. The actual chevron dismisses it.
            panel.inert = true;
            Object.assign(panel.style,{display:'flex',opacity:'1',marginLeft:'0',transform:'none'});
            panel.dataset.opensLeft = 'true';
            arrow.setAttribute('aria-expanded','true');
            arrow.firstElementChild.style.transform = 'rotate(180deg)';
            bar.dataset.nkOpen = 'mic';
            window.renderFloatingMicList(panel).then(rendered => {
                if (panel !== popup || !rendered) return;
                const bounds = parent.getBoundingClientRect();
                const place = mic.getBoundingClientRect();
                const scale = bounds.width / parent.offsetWidth || 1;
                const x = (place.left - bounds.left) / scale;
                const y = (place.top - bounds.top + place.height/2) / scale;
                panel.style.left = Math.round(x - panel.offsetWidth - 14) + 'px';
                panel.style.top = Math.max(42,Math.round(y - panel.offsetHeight/2)) + 'px';
                notify('micArrow');
            });
        }
        function hide() {
            if (!popup) return;
            disposeVoiceRecognitionPopover?.();
            popup.remove();
            popup = null;
            arrow.setAttribute('aria-expanded','false');
            arrow.firstElementChild.style.transform = '';
            delete bar.dataset.nkOpen;
        }
        return {active, show, hide, screen: () => popup?.querySelector('[data-neko-mic-main-action="screen"]') ?? null};
    }

    // Install one copy of the shared menu. Multiple visits use fresh data and
    // fresh DOM, but the menu installs its document listeners just once.
    const scope = Object.assign(new EventTarget(), {
        NekoIcons: page.NekoIcons, NekoUI: page.NekoUI,
        matchMedia: page.matchMedia.bind(page), t, i18next,
        lanlan_config: {lanlan_name: labels.practice.name},
        localStorage: {getItem: () => null, setItem() {}}, open() {},
        nekoAgentPower: {
            read: () => ({known:true, enabled:false, ready:true, busy:false}),
            subscribe: () => () => {}, refresh: async () => {}, set: async () => ({ok:false})
        }
    });
    (function install(window, fetch) {
        /* TOPICS */
        /* MENU */
    })(scope, async () => Response.error());

    let current;
    page.WeekParts ||= {};
    page.WeekParts.controls = async (host, send, opts = {}) => {
        current?.destroy();
        const day = Number(String(opts.day ?? '').replace(/^D/i,'')) || 0;
        // Keep the real lesson day for the social icon. Only the menu path
        // is shared with day one's tracking exercise.
        const gazeTour = day === 4 && opts.tour === 'gaze';
        const trackingMenu = day === 1 || gazeTour;
        const root = document.createElement('div');
        root.dataset.weekControls = '';
        Object.assign(root.style, {position:'absolute', inset:'0', pointerEvents:'none'});
        host.appendChild(root);
        const abort = new AbortController();
        const {signal} = abort;
        const listeners = new Set();
        const menu = scope.NekoAvatarMenu;
        const values = {
            mouseTrackingEnabled: opts.tracking ?? true, live2dFullscreenTrackingEnabled: false,
            avatarKind: 'live2d', avatarReactionBubbleEnabled: true, avatarBubbleTextEnabled: true,
            autoCatEnabled: false, catAudioEnabled: true, gravityCatEnabled: true,
            startupDefaultForm: 'model', goodbyeIdleAppearance: 'cat',
            edgePeekEnabled: false, edgePeekLockEnabled: false,
            renderQuality: 'high', targetFrameRate: 60,
            proactiveChatEnabled: opts.proactive ?? true, proactiveChatInterval: 15, proactiveVisionEnabled: false,
            proactiveVideoChatEnabled: false, proactivePersonalChatEnabled: false,
            proactiveVisionChatEnabled: false, proactiveCommunityChatEnabled: false,
            proactiveNewsChatEnabled: false, proactiveMusicEnabled: true,
            proactiveMemeEnabled: true, proactiveTheaterInviteEnabled: false,
            speakerVolume: 100, speakerMuted: false, textGuardMaxLength: 300,
            microphoneDevices: [], speakerDevices: [],
            chatSurfaceMode: 'compact', chatAutoCollapseOnEnter: false, allowInterrupt: true, mergeMessagesEnabled: true,
            appVersion: '', hotkeys: {}
        };
        Object.assign(scope, values);
        let popup, dialog, destroyed = false, muted = 0;
        const notify = (name, status = true) => {
            if (!destroyed && !muted && !root.hidden) send(name, status);
        };
        const controls = makeButtons(root, day, () => {
            if (dialog) return;
            voicePanel.hide();
            if (isQuick()) hideQuick(); else showQuick();
            notify('star', isQuick());
        }, () => { hideQuick(); notify('rest'); }, locked => {
            hideQuick();
            controls.setLocked(locked);
            notify('lock', locked);
        }, () => { hideQuick(); notify('social'); }, () => {
            if (dialog || day !== 3) return;
            hideQuick();
            if (voicePanel.active()) { voicePanel.hide(); notify('closeMic'); }
            else voicePanel.show();
        });
        const {star, rest, lock, bar, mic, micArrow, social} = controls;
        rest.inert = lock.inert = !!day && (day !== 4 || gazeTour);
        star.inert = day === 4 && !gazeTour;
        const parts = Object.assign(document.createElement('div'), {className:'nk-orbs-host'});
        Object.assign(parts.style, {position:'absolute',inset:'0',pointerEvents:'none',zIndex:'5'});
        root.appendChild(parts);
        const voicePanel = makeMic(parts, micArrow, bar, mic, notify);
        scope.NekoSettingsStore = {
            isAvailable: key => Object.hasOwn(values,key),
            get: key => values[key],
            getDisplayState: key => ({value:values[key]}),
            settlesLater: () => false, bindManager() {}, preview() {},
            canRun: name => name === 'openPage',
            run: async (action, pageName) => {
                if (action !== 'openPage' || pageName !== 'modelManager') return {ok:false};
                notify('model');
                return {ok:true};
            },
            read: async () => ({...values}),
            subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
            async set(key, value) {
                const action = {mouseTrackingEnabled:'tracking', proactiveChatEnabled:'proactive', proactiveChatInterval:'frequency'}[key];
                if (!action || destroyed) return {ok:false};
                values[key] = value;
                for (const fn of listeners) fn({key});
                notify(action, value);
                return {ok:true};
            }
        };
        scope.nekoAgentButton = {handleClick() { hideQuick(); notify('power'); return true; }};
        const manager = {
            closePopupById: hideQuick,
            _createMenuItem: item => ({click() {
                if (item.id !== 'memory') return;
                hideQuick();
                notify('memory');
            }})
        };
        const popupId = 'live2d-popup-settings';
        const detail = {buttonId:'settings',popupId};
        function isQuick() { return popup?.style.display === 'flex'; }
        function expanded(value) {
            star.setAttribute('aria-expanded',String(value));
            star.dataset.active = String(value);
            if (value) bar.dataset.nkOpen = 'settings';
            else delete bar.dataset.nkOpen;
        }
        function hideQuick() {
            if (!isQuick()) return;
            scope.dispatchEvent(new CustomEvent('neko-avatar-popup-closing',{detail}));
            popup.style.display = 'none';
            expanded(false);
        }
        function showQuick() {
            if (!popup) {
                popup = document.createElement('div');
                popup.id = popupId;
                popup.className = 'live2d-popup live2d-popup-settings';
                popup.dataset.nekoSettingsLayout = 'quick';
                Object.assign(popup.style, {
                    position:'absolute', display:'none', pointerEvents:'auto', border:'var(--neko-popup-border)'
                });
                parts.appendChild(popup);
                menu.buildQuickPanel(manager,'live2d',popup);
                const quick = targets();
                const allow = [quick.settings, quick.memory, quick.power, quick.proactive];
                for (const button of popup.querySelectorAll('button,[role="switch"],input,[tabindex]')) {
                    if (!allow.some(node => node?.contains(button))) button.inert = true;
                }
                for (const row of popup.querySelectorAll('.nk-pillrow')) row.inert = true;
                if (day) {
                    quick.settings.inert = !trackingMenu && ![3,5].includes(day);
                    quick.proactive.inert = day !== 3;
                    quick.power.inert = day !== 6;
                    quick.memory.inert = day !== 7;
                }
            }
            popup.style.display = 'flex';
            const bounds = root.getBoundingClientRect();
            const place = star.getBoundingClientRect();
            const scale = bounds.width / root.offsetWidth || 1;
            const x = (place.left - bounds.left) / scale;
            const y = (place.top - bounds.top + place.height/2) / scale;
            popup.style.left = Math.max(0, x - popup.offsetWidth - 14) + 'px';
            popup.style.top = Math.max(42,Math.min(875 - popup.offsetHeight, y - popup.offsetHeight/2)) + 'px';
            expanded(true);
            scope.dispatchEvent(new CustomEvent('neko-avatar-popup-opening',{detail}));
        }
        function targets() {
            const quick = selector => popup?.querySelector(selector) || null;
            const inWindow = selector => dialog?.querySelector(selector) || null;
            const inChat = selector => inWindow('[data-nk-section="chat"] ' + selector);
            return {
                star, lock, rest, mic, social, micArrow, closeMic:micArrow, screen:voicePanel.screen(),
                proactive: dialog ? inChat('[data-neko-setting="proactiveChatEnabled"]')?.closest('[role="switch"]') : quick('#live2d-toggle-proactive-chat'),
                vision: quick('#live2d-toggle-proactive-vision'),
                settings: quick('#live2d-menu-all-settings'),
                chat: inWindow('[data-nk-nav="chat"]'), topics: inChat('.nk-topics'),
                few: inChat('.nk-track button:first-of-type'), voice: inWindow('[data-nk-nav="voice"]'),
                frequency: inChat('.nk-track'), character: inWindow('[data-nk-nav="character"]'),
                model: inWindow('[data-i18n="settings.menu.modelSettings"]')?.closest('button') ?? null,
                close: inWindow('.nk-winbtn--close'),
                power: quick('#live2d-menu-power'), memory: quick('#live2d-menu-memory'),
                avatar: inWindow('[data-nk-nav="avatar"]'),
                tracking: inWindow('[data-neko-setting="mouseTrackingEnabled"]')?.closest('label') ?? null
            };
        }
        scope.addEventListener('neko-settings-section-changed', ({detail}) => {
            const first = !dialog;
            if (first) {
                dialog = document.getElementById('neko-settings-window');
                root.appendChild(dialog);
                Object.assign(dialog.style, {
                    position:'absolute',zIndex:'9',justifyItems:'end',paddingRight:'30px',
                    backdropFilter:'none',webkitBackdropFilter:'none'
                });
                dialog.style.setProperty('background','transparent','important');
                // Only the settings window receives clicks. The lesson card and
                // the character remain available outside its actual bounds.
                dialog.style.pointerEvents = 'none';
                dialog.querySelector('.nk-set__frame').style.pointerEvents = 'auto';
                const {chat, voice, character, avatar} = targets();
                const activeNav = trackingMenu ? [avatar] : day === 5 ? [character] : day === 3 ? [chat, voice] : [chat, voice, character, avatar];
                for (const node of dialog.querySelectorAll('[data-nk-nav],.nk-set__searchbox')) {
                    if (!activeNav.includes(node)) node.inert = true;
                }
                chat.addEventListener('click', () => notify('chat'), {signal});
                dialog.addEventListener('change', event => {
                    if (event.target.closest('.nk-topic')) notify('topics', event.target.checked);
                }, {signal,capture:true});
            }
            const section = dialog.querySelector('[data-nk-section="' + detail.section + '"]');
            const {model, tracking, topics, frequency, proactive} = targets();
            let allow = [];
            if (detail.section === 'character') allow = [model];
            if (detail.section === 'avatar') allow = [tracking];
            if (detail.section === 'chat' && (!day || day === 3)) allow = [topics, frequency, proactive];
            for (const el of section.querySelectorAll('button,input,select,[role="switch"],[tabindex],label,.nk-topic')) {
                if (el.matches('.nk-topic__link') || !allow.some(node => node?.contains(el) || (node && el.contains(node)))) el.inert = true;
            }
            if (first) notify('settings');
            else if (detail.section !== 'chat') notify(detail.section);
        }, {signal});
        scope.addEventListener('neko-settings-window-closed', () => {
            dialog = null;
            notify('close');
        }, {signal});
        function closeAll() {
            muted++;
            try {
                hideQuick();
                voicePanel.hide();
                if (dialog) {
                    const old = dialog;
                    menu.closeSettings();
                    old.remove();
                }
            } finally { muted--; }
        }
        function command(cmd, value) {
            if (destroyed) return;
            if (cmd === 'visible') {
                if (!value) closeAll();
                root.hidden = !value;
            }
            if (cmd === 'locked') {
                closeAll();
                controls.setLocked(!!value);
            }
            if (cmd === 'closeMic') voicePanel.hide();
            if (cmd === 'close') closeAll();
        }
        function destroy() {
            if (destroyed) return;
            destroyed = true;
            closeAll();
            abort.abort();
            listeners.clear();
            controls.destroy();
            root.remove();
            scope.nekoAgentButton = null;
            scope.NekoSettingsStore = null;
            current = null;
        }
        current = {targets, do:command, destroy};
        return current;
    };
})(window);

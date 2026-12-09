/**
 * 设置页的独立窗口（/settings_window）的启动脚本。
 *
 * 桌面端：壳的设置窗加载这一页，预加载脚本给了 window.nekoDesktopSettings。这里
 *   拿到第一份快照 → NekoSettingsStore.use(壳的来源) → NekoAvatarMenu.openSettings(null, 前缀, 分区) → ready()
 * 之后：
 *   - 主题跟着快照的 darkMode 走（壳推来新快照时跟着换）
 *   - 要停的分区：地址里的 #分区 优先，没有就用快照的 section；壳要换分区时 sectionRequest 会加一，这时才切过去
 *     （平时推快照不会把用户拽回去）
 *   - 界面切了分区（发 neko-settings-section-changed）告诉壳 window.setSection
 *   - 用户按了关闭钮或者 Esc，界面会自己收起并发 neko-settings-window-closed：请壳关掉这个窗口
 *   - 界面语言跟壳：壳加载这一页时地址里带 ui_lang，换语言时壳带着新语言重新加载这一页
 *
 * 浏览器里直接打开这个地址（没有壳的接口）：这一页只给桌面端用，回到主页，从她身边的「设置」打开。
 */
(function () {
    'use strict';

    if (typeof window === 'undefined' || window.NekoSettingsWindow) return;

    const SECTIONS = ['chat', 'voice', 'avatar', 'privacy', 'character', 'appearance', 'social', 'advanced', 'desktop', 'hotkeys', 'about'];
    const PREFIX = 'settings';
    const I18N_WAIT_MS = 2500;
    const ENTER_HIDDEN_FALLBACK_MS = 450;
    const ENTER_UNFOCUSED_FALLBACK_MS = 120;
    const ENTER_VISIBLE_FALLBACK_MS = 60;
    const ARMING_CLASS = 'nk-settings-window--arming';
    const ENTERED_CLASS = 'nk-settings-window--entered';

    const bridge = window.nekoDesktopSettings;
    const state = { provider: null, sectionRequest: null, section: null, closing: false, started: false, enterDisarm: null };

    function goHome() {
        try { window.location.replace('/'); } catch (_) {}
    }

    function applyTheme(snapshot) {
        if (!snapshot || typeof snapshot.darkMode !== 'boolean') return;
        const root = document.documentElement;
        root.setAttribute('data-theme', snapshot.darkMode ? 'dark' : 'light');
        root.classList.toggle('dark', snapshot.darkMode);
    }

    function sectionFromHash() {
        const raw = (window.location.hash || '').replace(/^#/, '');
        return SECTIONS.indexOf(raw) !== -1 ? raw : null;
    }

    function knownSection(value) {
        return typeof value === 'string' && SECTIONS.indexOf(value) !== -1 ? value : null;
    }

    // 文案还没加载好就建界面，会先闪一下中文兜底字：等它一会儿（最多 I18N_WAIT_MS），到点了照样建
    function waitForI18n() {
        const ready = () => typeof window.t === 'function' && !!window.i18n
            && (window.i18n.isInitialized === true || typeof window.i18n.isInitialized === 'undefined');
        if (ready()) return Promise.resolve();
        return new Promise((resolve) => {
            let done = false;
            const finish = () => {
                if (done) return;
                done = true;
                window.removeEventListener('localechange', finish);
                resolve();
            };
            window.addEventListener('localechange', finish);
            setTimeout(finish, I18N_WAIT_MS);
        });
    }

    function prefersReducedMotion() {
        try {
            return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
        } catch (_) {
            return false;
        }
    }

    // 壳在 show:false 隐藏态下建好页面，收到 ready() 才显示窗口。
    // 先暂缓外壳金边/斜光、暗处显影与标题流光，等窗口真正可见或获焦时再统一从 0% 起播一次；
    // 每条等待路径都配超时兜底（防止后台窗口或特殊平台漏事件），且只在首次上屏触发，后续推快照不重播。
    function armInitialEnter() {
        const body = document.body;
        if (!body) return;
        body.classList.remove(ENTERED_CLASS);
        if (prefersReducedMotion()) {
            body.classList.remove(ARMING_CLASS);
            return;
        }
        body.classList.add(ARMING_CLASS);
    }

    function scheduleInitialEnterRelease() {
        const body = document.body;
        if (!body) return;
        if (typeof state.enterDisarm === 'function') {
            state.enterDisarm();
            state.enterDisarm = null;
        }
        if (prefersReducedMotion()) {
            body.classList.remove(ARMING_CLASS);
            body.classList.add(ENTERED_CLASS);
            return;
        }
        let released = false;
        let timerId = null;
        let rafId = null;
        const cleanup = () => {
            if (timerId !== null) {
                clearTimeout(timerId);
                timerId = null;
            }
            if (rafId !== null && typeof window.cancelAnimationFrame === 'function') {
                window.cancelAnimationFrame(rafId);
                rafId = null;
            }
            document.removeEventListener('visibilitychange', onVisibilityChange);
            window.removeEventListener('focus', release);
        };
        const release = () => {
            if (released) return;
            released = true;
            cleanup();
            state.enterDisarm = null;
            // 强制提交暂缓态样式，确保移除 arming 类后三段入场动画在同一帧从 0% 起跑
            void body.offsetWidth;
            body.classList.remove(ARMING_CLASS);
            body.classList.add(ENTERED_CLASS);
        };
        const onVisibilityChange = () => {
            if (!document.hidden) release();
        };
        state.enterDisarm = cleanup;

        if (document.hidden) {
            document.addEventListener('visibilitychange', onVisibilityChange);
            window.addEventListener('focus', release);
            timerId = setTimeout(release, ENTER_HIDDEN_FALLBACK_MS);
            return;
        }
        const focused = typeof document.hasFocus === 'function' ? document.hasFocus() : true;
        if (!focused) {
            window.addEventListener('focus', release);
            timerId = setTimeout(release, ENTER_UNFOCUSED_FALLBACK_MS);
            return;
        }
        if (typeof window.requestAnimationFrame === 'function') {
            rafId = window.requestAnimationFrame(release);
        }
        timerId = setTimeout(release, ENTER_VISIBLE_FALLBACK_MS);
    }

    function open(section) {
        const menu = window.NekoAvatarMenu;
        if (!menu || typeof menu.openSettings !== 'function') throw new Error('the settings UI is not loaded');
        state.section = section;
        menu.openSettings(null, PREFIX, section);
    }

    // 壳要求换分区：点导航里对应的那一项（窗口里的其他状态不动）；那个分区在这台环境里没有就不动
    function showSection(section) {
        const button = document.querySelector(`.nk-set__navbtn[data-nk-nav="${section}"]`);
        if (!button) return false;
        button.click();
        state.section = section;
        return true;
    }

    function onSnapshot(snapshot) {
        applyTheme(snapshot);
        if (!state.started || !snapshot) return;
        if (snapshot.sectionRequest !== state.sectionRequest) {
            state.sectionRequest = snapshot.sectionRequest;
            const section = knownSection(snapshot.section);
            if (section && section !== state.section) showSection(section);
        }
    }

    function invoke(action, payload) {
        try {
            return Promise.resolve(bridge.invoke(action, payload)).catch(() => ({ ok: false }));
        } catch (_) {
            return Promise.resolve({ ok: false });
        }
    }

    function listen() {
        // 界面收起了（关闭钮、Esc）：这个窗口里没有别的东西，请壳关掉窗口
        window.addEventListener('neko-settings-window-closed', () => {
            if (state.closing) return;
            state.closing = true;
            invoke('window.close');
        });
        // 界面换了分区（neko-settings-section-changed）：告诉壳，下次打开回到这里。
        // 刚打开窗口时停在哪一项也会发一次（previous 为空），那一项本来就是壳给的或地址里带的，不用再告诉壳
        window.addEventListener('neko-settings-section-changed', (event) => {
            const detail = (event && event.detail) || {};
            if (!detail.previous) return;
            const section = knownSection(detail.section);
            if (!section) return;
            state.section = section;
            invoke('window.setSection', { section });
        });
    }

    function start() {
        const store = window.NekoSettingsStore;
        const factory = window.NekoSettingsShellProvider;
        if (!store || typeof store.use !== 'function' || !factory || typeof factory.create !== 'function') {
            return Promise.reject(new Error('the settings store or the shell provider is not loaded'));
        }
        const provider = factory.create(bridge, { onSnapshot });
        state.provider = provider;
        return provider.start().then((snapshot) => {
            store.use(provider);
            applyTheme(snapshot);
            state.sectionRequest = snapshot.sectionRequest;
            return waitForI18n().then(() => snapshot);
        }).then((first) => {
            // 等翻译的工夫壳可能又推了新快照（要换分区）：按最新的那份打开
            const snapshot = (typeof provider.getSnapshot === 'function' && provider.getSnapshot()) || first;
            state.sectionRequest = snapshot.sectionRequest;
            const section = sectionFromHash() || knownSection(snapshot.section) || 'chat';
            listen();
            armInitialEnter();
            open(section);
            state.started = true;
            bridge.ready();
            scheduleInitialEnterRelease();
        });
    }

    window.NekoSettingsWindow = {
        get provider() { return state.provider; },
        get section() { return state.section; },
        start
    };

    if (!bridge || typeof bridge.getSnapshot !== 'function' || typeof bridge.ready !== 'function') {
        goHome();
        return;
    }

    const run = () => {
        start().catch((error) => {
            // 起不来就不报「好了」：壳到点会改开它自带的那一页
            console.error('[settings-window] start failed:', error);
        });
    };
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', run, { once: true });
    else run();
})();

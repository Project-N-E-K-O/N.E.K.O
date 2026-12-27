/**
 * 通用异步模态对话框系统
 * 用于替代 alert(), confirm(), prompt() 等同步弹窗
 * 适用于 Electron 环境
 */

(function() {
    'use strict';

    const _decisionPromptQueue = [];
    let _decisionPromptActive = false;
    const NO_IMPLICIT_CLOSE = Symbol('NO_IMPLICIT_CLOSE');
    // 开机自启询问（autostart-retention 皮肤）卡片上方那张 Yui 托腮的贴纸
    const AUTOSTART_RETENTION_PEEK_SRC = '/static/assets/ui/yui-lean.png';

    function safeT(key, fallback) {
        if (typeof window.safeT === 'function') {
            return window.safeT(key, fallback);
        }
        if (window.t && typeof window.t === 'function') {
            const translated = window.t(key, fallback);
            if (typeof translated === 'string') {
                return translated;
            }
        }
        return typeof fallback === 'string' ? fallback : key;
    }

    function renderMiniMarkdown(text) {
        let content = String(text || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;');

        content = content.replace(/^#{1,6}\s+(.+)$/gm, '<strong>$1</strong>');
        content = content.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
        content = content.replace(/(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)/g, '<em>$1</em>');
        content = content.replace(
            /^[-•]\s+(.+)$/gm,
            '<li style="margin-left:18px;list-style:disc;text-align:left;">$1</li>'
        );
        content = content.replace(/\n/g, '<br>');
        content = content.replace(/<\/li><br><li/g, '</li><li');
        return content;
    }

    if (typeof window.renderMiniMarkdown !== 'function') {
        window.renderMiniMarkdown = renderMiniMarkdown;
    }

    // 这一页的共用弹窗是不是晴窗 / 星辉的样子（规则在 static/css/neko-ui.css 的「共用弹窗」一节）。
    // 哪些页面算，名单只在样式库的脚本里有一份（NekoUI.usesStellarDialogs）；没加载样式库的页面一定是旧样子，
    // 点确认后不等点亮动效，直接关。
    function usesStellarDialogs() {
        const ui = window.NekoUI;
        return !!(ui && typeof ui.usesStellarDialogs === 'function' && ui.usesStellarDialogs());
    }

    function applyModalTextContent(node, text, format) {
        if (!node) {
            return;
        }

        if (format === 'markdown') {
            node.classList.add('modal-body-markdown');
            node.innerHTML = renderMiniMarkdown(text);
            return;
        }

        node.textContent = String(text || '');
    }

    // 创建对话框样式
    const style = document.createElement('style');
    style.textContent = `
        .modal-overlay {
            position: fixed;
            top: 0;
            left: 0;
            width: 100%;
            height: 100%;
            background: var(--nts-overlay-bg, rgba(0, 0, 0, 0.5));
            display: flex;
            align-items: center;
            justify-content: center;
            z-index: 2147483647;
            animation: fadeIn 0.2s ease-out;
            pointer-events: auto !important;
        }

        @keyframes fadeIn {
            from { opacity: 0; }
            to { opacity: 1; }
        }

        @keyframes slideIn {
            from { transform: translateY(-20px); opacity: 0; }
            to { transform: translateY(0); opacity: 1; }
        }

        .modal-dialog {
            background: var(--nts-modal-bg, white);
            border-radius: var(--nts-modal-radius, 12px);
            box-shadow: 0 8px 32px rgba(0, 0, 0, 0.3);
            min-width: 320px;
            max-width: 500px;
            /* 竖着分三段：标题、正文、按钮。弹窗最高只到窗口高减上下各 16；装不下时只有正文变矮、自己滚，
               按钮一直露在外面。正文平时最高 60vh（下面 .modal-body），高窗口里和以前一样高。
               窗口矮到连标题和按钮都放不下时（小聊天窗里三颗按钮竖着排），整个弹窗自己滚 */
            display: flex;
            flex-direction: column;
            max-height: calc(100vh - 32px);
            overflow: hidden auto;
            animation: slideIn 0.3s ease-out;
            pointer-events: auto !important;
        }

        .modal-dialog > :is(.modal-header, .modal-note, .modal-footer) {
            flex: none;
        }

        .modal-header {
            padding: 20px 24px 16px;
            border-bottom: 1px solid #e0e0e0;
            pointer-events: auto !important;
        }

        .modal-title {
            margin: 0;
            font-size: 1.2rem;
            font-weight: 600;
            color: var(--nts-modal-text, #222);
            pointer-events: auto !important;
        }

        .modal-body {
            overflow-wrap: anywhere;   /* 没有空格的长路径也要换行，不然右边被切、底下出横条 */
            padding: 20px 24px;
            color: var(--nts-modal-text, #444);
            font-size: 1rem;
            line-height: 1.6;
            max-height: 60vh;
            overflow-y: auto;
            white-space: pre-wrap;
            pointer-events: auto !important;
        }

        .modal-body-markdown {
            white-space: normal;
        }

        .modal-input {
            width: 100%;
            padding: 10px 12px;
            border: 1px solid #ccc;
            border-radius: 6px;
            font-size: 1rem;
            margin-top: 12px;
            box-sizing: border-box;
            font-family: inherit;
            pointer-events: auto !important;
        }

        .modal-input:focus {
            outline: none;
            border-color: #4f8cff;
            box-shadow: 0 0 0 3px rgba(79, 140, 255, 0.1);
        }

        .modal-footer {
            padding: 16px 24px;
            border-top: 1px solid #e0e0e0;
            display: flex;
            justify-content: flex-end;
            gap: 10px;
            pointer-events: auto !important;
        }

        .modal-btn {
            padding: 8px 20px;
            border: none;
            border-radius: 6px;
            font-size: 1rem;
            cursor: pointer;
            transition: all 0.2s;
            font-weight: 500;
            pointer-events: auto !important;
        }

        .modal-btn:focus {
            outline: none;
            box-shadow: 0 0 0 3px rgba(79, 140, 255, 0.2);
        }

        .modal-btn-primary {
            background: #4f8cff;
            color: white;
        }

        .modal-btn-primary:hover {
            background: #3a7ae8;
        }

        .modal-btn-primary:active {
            background: #2662c8;
        }

        .modal-btn-secondary {
            background: #e0e0e0;
            color: #444;
        }

        .modal-btn-secondary:hover {
            background: #d0d0d0;
        }

        .modal-btn-secondary:active {
            background: #c0c0c0;
        }

        .modal-btn-danger {
            background: #e74c3c;
            color: white;
        }

        .modal-btn-danger:hover {
            background: #d43f2f;
        }

        .modal-btn-danger:active {
            background: #c0392b;
        }

        .modal-overlay-autostart-retention {
            background: rgba(245, 248, 255, 0.62);
        }

        .modal-dialog-autostart-retention {
            position: relative;
            min-width: 0;
            width: min(520px, calc(100vw - 40px));
            max-width: min(520px, calc(100vw - 40px));
            margin-top: 62px;
            padding-top: 78px;
            overflow: visible;
            border: 1px solid rgba(255, 255, 255, 0.88);
            border-radius: 34px;
            background: linear-gradient(180deg, #fff9fb 0%, #eef7ff 100%);
            box-shadow: 0 24px 58px rgba(95, 135, 190, 0.24), inset 0 1px 0 rgba(255,255,255,0.9);
        }

        .modal-dialog-autostart-retention .modal-header {
            padding: 4px 36px 8px;
            border-bottom: 0;
            text-align: center;
        }

        .modal-dialog-autostart-retention .modal-title {
            color: #26374d;
            font-size: 25px;
            font-weight: 900;
            line-height: 1.25;
        }

        .modal-dialog-autostart-retention .modal-body {
            padding: 10px 42px 8px;
            color: #61718a;
            font-size: 15px;
            font-weight: 700;
            line-height: 1.65;
            text-align: center;
            white-space: normal;
        }

        .modal-dialog-autostart-retention .modal-note {
            padding: 0 42px 24px !important;
            color: #8795aa !important;
            font-weight: 700;
            text-align: center;
        }

        .modal-dialog-autostart-retention .modal-footer {
            justify-content: center;
            gap: 18px;
            padding: 2px 28px 34px;
            border-top: 0;
        }

        .modal-dialog-autostart-retention .modal-btn {
            min-width: 132px;
            min-height: 46px;
            border-radius: 999px;
            font-weight: 900;
            box-shadow: inset 0 4px 8px rgba(255,255,255,0.48);
        }

        .modal-dialog-autostart-retention .modal-btn-primary {
            background: linear-gradient(135deg, #6bb0f2, #9dcbff);
            box-shadow: 0 14px 28px rgba(107,176,242,0.32), inset 0 4px 8px rgba(255,255,255,0.46);
        }

        .modal-dialog-autostart-retention .modal-btn-primary:hover {
            background: linear-gradient(135deg, #5fa8ee, #8ec2ff);
            transform: translateY(-3px);
        }

        .modal-dialog-autostart-retention .modal-btn-secondary {
            color: #8fa3c0;
            background: rgba(255, 255, 255, 0.78);
            box-shadow: 0 10px 20px rgba(95,135,190,0.12), inset 0 4px 8px rgba(255,255,255,0.72);
        }

        .modal-dialog-autostart-retention .modal-btn-secondary:hover {
            background: #ffffff;
            transform: translateY(-3px);
        }

        .modal-dialog-autostart-retention {
            --exit-text-main: #26374d;
            --exit-text-sub: #61718a;
            --exit-card-border: rgba(255,255,255,0.88);
            --exit-card-bg: linear-gradient(180deg, rgba(255,249,251,0.96) 0%, rgba(238,247,255,0.96) 100%);
            --exit-card-shadow: rgba(95,135,190,0.24);
            --exit-button-stay: linear-gradient(135deg, #6bb0f2, #9dcbff);
            --exit-button-leave: rgba(255, 255, 255, 0.78);
            /* 宽度跟着文案走：标题、说明、两颗按钮都放得下一行。文案最长的西语约 682 宽 */
            width: fit-content;
            min-width: min(520px, calc(100vw - 72px));
            max-width: min(690px, calc(100vw - 72px));
            /* Yui 的托腮贴纸从卡片上沿探出来（标记见下面 createModal）：图高 215，底下 58 藏在卡片后面
               （画面主体约 212 高、被盖住约 56，上下各有一圈约 1.5 像素的半透明边） */
            --autostart-peek-art: 215px;
            --autostart-peek-tuck: 58px;
            margin-top: 0;
            padding: 40px 44px 24px;
            border: 2px solid var(--exit-card-border);
            border-radius: 45px;
            background: var(--exit-card-bg);
            box-shadow: 0 40px 80px var(--exit-card-shadow), inset 0 10px 20px rgba(255,255,255,0.78);
            backdrop-filter: blur(15px);
            -webkit-backdrop-filter: blur(15px);
            color: var(--exit-text-main);
        }

        /* 头几次询问没有「不再提示」，最下面就是两颗大按钮：下边距补到和上边差不多 */
        .modal-dialog-autostart-retention:not(:has(.modal-btn-link)) {
            padding-bottom: 38px;
        }

        /* 贴纸在的时候，卡片的 margin-top 等于露出来的高度，贴纸和卡片合起来在窗口里居中；
           图没加载出来、贴纸被拿掉时（见 createModal），卡片照常居中，上面不留空白 */
        .modal-dialog-autostart-retention:has(> .autostart-retention-peek) {
            margin-top: calc(var(--autostart-peek-art) - var(--autostart-peek-tuck));
            max-height: calc(100vh - 32px - (var(--autostart-peek-art) - var(--autostart-peek-tuck)));
        }

        /* 这张卡的正文只有一两句，不拿它来让高度（收没了就只剩按钮）。窗口矮到卡片加贴纸放不下时，
           贴纸先让位，卡片用上整个窗口的高度，再放不下就整张自己滚。
           窄窗口里按钮一颗一行、标题和说明会折行，卡片更高，所以更早让位。
           下面几条线是按八种语言里最高的那张卡量出来的，文案、字号或间距改了要重新量 */
        .modal-dialog-autostart-retention > .modal-body {
            flex: none;
        }

        @media (max-height: 460px), (max-width: 760px) and (max-height: 640px), (max-width: 359px) and (max-height: 710px) {
            .modal-dialog.modal-dialog-autostart-retention {
                margin-top: 0;
                max-height: calc(100vh - 32px);
                overflow: hidden auto;
            }

            .modal-dialog-autostart-retention > .autostart-retention-peek {
                display: none;
            }
        }

        /* 贴纸露在卡片上面的那一截：一个立在卡片上沿、只有露出部分那么高的框，图在框里顶对齐，
           多出来的底边被框裁掉，看上去就是被卡片盖住。框的底边是一条和卡片描边一样粗的透明边
           （宽度直接继承卡片的，晴窗星辉和旧样子的描边粗细不同也不用另写），裁掉图的那条线正好落在描边外沿。
           不用负的层级把图压到卡片后面：卡片进场的动画期间它自己是一个层叠上下文，
           压在后面的图会先盖在卡片上、动画播完才跳到后面。静态图，不跟鼠标换表情；不拦点击 */
        .modal-dialog-autostart-retention .autostart-retention-peek {
            position: absolute;
            bottom: 100%;
            left: 50%;
            box-sizing: content-box;
            height: calc(var(--autostart-peek-art) - var(--autostart-peek-tuck));
            border-bottom-style: solid;
            border-bottom-color: transparent;
            border-bottom-width: inherit;
            overflow: hidden;
            transform: translateX(-50%);
            pointer-events: none !important;
            user-select: none;
        }

        .modal-dialog-autostart-retention .autostart-retention-peek-art {
            display: block;
            width: auto;
            max-width: none;
            height: var(--autostart-peek-art);
            pointer-events: none !important;
            -webkit-user-drag: none;
        }

        .modal-dialog-autostart-retention .modal-header {
            padding: 0;
        }

        .modal-dialog-autostart-retention .modal-title {
            margin: 0 0 8px;
            text-wrap: balance;
            color: var(--exit-text-main);
            font-size: 29px;
            font-weight: 900;
            line-height: 1.22;
            letter-spacing: 0;
            overflow-wrap: anywhere;
        }

        .modal-dialog-autostart-retention .modal-body {
            padding: 0;
            text-wrap: balance;
            color: var(--exit-text-sub);
            font-size: 16px;
            font-weight: 800;
            line-height: 1.45;
            overflow-wrap: anywhere;
        }

        .modal-dialog-autostart-retention .modal-note {
            padding: 8px 0 0 !important;
            color: var(--exit-text-sub) !important;
            font-size: 13px;
            font-weight: 800;
            line-height: 1.45;
            opacity: 0.78;
        }

        /* 两颗大按钮一行，「不再提示」自己占第二行，全部排在卡片的中线上。
           用网格而不是会换行的弹性行：小字不和按钮抢一行的宽度，卡片的宽度也不会把它算进去 */
        .modal-dialog-autostart-retention .modal-footer {
            display: grid;
            grid-template-columns: auto auto;
            justify-content: center;
            gap: 12px 18px;
            padding: 30px 0 0;
        }

        .modal-dialog-autostart-retention .modal-btn {
            min-width: 188px;
            min-height: 0;
            padding: 15px 36px;
            border: 0;
            border-radius: 999px;
            font-size: 17px;
            font-weight: 900;
            line-height: 1.2;
            letter-spacing: 0;
            white-space: normal;
            cursor: pointer;
            position: relative;
            overflow: hidden;
            transition: transform 0.18s ease, box-shadow 0.18s ease, filter 0.18s ease, background 0.18s ease;
        }

        .modal-dialog-autostart-retention .modal-btn-primary {
            color: #ffffff;
            background: linear-gradient(135deg, #52aaf3 0%, #85c8ff 100%);
            box-shadow: 0 14px 26px rgba(82,170,243,0.34), inset 0 3px 8px rgba(255,255,255,0.42);
        }

        .modal-dialog-autostart-retention .modal-btn-secondary {
            color: #8798ad;
            background: rgba(255, 255, 255, 0.86);
            border: 1px solid rgba(174, 200, 226, 0.42);
            box-shadow: 0 12px 22px rgba(95,135,190,0.10), inset 0 3px 8px rgba(255,255,255,0.76);
        }

        .modal-dialog-autostart-retention .modal-btn-link {
            grid-column: 1 / -1;
            justify-self: center;
            min-width: 0;
            padding: 6px 14px;
            color: #5f6d7f;
            background: transparent;
            box-shadow: none;
            font-size: 15px;
            font-weight: 700;
        }

        .modal-dialog-autostart-retention .modal-btn:not(.modal-btn-link):hover,
        .modal-dialog-autostart-retention .modal-btn:not(.modal-btn-link):focus-visible {
            transform: translateY(-2px);
            outline: none;
            filter: brightness(1.03);
        }

        .modal-dialog-autostart-retention .modal-btn-link:hover,
        .modal-dialog-autostart-retention .modal-btn-link:focus-visible {
            color: #314158;
            text-decoration: underline;
            outline: none;
        }

        .modal-dialog-autostart-retention .modal-btn:active {
            transform: translateY(1px) scale(0.98);
        }

        .modal-dialog-autostart-retention .modal-btn-link:active {
            transform: none;
        }

        /* 窗口放不下最宽的那张卡（西语，约 682 加两边各 36）时，按钮一颗一行、一样宽 */
        @media (max-width: 760px) {
            .modal-dialog-autostart-retention .modal-footer {
                grid-template-columns: auto;
                row-gap: 16px;
            }
        }

        @media (max-width: 560px) {
            .modal-dialog-autostart-retention {
                padding-inline: 28px;
            }

            .modal-dialog-autostart-retention .modal-footer {
                justify-content: stretch;
            }

            .modal-dialog-autostart-retention .modal-btn:not(.modal-btn-link) {
                min-width: 0;
            }
        }

        [data-theme="dark"] .modal-overlay-autostart-retention {
            background: rgba(8, 13, 22, 0.62);
        }

        [data-theme="dark"] .modal-dialog-autostart-retention {
            border-color: rgba(255, 255, 255, 0.08);
            background: linear-gradient(180deg, #1f2837 0%, #121b27 100%);
            box-shadow: 0 24px 58px rgba(0,0,0,0.34), inset 0 1px 0 rgba(255,255,255,0.08);
        }

        [data-theme="dark"] .modal-dialog-autostart-retention .modal-title {
            color: #f5f7fb;
        }

        [data-theme="dark"] .modal-dialog-autostart-retention .modal-body {
            color: #c8d4e5;
        }

        [data-theme="dark"] .modal-dialog-autostart-retention .modal-note {
            color: #9dafc6 !important;
        }

        [data-theme="dark"] .modal-dialog-autostart-retention .modal-btn-secondary {
            color: #d2deee;
            background: rgba(255, 255, 255, 0.12);
            border-color: rgba(255,255,255,0.12);
            box-shadow: 0 10px 20px rgba(0,0,0,0.22), inset 0 4px 8px rgba(255,255,255,0.10);
        }

        [data-theme="dark"] .modal-dialog-autostart-retention .modal-btn-link {
            color: #9dafc6;
        }

        [data-theme="dark"] .modal-dialog-autostart-retention .modal-btn-link:hover,
        [data-theme="dark"] .modal-dialog-autostart-retention .modal-btn-link:focus-visible {
            color: #d8e6f7;
        }
    `;
    document.head.appendChild(style);

    /**
     * 创建模态对话框
     */
    function emitDecisionPromptLifecycleEvent(type, detail) {
        try {
            window.dispatchEvent(new CustomEvent(type, {
                detail: Object.assign({ source: 'common-dialogs' }, detail || {})
            }));
        } catch (_) {
            // ignore
        }
    }

    function refreshCompactInteractionGeometry() {
        try {
            window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-refresh'));
        } catch (_) {
            // 非紧凑窗口不提供几何桥，普通网页弹窗无需额外处理。
        }
    }

    function temporarilyHideReactChatOverlayForModal(modalConfig) {
        if (!modalConfig || modalConfig.skin !== 'autostart-retention') {
            return function noop() {};
        }
        const overlay = document.getElementById('react-chat-window-overlay');
        if (!overlay || overlay.hidden) {
            return function noop() {};
        }

        const body = document.body;
        const hadOpenClass = !!(
            body
            && body.classList
            && typeof body.classList.contains === 'function'
            && body.classList.contains('react-chat-window-open')
        );
        overlay.hidden = true;
        if (body && body.classList && typeof body.classList.remove === 'function') {
            body.classList.remove('react-chat-window-open');
        }

        return function restoreReactChatOverlay() {
            if (overlay.hidden) {
                overlay.hidden = false;
            }
            if (hadOpenClass && body && body.classList && typeof body.classList.add === 'function') {
                body.classList.add('react-chat-window-open');
            }
        };
    }

    function createModal(config) {
        return new Promise((resolve) => {
            const modalConfig = config || {};
            const returnFocus = document.activeElement;
            const isAutostartRetentionSkin = modalConfig.skin === 'autostart-retention';
            const isTheaterSkin = modalConfig.skin === 'theater';
            const isDecisionPrompt = modalConfig.type === 'decision';
            const restoreObscuredUi = temporarilyHideReactChatOverlayForModal(modalConfig);
            let settled = false;
            const dismissValue = Object.prototype.hasOwnProperty.call(modalConfig, 'dismissValue')
                ? modalConfig.dismissValue
                : (modalConfig.type === 'prompt'
                    ? null
                    : (modalConfig.type === 'decision' ? NO_IMPLICIT_CLOSE : false));

            // 创建遮罩层
            const overlay = document.createElement('div');
            overlay.className = 'modal-overlay';
            if (isAutostartRetentionSkin) {
                overlay.classList.add('modal-overlay-autostart-retention');
            } else if (isTheaterSkin) {
                overlay.classList.add('modal-overlay-theater');
            }

            // 创建对话框
            const dialog = document.createElement('div');
            dialog.className = 'modal-dialog';
            if (isAutostartRetentionSkin) {
                dialog.classList.add('modal-dialog-autostart-retention');
            } else if (isTheaterSkin) {
                dialog.classList.add('modal-dialog-theater');
                // 公共弹窗位于 React 根节点之外，必须单独登记为透明桌面窗口的原生命中岛。
                dialog.setAttribute('data-compact-geometry-owner', 'surface');
                dialog.setAttribute('data-compact-geometry-item', 'theaterModal');
                // 弹窗打开时先聚焦容器，避免程序焦点让第一个按钮误显示成已选择状态。
                dialog.tabIndex = -1;
            }
            dialog.setAttribute('role', 'dialog');
            dialog.setAttribute('aria-modal', 'true');
            dialog.setAttribute('aria-label', modalConfig.ariaLabel || modalConfig.title || modalConfig.message || 'Dialog');
            if (modalConfig.maxWidth) {
                dialog.style.maxWidth = String(modalConfig.maxWidth);
            }

            if (isAutostartRetentionSkin) {
                // Yui 托腮的贴纸，从卡片上沿探出来（样式见上面 .autostart-retention-peek）。只是装饰：读屏跳过，不拦点击
                const peek = document.createElement('div');
                peek.className = 'autostart-retention-peek';
                peek.setAttribute('aria-hidden', 'true');
                const peekArt = document.createElement('img');
                peekArt.className = 'autostart-retention-peek-art';
                // 图没加载出来就把贴纸整块拿掉：卡片让出的那截上边距跟着贴纸走，不会留一片空白
                peekArt.addEventListener('error', () => {
                    if (peek.parentNode) {
                        peek.parentNode.removeChild(peek);
                    }
                });
                peekArt.src = AUTOSTART_RETENTION_PEEK_SRC;
                peekArt.alt = '';
                peekArt.draggable = false;
                peek.appendChild(peekArt);
                dialog.appendChild(peek);
            }

            // 创建标题
            let header = null;
            if (modalConfig.title) {
                header = document.createElement('div');
                header.className = 'modal-header';
                const title = document.createElement('h3');
                title.className = 'modal-title';
                title.textContent = modalConfig.title;
                header.appendChild(title);
                dialog.appendChild(header);
            }

            // 创建内容
            const body = document.createElement('div');
            body.className = 'modal-body';
            applyModalTextContent(body, modalConfig.message || '', modalConfig.messageFormat);

            // 如果是 prompt 类型，添加输入框
            let input = null;
            if (modalConfig.type === 'prompt') {
                input = document.createElement('input');
                input.type = 'text';
                input.className = 'modal-input';
                input.value = modalConfig.defaultValue || '';
                input.placeholder = modalConfig.placeholder || '';

                // 可选的输入属性（如 maxlength 等）
                if (modalConfig.inputAttributes && typeof modalConfig.inputAttributes === 'object') {
                    Object.keys(modalConfig.inputAttributes).forEach((k) => {
                        const v = modalConfig.inputAttributes[k];
                        if (v === undefined || v === null) return;
                        // 兼容部分 DOM 属性（如 maxLength）
                        if (k in input) {
                            try { input[k] = v; } catch (e) { /* ignore */ }
                        }
                        try { input.setAttribute(k, String(v)); } catch (e) { /* ignore */ }
                    });
                }

                const normalizeValue = () => {
                    if (typeof modalConfig.normalize === 'function') {
                        try {
                            const next = modalConfig.normalize(input.value);
                            if (typeof next === 'string' && next !== input.value) {
                                input.value = next;
                            }
                        } catch (e) {
                            // ignore
                        }
                    }
                };

                const validateValue = () => {
                    if (typeof modalConfig.validator === 'function') {
                        try {
                            const err = modalConfig.validator(input.value);
                            if (err) {
                                input.setCustomValidity(String(err));
                                return false;
                            }
                        } catch (e) {
                            // ignore
                        }
                    }
                    input.setCustomValidity('');
                    return true;
                };

                // 绑定输入事件（支持 IME）
                const onInput = () => {
                    normalizeValue();
                    validateValue();
                    if (typeof modalConfig.onInput === 'function') {
                        try { modalConfig.onInput(input); } catch (e) { /* ignore */ }
                    }
                };
                input.addEventListener('input', onInput);
                input.addEventListener('compositionend', onInput);
                // 初次校验
                setTimeout(onInput, 0);
                body.appendChild(input);
            }

            dialog.appendChild(body);

            let note = null;
            if (modalConfig.note) {
                note = document.createElement('div');
                note.className = 'modal-note';
                note.style.cssText = 'padding:0 24px 20px;color:#64748b;font-size:13px;line-height:1.6;';
                applyModalTextContent(note, modalConfig.note, modalConfig.noteFormat);
                dialog.appendChild(note);
            }

            // 创建按钮区域
            const footer = document.createElement('div');
            footer.className = 'modal-footer';

            function finish(value, triggerBtn) {
                if (settled) return;
                settled = true;
                // 决定在点下去的这一刻就交给调用方：有的调用方要在这一下点击里做事（小剧场结束时开选剧页），
                // 有的靠它记下「已经答过了」（首页的情境提示）。后面等点亮、淡出只是收起弹窗的过程，
                // 不能让调用方晚知道；Promise 仍然等弹窗收完才给结果。
                if (typeof modalConfig.onResolve === 'function') {
                    try {
                        modalConfig.onResolve(value, {
                            overlay: overlay,
                            dialog: dialog,
                        });
                    } catch (error) {
                        console.warn('[Dialog] onResolve failed:', error);
                    }
                }
                const commitClose = () => {
                    document.removeEventListener('keydown', escHandler);
                    // 动画与 DOM 清理均为 200ms；保持末帧，避免两者调度错开时闪回可见状态。
                    overlay.style.animation = 'fadeOut 0.2s ease-out forwards';
                    setTimeout(() => {
                        const active = document.activeElement;
                        const shouldRestoreFocus = !active || active === document.body
                            || (typeof dialog.contains === 'function' && dialog.contains(active))
                            || modalFocusables().includes(active);
                        if (overlay.parentNode) {
                            overlay.parentNode.removeChild(overlay);
                        }
                        if (isTheaterSkin) refreshCompactInteractionGeometry();
                        if (isDecisionPrompt) {
                            emitDecisionPromptLifecycleEvent('neko:decision-prompt-closed', {
                                skin: modalConfig.skin || '',
                                type: modalConfig.type || ''
                            });
                        }
                        restoreObscuredUi();
                        if (shouldRestoreFocus && returnFocus && typeof returnFocus.focus === 'function'
                            && (returnFocus.isConnected === undefined || returnFocus.isConnected)) {
                            try {
                                returnFocus.focus({ preventScroll: true });
                            } catch (error) {
                                // The opener may have been removed while the modal was open.
                            }
                        }
                        resolve(value);
                    }, 200);
                };
                const isMultiButtonDialog = footer.querySelectorAll('.modal-btn').length > 1;
                if (
                    usesStellarDialogs()
                    && isMultiButtonDialog
                    && modalConfig.type !== 'alert'
                    && triggerBtn
                    && window.NekoUI
                    && typeof window.NekoUI.waitFlash === 'function'
                ) {
                    if (typeof triggerBtn.setAttribute === 'function') {
                        triggerBtn.setAttribute('aria-disabled', 'true');
                    }
                    window.NekoUI.waitFlash(triggerBtn).then(commitClose, commitClose);
                } else {
                    commitClose();
                }
            }

            function dismissIfAllowed() {
                if (dismissValue === NO_IMPLICIT_CLOSE) {
                    return;
                }
                finish(dismissValue);
            }

            // 根据类型创建按钮
            if (modalConfig.type === 'alert') {
                const okBtn = document.createElement('button');
                okBtn.className = 'modal-btn modal-btn-primary';
                let okText = modalConfig.okText;
                if (!okText) {
                    okText = safeT('common.ok', '确定');
                }
                okBtn.textContent = okText;
                okBtn.onclick = () => {
                    finish(true);
                };
                footer.appendChild(okBtn);
            } else if (modalConfig.type === 'confirm') {
                const cancelBtn = document.createElement('button');
                // 取消是退出的动作：晴窗 / 星辉里只有字（modal-btn-ghost）；旧样子的页面不认识这个类，照旧是次按钮
                cancelBtn.className = 'modal-btn modal-btn-secondary modal-btn-ghost';
                let cancelText = modalConfig.cancelText;
                if (!cancelText) {
                    cancelText = safeT('common.cancel', '取消');
                }
                cancelBtn.textContent = cancelText;
                cancelBtn.onclick = () => {
                    finish(false);
                };
                footer.appendChild(cancelBtn);

                const okBtn = document.createElement('button');
                okBtn.className = modalConfig.danger ? 'modal-btn modal-btn-danger' : 'modal-btn modal-btn-primary';
                let okText = modalConfig.okText;
                if (!okText) {
                    okText = safeT('common.ok', '确定');
                }
                okBtn.textContent = okText;
                okBtn.onclick = () => {
                    finish(true, modalConfig.danger ? null : okBtn);
                };
                footer.appendChild(okBtn);
            } else if (modalConfig.type === 'prompt') {
                const cancelBtn = document.createElement('button');
                // 取消是退出的动作：晴窗 / 星辉里只有字（modal-btn-ghost）；旧样子的页面不认识这个类，照旧是次按钮
                cancelBtn.className = 'modal-btn modal-btn-secondary modal-btn-ghost';
                cancelBtn.textContent = modalConfig.cancelText || safeT('common.cancel', '取消');
                cancelBtn.onclick = () => {
                    finish(null);
                };
                footer.appendChild(cancelBtn);

                const okBtn = document.createElement('button');
                okBtn.className = 'modal-btn modal-btn-primary';
                okBtn.textContent = modalConfig.okText || safeT('common.ok', '确定');
                okBtn.onclick = () => {
                    // 确认前先归一化和校验
                    if (typeof modalConfig.normalize === 'function') {
                        try { input.value = modalConfig.normalize(input.value); } catch (e) { /* ignore */ }
                    }
                    if (typeof modalConfig.validator === 'function') {
                        let err = '';
                        try { err = modalConfig.validator(input.value) || ''; } catch (e) { err = ''; }
                        if (err) {
                            input.setCustomValidity(String(err));
                            if (typeof input.reportValidity === 'function') input.reportValidity();
                            return;
                        }
                    }
                    input.setCustomValidity('');
                    finish(input.value, okBtn);
                };
                footer.appendChild(okBtn);

                // Enter 键确认
                input.addEventListener('keydown', (e) => {
                    if (e.key === 'Enter') {
                        // Enter 行为与确定按钮一致
                        if (typeof modalConfig.normalize === 'function') {
                            try { input.value = modalConfig.normalize(input.value); } catch (e) { /* ignore */ }
                        }
                        if (typeof modalConfig.validator === 'function') {
                            let err = '';
                            try { err = modalConfig.validator(input.value) || ''; } catch (e) { err = ''; }
                            if (err) {
                                input.setCustomValidity(String(err));
                                if (typeof input.reportValidity === 'function') input.reportValidity();
                                return;
                            }
                        }
                        input.setCustomValidity('');
                        finish(input.value);
                    } else if (e.key === 'Escape' && modalConfig.closeOnEscape !== false) {
                        dismissIfAllowed();
                    }
                });
            } else if (modalConfig.type === 'decision') {
                const buttons = Array.isArray(modalConfig.buttons) && modalConfig.buttons.length > 0
                    ? modalConfig.buttons
                    : [{
                        value: 'confirm',
                        text: safeT('common.confirm', '确认'),
                        variant: 'primary'
                    }];

                buttons.forEach((buttonConfig, index) => {
                    const button = document.createElement('button');
                    const variant = buttonConfig.variant === 'danger'
                        ? 'modal-btn-danger'
                        : (buttonConfig.variant === 'primary'
                            ? 'modal-btn-primary'
                            : (buttonConfig.variant === 'link' ? 'modal-btn-link' : 'modal-btn-secondary'));
                    button.className = 'modal-btn ' + variant;
                    button.textContent = String(buttonConfig.text || ('Button ' + (index + 1)));
                    button.onclick = () => {
                        finish(buttonConfig.value, buttons.length > 1 && variant === 'modal-btn-primary' ? button : null);
                    };
                    footer.appendChild(button);
                });
            }

            dialog.appendChild(footer);
            overlay.appendChild(dialog);

            function modalFocusables() {
                const controls = [];
                if (input && !input.disabled && typeof input.focus === 'function') controls.push(input);
                footer.querySelectorAll('.modal-btn').forEach((button) => {
                    if (!button.disabled && typeof button.focus === 'function') controls.push(button);
                });
                return controls;
            }

            // 点击遮罩层关闭（可选）
            if (modalConfig.closeOnClickOutside !== false) {
                overlay.addEventListener('click', (e) => {
                    if (e.target === overlay) {
                        dismissIfAllowed();
                    }
                });
            }

            // ESC 键关闭
            const escHandler = (e) => {
                const openOverlays = document.querySelectorAll('.modal-overlay');
                if (openOverlays.length > 0 && openOverlays[openOverlays.length - 1] !== overlay) return;
                if (e.key === 'Tab') {
                    const focusable = modalFocusables();
                    const first = focusable[0];
                    const last = focusable[focusable.length - 1];
                    const activeIndex = focusable.indexOf(document.activeElement);
                    if (!first) {
                        if (typeof e.preventDefault === 'function') e.preventDefault();
                        dialog.focus();
                    } else if (e.shiftKey && activeIndex <= 0) {
                        if (typeof e.preventDefault === 'function') e.preventDefault();
                        last.focus();
                    } else if (!e.shiftKey && (activeIndex === -1 || activeIndex === focusable.length - 1)) {
                        if (typeof e.preventDefault === 'function') e.preventDefault();
                        first.focus();
                    }
                    return;
                }
                if (modalConfig.closeOnEscape === false) {
                    return;
                }
                if (e.key === 'Escape') {
                    dismissIfAllowed();
                }
            };
            document.addEventListener('keydown', escHandler);

            // 添加到页面
            document.body.appendChild(overlay);
            if (isTheaterSkin) {
                refreshCompactInteractionGeometry();
                // 弹入动画使用 transform；动画结束后再上报一次最终命中区域，避免透明窗口沿用起始位置。
                dialog.addEventListener('animationend', refreshCompactInteractionGeometry, { once: true });
                window.setTimeout(refreshCompactInteractionGeometry, 320);
            }
            if (isDecisionPrompt) {
                emitDecisionPromptLifecycleEvent('neko:decision-prompt-opened', {
                    skin: modalConfig.skin || '',
                    type: modalConfig.type || ''
                });
            }

            if (typeof modalConfig.onShown === 'function') {
                const notifyShown = function () {
                    Promise.resolve()
                        .then(function () {
                            return modalConfig.onShown({
                                overlay: overlay,
                                dialog: dialog,
                                close: finish,
                            });
                        })
                        .catch(function (error) {
                            console.warn('[Dialog] onShown failed:', error);
                        });
                };
                if (typeof requestAnimationFrame === 'function') {
                    requestAnimationFrame(notifyShown);
                } else {
                    setTimeout(notifyShown, 0);
                }
            }

            // 自动聚焦
            setTimeout(() => {
                if (input) {
                    input.focus();
                    input.select();
                } else if (isTheaterSkin) {
                    dialog.focus();
                } else {
                    const primaryBtn = footer.querySelector('.modal-btn-primary');
                    const firstBtn = footer.querySelector('.modal-btn');
                    if (primaryBtn) {
                        primaryBtn.focus();
                    } else if (firstBtn) {
                        firstBtn.focus();
                    }
                }
            }, 100);
        });
    }

    /**
     * 显示警告对话框（替代 alert）
     * @param {string} message - 消息内容
     * @param {string} title - 标题（可选）
     * @returns {Promise<boolean>}
     */
    window.showAlert = function(message, title = null) {
        if (title === null) {
            title = safeT('common.alert', '提示');
        }
        return createModal({
            type: 'alert',
            title: title,
            message: message,
        });
    };

    /**
     * 显示确认对话框（替代 confirm）
     * @param {string} message - 消息内容
     * @param {string} title - 标题（可选）
     * @param {Object} options - 额外选项
     * @returns {Promise<boolean>}
     */
    window.showConfirm = function(message, title = null, options = {}) {
        if (title === null) {
            title = safeT('common.confirm', '确认');
        }
        return createModal({
            type: 'confirm',
            title: title,
            ariaLabel: options.ariaLabel,
            message: message,
            okText: options.okText,
            cancelText: options.cancelText,
            danger: options.danger || false,
            skin: options.skin,
            onResolve: options.onResolve,
        });
    };

    /**
     * 显示输入对话框（替代 prompt）
     * @param {string} message - 消息内容
     * @param {string} defaultValue - 默认值
     * @param {string} title - 标题（可选）
     * @returns {Promise<string|null>}
     */
    window.showPrompt = function(message, defaultValue = '', title = null, options = {}) {
        if (title === null) {
            title = safeT('common.input', '输入');
        }
        return createModal({
            type: 'prompt',
            title: title,
            message: message,
            defaultValue: defaultValue,
            placeholder: options.placeholder,
            okText: options.okText,
            cancelText: options.cancelText,
            inputAttributes: options.inputAttributes,
            normalize: options.normalize,
            validator: options.validator,
            onInput: options.onInput,
        });
    };

    window.showDecisionPrompt = function(config = {}) {
        return new Promise((resolve, reject) => {
            _decisionPromptQueue.push({ config, resolve, reject });

            const drainDecisionPromptQueue = () => {
                if (_decisionPromptActive || _decisionPromptQueue.length === 0) {
                    return;
                }

                const nextPrompt = _decisionPromptQueue.shift();
                _decisionPromptActive = true;
                createModal(Object.assign({}, nextPrompt.config, { type: 'decision' }))
                    .then((value) => {
                        nextPrompt.resolve(value);
                    })
                    .catch((error) => {
                        nextPrompt.reject(error);
                    })
                    .finally(() => {
                        _decisionPromptActive = false;
                        drainDecisionPromptQueue();
                    });
            };

            drainDecisionPromptQueue();
        });
    };

    // 添加 fadeOut 动画
    const fadeOutStyle = document.createElement('style');
    fadeOutStyle.textContent = `
        @keyframes fadeOut {
            from { opacity: 1; }
            to { opacity: 0; }
        }
    `;
    document.head.appendChild(fadeOutStyle);

})();

/**
 * 禁用浏览器缩放和关闭标签页快捷键
 * 阻止 Ctrl+/Ctrl-、Ctrl+滚轮 和 Ctrl/Cmd+W 关闭标签页
 */
(function() {
    'use strict';
    
    // 禁用 Ctrl+/-、Ctrl+0 和 Ctrl/Cmd+W 键盘快捷键
    document.addEventListener('keydown', function(event) {
        // 检测 Ctrl 或 Cmd 键（Mac）
        if (event.ctrlKey || event.metaKey) {
            // 禁用加号、减号、等号（=键位常用作+）和数字0
            if (event.key === '+' || 
                event.key === '=' || 
                event.key === '-' || 
                event.key === '_' || 
                event.key === '0' ||
                event.key === 'w' ||
                event.key === 'W') {
                event.preventDefault();
                return false;
            }
        }
    }, { passive: false });
    
    // 禁用 Ctrl + 滚轮缩放
    document.addEventListener('wheel', function(event) {
        if (event.ctrlKey || event.metaKey) {
            event.preventDefault();
            return false;
        }
    }, { passive: false });
    
    // 禁用触控板的双指缩放手势（适用于部分浏览器）
    document.addEventListener('gesturestart', function(event) {
        event.preventDefault();
        return false;
    }, { passive: false });
    
    document.addEventListener('gesturechange', function(event) {
        event.preventDefault();
        return false;
    }, { passive: false });
    
    document.addEventListener('gestureend', function(event) {
        event.preventDefault();
        return false;
    }, { passive: false });
    
    console.log('页面缩放及关闭标签页快捷键已禁用');
})();

/**
 * 共享窗口管理工具
 * 用于防止重复打开同一个窗口
 */
(function() {
    'use strict';
    
    // 初始化已打开窗口的存储
    if (!window._openedWindows) {
        window._openedWindows = {};
    }
    const SHARED_NAMED_WINDOW_PREFIX = 'neko:named-window:';
    const SHARED_NAMED_WINDOW_FOCUS_PREFIX = 'neko:named-window-focus:';
    const SHARED_NAMED_WINDOW_TTL_MS = 5000;
    const MODEL_MANAGER_SINGLETON_WINDOW_NAME = 'neko_model_manager_singleton';
    
    /**
     * 打开或聚焦窗口
     * 如果同名窗口已存在且未关闭，则聚焦到该窗口
     * 否则打开新窗口
     * 
     * @param {string} url - 要打开的 URL
     * @param {string} windowName - 窗口名称（用于标识和重用）
     * @param {string} [features] - 窗口特性（可选，默认为标准设置窗口）
     * @param {{navigateOnReuse?: boolean, onReuse?: Function, shouldNavigateOnReuse?: Function, preserveGeometryOnReuse?: boolean, delegateNavigationToSharedWindow?: boolean}} [options] - 复用同名窗口时的行为
     *   - preserveGeometryOnReuse: 复用已有窗口时不按 features 重设尺寸/位置（保留用户拖动后的窗口）
     *   - delegateNavigationToSharedWindow: navigateOnReuse 时若没有本地 handle 但同名窗口已在共享登记中活跃，
     *     不再用 window.open(name) 直接导航（会丢掉目标页未保存内容），而是把目标 URL 以
     *     { type: 'neko:navigate-on-reuse', url } 消息发给该窗口，由它自行确认后跳转
     * @returns {Window|null} - 返回窗口对象
     */
    window.openOrFocusWindow = function(url, windowName, features, options) {
        // 默认窗口特性（移除 noopener 以便获取窗口引用）
        const defaultFeatures = 'width=1000,height=800,menubar=no,toolbar=no,location=no,status=no';
        features = features || defaultFeatures;
        const targetUrl = resolveOpenedWindowUrl(url);
        const normalizedOptions = options && typeof options === 'object' ? options : {};
        const isModelManager = isModelManagerWindowUrl(targetUrl);
        const effectiveWindowName = isModelManager
            ? MODEL_MANAGER_SINGLETON_WINDOW_NAME
            : windowName;

        // 检查窗口是否已打开且未关闭
        const existingWindow = window._openedWindows[effectiveWindowName];
        if (existingWindow && !existingWindow.closed) {
            if (isModelManager) {
                if (typeof normalizedOptions.onReuse === 'function') {
                    normalizedOptions.onReuse();
                }
                requestOpenedWindowRestoreIfMinimized(existingWindow);
                return existingWindow;
            }
            if (normalizedOptions.navigateOnReuse
                && (typeof normalizedOptions.shouldNavigateOnReuse !== 'function'
                    || normalizedOptions.shouldNavigateOnReuse(existingWindow, targetUrl) !== false)) {
                navigateOpenedWindow(existingWindow, targetUrl, !!normalizedOptions.navigateOnReuse);
            }
            if (!normalizedOptions.preserveGeometryOnReuse) {
                applyOpenedWindowFeatures(existingWindow, features);
            }
            requestOpenedWindowRestore(existingWindow);
            existingWindow.focus();
            return existingWindow;
        }

        const delegateNavigation = !!(normalizedOptions.navigateOnReuse
            && normalizedOptions.delegateNavigationToSharedWindow);
        if ((!normalizedOptions.navigateOnReuse || delegateNavigation)
            && isSharedNamedWindowActive(effectiveWindowName)) {
            if (typeof normalizedOptions.onReuse === 'function') {
                normalizedOptions.onReuse();
            }
            requestSharedNamedWindowFocus(
                effectiveWindowName,
                delegateNavigation ? { type: 'neko:navigate-on-reuse', url: targetUrl } : undefined
            );
            return createSharedNamedWindowProxy(effectiveWindowName);
        }

        // 没有本地 handle 且目标页未登记为活跃时，直接按 URL 打开。
        // 避免先打开 about:blank；部分 Electron/window.open handler 会因此卡住。
        const newWindow = window.open(targetUrl, effectiveWindowName, features);
        if (newWindow) {
            cacheOpenedWindow(effectiveWindowName, newWindow);
            applyOpenedWindowFeatures(newWindow, features);
            if (!isModelManager) requestOpenedWindowRestore(newWindow);
        }
        return newWindow;
    };

    function isModelManagerWindowUrl(url) {
        try {
            const pathname = new URL(url, window.location.href).pathname;
            return pathname === '/model_manager' || pathname === '/l2d';
        } catch (_) {
            return false;
        }
    }

    window.isModelManagerWindowUrl = isModelManagerWindowUrl;

    function isReusableNamedWindowName(windowName) {
        if (!windowName) return false;
        const name = String(windowName).toLowerCase();
        return name !== '_blank' && name !== '_self' && name !== '_parent' && name !== '_top';
    }

    function resolveOpenedWindowUrl(url) {
        try {
            return new URL(url, window.location.href).toString();
        } catch (_) {
            return url;
        }
    }

    function getSharedNamedWindowKey(windowName) {
        return SHARED_NAMED_WINDOW_PREFIX + String(windowName || '');
    }

    function getSharedNamedWindowFocusKey(windowName) {
        return SHARED_NAMED_WINDOW_FOCUS_PREFIX + String(windowName || '');
    }

    function isSharedNamedWindowActive(windowName) {
        if (!isReusableNamedWindowName(windowName)) return false;
        try {
            const storage = window.localStorage;
            if (!storage) return false;
            const raw = storage.getItem(getSharedNamedWindowKey(windowName));
            if (!raw) return false;
            const data = JSON.parse(raw);
            const timestamp = Number(data && data.timestamp);
            return Number.isFinite(timestamp) && (Date.now() - timestamp) < SHARED_NAMED_WINDOW_TTL_MS;
        } catch (_) {
            return false;
        }
    }

    function requestSharedNamedWindowFocus(windowName, payload) {
        if (!isReusableNamedWindowName(windowName)) return;
        const message = {
            type: payload ? 'neko:named-window-message' : 'neko:named-window-focus',
            windowName: windowName,
            payload: payload || null,
            timestamp: Date.now()
        };
        try {
            if ('BroadcastChannel' in window) {
                const channel = new BroadcastChannel('neko:named-window');
                channel.postMessage(message);
                channel.close();
            }
        } catch (_) {}
        try {
            window.localStorage.setItem(getSharedNamedWindowFocusKey(windowName), JSON.stringify(message));
        } catch (_) {}
    }

    function createSharedNamedWindowProxy(windowName) {
        const proxy = {
            focus: function() {
                requestSharedNamedWindowFocus(windowName);
            },
            close: function() {},
            postMessage: function(message) {
                requestSharedNamedWindowFocus(windowName, message);
            }
        };
        Object.defineProperty(proxy, 'closed', {
            get: function() {
                return !isSharedNamedWindowActive(windowName);
            }
        });
        return proxy;
    }

    function cacheOpenedWindow(windowName, targetWindow) {
        if (!windowName || !targetWindow) return;
        window._openedWindows[windowName] = targetWindow;

        // 监听窗口关闭事件，清理引用
        const checkClosed = setInterval(() => {
            if (targetWindow.closed) {
                clearInterval(checkClosed);
                // 只有当缓存的引用仍然是这个窗口时才删除
                // 防止在1秒内重新打开同名窗口时误删新窗口的引用
                if (window._openedWindows[windowName] === targetWindow) {
                    delete window._openedWindows[windowName];
                }
            }
        }, 1000);
    }

    function navigateOpenedWindow(targetWindow, url, replace) {
        if (!targetWindow || targetWindow.closed || !url) return;
        try {
            if (replace && targetWindow.location && typeof targetWindow.location.replace === 'function') {
                targetWindow.location.replace(url);
            } else {
                targetWindow.location.href = url;
            }
        } catch (_) {
            try {
                targetWindow.location.href = url;
            } catch (_) {}
        }
    }

    function getOpenedWindowFeatureNumber(features, name) {
        if (!features || !name) return null;
        const pattern = new RegExp('(?:^|,)\\s*' + name + '\\s*=\\s*(-?\\d+)', 'i');
        const match = String(features).match(pattern);
        if (!match) return null;
        const value = Number(match[1]);
        return Number.isFinite(value) ? value : null;
    }

    function applyOpenedWindowFeatures(targetWindow, features) {
        if (!targetWindow || targetWindow.closed || !features) return;
        const width = getOpenedWindowFeatureNumber(features, 'width');
        const height = getOpenedWindowFeatureNumber(features, 'height');
        const left = getOpenedWindowFeatureNumber(features, 'left');
        const top = getOpenedWindowFeatureNumber(features, 'top');
        try {
            if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
                targetWindow.resizeTo(width, height);
            }
        } catch (_) {}
        try {
            if (Number.isFinite(left) && Number.isFinite(top)) {
                targetWindow.moveTo(left, top);
            }
        } catch (_) {}
    }

    function requestOpenedWindowRestore(targetWindow) {
        if (!targetWindow || targetWindow.closed) return;
        try {
            // 不限定来源：喵能力控制台在插件服务的端口上，和本页不同源，限定了就送不到。桌面端里
            // window.focus() 叫不动别的窗口，只有这条消息管用。消息里没有任何数据。
            targetWindow.postMessage({ type: 'neko:restore-window' }, '*');
        } catch (error) {
            // 目标窗口可能正在关闭
        }
    }

    window.requestOpenedWindowRestore = requestOpenedWindowRestore;

    function requestOpenedWindowRestoreIfMinimized(targetWindow) {
        if (!targetWindow || targetWindow.closed) return;
        var hasNativeRestoreBridge = false;
        try {
            var targetWindowControl = targetWindow.nekoWindowControl;
            hasNativeRestoreBridge = !!(
                targetWindowControl &&
                typeof targetWindowControl.restoreIfMinimized === 'function'
            );
        } catch (_) {}
        try {
            targetWindow.postMessage({ type: 'neko:restore-window-if-minimized' }, window.location.origin);
        } catch (_) {}
        if (!hasNativeRestoreBridge) {
            try {
                if (targetWindow.document && targetWindow.document.hidden === true) {
                    targetWindow.focus();
                }
            } catch (_) {}
        }
    }

    window.requestOpenedWindowRestoreIfMinimized = requestOpenedWindowRestoreIfMinimized;

    /**
     * 计算「在当前所在显示器可用区域内居中」的 window.open features 字符串。
     * 多显示器下 window.open 的 left/top 是相对整个虚拟桌面原点的坐标，必须叠加当前屏幕
     * 偏移（screen.availLeft/availTop，回退 window.screenX/screenY），否则副屏打开会按主屏
     * 原点居中、跳回主屏。调用方负责把尺寸 clamp 好后传入最终窗口尺寸。
     *
     * @param {number} windowWidth - 最终窗口宽度
     * @param {number} windowHeight - 最终窗口高度
     * @returns {string}
     */
    function buildCenteredPopupFeatures(windowWidth, windowHeight) {
        const screenRef = window.screen || {};
        const width = Math.max(1, Math.floor(Number(windowWidth)) || 1);
        const height = Math.max(1, Math.floor(Number(windowHeight)) || 1);
        const availableWidth = Math.max(width, Number(screenRef.availWidth || screenRef.width) || width);
        const availableHeight = Math.max(height, Number(screenRef.availHeight || screenRef.height) || height);
        const screenLeft = Number.isFinite(screenRef.availLeft) ? screenRef.availLeft : (Number(window.screenX) || 0);
        const screenTop = Number.isFinite(screenRef.availTop) ? screenRef.availTop : (Number(window.screenY) || 0);
        const left = Math.round(screenLeft + Math.max(0, (availableWidth - width) / 2));
        const top = Math.round(screenTop + Math.max(0, (availableHeight - height) / 2));
        return `width=${width},height=${height},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;
    }

    window.buildCenteredPopupFeatures = buildCenteredPopupFeatures;

    function buildApiKeySettingsWindowFeatures(width = 1240, height = 940) {
        const availableWidth = Math.max(1, Number(window.screen && (window.screen.availWidth || window.screen.width)) || width);
        const availableHeight = Math.max(1, Number(window.screen && (window.screen.availHeight || window.screen.height)) || height);
        const windowWidth = Math.min(width, Math.max(720, availableWidth - 80));
        const windowHeight = Math.min(height, Math.max(560, availableHeight - 80));
        if (typeof window.buildCenteredPopupFeatures === 'function') {
            return window.buildCenteredPopupFeatures(windowWidth, windowHeight);
        }
        const left = Math.max(0, Math.floor((availableWidth - windowWidth) / 2));
        const top = Math.max(0, Math.floor((availableHeight - windowHeight) / 2));
        return `width=${windowWidth},height=${windowHeight},left=${left},top=${top},menubar=no,toolbar=no,location=no,status=no,resizable=yes,scrollbars=yes`;
    }

    window.buildApiKeySettingsWindowFeatures = buildApiKeySettingsWindowFeatures;

    window.addEventListener('message', function(event) {
        if (event.origin !== window.location.origin) return;
        if (!event.data) return;
        const api = window.nekoWindowControl;
        if (!api) return;
        if (event.data.type === 'neko:restore-window-if-minimized') {
            if (typeof api.restoreIfMinimized !== 'function') return;
            Promise.resolve(api.restoreIfMinimized()).catch(function() {});
            return;
        }
        if (event.data.type === 'neko:restore-window' && typeof api.restore === 'function') {
            Promise.resolve(api.restore()).catch(function() {
                // 非 Electron 环境下忽略
            });
        }
    });
    
    /**
     * 关闭指定名称的窗口
     * 
     * @param {string} windowName - 窗口名称
     */
    window.closeNamedWindow = function(windowName) {
        const win = window._openedWindows[windowName];
        if (win && !win.closed) {
            win.close();
        }
        delete window._openedWindows[windowName];
    };
    
    /**
     * 统一的页面关闭函数
     * 适用于通过 window.open() 或 iframe 打开的页面
     * 
     * @param {string} [closeMessageType] - 发送给父窗口的消息类型（用于 iframe 模式）
     */
    window.closeCurrentPage = function(closeMessageType) {
        if (window.opener) {
            // 如果是通过 window.open() 打开的，直接关闭
            window.close();
        } else if (window.parent && window.parent !== window) {
            // 如果在 iframe 中，通知父窗口关闭
            if (closeMessageType) {
                window.parent.postMessage({ type: closeMessageType }, '*');
            } else {
                window.parent.postMessage({ type: 'close_page' }, '*');
            }
        } else {
            // 普通页面，返回上一页或主页
            if (window.history.length > 1) {
                window.history.back();
            } else {
                window.location.href = '/';
            }
        }
    };
    
    console.log('窗口管理工具已加载');
})();

/**
 * 设置窗口里「这台电脑上这个程序」的两个分区：「桌面」和「关于」。
 *
 * 导航里它们排在细线下面（上面一组是她的设置）。这里的设置都归桌面壳管，
 * 值通过读写层（NekoSettingsStore）走壳的接口；浏览器里、老版本的壳里这些键不可用，对应的行就不建。
 * 所以浏览器里「桌面」分区只剩「开机自启」一行（斜体写着只在桌面版里可用），「关于」不出现。
 *
 * 行都用 avatar-ui-menu.js 交出来的那套零件（NekoAvatarMenu.kit），控件都来自 NekoUI，这个文件不定义任何控件的样子。
 * 键名、动作名见 frontend/app-shell/src/settings/app-settings-desktop-keys.ts。
 * 恢复默认、重新生成密钥、重启这些的确认框由壳自己弹，页面不弹；壳答复没成（用户点了取消也算），界面按原值画回去。
 */
(function () {
    'use strict';

    const menu = window.NekoAvatarMenu;
    if (!menu || typeof menu.registerSection !== 'function' || !menu.kit) return;
    const {
        tr, el, textNode, store, sget, sset, savailable, follow,
        groupCard, rowShell, switchRow, trackRow, sliderRow, selectRow, linkRow, onFirstShow
    } = menu.kit;
    const ui = () => window.NekoUI || {};
    const K = 'avatarMenu.settings.desktop.';
    const A = 'avatarMenu.settings.about.';

    // ── 小零件 ──────────────────────────────────────────────

    // 不是「改一个值」的事（保存端口、复制密钥、打开预览）：读写层的来源提供了才能做
    const canRun = (action) => {
        const current = store();
        return !!current && typeof current.canRun === 'function' && current.canRun(action) === true;
    };
    const run = (action, payload) => {
        const current = store();
        if (!current || typeof current.run !== 'function') return Promise.resolve({ ok: false });
        return current.run(action, payload);
    };

    function setText(node, key, fallback, params) {
        node.textContent = tr(key, fallback, params);
        // 带参数的句子切语言时没法自动重译，不挂 data-i18n（下次重画时会按新语言再出一遍）
        if (key && !params) node.setAttribute('data-i18n', key);
        else node.removeAttribute('data-i18n');
    }

    function button(key, fallback, onClick, variant) {
        return ui().createButton({
            labelKey: key, label: fallback, size: 'sm', variant: variant || 'secondary',
            onClick: (event) => { event.stopPropagation(); onClick(event); }
        });
    }

    function setButtonLabel(node, key, fallback) {
        const label = node.querySelector('span');
        if (label) setText(label, key, fallback);
    }

    // 右边放按钮（或别的现成控件）的一行
    function controlRow(opts, controls, className) {
        const row = rowShell(className || 'nk-setrow', opts);
        const ctl = el('div', 'nk-setrow__ctl');
        controls.forEach((node) => { if (node) ctl.appendChild(node); });
        row.appendChild(ctl);
        return row;
    }

    // 这一行只在别的键是某个值时才有（「预设」只在来源选了预设时有）：跟着那几个键显示、隐藏。
    // 用内联的 display：行的样式写了 display: grid，hidden 属性盖不过它；「卡里一行都没有就不显示这张卡」的规则认的也是内联的 display
    function showWhen(row, keys, test) {
        const inner = row._nkSync;
        row._nkSync = () => {
            const nextDisplay = test() ? '' : 'none';
            const changed = row.style.display !== nextDisplay;
            row.style.display = nextDisplay;
            if (typeof inner === 'function') inner();
            if (changed && row.classList.contains('nk-setrow--track') && typeof ui().fitTracks === 'function') {
                ui().fitTracks(row);
            }
        };
        row._nkSync();
        follow(row, keys);
        return row;
    }

    // 一句结果（存上了、没存上、填得不对）：样式库的状态小标。平时不占位置
    function statusLine() {
        const node = el('p', 'nk-status nk-setapp__status');
        node.setAttribute('role', 'status');
        node.style.display = 'none';
        const TYPES = { ok: 'nk-status--ok', warn: 'nk-status--warn', error: 'nk-status--danger' };
        const paint = (type) => {
            Object.keys(TYPES).forEach((name) => node.classList.toggle(TYPES[name], name === type));
            node.style.display = '';
        };
        return {
            element: node,
            show(type, key, fallback, params) { setText(node, key, fallback, params); paint(type); },
            // 壳自己给的一句话（已经是用户的语言），原样显示
            say(type, message) { node.removeAttribute('data-i18n'); node.textContent = message; paint(type); },
            clear() { node.textContent = ''; node.style.display = 'none'; }
        };
    }

    // 折叠组：很少动的一组收成一行，点开才展开（NekoUI.createDisclosure）。返回 { element, body }，行往 body 里放。
    // 组件库里没有这个控件时不折，行直接排在卡里
    function fold(parent, opts) {
        if (typeof ui().createDisclosure !== 'function') return { element: parent, body: parent };
        const group = ui().createDisclosure({
            titleKey: opts.titleKey, title: opts.title, hintKey: opts.hintKey, hint: opts.hint, open: false
        });
        group.element.classList.add('nk-setapp__fold');
        parent.appendChild(group.element);
        return group;
    }

    const hasField = () => typeof ui().createField === 'function';
    // 输入框里现在的字。数字框空着时 getValue 给的是 null
    const textOf = (field) => {
        const value = field.getValue();
        return value === null || value === undefined ? '' : String(value).trim();
    };

    // ── 启动 ────────────────────────────────────────────────

    // 开机自启。浏览器里用不了：这一行照样显示，说明换成一句斜体的生效前提
    function autostartRow(pane) {
        const supported = () => sget('autostartSupported') === true;
        const row = switchRow({
            key: 'autostartEnabled', watch: ['autostartSupported'],
            titleKey: K + 'autostart', title: '开机自启',
            hintKey: K + 'autostartHint', hint: '开机后自动启动 N.E.K.O',
            isDisabled: () => !supported()
        });
        const hint = row.querySelector('.nk-setrow__hint');
        const rowSync = row._nkSync;
        row._nkSync = () => {
            rowSync();
            const usable = supported();
            setText(hint, usable ? K + 'autostartHint' : K + 'desktopOnly', usable ? '开机后自动启动 N.E.K.O' : '只在桌面版里可用');
            hint.classList.toggle('nk-setrow__hint--note', !usable);
        };
        row._nkSync();
        // 能不能用、现在开没开，要问一次才知道
        onFirstShow(pane, () => {
            if (store()) store().read().then(() => { if (row.isConnected) row._nkSync(); }).catch(() => {});
        });
        return row;
    }

    // 开屏动画的素材：页面量出宽高再交给壳（壳原来那页也是页面量的）。量不出来、太大、放不了的都算不能用
    const MEDIA_KINDS = { png: 'image', jpg: 'image', jpeg: 'image', gif: 'image', webp: 'image', mp4: 'video', webm: 'video' };
    const MEDIA_ACCEPT = '.png,.jpg,.jpeg,.webp,.gif,.mp4,.webm';
    const MEDIA_MAX_BYTES = 50 * 1024 * 1024;

    function measureMedia(file) {
        const extension = String((file && file.name) || '').split('.').pop().toLowerCase();
        const kind = Object.prototype.hasOwnProperty.call(MEDIA_KINDS, extension) ? MEDIA_KINDS[extension] : '';
        if (!kind || !file.size || file.size > MEDIA_MAX_BYTES) return Promise.reject(new Error('invalid_startup_media'));
        const video = kind === 'video';
        const media = document.createElement(video ? 'video' : 'img');
        const url = URL.createObjectURL(file);
        let timer = 0;
        return new Promise((resolve, reject) => {
            const fail = () => reject(new Error('invalid_startup_media'));
            timer = setTimeout(fail, 12000);
            media.onerror = fail;
            if (video) {
                media.muted = true;
                media.preload = 'auto';
                media.onloadeddata = resolve;
            } else {
                media.onload = resolve;
            }
            media.src = url;
        }).then(() => {
            const width = video ? media.videoWidth : media.naturalWidth;
            const height = video ? media.videoHeight : media.naturalHeight;
            const sized = Number.isInteger(width) && Number.isInteger(height) && width > 0 && height > 0
                && width <= 8192 && height <= 8192 && width * height <= 40000000;
            if (!sized || (video && !(Number.isFinite(media.duration) && media.duration > 0))) throw new Error('invalid_startup_media');
            return { width, height };
        }).finally(() => {
            clearTimeout(timer);
            media.onerror = null;
            media.onload = null;
            media.onloadeddata = null;
            if (video) media.pause();
            media.removeAttribute('src');
            if (video) media.load();
            URL.revokeObjectURL(url);
        });
    }

    const ASPECTS = [
        { value: 'source', labelKey: K + 'startupMediaAspectSource', label: '跟随素材' },
        { value: '16:9', label: '16:9' },
        { value: '4:3', label: '4:3' },
        { value: '1:1', label: '1:1' },
        { value: '9:16', label: '9:16' },
        { value: 'custom', labelKey: K + 'custom', label: '自定义' }
    ];

    // 「开屏动画」：启动时放的那张图或那段视频。项多、很少动，收在一个折叠组里。
    // 哪一项在什么情况下才有，照壳原来那页：预设只在来源是预设时有；素材、窗口比例只在自定义时有；
    // 播放结束后、等待特效只对会动的素材有；屏幕占比要有素材才有（静态预设没有素材）
    function buildStartupMedia(card) {
        const group = fold(card, {
            titleKey: K + 'startupMedia', title: '开屏动画',
            hintKey: K + 'startupMediaHint', hint: '启动时放的那张图或那段视频'
        });
        const body = group.body;
        const status = statusLine();
        const rows = [];
        let busy = false;
        const refresh = () => rows.forEach((row) => { if (typeof row._nkSync === 'function') row._nkSync(); });
        const source = () => (sget('startupMediaSource') === 'custom' ? 'custom' : 'preset');
        const info = () => sget('startupMediaInfo') || null;
        const animated = () => { const media = info(); return !!media && (media.kind === 'video' || media.animated === true); };
        const WATCH = ['startupMediaSource', 'startupMediaPreset', 'startupMediaInfo', 'startupMediaPlaybackMode', 'startupMediaAspectRatio'];
        const add = (row, test) => {
            rows.push(row);
            body.appendChild(test ? showWhen(row, WATCH, test) : row);
            return row;
        };

        // 换素材、恢复默认：一次只做一件，做的时候这一组的按钮先不能点
        const change = (operation) => {
            if (busy) return;
            busy = true;
            status.clear();
            refresh();
            let measured = false;
            Promise.resolve().then(operation.prepare).then((payload) => {
                measured = true;
                return run(operation.action, payload);
            }).then((answer) => {
                if (!answer || answer.ok !== true) throw new Error('startup_media_save_failed');
            }).catch(() => {
                if (measured) status.show('error', K + 'startupMediaSaveFailed', '没存上，开屏还是原来的，请再试一次');
                else status.show('error', K + 'startupMediaInvalid', '这个文件显示不了或放不了，请选 50MB 以内的图片、GIF 或视频');
            }).then(() => {
                busy = false;
                refresh();
            });
        };

        add(trackRow({
            key: 'startupMediaSource', ordered: false,
            titleKey: K + 'startupMediaSource', title: '来源',
            options: [
                { value: 'preset', labelKey: K + 'startupMediaPreset', label: '预设' },
                { value: 'custom', labelKey: K + 'custom', label: '自定义' }
            ]
        }));
        add(trackRow({
            key: 'startupMediaPreset', ordered: false,
            titleKey: K + 'startupMediaPreset', title: '预设',
            options: [
                { value: 'static', labelKey: K + 'startupMediaPresetStatic', label: '静态' },
                { value: 'official', labelKey: K + 'startupMediaPresetYui', label: 'YUI 动态' }
            ]
        }), () => source() === 'preset');

        // 自定义的素材：现在用的是什么（类型、尺寸）、换一个、恢复默认
        if (canRun('startupMedia.import')) {
            const picker = el('input');
            picker.type = 'file';
            picker.accept = MEDIA_ACCEPT;
            picker.hidden = true;
            picker.tabIndex = -1;
            picker.addEventListener('click', (event) => event.stopPropagation());
            picker.addEventListener('change', () => {
                const file = picker.files && picker.files[0];
                picker.value = '';
                if (!file) return;
                change({
                    action: 'startupMedia.import',
                    prepare: () => measureMedia(file).then((size) => ({ file, width: size.width, height: size.height }))
                });
            });
            const current = el('span', 'nk-setrow__value');
            const choose = button('common.selectFile', '选择文件', () => picker.click(), 'tonal');
            const reset = canRun('startupMedia.reset')
                ? button(K + 'restoreDefault', '恢复默认', () => change({ action: 'startupMedia.reset', prepare: () => undefined }), 'ghost')
                : null;
            const row = controlRow({
                titleKey: K + 'startupMediaFile', title: '自定义素材',
                tipKey: K + 'startupMediaFileTip', tip: '支持图片、GIF 和视频，文件最大 50MB'
            }, [current, choose, reset]);
            row.appendChild(picker);
            row._nkSync = () => {
                const media = info();
                if (media && Number(media.width) > 0 && Number(media.height) > 0) {
                    const kindKey = media.kind === 'video' ? 'startupMediaKindVideo' : media.animated === true ? 'startupMediaKindAnimated' : 'startupMediaKindImage';
                    const kindName = tr(K + kindKey, media.kind === 'video' ? '视频' : media.animated === true ? '动图' : '图片');
                    current.textContent = `${kindName} ${media.width}×${media.height}`;
                    current.style.display = '';
                } else {
                    current.textContent = '';
                    current.style.display = 'none';
                }
                choose.disabled = busy;
                if (reset) reset.disabled = busy || !media;
            };
            add(row, () => source() === 'custom');
        }

        if (canRun('startupPreview.open')) {
            let opening = false;
            const open = button(K + 'startupMediaPreviewOpen', '打开预览', () => {
                if (opening || busy) return;
                opening = true;
                status.clear();
                refresh();
                run('startupPreview.open').then((answer) => {
                    if (!answer || answer.ok !== true) status.show('error', K + 'startupMediaPreviewFailed', '预览打不开，请再试一次');
                }).then(() => {
                    opening = false;
                    refresh();
                });
            });
            const row = controlRow({ titleKey: K + 'startupMediaPreview', title: '预览' }, [open]);
            // 选了自定义、还没选素材：没有东西可看
            row._nkSync = () => { open.disabled = busy || opening || (source() === 'custom' && !info()); };
            add(row, () => true);
        }

        add(switchRow({
            key: 'startupMediaAlwaysOnTop',
            titleKey: K + 'startupMediaAlwaysOnTop', title: '开屏窗口置顶'
        }));
        add(trackRow({
            key: 'startupMediaPlaybackMode', ordered: false,
            titleKey: K + 'startupMediaPlaybackMode', title: '播放结束后',
            options: [
                { value: 'freeze', labelKey: K + 'startupMediaPlaybackFreeze', label: '定格' },
                { value: 'black', labelKey: K + 'startupMediaPlaybackBlack', label: '黑屏等待' },
                { value: 'loop', labelKey: K + 'startupMediaPlaybackLoop', label: '循环' }
            ]
        }), animated);
        add(switchRow({
            key: 'startupMediaWaitingEffects',
            titleKey: K + 'startupMediaWaitingEffects', title: '等待特效'
        }), () => animated() && sget('startupMediaPlaybackMode') !== 'loop');
        add(sliderRow({
            key: 'startupMediaScreenPercent',
            titleKey: K + 'startupMediaScreenPercent', title: '屏幕占比',
            tipKey: K + 'startupMediaScreenPercentTip', tip: '开屏窗口最多占屏幕可用宽、高的这个比例',
            min: 10, max: 100, step: 1, format: (value) => `${value}%`
        }), () => !!info());
        add(selectRow({
            key: 'startupMediaAspectRatio',
            titleKey: K + 'startupMediaAspectRatio', title: '窗口比例',
            load: () => ASPECTS
        }), () => source() === 'custom' && !!info());

        // 自定义比例：宽、高两个数（1 到 10000 的整数），两个都填对了才存
        if (hasField()) {
            const valid = (text) => /^\d+$/.test(text) && Number(text) >= 1 && Number(text) <= 10000;
            const read = () => sget('startupMediaCustomSize') || {};
            let fields = null;
            const commit = () => {
                const width = textOf(fields.width);
                const height = textOf(fields.height);
                fields.width.setInvalid(!valid(width));
                fields.height.setInvalid(!valid(height));
                if (!valid(width) || !valid(height)) return;
                const saved = read();
                if (Number(width) === saved.width && Number(height) === saved.height) return;
                sset('startupMediaCustomSize', { width: Number(width), height: Number(height) });
            };
            const make = (labelKey, label) => {
                const field = ui().createField({
                    type: 'number', min: 1, max: 10000,
                    ariaLabelKey: labelKey, ariaLabel: label,
                    onInput: () => field.setInvalid(false),
                    onCommit: commit
                });
                return field;
            };
            fields = {
                width: make(K + 'startupMediaCustomWidth', '比例宽'),
                height: make(K + 'startupMediaCustomHeight', '比例高')
            };
            const colon = el('span', 'nk-setapp__ratio-sep', ':');
            colon.setAttribute('aria-hidden', 'true');
            const row = controlRow({ titleKey: K + 'startupMediaCustomSize', title: '自定义比例' },
                [fields.width.element, colon, fields.height.element]);
            row._nkSync = () => {
                // 正在往里填的时候不拿存着的值去盖
                if (row.contains(document.activeElement)) return;
                const saved = read();
                fields.width.setValue(saved.width === undefined ? '' : saved.width);
                fields.height.setValue(saved.height === undefined ? '' : saved.height);
                fields.width.setInvalid(false);
                fields.height.setInvalid(false);
            };
            follow(row, ['startupMediaCustomSize']);
            add(row, () => source() === 'custom' && !!info() && sget('startupMediaAspectRatio') === 'custom');
        }

        body.appendChild(status.element);
    }

    function buildStartupCard(pane) {
        const card = groupCard(K + 'startupGroup', '启动');
        card.appendChild(autostartRow(pane));
        if (savailable('startupMediaSource')) buildStartupMedia(card);
        return card;
    }

    // ── 窗口 ────────────────────────────────────────────────

    function buildWindowCard() {
        const card = groupCard(K + 'windowGroup', '窗口');
        const add = (key, name, title, hint, tip) => {
            if (!savailable(key)) return;
            card.appendChild(switchRow({
                key,
                titleKey: K + name, title,
                hintKey: K + name + 'Hint', hint,
                tipKey: tip ? K + name + 'Tip' : '', tip: tip || ''
            }));
        };
        add('globalAlwaysOnTop', 'alwaysOnTop', '全局置顶', '让她一直显示在其他窗口上面');
        add('windowMode', 'windowMode', '窗口模式', '显示成普通窗口，直播软件能选到她；切换后会重新加载',
            '让她显示成普通窗口、出现在任务栏里，直播软件能选到她。切换后会重新加载。');
        // [ARCHIVED / ALPHA] 完整「节能模式」（powerSaveMode）入口已移除：新版本 UI 大变动导致该模式无法如期通过验收，
        // 留待后续版本重新适配与验收；底层运行时兼容代码与多语言文案暂保留不清理，桌面端由 alpha flag 门控。
        // 此处替换为「节能探身」，仅在贴边探身期间裁剪窗口。
        add('peekPowerSaveMode', 'peekPowerSave', '节能探身', '仅在贴边探身时把她的窗口缩到探身区域；目前只对 Live2D 模型生效',
            '仅在贴边探身期间把她的透明窗口缩小到屏幕边缘露出的区域，减少显卡绘制面积；平时仍保持整屏。目前只对 Live2D 模型生效，裁剪期间不显示喵能力的任务悬浮窗。');
        add('preventSystemSleep', 'preventSleep', '防止电脑睡眠', '她还在的时候，尽量不让电脑进入睡眠');
        add('linuxUseNativeNotify', 'nativeNotify', '使用系统通知', '用系统自带的通知显示消息；关掉后用内置的通知窗口');
        return card;
    }

    // ── 服务器模式 ──────────────────────────────────────────

    // 可信域名和配对密钥存在后端，不在快照里：进这个分区时读一次。密钥本身不会给到页面，「复制」是壳直接写进剪贴板
    function buildRemoteAccess(card, pane) {
        const status = statusLine();
        const state = { hosts: '', loaded: false, managedKey: false, pending: false };
        const field = ui().createField({
            type: 'text', maxLength: 2048,
            placeholder: 'example.cpolar.cn',
            ariaLabelKey: K + 'remoteHosts', ariaLabel: '可信域名',
            onInput: () => { status.clear(); paint(); }
        });
        field.element.classList.add('nk-setapp__field--wide');
        const draft = () => textOf(field);
        // 没读到之前不知道后端里存着什么，不让填（免得把已有的域名盖掉）；读不到时这个按钮用来再读一次
        const save = button('common.save', '保存', () => (state.loaded ? act('save', { hosts: draft() }) : act('get')), 'tonal');
        const copy = button(K + 'remoteCopy', '复制', () => act('copy'));
        const rotate = canRun('remoteAccess.rotate') ? button(K + 'remoteRotate', '重新生成', () => act('rotate'), 'danger') : null;

        const hostsRow = controlRow({
            titleKey: K + 'remoteHosts', title: '可信域名',
            hintKey: K + 'remoteHostsHint', hint: '可以直接贴公网网址，也可以只填域名；多个用英文逗号隔开'
        }, [field.element, save], 'nk-setrow nk-setrow--stack');
        field.element.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' || save.disabled) return;
            event.preventDefault();
            save.click();
        });
        const keyRow = controlRow({
            titleKey: K + 'remoteKey', title: '配对密钥',
            hintKey: K + 'remoteKeyHint', hint: '远程访问时用它配对；重新生成后现有的远程会话要重新配对'
        }, [canRun('remoteAccess.copy') ? copy : null, rotate]);
        const keyHint = keyRow.querySelector('.nk-setrow__hint');

        function paint() {
            field.setDisabled(state.pending || !state.loaded);
            setButtonLabel(save, state.loaded ? 'common.save' : K + 'remoteReload', state.loaded ? '保存' : '重新读取');
            save.disabled = state.pending || (state.loaded && draft() === state.hosts);
            copy.disabled = state.pending;
            if (rotate) rotate.disabled = state.pending || state.managedKey;
            if (state.managedKey) setText(keyHint, K + 'remoteKeyManaged', '密钥由环境变量 NEKO_INSTANCE_ACCESS_KEY 管着，这里不能重新生成');
            else setText(keyHint, K + 'remoteKeyHint', '远程访问时用它配对；重新生成后现有的远程会话要重新配对');
        }

        const DONE = {
            save: ['remoteSaved', '可信域名已保存'],
            copy: ['remoteCopied', '密钥已复制'],
            rotate: ['remoteRotated', '新密钥已生成，点「复制」拿到它']
        };
        const FAILED = {
            unavailable: ['remoteUnavailable', '后端还没准备好远程访问，请确认桌面端连的是更新后的本机后端'],
            invalid_hosts: ['remoteInvalidHosts', '请填有效的域名或公网网址'],
            managed_key: ['remoteKeyManaged', '密钥由环境变量 NEKO_INSTANCE_ACCESS_KEY 管着，这里不能重新生成']
        };

        function act(action, payload) {
            if (state.pending) return;
            state.pending = true;
            status.clear();
            paint();
            run('remoteAccess.' + action, payload).then((answer) => answer || { ok: false }, () => ({ ok: false })).then((answer) => {
                state.pending = false;
                if (answer.ok === true) {
                    if (action !== 'copy') {
                        if (typeof answer.hosts === 'string') state.hosts = answer.hosts;
                        state.managedKey = answer.managedKey === true;
                        // 换密钥的答复里没有域名列表：没读到过列表就别把空表单放开（保存会整份盖掉已有域名）
                        if (action !== 'rotate') {
                            state.loaded = true;
                            field.setValue(state.hosts);
                        }
                    }
                    if (DONE[action]) status.show('ok', K + DONE[action][0], DONE[action][1]);
                } else if (answer.error_code !== 'cancelled') {
                    // 用户在壳的确认框里点了取消：什么都不说
                    if (answer.error_code === 'managed_key') state.managedKey = true;
                    const failed = FAILED[answer.error_code] || ['remoteFailed', '没成，请再试一次'];
                    status.show('error', K + failed[0], failed[1]);
                }
                if (hostsRow.isConnected) paint();
            });
        }

        card.appendChild(hostsRow);
        if (keyRow.querySelector('.nk-btn')) card.appendChild(keyRow);
        card.appendChild(status.element);
        paint();
        onFirstShow(pane, () => act('get'));
    }

    function buildServerCard(pane) {
        if (!savailable('serverMode')) return null;
        const card = groupCard();
        // 这一行开关就是卡头
        const head = switchRow({
            key: 'serverMode',
            titleKey: K + 'serverMode', title: '服务器模式',
            hintKey: K + 'serverModeHint', hint: '收起桌面上的她，改用浏览器远程访问；重启后默认关闭',
            tipKey: K + 'serverModeTip', tip: '把桌面上的她收起来，后端照常运行，改成用浏览器远程访问。切换后会重新加载；这个状态不保存，重启以后默认是关的。'
        });
        head.classList.add('nk-setrow--head');
        card.appendChild(head);
        if (canRun('remoteAccess.get') && hasField()) buildRemoteAccess(card, pane);
        return card;
    }

    // ── 网络、数据 ──────────────────────────────────────────

    function buildNetworkCard() {
        if (!savailable('disableProxy')) return null;
        const card = groupCard(K + 'networkGroup', '网络');
        card.appendChild(switchRow({
            key: 'disableProxy',
            titleKey: K + 'disableProxy', title: '禁用代理（直连）',
            hintKey: K + 'disableProxyHint', hint: '不走系统代理，直接连接'
        }));
        return card;
    }

    function buildDataCard() {
        if (!canRun('openPage')) return null;
        const card = groupCard(K + 'dataGroup', '数据');
        card.appendChild(linkRow({
            titleKey: K + 'storage', title: '更改存储位置',
            hintKey: K + 'storageHint', hint: '更改角色数据保存在哪里',
            onClick: () => { run('openPage', 'storage'); }
        }));
        return card;
    }

    // ── 改了要重启 ──────────────────────────────────────────

    // 启动沙箱（只有 Windows）：启动失败过的话程序会自己把沙箱关掉一部分或全部，这里说现在是什么状态、怎么恢复。
    // 一行说明只写现在的状态；原因、怎么恢复放进鼠标移上去的提示里（一行放不下）
    function sandboxRow() {
        const read = () => sget('startupSandboxFallback') || {};
        if (!savailable('startupSandboxFallback') || read().supported !== true || !canRun('resetStartupSandboxFallback')) return null;
        const reset = button(K + 'restoreDefault', '恢复默认', () => {
            reset.disabled = true;
            run('resetStartupSandboxFallback').then(() => { if (row.isConnected) row._nkSync(); });
        });
        const row = controlRow({
            titleKey: K + 'sandbox', title: '启动沙箱',
            hintKey: K + 'sandboxOn', hint: '沙箱正常启用'
        }, [reset]);
        const hint = row.querySelector('.nk-setrow__hint');
        row._nkSync = () => {
            const state = read();
            const level = Number(state.level) || 0;                 // 存着的等级：重启以后用它
            const activeLevel = Number(state.activeLevel) || 0;     // 这一次运行实际关到哪一级
            const externalLevel = Number(state.externalLevel) || 0; // 启动参数里自己带的开关
            const effective = Math.max(activeLevel, externalLevel);
            if (activeLevel > 0 && level === 0) setText(hint, K + 'sandboxResetPending', '已恢复默认，重启后重新启用沙箱');
            else if (effective >= 2) setText(hint, K + 'sandboxAllOff', '现在全部沙箱都关着，所有页面都不在沙箱里运行');
            else if (effective === 1) setText(hint, K + 'sandboxGpuOff', '现在关着 GPU 进程的沙箱');
            else setText(hint, K + 'sandboxOn', '沙箱正常启用');
            const more = [];
            if (activeLevel > 0) {
                const reason = state.activeReason || state.reason;
                more.push(reason === 'sandbox-launch-failed'
                    ? tr(K + 'sandboxReasonLaunchFailed', '上次启动时有子进程没能启动，程序自动关掉了沙箱以便能正常打开。')
                    : tr(K + 'sandboxReasonUnfinished', '上次启动没有完成，程序自动关掉了沙箱以便能正常打开。'));
            }
            if (level > 0) more.push(tr(K + 'sandboxResetTip', '点「恢复默认」并重启就能重新启用沙箱；之后又启动失败的话会再次自动关掉。'));
            if (externalLevel > 0) more.push(tr(K + 'sandboxExternal', '启动参数里还带着 --no-sandbox 或 --disable-gpu-sandbox，它关掉的沙箱这里管不到，要去掉那个参数。'));
            if (more.length) row.title = more.join(' ');
            else row.removeAttribute('title');
            reset.disabled = level <= 0;
        };
        row._nkSync();
        follow(row, ['startupSandboxFallback']);
        return row;
    }

    // 端口：四个服务各一个端口，另有四个「服务不在这台电脑上」时才填的地址。
    // 要填完整的一组才有意义，所以这里有「保存」；保存后重启才生效，保存成功以后才出现「立即重启」
    const PORTS = [
        ['MAIN_SERVER_PORT', 'MAIN_SERVER_URL', 'portMain', '主服务', '前端页面和接口；重启后生效'],
        ['MEMORY_SERVER_PORT', 'MEMORY_SERVER_URL', 'portMemory', '记忆服务', '记忆的存储和检索；重启后生效'],
        ['TOOL_SERVER_PORT', 'TOOL_SERVER_URL', 'portTool', 'Agent 和工具服务', 'Agent 调度和工具执行；重启后生效'],
        ['USER_PLUGIN_SERVER_PORT', 'USER_PLUGIN_SERVER_URL', 'portPlugin', '插件服务', '用户插件的运行；重启后生效']
    ];

    function buildPorts(body) {
        const status = statusLine();
        const saved = () => ({ ports: sget('ports') || {}, urls: sget('customUrls') || {} });
        const portFields = {};
        const urlFields = {};
        let dirty = false;
        const touch = () => { dirty = true; status.clear(); };

        PORTS.forEach(([portKey, , name, title, hint]) => {
            const field = ui().createField({
                type: 'number', min: 1, max: 65535,
                ariaLabelKey: K + name + 'Port', ariaLabel: title + '端口',
                onInput: () => { field.setInvalid(false); touch(); }
            });
            portFields[portKey] = field;
            body.appendChild(controlRow({
                titleKey: K + name + 'Port', title: title + '端口',
                hintKey: K + name + 'PortHint', hint
            }, [field.element]));
        });

        const urls = fold(body, {
            titleKey: K + 'customUrls', title: '自定义服务地址',
            hintKey: K + 'customUrlsHint', hint: '服务不在这台电脑上时才需要填；重启后生效'
        });
        PORTS.forEach(([, urlKey, name, title]) => {
            const field = ui().createField({
                type: 'text', maxLength: 2048, width: 260,
                placeholder: 'https://x.x.x.x:xxxx',
                ariaLabelKey: K + name, ariaLabel: title,
                onInput: () => { field.setInvalid(false); touch(); }
            });
            urlFields[urlKey] = field;
            urls.body.appendChild(controlRow({ titleKey: K + name, title }, [field.element]));
        });

        const fill = (ports, addresses) => {
            PORTS.forEach(([portKey, urlKey]) => {
                portFields[portKey].setValue(ports[portKey] === undefined ? '' : ports[portKey]);
                portFields[portKey].setInvalid(false);
                urlFields[urlKey].setValue(addresses[urlKey] || '');
                urlFields[urlKey].setInvalid(false);
            });
        };
        const drafted = () => {
            const ports = {};
            const addresses = {};
            PORTS.forEach(([portKey, urlKey]) => {
                ports[portKey] = textOf(portFields[portKey]);
                const address = textOf(urlFields[urlKey]);
                if (address) addresses[urlKey] = address;
            });
            return { ports, urls: addresses };
        };
        const same = (draft, base) => PORTS.every(([portKey, urlKey]) => String(draft.ports[portKey]) === String(base.ports[portKey] === undefined ? '' : base.ports[portKey])
            && (draft.urls[urlKey] || '') === (base.urls[urlKey] || ''));

        const restart = canRun('app.restart') ? button(K + 'restartNow', '立即重启', () => {
            restart.disabled = true;
            setButtonLabel(restart, K + 'restarting', '正在重启…');
            // 没重启成（用户在壳的确认框里点了取消、开发版只是重新加载）：按钮恢复原样
            run('app.restart').then((answer) => answer || { ok: false }, () => ({ ok: false })).then((answer) => {
                if (answer.ok === true || !restart.isConnected) return;
                restart.disabled = false;
                setButtonLabel(restart, K + 'restartNow', '立即重启');
            });
        }) : null;
        if (restart) restart.style.display = 'none';

        const reset = button(K + 'restoreDefault', '恢复默认', () => {
            fill(sget('defaultPorts') || {}, {});
            dirty = !same(drafted(), saved());
            if (dirty) status.show('warn', K + 'portsResetDraft', '已改回默认值，还没保存');
            else status.show('ok', K + 'portsResetSame', '已经是默认端口');
        }, 'ghost');

        const save = button('common.save', '保存', () => {
            const draft = drafted();
            const ports = {};
            let valid = true;
            PORTS.forEach(([portKey]) => {
                const text = draft.ports[portKey];
                const ok = /^\d+$/.test(text) && Number(text) >= 1 && Number(text) <= 65535;
                portFields[portKey].setInvalid(!ok);
                if (ok) ports[portKey] = Number(text);
                else valid = false;
            });
            if (!valid) { status.show('error', K + 'portsInvalid', '端口号要是 1 到 65535 之间的整数'); return; }
            if (new Set(Object.values(ports)).size !== PORTS.length) { status.show('error', K + 'portsDuplicate', '四个端口不能相同'); return; }
            save.disabled = true;
            run('ports.save', { ports, urls: draft.urls }).then((answer) => answer || { ok: false }, () => ({ ok: false })).then((answer) => {
                save.disabled = false;
                if (answer.ok === true) {
                    dirty = false;
                    status.show('ok', K + 'portsSaved', '已保存，重启后生效');
                    if (restart) restart.style.display = '';
                } else if (typeof answer.error === 'string' && answer.error) {
                    status.say('error', answer.error);
                } else {
                    status.show('error', K + 'portsSaveFailed', '没存上，请再试一次');
                }
            });
        }, 'tonal');

        const actions = el('div', 'nk-setapp__actions');
        actions.appendChild(reset);
        actions.appendChild(save);
        if (restart) actions.appendChild(restart);
        body.appendChild(actions);
        body.appendChild(status.element);

        // 壳那边的值变了（别处保存的）：没在改的时候跟着换，正改到一半就不动它
        actions._nkSync = () => { if (!dirty) { const base = saved(); fill(base.ports, base.urls); } };
        actions._nkSync();
        follow(actions, ['ports', 'customUrls']);

        // 壳事后才说的两件事（读写层的 onNotice）：保存端口以后它去探测自定义的主服务地址，不通；
        // 点了「立即重启」，过后发现没重启成。这一组不在页面上了就不再听
        const current = store();
        if (current && typeof current.onNotice === 'function') {
            let placed = false;
            setTimeout(() => { placed = true; }, 0);
            const off = current.onNotice((notice) => {
                if (!actions.isConnected) {
                    if (placed) off();
                    return;
                }
                if (notice.type === 'portProbeFailed') {
                    status.show('error', K + 'portsProbeFailed', '自定义的主服务地址 {{url}} 连不上，检查一下地址', { url: notice.url || '' });
                } else if (notice.type === 'restartFailed') {
                    if (restart) {
                        restart.disabled = false;
                        restart.style.display = '';
                        setButtonLabel(restart, K + 'restartNow', '立即重启');
                    }
                    status.show('error', K + 'restartFailed', '没能重启，请手动退出程序再打开');
                }
            });
        }
    }

    function buildRestartCard() {
        const rows = [];
        const add = (key, name, title, hint) => {
            if (!savailable(key)) return;
            rows.push(switchRow({ key, titleKey: K + name, title, hintKey: K + name + 'Hint', hint }));
        };
        add('compatibilityMode', 'compatibility', '兼容模式', '画面显示异常时再打开；重启后生效');
        add('windowsDisableWgcCapture', 'disableWgc', '关闭 Windows Graphics Capture', '只在屏幕分享抓不到画面时关，分享会变慢；重启后生效');
        const sandbox = sandboxRow();
        if (sandbox) rows.push(sandbox);
        add('linuxForceX11', 'forceX11', 'Linux X11 模式', '强制走 X11；重启后生效');
        const ports = savailable('ports') && canRun('ports.save') && hasField();
        if (!rows.length && !ports) return null;
        const card = groupCard();
        const group = fold(card, {
            titleKey: K + 'restartGroup', title: '改了要重启',
            hintKey: K + 'restartGroupHint', hint: '很少需要动的设置，改完重启程序才生效'
        });
        rows.forEach((row) => group.body.appendChild(row));
        if (ports) buildPorts(group.body);
        return card;
    }

    // ── 两个分区 ────────────────────────────────────────────

    function buildDesktopSection(manager, prefix, pane) {
        // 一行都没建出来的卡不放（浏览器里除了「启动」都是这样）
        const filled = (build) => {
            const card = build(pane);
            return card && card.querySelector(':scope > :not(.nk-groupcard__head)') ? card : null;
        };
        const add = (build) => { const card = filled(build); if (card) pane.appendChild(card); };
        [buildStartupCard, buildWindowCard, buildServerCard, buildNetworkCard].forEach(add);
        // 「数据」卡里的入口要在她的页面那边打开：她被收起来（服务器模式）以后打不开，这张卡跟着撤掉，她回来再放回原位。
        // 别的卡读写的都是壳自己的东西，不受影响
        const dataSlot = document.createComment('data');
        pane.appendChild(dataSlot);
        let dataCard = null;
        const syncData = () => {
            if (canRun('openPage')) {
                if (dataCard) return;
                dataCard = filled(buildDataCard);
                if (dataCard) pane.insertBefore(dataCard, dataSlot.nextSibling);
            } else if (dataCard) {
                dataCard.remove();
                dataCard = null;
            }
        };
        syncData();
        add(buildRestartCard);
        const current = store();
        if (!current || typeof current.subscribe !== 'function') return;
        // 分区是先建好、紧接着才放进页面的；过了这一拍还不在页面上，就是窗口已经关了
        let placed = false;
        setTimeout(() => { placed = true; }, 0);
        const off = current.subscribe(() => {
            if (!pane.isConnected) {
                if (placed) off();
                return;
            }
            syncData();
        });
    }

    function buildAboutSection(manager, prefix, pane) {
        const card = groupCard();
        const version = rowShell('nk-setrow', { titleKey: A + 'version', title: '版本' });
        const ctl = el('div', 'nk-setrow__ctl');
        const value = el('span', 'nk-setrow__value');
        ctl.appendChild(value);
        version.appendChild(ctl);
        version._nkSync = () => { value.textContent = String(sget('appVersion') || ''); };
        version._nkSync();
        follow(version, ['appVersion']);
        card.appendChild(version);
        if (canRun('openFeedback')) {
            card.appendChild(linkRow({
                titleKey: A + 'feedback', title: '反馈与建议',
                onClick: () => { run('openFeedback'); }
            }));
        }
        pane.appendChild(card);
        // 程序不自己检查更新：告诉用户新版本从哪来（壳原来那页的同一段话）
        pane.appendChild(textNode('p', 'nk-setapp__note', A + 'updateNote',
            '应用不会自己检查更新。Windows 便携版和 Linux AppImage 用 N.E.K.O.-Launcher 更新；其他版本请到 N.E.K.O. 的 GitHub Releases 下载新版。'));
    }

    // order：细线下面这一组里的先后（桌面、快捷键、关于）。「快捷键」在 avatar-ui-menu-hotkeys.js 里登记
    menu.registerSection({
        id: 'desktop', icon: 'screen', group: 'app', order: 10,
        titleKey: 'avatarMenu.settings.nav.desktop', title: '桌面',
        build: buildDesktopSection
    });
    menu.registerSection({
        id: 'about', icon: 'info', group: 'app', order: 30,
        titleKey: 'avatarMenu.settings.nav.about', title: '关于',
        available: () => savailable('appVersion'),
        build: buildAboutSection
    });
})();

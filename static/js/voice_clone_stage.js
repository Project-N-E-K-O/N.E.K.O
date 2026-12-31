// 音色注册页的展示与本地试听。音色应用、注册及远端预览仍由 voice_clone.js 管理。
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const svgNS = 'http://www.w3.org/2000/svg';
    const wave = $('voice-wave');
    const local = new Audio();
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    let context, analyser, bins, currentFile;
    let playRequest = 0;
    const tr = (key, fallback) => window.t ? window.t(key, fallback) : fallback;

    // 空闲时保留设计稿的对称轮廓。列表里的小波形仅作装饰，不代表已经加载音频。
    function drawWave(svg, index = 0) {
        const count = index ? 41 : 47;
        svg.setAttribute('stroke', 'currentColor');
        svg.setAttribute('stroke-linecap', 'round');
        for (let i = 0; i < count; i++) {
            const bar = document.createElementNS(svgNS, 'line');
            const t = i / (count - 1);
            const x = index ? 2 + 136 * t : 115 + 570 * t;
            let h;
            if (index) {
                const peak = Math.sin((t * 4 + index * .31) * Math.PI) ** 2;
                h = 1 + 11 * (.22 + .78 * peak) * (.45 + .55 * Math.sin(i * 13.3 + index) ** 2) * Math.sin(t * Math.PI);
                bar.setAttribute('stroke-width', '1.7');
                bar.style.setProperty('--wave-delay', -((i * 73 + index * 97) % 920) + 'ms');
            } else {
                const d = Math.abs(i - 23);
                bar.style.setProperty('--pulse-delay', d * 12 + 'ms');
                bar.style.setProperty('--pulse-height', 1.3 + .55 * Math.sin(d * .72) ** 2);
                h = 1 + (66 * Math.exp(-d * d / 2.4) + 36 * Math.exp(-((d - 11) ** 2) / 2.2)
                    + 17 * Math.exp(-((d - 17) ** 2) / 1.2) + 17 * (.16 + .84 * Math.cos(d * 1.34) ** 2))
                    * Math.min(1, (24 - d) / 6);
            }
            bar.setAttribute('vector-effect', 'non-scaling-stroke');
            bar.setAttribute('x1', x);
            bar.setAttribute('x2', x);
            bar.setAttribute('y1', -h);
            bar.setAttribute('y2', h);
            svg.append(bar);
        }
    }

    function pulseWave() {
        // 本地播放时优先显示实际频谱。连续选择时从中心重新向两端传递。
        if (reduced.matches || document.hidden || !local.paused || !wave.getClientRects().length) return;
        if (wave.classList.contains('is-pulsing')) {
            wave.classList.remove('is-pulsing');
            // 让浏览器先结算上一轮 CSS 动画，再开始新的选择反馈。
            wave.getAnimations({ subtree: true });
        }
        wave.classList.add('is-pulsing');
    }

    function initScene(ui) {
        const stars = document.querySelector('.voice-constellation');
        const theme = $('voice-theme');
        let lastCheck = -Infinity;
        function clearScene() {
            for (const star of stars.children) star.classList.remove('is-lit');
            wave.classList.remove('is-pulsing');
        }
        function syncTheme() {
            theme.replaceChildren(ui.icon(document.documentElement.dataset.theme === 'dark' ? 'sun' : 'moon'));
            clearScene();
        }
        theme.addEventListener('click', () => window.nekoTheme.toggle());
        // 桌面端初始化、跨窗口和系统主题同步都会直接更新根元素。
        new MutationObserver(syncTheme).observe(document.documentElement, {
            attributes: true, attributeFilter: ['data-theme']
        });
        syncTheme();
        document.addEventListener('visibilitychange', clearScene);
        reduced.addEventListener('change', clearScene);
        stars.addEventListener('animationend', event => event.target.classList.remove('is-lit'));
        document.querySelector('.container').addEventListener('pointermove', event => {
            if (event.pointerType === 'touch' || event.buttons || reduced.matches || document.hidden) return;
            const { clientX: x, clientY: y, timeStamp: now } = event;
            if (x > innerWidth * .4 || y > innerHeight * .4 || now - lastCheck < 40) return;
            if (!event.target.matches('.container, .container-content')) return;
            lastCheck = now;
            for (const star of stars.children) {
                const rect = star.getBoundingClientRect();
                if (Math.hypot(x - rect.x - rect.width / 2, y - rect.y - rect.height / 2) < 44) {
                    star.classList.add('is-lit');
                }
            }
        }, { passive: true });

        wave.addEventListener('animationend', event => {
            if (event.target === wave.lastElementChild) wave.classList.remove('is-pulsing');
        });
        local.addEventListener('play', () => wave.classList.remove('is-pulsing'));
        document.querySelector('.voice-mode-grid').addEventListener('click', event => {
            if (event.target.closest('.clone-method-btn[aria-selected="true"]')) pulseWave();
        });
        // 下拉按钮会阻止冒泡。捕获按钮点击，菜单选项仍由下方的 change 反馈。
        document.querySelector('.voice-settings').addEventListener('click', event => {
            const control = event.target.closest('.api-provider-dropdown-trigger, #prefix, #importExistingVoice');
            if (control && !control.disabled) pulseWave();
        }, { capture: true });
        for (const id of ['voiceProvider', 'refLanguage', 'audioFile']) {
            $(id).addEventListener('change', pulseWave);
        }
    }

    function decorateList(container) {
        container.querySelectorAll('.voice-list-item').forEach((item, i) => {
            const actions = item.querySelector('.voice-actions');
            const name = item.querySelector('.voice-name');
            if (!actions || !name || actions.querySelector('.voice-more')) return;
            const mini = document.createElementNS(svgNS, 'svg');
            mini.classList.add('voice-mini-wave');
            mini.setAttribute('viewBox', '0 -16 140 32');
            mini.setAttribute('preserveAspectRatio', 'none');
            mini.setAttribute('aria-hidden', 'true');
            drawWave(mini, i + 1);
            const panel = document.createElement('div');
            panel.className = 'voice-options';
            panel.popover = 'auto';
            const title = document.createElement('strong');
            title.textContent = name.firstChild?.textContent || item.dataset.voiceId;
            name.title = title.textContent;
            panel.append(title);
            panel.append(...name.querySelectorAll('span'), ...item.querySelectorAll('.voice-id, .voice-date'));
            // 复用原有按钮，以保留提供商权限、覆盖/删除确认和禁用状态。
            panel.append(...actions.querySelectorAll(':scope > button:not(:first-child)'));
            const more = document.createElement('button');
            more.type = 'button';
            more.className = 'voice-more nk-iconbtn nk-iconbtn--sm';
            more.title = tr('wardrobe.more', '更多') + ' · ' + title.textContent;
            more.setAttribute('aria-label', more.title);
            more.append(window.NekoIcons?.create?.('more') ?? '…');
            more.popoverTargetElement = panel;
            panel.addEventListener('beforetoggle', event => {
                if (event.newState !== 'open') return;
                const rect = more.getBoundingClientRect();
                panel.style.right = Math.max(8, innerWidth - rect.right) + 'px';
                const above = rect.top > innerHeight / 2;
                panel.style.top = above ? 'auto' : rect.bottom + 4 + 'px';
                panel.style.bottom = above ? innerHeight - rect.top + 4 + 'px' : 'auto';
            });
            panel.addEventListener('click', event => {
                if (event.target.closest('button') && panel.matches(':popover-open')) panel.hidePopover();
            }, { capture: true });
            actions.append(mini, more, panel);
        });
    }

    function pauseLocal() {
        // pause() 无法取消仍在等待 AudioContext.resume() 的请求。
        playRequest++;
        local.pause();
    }

    function watchPreview(audio, buttons) {
        audio.addEventListener('play', pauseLocal);
        if (!buttons) return; // 创意工坊的原生播放器没有列表波形。
        audio.addEventListener('playing', pulseWave, { once: true });

        // 音柱起伏由 CSS 处理，仅用媒体时钟更新已播部分。列表刷新时按钮集合会更新。
        let playing = false;
        function sync(event) {
            if (event.type === 'playing') playing = true;
            if (event.type === 'waiting' || event.type === 'pause') playing = false;
            const position = audio.duration > 0 ? audio.currentTime / audio.duration : 0;
            for (const button of buttons) {
                if (!button.isConnected) continue;
                const mini = button.parentElement.querySelector('.voice-mini-wave');
                if (!mini) continue;
                mini.classList.toggle('is-running', playing);
                const bars = mini.children;
                const played = Math.round(position * bars.length);
                for (let i = 0; i < bars.length; i++) {
                    bars[i].classList.toggle('is-played', i < played);
                }
            }
        }
        for (const event of ['playing', 'waiting', 'pause', 'timeupdate']) {
            audio.addEventListener(event, sync);
        }
    }

    function resetWave() {
        for (const bar of wave.children) bar.style.scale = '';
    }

    function sampleWave() {
        if (!analyser || local.paused || reduced.matches || document.hidden) return;
        analyser.getByteFrequencyData(bins);
        const peak = Math.max(...bins) / 255;
        const middle = (wave.children.length - 1) / 2;
        Array.from(wave.children).forEach((bar, i) => {
            const d = Math.abs(i - middle);
            const energy = bins[1 + Math.round(d * 1.2)] / 255;
            const h = 1 + 94 * Math.sqrt(1 - d / (middle + 1)) * (.75 * energy + peak * (.08 + .17 * Math.cos(d * 1.47) ** 2));
            bar.style.scale = '1 ' + h / Number(bar.getAttribute('y2'));
        });
    }

    function initWarningTips() {
        const settings = document.querySelector('.voice-settings');
        const viewport = settings.closest('.container-content');
        let active;

        function hide() {
            active?.classList.remove('is-visible');
            active = null;
        }

        function position() {
            if (!active) return;
            const form = settings.getBoundingClientRect();
            const bounds = viewport.getBoundingClientRect();
            const trigger = active.parentElement.getBoundingClientRect();
            if (!trigger.height || trigger.bottom < bounds.top || trigger.top > bounds.bottom) {
                hide();
                return;
            }
            // 优先放在整组字段上方。窄屏滚动时优先避开表单和导入按钮。
            const height = active.offsetHeight;
            const gap = 14;
            const input = $('cloneInputContainer').getBoundingClientRect();
            // 单列时文件栏紧挨表单上沿，提示放在文件栏上方。
            const topEdge = input.bottom <= form.top ? input.top : form.top;
            const below = Math.max(form.bottom, $('importExistingVoice').getBoundingClientRect().bottom) + gap;
            const min = bounds.top + 8;
            const max = bounds.bottom - height - 8;
            let top = topEdge - gap - height;
            if (top < min) top = below <= max ? below : trigger.top - height - gap;
            if (top < min) top = trigger.bottom + gap;
            active.style.bottom = (form.bottom - Math.max(min, Math.min(max, top)) - height) + 'px';
        }

        for (const tip of settings.querySelectorAll('.vc-warn-tip')) {
            const popup = tip.querySelector('.vc-warn-tip-pop');
            function show() {
                if (active === popup) return;
                hide();
                active = popup;
                position();
                active?.classList.add('is-visible');
            }
            function close() {
                if (active === popup) hide();
            }
            tip.addEventListener('pointerenter', show);
            tip.addEventListener('pointerleave', close);
            tip.addEventListener('focusin', show);
            tip.addEventListener('focusout', close);
        }
        document.addEventListener('keydown', event => {
            if (event.key === 'Escape') hide();
        });
        viewport.addEventListener('scroll', position, { passive: true });
        window.addEventListener('resize', position);
    }

    function initPlayer(ui) {
        const input = $('audioFile');
        const section = $('fileCloneSection');
        const label = $('fileInputLabel');
        const text = label.querySelector('.file-text');
        const result = $('result');
        // 结果区也承载注册和应用音色的消息，只移除本播放器写入的错误。
        const playError = document.createElement('div');
        playError.className = 'error';
        function clearPlayError() {
            if (playError.parentNode !== result) return;
            playError.remove();
            if (!result.hasChildNodes()) result.classList.remove('error');
        }
        const play = document.createElement('button');
        play.type = 'button';
        play.id = 'local-play';
        play.className = 'nk-iconbtn';
        const clock = document.createElement('time');
        const seek = ui.createSlider({
            min: 0, max: 1000, step: 1, value: 0, ariaLabelKey: 'voice.seek', ariaLabel: '播放进度',
            onInput(value) {
                if (Number.isFinite(local.duration)) local.currentTime = local.duration * value / 1000;
            }
        });
        input.before(play);
        $('fileNameDisplay').after(seek.element, clock);
        function syncButton() {
            play.replaceChildren(ui.icon(local.paused ? 'media-play' : 'media-pause'));
            const key = local.paused ? 'common.play' : 'common.pause';
            play.dataset.i18nTitle = play.dataset.i18nAria = key;
            play.title = tr(key, local.paused ? '播放' : '暂停');
            play.setAttribute('aria-label', play.title);
        }
        function syncClock() {
            const duration = Number.isFinite(local.duration) ? local.duration : 0;
            const seconds = local.ended ? duration : local.currentTime || duration;
            clock.textContent = [Math.floor(seconds / 60), Math.floor(seconds % 60)].map(v => String(v).padStart(2, '0')).join(':');
            seek.setValue(duration ? 1000 * local.currentTime / duration : 0);
            seek.refresh();
        }
        function syncFile() {
            const file = input.files[0] || null;
            // 工坊预载音频使用独立播放器，不会填入本地文件控件。
            const hasFile = !!getEffectiveAudioFile();
            section.classList.toggle('has-file', hasFile);
            $('fileNameDisplay').hidden = !hasFile;
            if (file === currentFile) return;
            currentFile = file;
            clearPlayError();
            pauseLocal();
            if (local.src) URL.revokeObjectURL(local.src);
            if (file) local.src = URL.createObjectURL(file);
            else local.removeAttribute('src');
            play.hidden = clock.hidden = !file;
            label.querySelector('svg').replaceWith(ui.icon(file ? 'swap' : 'folder'));
            text.dataset.i18n = file ? 'voice.changeFile' : 'voice.chooseFile';
            text.textContent = tr(text.dataset.i18n, file ? '更换文件' : '选择文件');
            syncButton();
            syncClock();
            resetWave();
        }
        play.addEventListener('click', async () => {
            if (!local.paused) return pauseLocal();
            if (section.inert || !currentFile) return;
            clearPlayError();
            const request = ++playRequest;
            const file = currentFile;
            for (const session of activeVoicePreviewSessions.values()) finishVoicePreviewSession(session);
            $('workshopVoicePreview').pause();
            // 仅在用户主动播放时创建音频图，静态与减少动态效果模式无需采样。
            try {
                if (window.AudioContext && !reduced.matches && !analyser) {
                    context ??= new AudioContext();
                    const node = context.createAnalyser();
                    node.fftSize = 512;
                    bins = new Uint8Array(node.frequencyBinCount);
                    context.createMediaElementSource(local).connect(node).connect(context.destination);
                    analyser = node;
                }
            } catch (err) {
                console.warn('Voice waveform unavailable', err);
            }
            try {
                if (analyser) await context.resume();
                if (request !== playRequest || section.inert || file !== input.files[0]) return;
                await local.play();
            } catch (err) {
                if (request !== playRequest || err.name === 'AbortError') return;
                playError.textContent = window.t ? window.t('voice.playFailed', { error: err.message }) : err.message;
                if (!result.hasChildNodes()) result.classList.add('error');
                result.append(playError);
            }
        });
        local.addEventListener('play', syncButton);
        local.addEventListener('pause', syncButton);
        local.addEventListener('ended', resetWave);
        local.addEventListener('loadedmetadata', syncClock);
        local.addEventListener('timeupdate', () => { syncClock(); sampleWave(); });
        reduced.addEventListener('change', resetWave);
        input.addEventListener('change', syncFile);
        // 静音裁剪及撤销会用 DataTransfer 替换文件，且不会再触发原生 change。
        new MutationObserver(syncFile).observe($('fileNameDisplay'), { childList: true });
        new MutationObserver(() => {
            if (section.inert) pauseLocal();
        }).observe(section, { attributes: true, attributeFilter: ['inert'] });
        watchPreview($('workshopVoicePreview'));
        window.addEventListener('pagehide', pauseLocal);
        syncFile();
    }

    window.VoiceStage = { decorateList, watchPreview, pulseWave, pauseLocal };
    document.addEventListener('DOMContentLoaded', () => {
        const ui = window.NekoUI;
        drawWave(wave);
        initScene(ui);
        initWarningTips();
        initPlayer(ui);
        const content = document.querySelector('.container-content');
        const result = $('result');
        new MutationObserver(() => {
            // 优先显示新错误。角色保存成功后仍需看到本地保存或 TTS 配置警告。
            const target = result.querySelector(':scope > .error:last-child')
                ?? result.querySelector('.voice-local-save-failed, .vllm-omni-clone-configuration-warning')
                ?? result.lastElementChild;
            if (target && target !== result.firstChild) {
                // 最多滚到提示首行，避免窄窗中多行警告的开头被裁掉。
                result.scrollTop += target.getBoundingClientRect().top - result.getBoundingClientRect().top;
            } else {
                result.scrollTop = 0;
            }
            // 单列布局中结果在按钮下方，更新时仅滚动必要距离，不转移焦点。
            if (result.hasChildNodes() && getComputedStyle(content).display === 'flex') {
                result.scrollIntoView({ block: 'nearest' });
            }
        }).observe(result, { childList: true });
        const list = $('voice-list-container');
        const closeMenu = () => list.querySelector('.voice-options:popover-open')?.hidePopover();
        content.addEventListener('scroll', closeMenu, { passive: true });
        window.addEventListener('resize', closeMenu);
        list.addEventListener('scroll', () => {
            closeMenu();
            if ('onscrollend' in list) list.classList.add('is-scrolling');
        }, { passive: true });
        list.addEventListener('scrollend', () => list.classList.remove('is-scrolling'));
    });
})();

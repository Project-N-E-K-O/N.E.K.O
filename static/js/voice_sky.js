// Shared by voice registration and owner enrollment. No microphone or playback access.
window.createVoiceSky = function createVoiceSky(isPlaying) {
    'use strict';
    const $ = id => document.getElementById(id);
    const wave = $('voice-wave');
    const svgNS = 'http://www.w3.org/2000/svg';
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    // 空闲时保留设计稿的对称轮廓。列表里的小波形仅作装饰，不代表已经加载音频。
    function drawWave(svg, index = 0) {
        const levels = svg.dataset.levels?.split(' ').map(Number);
        const count = levels ? levels.length : index ? 41 : 47;
        svg.setAttribute('stroke', 'currentColor');
        svg.setAttribute('stroke-linecap', 'round');
        for (let i = 0; i < count; i++) {
            const bar = document.createElementNS(svgNS, 'line');
            const t = i / (count - 1);
            let x = index ? 2 + 136 * t : 115 + 570 * t;
            let h;
            if (levels) {
                const offset = i - (count - 1) / 2;
                x = 400 + offset * 13.32;
                h = levels[i] * 1.11;
                bar.style.setProperty('--pulse-delay', Math.abs(offset) * 45 + 'ms');
                bar.style.setProperty('--pulse-height', '1.2');
            } else if (index) {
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
            if (!levels) bar.setAttribute('vector-effect', 'non-scaling-stroke');
            bar.setAttribute('x1', x);
            bar.setAttribute('x2', x);
            bar.setAttribute('y1', -h);
            bar.setAttribute('y2', h);
            svg.append(bar);
        }
    }

    function pulseWave() {
        // 本地播放时优先显示实际频谱。连续选择时从中心重新向两端传递。
        if (reduced.matches || document.hidden || isPlaying?.() || !wave.getClientRects().length) return;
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
            if (!event.target.matches('.container, .container-content, .voice-identity-content, .enrollment-card')) return;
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
    }

    drawWave(wave);
    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => initScene(window.NekoUI), { once: true });
    } else {
        initScene(window.NekoUI);
    }
    return { drawWave, pulseWave };
};

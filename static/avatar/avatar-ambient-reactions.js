// Local avatar accents. Only fixed cue names leave this page, never background audio.
(function () {
    'use strict';
    if (window.nekoAmbientReactions) return;

    const paths = {
        note: 'M17 3 L28 8 Q29 14 20 11 L20 22 C20 31 3 32 4 24 Q5 17 15 19 L15 5 Z',
        pair: 'M8 8 L28 3 V21 C28 28 16 30 16 23 Q16 18 24 18 V10 L12 13 V25 C12 32 0 33 0 27 Q0 22 8 22 Z',
        heart: 'M16 29 C12 25 1 18 2 10 C3 2 12 1 16 8 C20 1 29 2 30 10 C31 18 20 25 16 29 Z',
        star: 'M16 1 Q18 14 30 16 Q18 18 16 31 Q14 18 2 16 Q14 14 16 1 Z',
        bang: 'M10 4 Q16 0 22 4 L19 20 H13 Z M12 26 A4 4 0 1 0 20 26 A4 4 0 1 0 12 26 Z',
        bolt: 'M16 2 H28 L19 13 H27 L8 31 L13 19 H5 Z',
        shock: 'M5 22 L1 13 L10 15 L9 4 L18 12 L27 3 L25 16 L31 17 L24 25 L16 20 L11 29 Z'
    };
    const music = ['#ff659c', '#9561ef', '#15b9be', '#f59637'];
    const game = ['#ff744b', '#ffb20e', '#e64879', '#8766ed'];
    let lastId, started = 0, cue = null, model = null, direction = 1;
    let voice = null, voiceUrl = '', epoch = 0, nextVoice = 0, nextWarm = 0, profile = '';
    const sprites = new Set();

    function burst(manager, impact, level) {
        const anchor = manager === window.pngtuberManager ? null
            : window.avatarReactionBubble?.getActiveAvatarBubbleAnchor?.();
        const box = anchor?.bounds || manager.getModelScreenBounds?.() || manager.getStableAnchorRect?.();
        if (!box || !box.width || !box.height) return;
        const head = anchor?.headRect;
        const x = head?.centerX ?? anchor?.head?.x ?? box.left + box.width / 2;
        const y = head?.centerY ?? anchor?.head?.y ?? box.top + box.height * 0.19;
        const reach = Math.min(136, Math.max(42, head ? head.width * 0.48 : box.width * 0.24));
        const colors = impact ? game : music;
        const shapes = impact ? ['bang', 'bolt', 'shock', 'star'] : ['note', 'pair', 'star', 'heart'];
        const total = 1 + level * 2;
        for (let i = 0; i < total; i++) {
            // Fan out around the face. Fold a clipped wing onto the roomier
            // side and stagger its glyphs instead of stacking at the edge.
            let side = (i % 2 ? -1 : 1) * direction;
            const folded = Math.min(x, window.innerWidth - x) < reach + 24;
            if (folded) side = x < window.innerWidth / 2 ? 1 : -1;
            const slot = folded ? i : Math.floor(i / 2);
            const size = (i < 2 ? 30 : 21) + level * 4;
            const clamp = (v, max) => Math.max(3, Math.min(max - size - 3, v - size / 2));
            const upside = y < 120 ? 1 : -1;
            const row = [0, 1, -1, 2, -2, 3, -3][slot];
            const originX = x + side * (reach + (slot % 2 ? 20 : 0));
            const originY = y + upside * (reach * 0.28 + row * 36);
            const left = clamp(originX, window.innerWidth);
            const top = clamp(originY, window.innerHeight);
            const dx = clamp(originX + side * (42 + (slot % 2) * 24), window.innerWidth) - left;
            const dy = clamp(originY + upside * (46 + row * 14), window.innerHeight) - top;
            const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            svg.setAttribute('viewBox', '-3 -3 38 38');
            svg.setAttribute('aria-hidden', 'true');
            svg.style.cssText = 'position:fixed;pointer-events:none;z-index:1050;filter:drop-shadow(0 2px 2px #49295645);'
                + 'width:' + size + 'px;height:' + size + 'px;left:' + left + 'px;top:' + top + 'px';
            const shape = document.createElementNS(svg.namespaceURI, 'path');
            shape.setAttribute('d', paths[shapes[i % 4]]);
            shape.setAttribute('fill', colors[(i + level) % 4]);
            shape.setAttribute('stroke', 'white');
            shape.setAttribute('stroke-width', '4');
            shape.setAttribute('stroke-linejoin', 'round');
            shape.setAttribute('paint-order', 'stroke');
            svg.appendChild(shape);
            document.body.appendChild(svg);
            sprites.add(svg);
            const pose = (p, scale, turn, opacity) => ({
                transform: 'translate(' + dx * p + 'px,' + dy * p + 'px) rotate(' + side * turn + 'deg) scale(' + scale + ')',
                opacity
            });
            const anim = svg.animate([
                pose(0, 0.3, -15, 0), { ...pose(0.32, 1.2, 18, 1), offset: impact ? 0.14 : 0.25 },
                pose(0.73, 1, -6, 1), pose(1, 0.75, 20, 0)
            ], { delay: i * (impact ? 28 : 85), duration: impact ? 740 : 1370, fill: 'both' });
            anim.onfinish = anim.oncancel = () => { svg.remove(); sprites.delete(svg); };
        }
    }

    function quiet() {
        const state = window.appState;
        return state?.speakerMuted || window.appVolume?.voice?.isSilent?.() || window.NekoSettingsStore?.get?.('disableTts')
            || state?.isRecording || state?.lipSyncActive || state?.assistantSpeechActiveTurnId;
    }

    function stopVoice() {
        epoch++;
        if (voice) voice.pause();
        if (voiceUrl) URL.revokeObjectURL(voiceUrl);
        voice = null;
        voiceUrl = '';
    }

    function clearVisuals() {
        cue = model = null;
        for (const svg of sprites) svg.remove();
        sprites.clear();
    }

    function stop() {
        clearVisuals();
        stopVoice();
    }

    function identity() {
        return {
            character: window.lanlan_config?.lanlan_name,
            language: window.i18next?.language || document.documentElement.lang || 'en'
        };
    }

    async function request(path, body, timeout) {
        const security = window.nekoLocalMutationSecurity;
        for (let attempt = 0; attempt < 2; attempt++) {
            const headers = await security?.getMutationHeaders?.();
            const response = await fetch('/api/music/groove/' + path, {
                method: 'POST', headers: { 'Content-Type': 'application/json', ...headers },
                body: JSON.stringify(body), signal: AbortSignal.timeout(timeout), keepalive: path === 'context'
            });
            if (response.status !== 403 || attempt) return response;
            await security?.refreshToken?.();
        }
    }

    let listener = null, refreshAt = 0, reporting = Promise.resolve();

    // Serialize the transitions so a slow start cannot arrive after a stop.
    // Listening is independent of TTS, motion and the voice cooldown.
    function listening(active, includeSelf = false) {
        const who = active ? { ...identity(), includeSelf } : null;
        const now = performance.now();
        if (!who?.character && !listener) return;
        if (who?.character === listener?.character && who?.language === listener?.language
            && who?.includeSelf === listener?.includeSelf && now < refreshAt) return;
        const body = who?.character ? { ...who, event: 'listening' } : { ...listener, event: 'stopped' };
        listener = who?.character ? who : null;
        refreshAt = now + 8000;  // one envelope window, also catches track changes
        reporting = reporting.then(async () => {
            try {
                const response = await request('context', body, 3000);
                if (response.status === 200) return;
            } catch (_) { /* retry while listening */ }
            if (listener === who) refreshAt = performance.now() + 5000;
        });
    }

    async function warm(who, key) {
        nextWarm = performance.now() + 180000;
        try {
            const response = await request('voice', { ...who, group: 'prepare' }, 180000);
            if (response.status === 200 && (await response.json()).ready) return;
        } catch (_) { /* visual reactions work without TTS */ }
        if (key === profile) nextWarm = performance.now() + 30000;
    }

    function voiceVolume() {
        return Math.min(1, (window.appVolume?.voice?.gain?.() ?? 1) * 0.8);
    }

    async function play(scene, group, who, key) {
        const token = ++epoch;
        const requestedCue = cue;
        try {
            const response = await request('voice', { ...who, scene, group }, 500);
            if (response.status !== 200) {
                if (response.status === 204) nextWarm = 0;
                return;
            }
            const blob = await response.blob();
            if (token !== epoch || requestedCue !== cue || quiet() || document.hidden || performance.now() - started > 500
                || key !== JSON.stringify(identity())) return;
            voiceUrl = URL.createObjectURL(blob);
            voice = new Audio(voiceUrl);
            voice.volume = voiceVolume();
            voice.onended = voice.onerror = () => { if (epoch === token) stopVoice(); };
            await voice.play();
            if (epoch !== token) return;
            nextVoice = performance.now() + 26000;
            const receipt = response.headers?.get('X-Ambient-Receipt');
            if (receipt && key === JSON.stringify(identity())) {
                void request('context', { ...who, event: 'played', receipt }, 3000).catch(() => {});
            }
        } catch (_) { if (epoch === token) stopVoice(); }
    }

    function update(manager, scene, event, canReact) {
        if (!canReact || (model && model !== (manager.currentModel || manager.image))
            || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
            stop();
            if (event) lastId = event.id;
            return;
        }
        const now = performance.now();
        const who = identity(), key = JSON.stringify(who);
        if (profile !== key) { stop(); profile = key; nextWarm = 0; }
        if (quiet()) {
            if (voice) stopVoice();
        } else {
            if (who.character && now >= nextWarm) void warm(who, key);
            if (voice) voice.volume = voiceVolume();
        }
        if (!event || event.id === lastId) return;
        // A stale event from the other scene must never select a voice or pose.
        const impact = scene === 'game' && event.kind === 'impact';
        const music = scene === 'music' && (event.kind === 'notes' || event.kind === 'climax');
        if (!impact && !music) return;
        lastId = event.id;
        const level = event.level;
        clearVisuals();
        started = now;
        model = manager.currentModel || manager.image;
        direction = Math.random() < 0.5 ? -1 : 1;
        cue = { impact, level };
        burst(manager, impact, level);
        const light = event.kind === 'notes';
        if (!voice && !quiet() && who.character && now >= nextVoice && (!light || Math.random() < 0.15)
            && (light || level >= 2)) {
            const group = impact ? (level === 3 ? 'impact' : 'surprise') : light ? 'notes' : level === 3 ? 'climax' : 'rise';
            nextVoice = now + 3000;
            void play(scene, group, who, key);
        }
    }

    function moving() {
        return !!cue && performance.now() - started < (cue.impact ? 900 : 1650);
    }

    function apply(offsets) {
        if (!moving()) return;
        const t = (performance.now() - started) / (cue.impact ? 900 : 1650);
        // A sharp recoil with a damped return, or a double bounce and broad tilt.
        const pulse = cue.impact ? Math.sin(3 * Math.PI * t) * Math.exp(-4 * t) * 1.65
            : Math.sin(Math.PI * t) * (0.35 - 0.65 * Math.cos(4 * Math.PI * t));
        const scale = [0, 0.56, 1.65, 2.65][cue.level];
        const lift = pulse * scale;
        const lean = direction * (cue.impact ? pulse : Math.sin(2 * Math.PI * t)) * scale;
        offsets.ParamAngleY += lift;
        offsets.ParamAngleZ += lean * 0.75;
        offsets.ParamAngleX -= lean * 0.5;
        offsets.ParamBodyAngleY += lift * 0.85;
        offsets.ParamBodyAngleZ += lean * 0.52;
        offsets.ParamBodyAngleX += lean * 0.7;
    }

    window.nekoAmbientReactions = { update, stop, moving, apply, listening };
})();

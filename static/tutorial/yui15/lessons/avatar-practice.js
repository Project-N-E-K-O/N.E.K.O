(function () {
    'use strict';

    // Use the same animated ArtMeshes as the authored Yui performance (week/rig).
    // Their coordinates are in PIXI screen units, not page pixels.
    function target(t, feeding) {
        const manager = window.live2dManager;
        const model = manager?.currentModel;
        const view = manager?.pixi_app?.view;
        const screen = manager?.pixi_app?.renderer?.screen;
        if (!view || !model || model.destroyed || !view.isConnected ||
            model.visible === false || model.renderable === false || model.worldAlpha <= 0.1 ||
            (t.anchor !== view && !t.anchor?.contains(view)) ||
            !(manager.modelName === 'yui-lolita' || manager.modelRootPath === '/static/yui-lolita'
            || manager._lastLoadedModelPath?.includes('/static/yui-lolita/yui-lolita.model3.json'))) return null;
        try {
            const rect = view.getBoundingClientRect();
            if (!(rect.width && rect.height && screen?.width && screen.height)) return null;
            const mesh = model.internalModel;
            function point(id, top = false) {
                const b = mesh.getDrawableBounds('ArtMesh' + id);
                const local = mesh.localTransform.apply({ x: b.x + b.width / 2, y: b.y + (top ? 0 : b.height / 2) });
                const p = model.worldTransform.apply(local);
                return { x: rect.left + p.x * rect.width / screen.width,
                    y: rect.top + p.y * rect.height / screen.height };
            }
            const left = point(195), right = point(217);
            const span = Math.hypot(left.x - right.x, left.y - right.y);
            if (!Number.isFinite(span) || span < 4) return null;
            let { x, y } = point(230);
            if (!feeding) {
                const earL = point(169, true), earR = point(172, true);
                x = (left.x + right.x + earL.x + earR.x) / 4;
                y = (left.y + right.y + earL.y + earR.y) / 4;
            }
            if (!(x >= Math.max(0, rect.left) && y >= Math.max(0, rect.top)
                && x < Math.min(window.innerWidth, rect.right) && y < Math.min(window.innerHeight, rect.bottom))) return null;
            return { x, y, span, radius: Math.max(25, Math.min(feeding ? 75 : 116, span * (feeding ? 0.48 : 0.85))), view, model };
        } catch (_) {
            // PIXI can release a drawable between a model swap and the next frame.
            return null;
        }
    }

    function node(parent, type, name) {
        const el = document.createElement(type);
        el.className = 'yui15-d01-' + name;
        parent.append(el);
        return el;
    }

    // Only borrow the idle mouth. An unowned setMouth is rejected by the
    // manager as soon as speech starts, including silent gaps in a line.
    function candyMouth(t, model) {
        const manager = window.live2dManager;
        if (!manager?.hasActiveLipSync || !manager.setMouth) return null;
        let value = 0, previous, biteAt = null;

        function idle() {
            return window.live2dManager === manager && manager.currentModel === model &&
                !model.destroyed && !manager.hasActiveLipSync() && manager.mouthValue === value;
        }
        function release() {
            if (value && idle()) manager.setMouth(0);
            value = 0;
            previous = undefined;
            biteAt = null;
        }
        function bite(first) {
            release();
            // The first bite is part of 104's performance. Never queue a
            // bite behind speech: a late chew would no longer match the tap.
            if (!first && idle()) biteAt = window.performance.now();
        }
        function update(now, target) {
            const state = window.appState;
            if (!idle() || t.reduced || state?.lipSyncActive || state?.isPlaying || state?.isRecording ||
                state?.assistantSpeechActiveTurnId || manager._isLoadingModel || manager._isDraggingModel) {
                release();
                return;
            }
            const dt = previous == null ? 16 : Math.max(0, Math.min(now - previous, 64));
            previous = now;
            let next = value + (target - value) * (1 - Math.exp(-dt / (target > value ? 78 : 48)));
            if (biteAt !== null) {
                const elapsed = now - biteAt;
                if (elapsed < 240) {
                    const phase = Math.max(0, elapsed - 40) / 200;
                    next = .32 * Math.sin(Math.PI * phase) ** 2;
                } else biteAt = null;
            }
            if (next < .005) next = 0;
            if (Math.abs(next - value) > .001 && manager.setMouth(next) !== false) value = next;
        }
        return { update, release, bite };
    }

    // The real chat tool must already be selected. Only the local rehearsal
    // receives touches. Never pass a practice hit to a live chat interaction.
    async function playTool(t, feeding, start) {
        const { view, model } = start;
        const limit = feeding ? 3 : 2;
        const keys = feeding ? ['feed', 'eat', 'lastBite', 'drop'] : ['pet', 'againPet', 'pawDrop'];
        const stage = document.createElement('div');
        stage.className = 'yui15-d01-props';
        stage.setAttribute('aria-hidden', 'true');
        stage.classList.toggle('is-still', !!t.reduced);
        const ring = node(stage, 'span', 'ring');
        ring.classList.toggle('is-feeding', feeding);
        const icon = node(stage, 'img', 'tool');
        icon.alt = '';
        icon.hidden = true;
        const base = '/static/assets/avatar-tools/' + (feeding ? 'lollipop' : 'fist') + '/';
        icon.src = base + 'primary-pointer.png';
        const remove = t.prop(stage);
        const listeners = new AbortController();
        const sound = feeding ? new Audio('/static/sounds/avatar-tools/lollipop/bite.mp3') : null;
        const mouth = feeding ? candyMouth(t, model) : null;
        if (feeding && !t.reduced) icon.style.transitionProperty = 'height, transform';
        let count = 0, pointer = null, pressed = null, frame, reaction, error, stopped = false;
        let resting = null, recoil;

        function cleanup() {
            if (stopped) return;
            stopped = true;
            listeners.abort();
            cancelAnimationFrame(frame);
            sound?.pause();
            recoil?.cancel();
            mouth?.release();
            remove();
        }
        t.cleanup(cleanup);

        function locate() {
            const p = target(t, feeding);
            return p?.view === view && p.model === model ? p : null;
        }
        function distance(p, cursor) {
            return Math.hypot(cursor.x - p.x, cursor.y - p.y);
        }
        function near(p, cursor) {
            return p && cursor && distance(p, cursor) <= p.radius;
        }
        function refresh(now = 0) {
            if (stopped || t.signal.aborted) return;
            const p = locate();
            const close = count < limit && near(p, pointer) &&
                (!feeding || !document.elementFromPoint || document.elementFromPoint(pointer.x, pointer.y) === view);
            ring.hidden = !p || count === limit;
            icon.hidden = !p || !pointer || (count === limit && recoil?.playState !== 'running');
            if (!p) mouth?.release();
            else mouth?.update(now, close && !resting
                ? .36 + .46 * (1 - distance(p, pointer) / p.radius) : 0);
            if (p) {
                ring.style.left = p.x + 'px';
                ring.style.top = p.y + 'px';
                ring.style.width = ring.style.height = Math.min(64, p.radius * 1.5) + 'px';
                ring.classList.toggle('is-near', !!close);
                if (pointer) {
                    icon.style.left = pointer.x + 'px';
                    icon.style.top = pointer.y + 'px';
                    // Let the rim of the candy touch the lips without hiding the mouth.
                    const offered = close || recoil?.playState === 'running';
                    if (feeding) icon.style.transform = offered ? 'translate(-12%, -11%)' : '';
                    icon.style.height = Math.min(78, Math.max(40, p.span * 1.3)) * (offered ? 1 : 0.72) + 'px';
                }
            }
            frame = requestAnimationFrame(refresh);
        }

        function pulse(p) {
            if (feeding) {
                mouth?.bite(count === 1);
                // A click during a voiced line still gets immediate feedback.
                recoil?.cancel();
                if (!t.reduced) recoil = icon.animate?.([
                    { translate: '0 0' }, { translate: '-6% -13%', offset: .23 },
                    { translate: '14% 12%', offset: .62 }, { translate: '0 0' }
                ], { duration: 240, easing: 'ease-out' });
            }
            const spark = node(stage, 'span', 'spark');
            spark.style.left = p.x + 'px';
            spark.style.top = p.y + 'px';
            spark.addEventListener('animationend', () => spark.remove(), { once: true });
            if (sound && !t.muted && !window.appState?.speakerMuted) {
                const gain = Number(window.getSfxGain?.() ?? 1);
                if (gain <= 0) return;
                sound.volume = 0.35 * (Number.isFinite(gain) ? Math.min(gain, 1) : 1);
                sound.currentTime = 0;
                sound.play().catch(() => {});
            }
        }

        function handle(event) {
            if (stopped || t.signal.aborted || event.target !== view || event.isPrimary === false) return;
            if (event.type === 'pointerleave' || event.type === 'pointercancel') {
                pointer = pressed = resting = null;
                if (!feeding) icon.src = base + 'primary-pointer.png';
                return;
            }
            pointer = { x: event.clientX, y: event.clientY };
            if (event.type === 'pointermove') {
                // Compare both cursor positions to the same live mouth so idle sway
                // cannot count as an offer. Track the retreat until the user returns.
                if (resting && count < limit) {
                    const p = locate();
                    if (!p) return;
                    const from = distance(p, resting), to = distance(p, pointer);
                    if (to > p.radius) resting = { ...pointer, outside: true };
                    else if (to < from && (resting.outside || from - to >= 4)) resting = null;
                    else if (to > from) resting = pointer;
                }
                return;
            }
            if (event.button !== 0) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            if (count === limit) return;
            const p = locate();
            if (event.type === 'pointerdown') {
                pressed = near(p, pointer) ? event.pointerId : null;
                if (!feeding && pressed !== null) icon.src = base + 'secondary-pointer.png';
            } else if (event.type === 'pointerup') {
                const hit = pressed === event.pointerId && near(p, pointer);
                pressed = null;
                if (!feeding) icon.src = base + 'primary-pointer.png';
                if (feeding && hit) resting = pointer;
                if (event.pointerType === 'touch') pointer = null;
                if (!hit) {
                    t.caption(p ? keys[count] : 'noTarget');
                    return;
                }
                ++count;
                if (feeding) icon.src = base + (count === 1 ? 'secondary-pointer.png' : 'tertiary-icon.png');
                pulse(p);
                t.caption(keys[count]);
                // Start at the first actual bite or pat. Await it even if the
                // user puts the tool down while the line is still playing.
                if (count === 1) {
                    reaction = t.say(feeding ? 104 : 204, feeding ? 'nod' : 'shy')
                        .catch(err => { error = err; });
                }
            }
        }
        try {
            // PIXI registers a capture listener on the canvas at boot. Win
            // the *canvas-only* down/up before PIXI can start a native drag.
            const input = view.ownerDocument || view;
            for (const event of ['pointerdown', 'pointerup', 'pointermove', 'pointercancel', 'pointerleave', 'click']) {
                input.addEventListener(event, handle, { capture: true, signal: listeners.signal });
            }
            if (feeding) window.addEventListener?.('blur', () => {
                pointer = pressed = resting = null;
                mouth?.release();
            }, { signal: listeners.signal });
            refresh();
            await t.practice(keys[0], { action: 'drop' });
        } finally {
            cleanup();
            await reaction;
        }
        if (error) throw error;
        return count;
    }

    async function useTool(t, feeding) {
        const start = target(t, feeding);
        if (!start) {
            await t.note('noTarget');
            return 0;
        }
        const menu = await t.practice(feeding ? 'plus' : 'toolMenu', { action: 'tools' });
        if (!menu || menu.ok === false) return 0;
        await t.say(feeding ? 103 : 203, feeding ? 'bounce' : 'aside');
        const selected = await t.practice(feeding ? 'sugar' : 'paw', { action: feeding ? 'lollipop' : 'paw' });
        if (!selected || selected.ok === false) return 0;
        return await playTool(t, feeding, start);
    }

    async function reply(t, id, ideasStep) {
        const choices = ['A', 'B'].map(value => ({ id: value, text: t.label(value) }));
        const options = { messages: [{ role: 'assistant', text: t.line(id) }], choices };
        if (ideasStep) {
            const opened = await t.practice(ideasStep, { ...options, action: 'inspiration' });
            if (!opened) return null;
            if (opened.reason === 'unavailable') return await t.choice('choice', ['A', 'B']);
            if (opened.ok === false) return null;
        }
        const answer = await t.practice('choice', { ...options, action: 'choice' });
        if (answer?.reason === 'unavailable') return await t.choice('choice', ['A', 'B']);
        if (answer?.ok === false) return null;
        return answer?.choiceId;
    }

    window.Yui15AvatarPractice = { useTool, reply };
})();

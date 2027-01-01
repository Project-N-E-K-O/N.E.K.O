// The shell schedules one daily lesson. Load only that lesson, its localized
// directions and the selected voice bank. No conversation content is stored here.
(function (root) {
    'use strict';
    if (root.NekoYui15 || root !== root.top) return;
    const base = '/static/tutorial/yui15/';
    const version = new URL(document.currentScript.src, location.href).search;
    const modules = new Map();
    const languages = ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt'];
    root.Yui15Lessons = Object.create(null);
    root.Yui15Layouts = Object.create(null);
    let current = null, recording = null, muted = false;
    let dialogue, dialogueLocale;

    function language() {
        const code = String(root.i18n?.language || root.i18next?.language || document.documentElement.lang || 'en');
        if (languages.includes(code)) return code;
        if (/^zh/i.test(code)) return /tw|hant|hk/i.test(code) ? 'zh-TW' : 'zh-CN';
        return languages.find(item => code.toLowerCase().split('-')[0] === item) || 'en';
    }
    function load(name) {
        if (modules.has(name)) return modules.get(name);
        const pending = new Promise((resolve, reject) => {
            const css = name.endsWith('.css');
            const el = document.createElement(css ? 'link' : 'script');
            if (css) { el.rel = 'stylesheet'; el.href = base + name + version; }
            else el.src = base + name + version;
            const timer = setTimeout(() => fail(), 15000);
            const fail = () => {
                clearTimeout(timer);
                el.remove();
                modules.delete(name);
                reject(Error('Tutorial asset missing: ' + name));
            };
            el.onerror = fail;
            el.onload = () => { clearTimeout(timer); resolve(); };
            document.head.appendChild(el);
        });
        modules.set(name, pending);
        return pending;
    }
    // Only a live lesson needs a desktop continuation. A missing optional
    // asset cannot keep the avatar waiting for the normal 15 s load deadline.
    async function prepareAfterChat() {
        let timer;
        try {
            await Promise.race([
                Promise.all([load('after-bridge.js'), load('after-chat.js')]),
                new Promise(resolve => { timer = setTimeout(resolve, 900); })
            ]);
        } catch { /* Keep the lesson and the ordinary editor available. */ }
        finally { clearTimeout(timer); }
    }
    async function read(path, signal) {
        const controller = new AbortController();
        const abort = () => controller.abort();
        if (signal?.aborted) abort();
        else signal?.addEventListener('abort', abort, {once: true});
        const timeout = setTimeout(abort, 12000);
        try {
            const result = await fetch(base + path + version, {
                signal: controller.signal, mode: 'same-origin', credentials: 'same-origin'
            });
            if (!result.ok) throw Error('Missing lesson data');
            return await result.json();
        } finally {
            clearTimeout(timeout);
            signal?.removeEventListener('abort', abort);
        }
    }
    async function bank(lang, signal) {
        if (dialogueLocale === lang && dialogue) return dialogue;
        const lines = await read('dialogue/' + lang + '.json', signal);
        dialogue = lines;
        dialogueLocale = lang;
        return lines;
    }
    const voice = (lang, key) => '/static/assets/tutorial/yui15/' + lang + '/' + key + '.mp3' + version;
    function canceled() { return {status: 'cancelled'}; }
    // Goodbye hides the composer through the voice bridge even with no call.
    // Only the recall steps reserve the return button. Skipping recall can
    // leave the cat asleep through the transition and final card.
    function catHidesComposer(includeTransitions = false) {
        if (current?.day !== 4) return false;
        const cue = current.view?.layer.dataset;
        if (!cue) return false;
        const recall = cue.step === 'rest' || cue.step === 'kitty' || cue.line === '1-404';
        const closing = cue.step === 'outro' || (!cue.step && !cue.line);
        // A tap during 404 can advance the lesson before the avatar returns.
        // Keep the committed return until its completion or abort event.
        const returning = current.recalling === true;
        if (!recall && !(includeTransitions && (closing || returning))) return false;
        const session = root.nekoSessionControl;
        return !root.isMicStarting && !root.appState?.voiceStartPending
            && session?.isMicActive?.() === false && session.isMicRecording?.() === false
            && session.isScreenSharing?.() === false
            && (root.isNekoGoodbyeModeActive?.() === true || root.pngtuberManager?._goodbyeClicked === true
                || returning);
    }
    function forbidden() {
        return root.nekoWindowRole?.leaving || root.appState?.isSwitchingCatgirl
            || root.nekoTerminalControl?.isReadonly?.() || root.nekoTerminalControl?.isHandoverPending?.()
            || (current?.day !== 15 && (root.nekoTheaterRuntime?.isActive?.()
                || root.nekoTheaterRuntime?.blocksOrdinaryChat?.()))
            || root.appState?.isRecording || (root.appState?.voiceChatActive && !catHidesComposer(true));
    }
    function lifetime(cancel, signal) {
        root.addEventListener('pagehide', cancel, { once: true, signal });
        // Return commits before the avatar flags are cleared. The original
        // composer is restored later, before cat-return-complete.
        const run = current;
        if (run?.day === 4) {
            root.addEventListener('neko:cat-return-commit', () => {
                if (catHidesComposer(true)) run.recalling = true;
            }, { signal });
            const settled = () => { run.recalling = false; };
            root.addEventListener('neko:cat-return-complete', settled, { signal });
            root.addEventListener('neko:cat-return-abort', settled, { signal });
        }
        const id = setInterval(() => { if (forbidden()) cancel(); }, 300);
        signal.addEventListener('abort', () => clearInterval(id), { once: true });
    }
    async function prepare(run) {
        const { day, signal, lang } = run;
        const k = String(day).padStart(2, '0');
        const scripts = [load('steps.js'), load('performance.js'), load('scene.js'), load('lessons/' + k + '.js')];
        if (day < 3) scripts.push(load('lessons/avatar-practice.js'));
        scripts.push(load('framing.js'), load('actor-frame.js'), load('layouts/' + k + '.js'));
        // The live first day can hand off while the tray explanation is open.
        // A missing sofa asset should only affect the meeting, not the lesson.
        if (day === 1 && !run.replay) {
            Promise.all([load('sofa.js'), load('seat.js')]).catch(() => {});
        }
        if (day !== 3) scripts.push(load('lessons/' + (day === 2 ? '01' : k) + '.css'));
        const [copy, lines] = await Promise.all([
            read('lessons/' + k + '/' + lang + '.json', signal), bank(lang, signal), ...scripts
        ]);
        if (!root.Yui15Lessons[day] || !copy.title || !lines) throw Error('Invalid episode');
        run.bank = lines;
        run.copy = copy;
        run.voiceURL = key => voice(lang, key);
    }
    async function play(run) {
        const { day, lang, signal, runId } = run;
        if (day === 15) {
            if (!root.NekoTutorialEncounter?.playFinale) return canceled();
            return root.NekoTutorialEncounter.playFinale({signal, lang, runId, muted: run.muted});
        }
        const view = run.view = root.Yui15View.create(run);
        // Loading failures must leave the user a way out. No partial lesson is
        // promoted to completion and a retry never sends a chat message.
        while (!signal.aborted) {
            view.paint('loading', run.tr('loading'));
            try { await prepare(run); break; }
            catch (error) {
                if (signal.aborted) return canceled();
                console.warn('[Yui15] Lesson unavailable', day, error?.name);
                view.paint('unavailable', run.tr('unavailable'));
                const retry = await new Promise(resolve => {
                    signal.addEventListener('abort', () => resolve(false), { once: true });
                    view.action('later', () => resolve(false), true);
                    view.action('retry', () => resolve(true));
                });
                if (!retry) return canceled();
            }
        }
        if (signal.aborted) return canceled();
        run.framing = root.Yui15Framing?.create(run);
        const room = root.Yui15Scene?.room(signal);
        run.performance = root.Yui15Performance.create({ signal, lang });
        run.performance.setMuted(run.muted);
        const { api, intro, finish } = root.Yui15Steps.create(run);
        await intro();
        const ending = await root.Yui15Lessons[day](api);
        await api.closeChat();
        await finish();
        if (signal.aborted) return canceled();
        // The tray and sofa inherit day one's room. Crossfade to the
        // desktop only once, when their last line has actually finished.
        const toDesk = day !== 1 || run.replay;
        if (view.layer) view.layer.inert = true;
        if (toDesk) root.NekoYui15Chat?.returning?.(560);
        await Promise.allSettled([
            root.Yui15Scene?.leave?.(view.layer, 180, signal),
            toDesk && run.framing?.exit?.(560),
            toDesk && root.Yui15Scene?.leave?.(room, 560, signal)
        ]);
        if (signal.aborted) return canceled();
        if (!run.replay && (ending?.afterChat === 'text' || ending?.afterChat === 'quiet')) {
            return {status: 'completed', afterChat:ending.afterChat};
        }
        if (run.lastLine) return {status: 'completed', lastLine: run.lastLine};
        return {status: 'completed'};
    }
    async function run(day, { replay = false } = {}) {
        if (current || recording || meeting || !Number.isInteger(day) || day < 1 || day > 15 || forbidden()) return canceled();
        const controller = new AbortController();
        const { signal } = controller;
        let resolveAbort;
        const aborted = new Promise(resolve => { resolveAbort = resolve; });
        const state = current = {
            controller, signal, replay, lang: language(), day, muted, cleanups: [],
            runId: 'yui15-' + (root.crypto.randomUUID?.() || root.crypto.getRandomValues(new Uint32Array(4)).join('-')),
            tr: key => root.t('tutorial15.' + key, {day}),
            end(status, stopAuto = false) {
                if (signal.aborted) return;
                resolveAbort({status, stopAuto});
                controller.abort();
            }
        };
        lifetime(() => state.end('cancelled'), signal);
        try {
            return await Promise.race([aborted, play(state)]);
        } catch (error) {
            if (!signal.aborted && error?.name !== 'AbortError') console.warn('[Yui15] Lesson ended early', day, error?.name);
            return canceled();
        } finally {
            muted = state.muted;
            controller.abort();
            state.performance?.dispose();
            for (const fn of state.cleanups.reverse()) {
                try { fn(); } catch (error) { console.warn('[Yui15] Cleanup failed', error?.name); }
            }
            try { await root.NekoYui15Chat?.close(state.runId); }
            finally { if (current === state) current = null; }
        }
    }
    const preparedSeats = new WeakMap();
    let meeting;
    root.addEventListener('neko:yui15-seat-start', event => {
        const detail = event.detail;
        if (!detail?.signal || detail.signal.aborted) return;
        // Keep the recording, subtitle ranges and voice URL in one language
        // until this meeting ends, even if another lesson preloads a bank.
        const owner = meeting = {signal:detail.signal, ...preparedSeats.get(detail.signal)};
        preparedSeats.delete(detail.signal);
        detail.signal.addEventListener('abort', () => {
            if (meeting === owner) meeting = null;
        }, {once:true});
        // Reopening at a saved question need not start a recording.
        // The icebreaker has already awaited prepareSeat. Take the pending
        // camera synchronously, before it releases the tray's abort signal.
        const open = () => {
            if (meeting === owner && !detail.signal.aborted) return root.Yui15Seat.create(detail);
        };
        owner.ready = (async () => {
            if (!owner.lines) Object.assign(owner, await prepareSeat());
            return open();
        })().catch(() => undefined);
    });
    async function prepareSeat(locale, signal) {
        const lang = languages.includes(locale) ? locale : language();
        const [lines] = await Promise.all([bank(lang, signal), load('performance.js'), load('scene.js'),
            load('actor-frame.js'), load('sofa.js'), load('seat.js')]);
        const sheet = {lang, lines};
        if (signal && !signal.aborted) preparedSeats.set(signal, sheet);
        return sheet;
    }
    function getLine(id) {
        const lines = meeting ? meeting.lines : dialogueLocale === language() && dialogue;
        return lines?.['0-' + id] || null;
    }
    async function playSeat(id, { signal, onTime } = {}) {
        if (current || recording || signal?.aborted || forbidden() || !/^160[1-6]$/.test(String(id))) return false;
        const controller = new AbortController();
        const abort = () => controller.abort();
        const owner = meeting;
        recording = controller;
        // The next reply can take ownership in the same task, even while
        // the previous clip is still waiting for shared assets to load.
        const interrupted = new Promise(resolve => {
            controller.signal.addEventListener('abort', () => {
                if (recording === controller) recording = null;
                resolve(null);
            }, {once:true});
        });
        owner?.signal.addEventListener('abort', abort, {once:true});
        lifetime(abort, controller.signal);
        signal?.addEventListener('abort', abort, { once: true });
        let actor;
        try {
            const ready = await Promise.race([owner?.ready || prepareSeat(), interrupted]);
            if (controller.signal.aborted || (owner && owner !== meeting)) return false;
            const stage = owner ? ready : null;
            const key = '0-' + id;
            const {lang, lines} = owner || ready;
            const line = lines?.[key];
            if (!line) return false;
            actor = root.Yui15Performance.create({signal: controller.signal, lang});
            actor.setMuted(muted);
            const animate = stage?.begin(key, line, controller.signal);
            await actor.play({ key, line, src: voice(lang, key), onTime(t) {
                animate?.(t);
                onTime?.(t);
            } });
            if (!controller.signal.aborted && stage?.hold) {
                await Promise.race([stage.hold(key, controller.signal), interrupted]);
            }
            return !controller.signal.aborted;
        } catch (_) { return false; }
        finally {
            actor?.dispose();
            controller.abort();
            signal?.removeEventListener('abort', abort);
            owner?.signal.removeEventListener('abort', abort);
        }
    }
    root.NekoYui15 = Object.freeze({
        run, prepareSeat, getLine, playSeat, prepareAfterChat,
        get active() { return !!current; },
        get muted() { return current?.muted ?? muted; },
        get day() { return current?.day || null; },
        // Native ball dragging crops the whole pet window on pointer down.
        // A tutorial recall keeps the room visible until the real click.
        get holdingRecall() { return catHidesComposer(); },
        get seatActive() { return !!recording; },
        cancel() {
            current?.end('cancelled');
            if (meeting) root.dispatchEvent(new Event('neko:yui15-seat-interrupt'));
            recording?.abort();
        }
    });
})(window);

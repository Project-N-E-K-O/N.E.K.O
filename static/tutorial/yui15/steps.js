// Lesson code refers to a named step in its own localized script. Progress
// advances on actual controls or on a receipt from the window that owns them.
(function (root) {
    'use strict';
    const abortError = () => new DOMException('Lesson closed', 'AbortError');

    function create(run) {
        const { day, view, copy, signal, tr, runId, lang } = run;
        let current = null, counter = 0, reveal;
        // Only a borrowed opening bar can be handed back. Until an explicit
        // practice takes over, never cover a user's ball or a different host.
        let openingBar;
        function petPanel(previous) {
            if (openingBar === false && !previous) return;
            reveal ||= root.NekoYui15Cover?.hold(signal, previous);
        }
        const requireLive = () => { if (signal.aborted) throw abortError(); };
        function step(key) {
            const result = copy.steps[key];
            if (!Array.isArray(result) || !result[0]) throw Error('Unknown tutorial step ' + key);
            return result;
        }
        function caption(key) {
            if (signal.aborted) return;
            run.framing?.step(key);
            view.caption(key, key ? step(key) : null);
        }
        function wait(ms) {
            requireLive();
            return new Promise((resolve, reject) => {
                const deadline = view.storyTime() + ms;
                let timer;
                function end() {
                    clearTimeout(timer);
                    view.layer.removeEventListener('yui15-resume', tick);
                    reject(abortError());
                }
                function tick() {
                    if (view.paused) {
                        view.layer.addEventListener('yui15-resume', tick, {once: true});
                        return;
                    }
                    const left = deadline - view.storyTime();
                    if (left > 0) { timer = setTimeout(tick, Math.ceil(left)); return; }
                    signal.removeEventListener('abort', end);
                    resolve();
                }
                signal.addEventListener('abort', end, { once: true });
                tick();
            });
        }
        async function waitFor(check, ms = 4500) {
            const until = view.storyTime() + ms;
            do {
                requireLive();
                const result = check();
                if (result) return result;
                await wait(75);
            } while (view.storyTime() < until);
            return null;
        }
        function prompt(key, heading, detail, actions, tag) {
            requireLive();
            if (current) throw Error('Previous step is still running');
            run.framing?.step(key);
            view.paint(key, heading, detail, tag);
            const controller = new AbortController();
            current = controller;
            return new Promise((resolve, reject) => {
                const fail = () => reject(abortError());
                signal.addEventListener('abort', fail, { once: true });
                controller.signal.addEventListener('abort', () => signal.removeEventListener('abort', fail), { once: true });
                const finish = value => {
                    if (controller.signal.aborted || signal.aborted || view.paused) return;
                    resolve(value);
                };
                actions(finish, controller.signal, reject);
            }).finally(() => {
                controller.abort();
                current = null;
                if (!signal.aborted) {
                    view.point(null);
                    // Fade the intact completion card. Emptying it first would
                    // collapse it to a sliver in the first frame of the exit.
                    if (key !== 'outro') view.paint('', '', '');
                }
            });
        }
        const next = (key, heading, detail, action = 'next', tag = '') =>
            prompt(key, heading, detail, done => view.action(action, () => done(true)), tag);
        const note = key => {
            const [heading, detail] = step(key);
            return next(key, heading, detail);
        };
        async function choice(key, ids) {
            const [heading, detail] = step(key);
            if (openingBar) await closeChat();
            return prompt(key, heading, detail, done => {
                for (const id of ids) {
                    const el = view.action('choice', () => done(id), false, copy.labels[id]);
                    el.classList.add('y15-choice');
                    el.dataset.yui15Choice = id;
                }
            }, tr('choice'));
        }
        function skip(done, value) {
            return view.action('skip-step', () => done(value), true, tr('skipStep'));
        }
        // Embedded controls receive clicks as soon as they mount. Give the
        // toolbar time to move away before a page is added over its old spot.
        function frameStep(key) {
            requireLive();
            run.framing?.step(key);
            if (run.framing?.moving) return waitFor(() => !run.framing.moving, 700);
        }
        async function act(key, target, options = {}) {
            const [heading, detail] = step(key);
            // Pet controls and embedded pages are below the native chat view.
            // Wheel zoom uses the pet itself and does not open a panel.
            if (openingBar) await closeChat();
            else if (options.event !== 'wheel') petPanel();
            // The toolbar moves with the actor. Don't point to it while it
            // is crossing the screen or let a tap hit the previous position.
            const motion = frameStep(key);
            if (motion) await motion;
            const locate = typeof target === 'string' ? () => view.find(target)
                : typeof target === 'function' ? target : () => target;
            return prompt(key, heading, detail, (done, scope, fail) => {
                let timer, missingSince;
                const listen = options.event || 'click';
                function receive(event) {
                    if (scope.aborted || signal.aborted || view.paused) return;
                    const el = locate();
                    if (!el || !event.composedPath().includes(el)) return;
                    if (event.type === 'keydown' && !['Enter', ' '].includes(event.key)) return;
                    if (options.guard && !options.guard(event, el)) return;
                    if (options.block) {
                        event.preventDefault();
                        event.stopImmediatePropagation();
                    }
                    if (!options.until) done(true);
                }
                function poll() {
                    if (scope.aborted || signal.aborted) return;
                    try {
                        if (!view.paused) {
                            if (options.until?.()) return done(true);
                            const el = locate();
                            view.point(el);
                            if (view.visible(el)) {
                                if (missingSince) view.status('');
                                missingSince = 0;
                            } else {
                                missingSince ||= view.storyTime();
                                if (view.storyTime() - missingSince > (options.timeout ?? 4500)) {
                                    view.status(tr('missing'));
                                }
                            }
                        }
                        timer = setTimeout(poll, 85);
                    } catch (error) { fail(error); }
                }
                skip(done, false);
                if (!options.until || options.block) {
                    const settings = { capture: true, passive: false, signal: scope };
                    root.addEventListener(listen, receive, settings);
                    if (options.block && listen === 'click') root.addEventListener('keydown', receive, settings);
                }
                scope.addEventListener('abort', () => clearTimeout(timer), { once: true });
                poll();
            });
        }

        // The opening bar is a read-only view of the same practice session
        // as the following lesson. Do not let a late probe replace a real step.
        let pendingBar;
        const identity = () => root.appChatAvatarState?.getIdentity?.()?.uid || root.nekoWindowRole?.pinnedUid;
        function showBar() {
            requireLive();
            if (pendingBar) return pendingBar.ready;
            const chat = root.NekoYui15Chat;
            if (current || !chat?.open) return Promise.resolve(false);
            const job = pendingBar = {};
            let owner = identity();
            const active = () => pendingBar === job && !signal.aborted && chat === root.NekoYui15Chat &&
                !root.nekoWindowRole?.leaving && !root.appState?.isSwitchingCatgirl &&
                (!owner || owner === identity());
            job.ready = new Promise(resolve => {
                let timer, retry, requested = false;
                const delays = [120, 320, 600];
                function abandon() {
                    // close retires this visit synchronously, even when its
                    // native handoff ticket is still in flight.
                    requested = false;
                    try { Promise.resolve(chat.close?.(runId)).catch(() => {}); } catch { /* host left */ }
                }
                function finish(ok, closing = false) {
                    if (pendingBar !== job) return;
                    pendingBar = null;
                    clearTimeout(timer);
                    clearTimeout(retry);
                    signal.removeEventListener('abort', cancel);
                    if (!ok && requested && !closing) abandon();
                    resolve(ok);
                }
                const cancel = () => finish(false);
                job.stop = closing => finish(false, closing);
                signal.addEventListener('abort', cancel, { once: true });
                timer = setTimeout(cancel, 1800);
                async function probe() {
                    if (reveal) {
                        const release = reveal;
                        await release();
                        if (pendingBar === job && reveal === release) reveal = null;
                    }
                    if (!active()) return cancel();
                    owner ||= identity();
                    const stepId = String(++counter);
                    requested = true;
                    const result = await chat.open({ runId, stepId, action: 'view', messages: [], onlyIfExpanded: true });
                    if (!active()) return cancel();
                    if (result?.runId !== runId || result.stepId !== stepId || result.action !== 'view') return cancel();
                    if (result.ok === true) return finish(true);
                    if (result.reason !== 'unavailable' || !delays.length) return cancel();
                    abandon();
                    retry = setTimeout(start, delays.shift());
                }
                function start() { probe().catch(cancel); }
                start();
            });
            return job.ready;
        }

        async function closeChat() {
            pendingBar?.stop(true);
            const previous = await root.NekoYui15Chat?.close(runId);
            if (openingBar) openingBar = false;
            if (signal.aborted || reveal) return;
            // Between exercises the app may restore a wide, idle chat bar.
            // Give the dialogue that space until another reply is needed.
            petPanel(previous);
            if (reveal) await root.NekoYui15Cover.settled();
        }
        async function practice(key, options) {
            requireLive();
            pendingBar?.stop();
            openingBar = undefined;
            const [heading, detail] = step(key);
            if (reveal) {
                await reveal();
                reveal = null;
                requireLive();
            }
            run.escapeOwned = options.action === 'drop';
            try {
                const result = await prompt(key, heading, detail, (done, scope, fail) => {
                    skip(done, null);
                    const request = { ...options, runId, stepId: String(++counter) };
                    Promise.resolve(root.NekoYui15Chat?.open(request)).then(async receipt => {
                        if (scope.aborted) return;
                        const valid = receipt && receipt.runId === runId && receipt.stepId === request.stepId;
                        while (view.paused && !scope.aborted) await wait(100);
                        if (!scope.aborted) done(valid ? receipt : { ok: false, reason: 'unavailable' });
                    }).catch(fail);
                }, tr('practice'));
                if (!result || result.ok === false) await closeChat();
                return result;
            } finally { run.escapeOwned = false; }
        }
        async function relay(key, page, options) {
            const [title, body] = step(key);
            if (openingBar) await closeChat();
            else petPanel();
            requireLive();
            run.escapeOwned = true;
            return prompt(key, title, body, (done, scope, fail) => {
                skip(done, false);
                const details = { ...options, page, signal: scope, title, body, runId, lang, point: view.point, runSignal: signal,
                    stepId: String(++counter), skipLabel: tr('skipStep') };
                details.onCard = visible => {
                    if (!scope.aborted) view.layer.toggleAttribute('data-child-card', visible);
                };
                scope.addEventListener('abort', () => view.layer.removeAttribute('data-child-card'), {once:true});
                const guide = root.NekoYui15Relay?.wait(details);
                Promise.resolve(guide).then(async ok => {
                    while (view.paused && !scope.aborted) await wait(100);
                    if (!scope.aborted) done(ok === true);
                }).catch(fail);
            }).finally(() => { run.escapeOwned = false; });
        }
        async function settings(starKey, settingsKey) {
            const button = '.nk-quick [id$="-menu-all-settings"]';
            if (view.find('#neko-settings-window')) return true;
            if (!view.find(button) && !await act(starKey, '[id$="-btn-settings"]',
                { until: () => !!view.find(button) })) return false;
            return act(settingsKey, button);
        }
        function lineData(id) {
            const key = typeof id === 'string' && id.includes('-') ? id : (day <= 7 ? '1-' : '2-') + id;
            const line = run.bank[key];
            if (!line) throw Error('Missing recording ' + key);
            return { line, key };
        }
        let spoken = false, propReady = 0, speech = 0;
        function prop(el) {
            requireLive();
            const remove = view.prop(el);
            // Give an opening prop its first painted beat. Compositing the
            // new layers during speech can swallow the very first mouth pose.
            if (!spoken) propReady = view.storyTime() + 260;
            return remove;
        }
        async function say(id, pose, onTime) {
            requireLive();
            if (!spoken && propReady) {
                const remaining = propReady - view.storyTime();
                if (remaining > 0) await wait(remaining);
            }
            spoken = true;
            const { line, key } = lineData(id);
            const times = line.cues.map(item => item[0]);
            const turn = ++speech;
            let last;
            const subtitle = value => {
                view.sub(value);
                root.NekoYui15Chat?.cue?.(runId, value);
            };
            const visit = seconds => {
                if (signal.aborted || turn !== speech || view.layer.dataset.line !== key) return;
                let index = 0;
                while (index < times.length - 1 && seconds >= times[index + 1]) ++index;
                const text = line.cues[index][1];
                if (text !== last) { subtitle(text); last = text; }
                onTime?.(seconds, times);
            };
            run.framing?.line(key, !!current);
            view.layer.dataset.line = key;
            try {
                visit(0);
                await run.performance.play({ key, line, src: run.voiceURL(key), pose, onTime: visit });
                requireLive();
                // Only these endings differ. A caption being painted, or a
                // save being requested, is not a completed performance.
                if (turn === speech && !run.replay && (day === 7 || day === 13)) run.lastLine = key;
            } finally {
                if (turn === speech && view.layer.dataset.line === key) {
                    delete view.layer.dataset.line;
                    subtitle('');
                }
            }
        }
        const api = {
            day, lang, signal, runId, replay: run.replay, copy,
            label: key => copy.labels[key], line: id => lineData(id).line.text,
            find: view.find, prop, caption, choice, note, wait, waitFor, frameStep, act, relay,
            say, practice, settings, showBar, closeChat,
            releaseCamera: () => run.framing?.release(waitFor),
            cleanup(fn) { requireLive(); run.cleanups.push(fn); },
            get muted() { return run.muted; },
            get reduced() { return root.matchMedia('(prefers-reduced-motion: reduce)').matches; },
            get anchor() {
                return root.live2dManager?.pixi_app?.view || view.find('#live2d-canvas,#vrm-canvas,#mmd-canvas');
            }
        };
        return {
            api,
            async intro() {
                const opening = day >= 1 && day <= 14 ? showBar() : null;
                if (!opening) petPanel();
                const start = next('intro', copy.title, copy.intro, 'start', run.replay ? tr('rewatch') : '');
                // Draw Start immediately. A fast click still waits for the
                // bounded read-only mount before line one can send its cue.
                if (!opening) return start;
                const [ok, borrowed] = await Promise.all([start, opening]);
                openingBar = borrowed;
                return ok;
            },
            finish: () => next('outro', copy.title, copy.outro, 'finish', tr('completed'))
        };
    }
    root.Yui15Steps = { create };
})(window);

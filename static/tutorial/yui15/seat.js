// Props belong to the whole first meeting, including the two turns in which
// the user is free to type. Only a playing recording owns a subtitle.
(function (root) {
    'use strict';
    const doc = root.document;
    const clamp = (x, a, b) => Math.max(a, Math.min(b, x));

    // Place the actor and the real composer before the tray hands off. The
    // meeting can also start directly when a saved question is reopened.
    const head = {x:.471, y:.334, k:1.11};
    const seat = {side:'left', x:head.x, y:.765, span:.735};
    const reply = {x:.647, y:.729};
    let prepared;

    const smooth = x => { x = clamp(x, 0, 1); return x*x*(3-2*x); };
    const rise = (t, start, duration) => smooth((t-start)/duration);
    const pulse = (t, peak, radius) => smooth(1 - Math.abs(t-peak)/radius);

    // The ear meshes move independently of the head. Project the actual left
    // tip through both the stage and the optional draw-only seated camera.
    function earTip(face) {
        const manager = root.live2dManager, model = manager?.currentModel, app = manager?.pixi_app;
        try {
            const mesh = model?.internalModel, screen = app?.renderer?.screen;
            if (mesh && !model.destroyed && screen?.width && screen.height &&
                (manager.modelName === 'yui-lolita' || manager.modelRootPath === '/static/yui-lolita' ||
                manager._lastLoadedModelPath?.includes('/static/yui-lolita/yui-lolita.model3.json'))) {
                const canvas = app.view.getBoundingClientRect();
                const shot = root.NekoLive2DPresenceMotion?.presentedView?.(model);
                const tips = [169,172].map(id => {
                    const b = mesh.getDrawableBounds('ArtMesh'+id);
                    const local = mesh.localTransform.apply({x:b.x+b.width/2,y:b.y});
                    const p = model.worldTransform.apply(local);
                    return {
                        x:canvas.left + (p.x*(shot?.scale ?? 1) + (shot?.x ?? 0))*canvas.width/screen.width,
                        y:canvas.top + (p.y*(shot?.scale ?? 1) + (shot?.y ?? 0))*canvas.height/screen.height
                    };
                });
                const point = tips[0].x < tips[1].x ? tips[0] : tips[1];
                if (Math.abs(point.x - face.left) < face.width*.52 &&
                    Math.abs(point.y - face.top) < face.height*.6) return point;
            }
        } catch (_) { /* A character change can retire the mesh between two ticks. */ }
        return {x:face.left+.15*face.width,y:face.top-.08*face.height};
    }

    function lollipop(signal, caption) {
        const image = doc.createElement('img'), shadow = doc.createElement('span');
        image.className = 'y15-seat-candy';
        image.src = '/static/assets/avatar-tools/lollipop/primary-icon.png';
        image.alt = '';
        image.draggable = false;
        shadow.className = 'y15-seat-shadow';
        shadow.setAttribute('aria-hidden','true');
        function hide() { image.hidden = shadow.hidden = true; }
        hide();
        doc.body.append(shadow,image);
        signal.addEventListener('abort', () => { image.remove(); shadow.remove(); }, {once:true});

        function blockers() {
            const boxes = [...(root.NekoYui15Chat?.obstacles?.() || [])];
            if (!caption.hidden && caption.offsetWidth) boxes.push(caption.getBoundingClientRect());
            return boxes;
        }
        function put(spot, x, y, h, angle, opacity, height = 0, obstacles = blockers()) {
            if (opacity <= 0 || !Number.isFinite(x+y+h)) return hide();
            const pad = h*(spot === 'cushion' ? .42 : .66), W = root.innerWidth, H = root.innerHeight;
            x = clamp(x,pad,W-pad);
            y = clamp(y,pad,H-pad);
            // Prefer dropping below the composer. In a narrow window make
            // room on the free side, never by moving the user's actual input.
            for (const r of obstacles) {
                if (x+pad <= r.left || x-pad >= r.right || y+pad <= r.top || y-pad >= r.bottom) continue;
                if ((spot === 'cushion' || y >= (r.top+r.bottom)/2) && r.bottom+2*pad < H) y = r.bottom+pad;
                else if (r.top >= 2*pad) y = r.top-pad;
                else if (r.left >= 2*pad) x = r.left-pad;
                else if (r.right+2*pad <= W) x = r.right+pad;
                else return hide();
            }
            image.hidden = false;
            image.dataset.spot = spot;
            image.style.opacity = String(opacity);
            image.style.height = h+'px';
            // The centre of the round candy sits at 44% of the original PNG.
            image.style.transform = 'translate3d('+(x-h*.44*186/273)+'px,'+(y-h*.44)+'px,0) rotate('+angle+'deg)';
            shadow.hidden = spot !== 'cushion';
            if (!shadow.hidden) {
                shadow.style.width = h+'px';
                shadow.style.height = h*.18+'px';
                shadow.style.opacity = String(opacity * (1 - clamp(height/h,0,.88)));
                shadow.style.transform = 'translate3d('+(x-h*.37)+'px,'+(y+height+h*.17)+'px,0)';
            }
        }

        function draw(spot, t, cue, layout, motion, fade = 1) {
            const h = clamp(root.innerHeight*.132,64,164);
            if (spot === 'cushion') {
                // An impulse at takeoff, then three parabolic flights with
                // decreasing energy. Squash the contact shadow on the apron.
                const age = motion ? t-cue : 1.1;
                const progress = rise(age,-.16,.43);
                const arc = (start, duration) => {
                    const p = clamp((age-start)/duration,0,1);
                    return 4*p*(1-p);
                };
                const run = smooth(clamp(age/.99,0,1)**.56);
                const start = layout.left+layout.seamX, dx = -layout.side*layout.scale*79;
                const floor = Math.min(root.innerHeight-h*.72,layout.top+layout.apronY);
                // Fit the whole flight below the real composer. Clipping each
                // sample independently would flatten the top of the first hop.
                const boxes = blockers();
                let span = h*.75;
                for (const r of boxes) {
                    if (r.left > start+Math.max(0,dx)+h*.66 || r.right < start+Math.min(0,dx)-h*.66 ||
                        r.bottom > floor) continue;
                    span = Math.min(span,Math.max(0,floor-r.bottom-h*.44));
                }
                const p = clamp(age/.54,0,1);
                const lift = span*((1-p)*(.45+3*p) + .26*arc(.54,.27) + .068*arc(.81,.14));
                const angle = -layout.side * (-14 - 45*run + 11*arc(.54,.27));
                put(spot,start+dx*run,floor-lift,h*(.53+.47*progress),angle,fade*progress,lift,boxes);
                return;
            }
            let b;
            try { b = root.Yui15Scene.actor(); } catch (_) { return hide(); }
            if (!b) return hide();
            const face = {left:b.left,top:b.top,width:b.right-b.left,height:b.bottom-b.top};
            if (spot === 'ear') {
                const tip = earTip(face);
                const shake = motion ? pulse(t,.22,.14)-pulse(t,.52,.14) : 0;
                const peek = motion ? rise(t,.04,Math.min(.5,cue*.55)) : 1;
                const found = motion ? rise(t,cue-.21,.38) : 1;
                const size = clamp(face.height*.61,h*.66,h*1.12);
                put(spot,tip.x-size*(.05+.22*found+.055*shake),
                    tip.y+size*(.3-.21*peek-.22*found-.12*Math.abs(shake)),size,
                    6-14*found+22*shake,peek*fade);
            } else {
                const give = motion ? rise(t,cue,.56) : 0;
                put(spot,b.right+h*(.48+.68*give),b.bottom+h*(.05+.83*give)-h*.22*Math.sin(give*Math.PI),
                    h*(.82+.29*give),18-22*give,fade);
            }
        }
        return {draw,hide};
    }

    function motionAvailable(manager) {
        const avatarId = manager?.getAvatarPerformanceAvatarIds?.()?.[0] || 'main-live2d';
        const active = root.AvatarPerformance?.getDefaultCoordinator?.()?.getActiveSession?.({
            avatarId, capability:'motion'
        });
        return !active || active.owner === 'yui15' || active.owner === 'neko-face';
    }

    function arrange() {
        const lifetime = new AbortController();
        const chat = root.NekoYui15Chat;
        let placed = false, onRelease, room;
        function hideRoom() {
            room?.controller.abort();
            room = null;
        }
        function showRoom(preview = false) {
            if (room?.image?.isConnected || lifetime.signal.aborted) return;
            hideRoom();
            room = {controller:new AbortController()};
            room.image = root.Yui15Scene.room(room.controller.signal);
            // The lesson already showed this room. Don't fade from the desktop again.
            if (preview && room.image) room.image.style.animation = 'none';
        }
        const actor = root.Yui15ActorFrame?.create({
            signal: lifetime.signal,
            onRestore(reason) {
                placed = false;
                if (!lifetime.signal.aborted) onRelease?.(reason);
            }
        });
        placed = motionAvailable(root.live2dManager) && actor?.place(head, 0) === true;
        chat?.place?.(reply);
        return {
            showRoom, hideRoom,
            get placed() { return placed; },
            get yielded() { return !!actor && !placed; },
            onRelease(fn) { onRelease = fn; },
            async exit(ms) {
                if (lifetime.signal.aborted) return;
                // A missing or retiring backdrop must not prevent the actor
                // from returning to its own bounds.
                const background = async () => room?.image &&
                    root.Yui15Scene.leave?.(room.image,ms,room.controller.signal);
                await Promise.allSettled([placed && actor?.exit?.(ms), background()]);
            },
            dispose() {
                if (lifetime.signal.aborted) return;
                onRelease = null;
                hideRoom();
                lifetime.abort();
                chat?.place?.(null);
            }
        };
    }

    function prepare(signal) {
        if (!signal || signal.aborted) return;
        prepared?.dispose();
        const shot = arrange();
        let timer;
        const closed = 'neko:day1-systray-intro-closed';
        function onClose() {
            // Only the opaque backdrop and its input region have a deadline.
            // A slow route can still start normally on the original schedule.
            timer = root.setTimeout(() => {
                if (prepared?.take === take) shot.hideRoom();
            }, 1500);
        }
        function take() {
            if (prepared?.take !== take) return;
            prepared = null;
            if (timer != null) root.clearTimeout(timer);
            root.removeEventListener(closed, onClose);
            signal.removeEventListener('abort', dispose);
            return shot;
        }
        function dispose() { take()?.dispose(); }
        prepared = {take, dispose};
        signal.addEventListener('abort', dispose, {once:true});
        if (doc.body.classList.contains('neko-day1-systray-intro-open')) {
            root.addEventListener(closed, onClose, {once:true});
            shot.showRoom(true);
        }
        return {dispose};
    }

    function create({ signal, skip, clip }) {
        if (signal.aborted) return;
        const stage = doc.createElement('section');
        stage.id = 'yui15-seat';
        const caption = doc.createElement('div');
        caption.className = 'y15-caption y15-seat-caption';
        caption.setAttribute('aria-live', 'polite');
        caption.hidden = true;
        stage.appendChild(caption);
        if (typeof skip === 'function') {
            const button = doc.createElement('button');
            button.type = 'button';
            button.className = 'nk-btn nk-btn--sm nk-btn--ghost y15-skip-corner neko-dialog';
            button.textContent = root.t('tutorial15.skip');
            button.addEventListener('click', () => skip(), {signal});
            stage.appendChild(button);
        }
        const parts = ['back','front'].map(part => {
            const layer = root.Yui15Sofa.create({part});
            layer.canvas.className = 'y15-sofa';
            layer.canvas.dataset.part = part;
            return layer;
        });
        signal.addEventListener('abort', () => {
            stage.remove();
            for (const layer of parts) {
                layer.canvas.remove();
                layer.destroy();
            }
        }, {once:true});
        const shot = prepared?.take() || arrange();
        signal.addEventListener('abort', shot.dispose, {once:true});
        shot.showRoom();
        doc.body.append(...parts.map(p => p.canvas), stage);
        const update = root.Yui15Scene.follow(caption, signal);
        const canMove = () => !root.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches &&
            root.NekoSettingsStore?.get?.('live2dPresenceEnabled') !== false;
        const motion = canMove();
        let projection, exiting, finishExit;
        const state = {sit:clip === 1604 ? 1 : 0, cushion:0, bump:0};
        const layout = {}, candy = lollipop(signal,caption);
        // One uninterrupted shot, including the silences while the user
        // answers. Do not change saved model bounds, zoom or button anchors.
        const manager = root.live2dManager, model = manager?.currentModel;
        const camera = model && motion ? root.NekoLive2DPresenceMotion?.create?.(manager, {
            seated:true,
            canPlay() {
                if (signal.aborted || shot.yielded || model !== manager.currentModel || !canMove() ||
                    manager._userIdleAnimations?.length && manager._userIdleAutoPicked !== true) return false;
                return motionAvailable(manager);
            }
        }) : null;
        signal.addEventListener('abort', () => camera?.destroy(), {once:true});
        // The head is the camera anchor, the seat is fixed to the room.
        // A brief dip puts the weight on the cushion just before it springs.
        let inFrame = 0, resting = 0, elapsed = .67;
        function frame(approach = 0, listen = 0) {
            if (!camera) return;
            const side = state.side === 'right' ? 1 : -1;
            projection = {
                near: inFrame * (.71 + .20 * smooth(state.sit) + .09 * approach),
                side: side * inFrame * (-.22 - .32*listen),
                bob: inFrame * clamp(resting - .12*listen,-1,1)
            };
            return camera.apply(projection);
        }
        function draw() {
            root.Yui15Sofa.layout(state,layout);
            for (const part of parts) part.draw(state);
        }
        // The fixed shot is registered to the resting seat, independent of
        // head movement, the camera push-in, and both cushion compressions.
        function position() {
            if (signal.aborted || exiting) return;
            const w = root.innerWidth, h = root.innerHeight;
            let placement;
            if (shot.placed) {
                placement = root.Yui15Sofa.fit(w, h, seat);
            } else {
                // A manually moved or unavailable model keeps its own framing.
                const actor = root.Yui15Scene.actor();
                const x = actor ? (actor.left + actor.right) / 2 : w * .76;
                const width = Math.round(Math.min(w * .78, h * 1.39, w - 12));
                const side = x >= w / 2 ? 'right' : 'left';
                const {seatX} = root.Yui15Sofa.layout({width, side});
                const left = Math.round(clamp(x - seatX, -width * .18, w - width * .82));
                placement = {side, width, left, top:Math.round(h - width * .51)};
            }
            const {side, width, left, top} = placement;
            layout.left = left;
            layout.top = top;
            state.side = side;
            state.width = width;
            state.dpr = Math.min(root.devicePixelRatio || 1, 2);
            for (const {canvas} of parts) canvas.style.transform = 'translate(' + left + 'px,' + top + 'px)';
            draw();
        }
        shot.onRelease(reason => {
            if (exiting) {
                if (reason !== 'restore') finishExit?.();
                return;
            }
            camera?.destroy();
            position();
        });
        position();
        if (clip === 1604) {
            // A saved second question is already seated and has no audio
            // tick until the user replies. Hold the same shot as its ending.
            inFrame = 1;
            resting = .46;
            frame();
        }
        root.addEventListener('resize', position, {signal});
        // Keep the eyes closed between dubs. The next clip (or scene abort)
        // releases this temporary facial pose before taking the next one.
        let releaseEyes, final, listenFrame, waitingForSpot = false;
        function openEyes() {
            waitingForSpot = false;
            releaseEyes?.();
            releaseEyes = null;
        }
        function waitForHide(peek) {
            openEyes();
            waitingForSpot = peek;
            releaseEyes = root.Yui15Performance?.holdCandy?.(signal, peek);
        }
        if (clip === 1604) waitForHide(true);

        // Custom hiding places belong to the live conversation. Give its
        // speaker the eyes and mouth immediately. Only the seated view moves.
        function stopListening() {
            if (listenFrame != null) root.cancelAnimationFrame(listenFrame);
            listenFrame = null;
        }
        signal.addEventListener('abort',stopListening,{once:true});
        root.addEventListener('neko:yui15-seat-response', event => {
            if (signal.aborted || exiting || !waitingForSpot || event.detail?.signal !== signal) return;
            openEyes();
            if (!camera || shot.yielded) return;
            const start = root.performance.now();
            function listen(now) {
                if (signal.aborted || listenFrame == null) return;
                listenFrame = null;
                const t = (now-start)/1000;
                const lean = .75*rise(t,0,.37) + .25*pulse(t,.36,.24);
                if (frame(.72*rise(t,.04,.56),lean) && t < .6) {
                    listenFrame = root.requestAnimationFrame(listen);
                }
            }
            listenFrame = root.requestAnimationFrame(listen);
        }, {signal});

        function begin(key, line, lineSignal) {
            if (signal.aborted || exiting || lineSignal.aborted) return;
            stopListening();
            openEyes();
            final = null;
            candy.hide();
            let last = -1;
            const entered = key === '0-1601' ? 0 : elapsed;
            const second = line.cues[1]?.[0] ?? line.duration*.5;
            const jump = line.cues[2]?.[0] ?? second;
            const lean = line.cues[2]?.[0] ?? second + .38*(line.duration-second);
            const cushion = key === '0-1605', ear = key === '0-1606';
            // Continue the opening push if the user answers before it settles.
            const sitStart = Math.min(line.duration*.32, Math.max(.24,.67-entered));

            function paint(t, visible) {
                const age = t-jump;
                const spring = motion && cushion ? pulse(age,.16,.225) : 0;
                const land = motion && cushion ? pulse(age,.5,.13) : 0;
                const approach = motion && ear ? rise(t,lean-.15,.55) : 0;
                elapsed = Math.min(.67,entered+t);
                inFrame = visible*smooth(elapsed/.67);
                state.sit = key === '0-1601' ? 0 : motion && (key === '0-1602' || key === '0-1603')
                    ? clamp((t-sitStart)/Math.min(.64,line.duration*.68),0,1) : 1;
                // The first small bulge prompts the question. Only the second
                // lift and takeoff wait for the dubbed line's surprise cue.
                state.bump = motion && cushion ?
                    (.52*rise(t,.06,.46)+.48*rise(age,-.68,.46))*(1-rise(age,.16,.36)) : 0;
                state.cushion = motion && cushion ? clamp((age-.375)/.52,0,1) : 0;
                resting = -.54 + smooth(state.sit) - .23*state.bump - 1.14*spring + .41*land - .08*approach;
                frame(approach);
                draw();
                if (key === '0-1601') {
                    const show = motion ? rise(t,0,.19)*rise(line.duration-t,0,.18) : 1;
                    candy.draw('offer',t,Math.min(second,line.duration*.66),layout,motion,show);
                } else if (cushion || ear) {
                    candy.draw(cushion ? 'cushion' : 'ear',t,cushion ? jump : second,layout,motion,visible);
                }
            }
            if (cushion || ear) final = {key, lineSignal, paint, end:line.duration};
            lineSignal.addEventListener('abort', () => {
                candy.hide();
                caption.hidden = true;
                caption.textContent = '';
                update();
                if (!signal.aborted && !exiting && ['0-1602','0-1603','0-1604'].includes(key)) waitForHide(key === '0-1604');
            }, {once:true});
            return t => {
                if (signal.aborted || exiting || lineSignal.aborted) return;
                const cues = line.cues;
                let i = 0;
                while (i + 1 < cues.length && t >= cues[i+1][0]) i++;
                if (last !== i) {
                    last = i;
                    caption.textContent = cues[i][1];
                    caption.hidden = false;
                    update();
                }
                paint(t,1);
            };
        }

        // Both finds are terminal. Hold the revealed candy across the last
        // syllable, then withdraw together. A skip never waits out this beat.
        function hold(key, lineSignal) {
            if (signal.aborted || lineSignal.aborted || final?.key !== key || final.lineSignal !== lineSignal) return;
            const {paint,end} = final;
            final = null;
            return new Promise(resolve => {
                const start = root.performance.now();
                let request, deadline;
                function finish() {
                    root.clearTimeout(deadline);
                    root.cancelAnimationFrame(request);
                    signal.removeEventListener('abort',finish);
                    lineSignal.removeEventListener('abort',finish);
                    if (!signal.aborted && !lineSignal.aborted) {
                        inFrame = 0;
                        frame();
                        candy.hide();
                    }
                    resolve();
                }
                function tick(now) {
                    const elapsed = (now-start)/1000;
                    if (elapsed >= .9 || signal.aborted || lineSignal.aborted) return finish();
                    paint(end+elapsed,1-rise(elapsed,.43,.47));
                    request = root.requestAnimationFrame(tick);
                }
                signal.addEventListener('abort',finish,{once:true});
                lineSignal.addEventListener('abort',finish,{once:true});
                deadline = root.setTimeout(finish,900);
                if (motion) request = root.requestAnimationFrame(tick);
            });
        }
        // The recording has already released its props. A live answer can
        // still have its own close-up. Ease that projection out early so the
        // returning PIXI stage isn't magnified at the far end of its travel.
        function exit(duration = 560) {
            if (exiting) return exiting;
            if (signal.aborted) return Promise.resolve();
            let done, request, deadline;
            exiting = new Promise(resolve => { done = resolve; });
            stopListening();
            openEyes();
            const from = projection;
            const ms = motion && canMove() && Number.isFinite(duration) ? Math.max(0,duration) : 0;
            const start = root.performance.now();
            function finish() {
                if (!finishExit) return;
                finishExit = null;
                root.clearTimeout(deadline);
                root.cancelAnimationFrame(request);
                signal.removeEventListener('abort',finish);
                if (!signal.aborted) {
                    camera?.destroy();
                    for (const {canvas} of parts) canvas.style.opacity = '0';
                    shot.dispose();
                }
                done();
            }
            finishExit = finish;
            signal.addEventListener('abort',finish,{once:true});
            if (!ms) {
                finish();
                return exiting;
            }
            // Hold the two sofa layers at their last common location. Never
            // refit them to the restored actor, even on the last frame.
            const fade = new Promise(resolve => {
                function tick(now) {
                    if (!finishExit) return;
                    if (signal.aborted || !canMove()) return finish();
                    const p = Math.max(0,(now-start)/ms);
                    const opacity = String(1-smooth(p));
                    for (const {canvas} of parts) canvas.style.opacity = opacity;
                    if (from?.near && !released) {
                        const amount = 1-smooth(p/.65);
                        camera.apply({near:amount*from.near,side:amount*from.side,bob:amount*from.bob});
                        released = !amount;
                    }
                    if (p >= 1) resolve();
                    else request = root.requestAnimationFrame(tick);
                }
                let released = false;
                request = root.requestAnimationFrame(tick);
            });
            deadline = root.setTimeout(finish,ms+160);
            Promise.allSettled([fade, shot.exit(ms)]).then(finish);
            return exiting;
        }
        root.addEventListener('neko:yui15-seat-exit', ({detail}) => {
            if (!signal.aborted && detail?.signal === signal && typeof detail.waitUntil === 'function') {
                detail.waitUntil(exit());
            }
        }, {signal});
        return {begin, hold, exit};
    }
    root.Yui15Seat = Object.freeze({prepare, create});
})(window);

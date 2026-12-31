// Play one prepared line on the desktop actor. No chat events, live speech
// queue, persistent avatar transforms or changes to the character's mood.
(function (window) {
    'use strict';

    const clamp = n => Math.max(0, Math.min(1, n));
    const smooth = n => { const x = clamp(n); return x * x * (3 - 2 * x); };
    const rise = (t, a, b) => smooth((t - a) / (b - a));
    const pulse = (t, at, width) => 1 - smooth(Math.abs(t - at) / width);
    const variants = { ask: 'a', listen: 'b', shy: 'c', lean: 'c', A: 'a', B: 'b', C: 'c' };
    const day13 = {
        '2-1301': [0, .977, 2.617, 4.15],
        '2-1302': [0, 3.477, 5.38],
        '2-1303': [0, 2.597, 3.827, 4.607, 5.667, 6.66],
        '2-1304': [0, 1.725],
        '2-1305': [0, .845]
    };

    // Retarget only the actor clock to the recorded phrases. In particular
    // the countdown follows each language's spoken numbers, not a timer.
    function score(key, line) {
        const ref = day13[key];
        if (!ref) return t => t;
        const times = (line.cues || []).map(c => c[0]).concat(line.duration);
        if (times.length !== ref.length || times[0] !== 0 ||
            times.some((x, i) => !Number.isFinite(x) || (i && x <= times[i - 1]))) {
            return t => t * ref.at(-1) / line.duration;
        }
        return t => {
            let i = 1;
            while (i < times.length - 1 && t > times[i]) ++i;
            return ref[i - 1] + (ref[i] - ref[i - 1]) * (t - times[i - 1]) / (times[i] - times[i - 1]);
        };
    }

    function poseAt(key, pose, t, duration, mood) {
        const v = day13[key] ? null : variants[pose];
        const variant = key === '2-1302' ? 'c' : v;
        const elapsed = key === '2-1302' ? (t - 2.69) * 3.28 / (5.38 - 2.69) :
            t * Math.max(1, 3.3 / duration);
        const base = variant && window.NekoPresence.sample(variant, elapsed, 1, true,
            pose === 'lean' ? 'soft' : 'bashful');
        const beat = base || {
            look: rise(t, 0, .12) * rise(duration - t, 0, .18), gaze: .6,
            gx: 0, gy: 0, headX: 0, headY: 0, tilt: 0, blink: 0,
            soft: .4, smile: mood === 'happy' ? .64 : .23, flush: 0
        };
        if (base) beat.bodyY = -.38 * beat.look;
        if (key === '2-1301') {
            const startle = pulse(t, .22, .36), shy = rise(t, .77, 1.52);
            beat.bodyY = .60 * startle;
            beat.gaze = rise(t, 2, 2.36);
            beat.gy = -.46 * shy;
            beat.headY = 9 * startle - 6 * shy;
            beat.tilt = -7 * shy;
            beat.flush = .85 * rise(t, .8, 2.71);
        } else if (key === '2-1302') {
            if (!base) {
                beat.headY = -3; beat.tilt = -5; beat.gaze = rise(t, 1.66, 1.95);
                beat.gx = -.38; beat.smile = .56;
            }
        } else if (key === '2-1303') {
            const finish = 5.667;
            const count = day13[key].slice(1, 4).reduce((n, at) => n + pulse(t, at, .25), 0);
            const jump = pulse(t, finish + .08, .33);
            beat.gx = -.39; beat.gaze = 1 - rise(t, 1.94, 2.32) * rise(finish - t, .12, .40);
            beat.smile = .78; beat.flush = .42;
            beat.bodyY = .28 * count + .86 * jump; beat.headY = -7 * count + 8 * jump;
            beat.blink = .89 * rise(t, finish - .13, finish + .18) * rise(finish - t, -.8, -.44);
            beat.wink = pulse(t, finish + .80, .22);
        } else if (key === '2-1304' || key === '2-1305') {
            const seconds = key === '2-1305';
            beat.gaze = seconds ? .88 : .12; beat.gx = -.48;
            beat.gy = -.20; beat.headY = -3; beat.tilt = seconds ? -7 : -4;
            beat.flush = .44; beat.soft = .70;
        } else if (!v) {
            const bob = pulse(t, .23, .23) - .4 * pulse(t, .49, .22);
            switch (pose) {
            case 'bounce': beat.bodyY = .8 * bob; beat.headY = 9 * bob; break;
            case 'aside': beat.bodyX = .7; beat.headX = 16; beat.tilt = -10; beat.gx = -.26; break;
            case 'giggle': beat.bodyY = .3 * Math.sin(t * 14); beat.smile = .96; beat.blink = pulse(t, .4, .27); break;
            case 'peek': beat.tilt = -11; beat.headX = -13; beat.gaze = rise(t, .35, .56); beat.gx = -.5; break;
            case 'surprise': beat.headY = 13 * bob; beat.brow = .63; beat.soft = -.32; break;
            case 'blush': beat.flush = .87 * rise(t, .08, .62); beat.tilt = -6; beat.gy = -.35; beat.gaze = .2; break;
            case 'nod': beat.headY = -14 * bob; break;
            case 'shake': beat.headX = 15 * Math.sin(t * 12) * rise(.95 - t, 0, .3); break;
            default: return null;
            }
        }
        return beat;
    }


    // The feeding and mouse targets are the live model. Move the actor's
    // joints only, so the tutorial and PIXI keep the same pointer coordinates.
    function firstDays(key, t, duration, beat) {
        if (key === '1-103') {
            // She has spotted the lollipop. Its approach, not the last
            // vowel of this line, is what makes her open her mouth.
            const spot = pulse(t, .25, .26);
            const pick = pulse(t, duration * .64, .26);
            beat.brow = .56 * spot;
            beat.gaze = 1 - rise(t, .12, .34) * rise(duration - t, .24, .65);
            beat.gx = -.78; beat.gy = -.42;
            beat.headX = -8 * (1 - beat.gaze);
            beat.tilt = -6 * spot + 7 * pick;
            beat.headY = 10 * spot - 7 * pick;
            beat.smile = .72 + .22 * pick;
            beat.bodyY = .7 * spot + .3 * pick;
        } else if (key === '1-104' && t < .46) {
            const bite = pulse(t, .12, .16), relish = pulse(t, .31, .15);
            beat.headY = -12 * bite + 4 * relish;
            beat.blink = .92 * bite + .46 * relish;
            beat.smile = .92; beat.flush = .32 * relish;
        } else if (key === '1-109') {
            // She hears her name. The ears turn first, then her eyes meet ours.
            const u = t / duration, perk = pulse(u, .15, .15);
            const smile = rise(u, .17, .5) * rise(1 - u, .03, .25);
            beat.ears = .72 * perk + .28 * pulse(u, .37, .14);
            beat.earSide = .48 * pulse(u, .21, .21);
            beat.brow = .48 * perk;
            beat.gaze = rise(u, 0, .19);
            beat.headY = 10 * perk - 4 * pulse(u, .46, .18);
            beat.tilt = -9 * smile;
            beat.flush = .34 * smile;
            beat.smile = .52 + .44 * smile;
        } else if (key === '1-204' && t < 1.1) {
            const rub = Math.sin(t * 8) * rise(1.1 - t, 0, .46);
            beat.tilt = 14 * rub; beat.headX = 10 * rub;
            beat.headY = -4 + 12 * rise(t, .54, .92);
            beat.smile = .91; beat.blink = .88 * rise(.8 - t, .05, .27);
        }
    }


    // Each language supplies the same phrase boundaries. The head follows the
    // voice, while seat.js projects the cushion and the candy on its own layer.
    function closedEyes() {
        return {look:1, blink:1, soft:.64, smile:.54, flush:.21, gaze:1, gx:0, gy:0,
            headX:0, headY:-4, tilt:-4, ears:-.12, corner:.28};
    }

    function seatBeat(key, t, line) {
        const {duration, cues} = line;
        const second = cues?.[1]?.[0] ?? duration * .5;
        const third = cues?.[2]?.[0] ?? second + (duration - second) * .38;
        const v = t - second;
        const beat = closedEyes();
        if (key === '0-1601') {
            const reveal = rise(t, .02, .28) * rise(second - t, -.06, .4);
            const you = pulse(v, .12, .26), me = pulse(t, third + .08, .29);
            beat.look = rise(t, 0, .12) * rise(duration - t, 0, .3);
            beat.headX = 14 * reveal; beat.headY = -7 * reveal - 9 * you + 9 * me;
            beat.gaze = 1 - reveal; beat.gx = .78; beat.gy = -.38;
            beat.tilt = 8 * reveal - 9 * you + 6 * me; beat.brow = .54 * reveal;
            beat.blink = 0; beat.wink = pulse(t, third + .12, .18);
            beat.ears = .32 * (reveal + me); beat.smile = .72; beat.corner = .83;
        } else if (key === '0-1602') {
            const shut = rise(t, .04, Math.min(.39, duration * .31));
            const squeeze = pulse(t, Math.min(.44, duration * .43), .22);
            beat.look = rise(t, 0, .09); beat.blink = shut;
            beat.headY = -4 * shut - 12 * squeeze; beat.tilt = -4 * shut;
            beat.ears = .32 - .44 * shut - .39 * squeeze;
            beat.brow = -.55 * squeeze; beat.smile += .44 * squeeze;
        } else if (key === '0-1603') {
            // The first cue contains both "one" and "two".
            const one = pulse(t, second * .13, Math.min(.23, second * .19));
            const two = pulse(t, second * .59, Math.min(.24, second * .20));
            const half = pulse(v, .18, .28), three = pulse(t, third + .09, .24);
            beat.headY += -9 * one - 10 * two - 6 * half - 12 * three;
            beat.tilt += 8 * (one - two) + 14 * half + 5 * three;
            beat.ears += .46 * (one + two) + .22 * half + .69 * three;
            beat.earSide = .34 * (two - one) + .45 * half;
            beat.smile += .35 * half; beat.corner += .44 * half;
        } else if (key === '0-1604') {
            const ask = rise(t, 0, duration * .46);
            beat.headY += 8 * ask; beat.tilt += 12 * ask;
            beat.brow = .17 * ask; beat.ears += .44 * ask;
        } else if (key === '0-1605') {
            const down = rise(t, 0, Math.min(.55, second * .42)) * rise(-v, -.08, .20);
            const spring = pulse(v, .16, .24), tuck = pulse(v, .56, .28);
            const shy = rise(v, .42, Math.min(1.04, duration - second));
            beat.look = rise(duration - t, 0, .4);
            beat.blink = 1 - rise(t, .05, .23) + .94 * tuck;
            beat.headX = -16 * down + 8 * shy; beat.headY += -18 * down + 23 * spring - 6 * shy;
            beat.tilt += -9 * down + 14 * spring + 12 * shy;
            beat.gaze = 1 - down - .68 * shy; beat.gx = -.72 * down + .62 * shy; beat.gy = -.95;
            beat.brow = .62 * spring - .42 * shy; beat.ears += .84 * spring - .47 * shy;
            beat.soft = .4 - 1.2 * spring; beat.purse = shy; beat.corner = -.66 * shy;
            beat.smile = .16 + .18 * shy; beat.flush += .74 * shy;
        } else if (key === '0-1606') {
            const twitch = pulse(t, .22, .14) + pulse(t, .52, .14);
            const up = rise(t, .12, .55) * rise(third - t, -.22, .24);
            const found = pulse(v, .1, .29), grin = rise(t, third - .1, third + .42);
            beat.look = rise(duration - t, 0, .4);
            beat.blink = 1 - rise(t, .04, .24);
            beat.gaze = 1 - up; beat.gx = -.96; beat.gy = .98;
            beat.headX = -13 * up; beat.headY += 14 * up + 11 * found + 5 * grin;
            beat.tilt += -9 * up + 5 * twitch + 15 * grin;
            beat.ears += .51 * found - .32 * twitch; beat.earSide = -.45 * twitch;
            beat.brow = .55 * found; beat.soft = .45 - 1.1 * found + .4 * grin;
            beat.smile = .14 + .81 * grin; beat.corner = .91 * grin; beat.flush += .26 * grin;
        }
        return beat;
    }

    function peeking(t, since) {
        const beat = closedEyes();
        const peek = rise(since, .10, .40) * rise(-since, -.82, -.67);
        const caught = pulse(since, .91, .20);
        beat.blink = 1 - .38 * peek;
        beat.wink = 1;
        beat.gaze = 1 - peek; beat.gx = .61; beat.gy = -.45;
        beat.brow = .17 + .32 * peek - .71 * caught;
        beat.ears += .44 - .57 * caught; beat.earSide = .34 * peek;
        beat.smile += .33 * caught; beat.flush += .38 * pulse(since, 1.08, .55);
        beat.headY += 8 + 3 * peek - 11 * caught + .9 * Math.sin(t * 2.2);
        beat.tilt += 12 + 7 * peek - 6 * caught;
        return beat;
    }

    const shots = new Set(['1-101', '1-109', '2-1302', '2-1303']);

    // All four edges of a shot are bounded by this recording, including the
    // shortest dubs. The countdown uses the phrase clock; the close-up holds
    // over the second phrase and eases back through the last syllable.
    function lessonShot(key, line, t, scoreTime, side) {
        const remaining = line.duration - t;
        const drift = (x, a, b, c, d) => rise(x, a, b) * rise(d - x, 0, d - c);
        if (key === '2-1302') {
            const phrase = line.cues?.[1]?.[0] ?? line.duration * .65;
            const back = rise(remaining, .055, Math.min(.84, (line.duration - phrase) * .52));
            const lean = rise(t, phrase - .84, phrase + .08) * back;
            return {
                near: lean * (.92 + .08 * pulse(t, phrase + .12, .30)),
                side: side * .34 * lean,
                bob: back * (.19 * pulse(t, phrase + .38, .38) - .16 * pulse(t, phrase + .03, .29))
            };
        }
        if (key === '2-1303') {
            const count = day13[key].slice(1, 4).reduce((sum, at) =>
                sum + .18 * pulse(scoreTime, at + .04, .18) - .21 * pulse(scoreTime, at - .12, .14), 0);
            const jump = pulse(scoreTime, 5.78, .30);
            return {
                near: .28 * jump,
                bob: count + .34 * pulse(scoreTime, 5.44, .17) - jump
                    + .43 * pulse(scoreTime, 6.11, .19) - .13 * pulse(scoreTime, 6.34, .16)
            };
        }
        if (key === '1-109') {
            const u = t / line.duration;
            const answer = drift(u, .01, .32, .52, .94);
            return {near: .52 * answer, side: side * .16 * answer,
                bob: -.29 * pulse(u, .21, .19) + .11 * pulse(u, .43, .17)};
        }
        const u = t / line.duration, greet = drift(u, .035, .34, .56, .95);
        return {near: .36 * greet, side: side * .18 * greet, bob: -.46 * pulse(u, .22, .19) + .18 * pulse(u, .41, .17)};
    }

    function speechFrame(line) {
        const frames = line.frames || [], fps = line.fps || 60;
        const energy = i => frames[i]?.[0] || 0;
        const levels = frames.map(f => f[0]).filter(v => v > .01).sort((a, b) => a - b);
        const scale = Math.max(.065, Math.min(.255, levels[Math.floor(levels.length * .93)] || .155));
        let previous = 0, mouth = 0;
        return t => {
            const pos = t * fps, i = Math.floor(pos);
            let env = energy(i) + (energy(i + 1) - energy(i)) * (pos - i);
            // Preserve a short onset between rendered frames without replaying old peaks.
            for (let j = Math.max(i - 3, Math.floor(previous * fps) + 1); j < i; j++) env = Math.max(env, .8 * energy(j));
            const target = .86 * clamp((env - .004) / scale) ** .68;
            mouth += (target - mouth) * (1 - Math.exp((previous - t) / (target > mouth ? .018 : .037)));
            previous = t;
            return { env, voiced: env > .011, f0: frames[Math.round(pos)]?.[1] || 0, t, mouth };
        };
    }

    function speaking() {
        const s = window.appState;
        return !!(s?.isPlaying || s?.isRecording || s?.assistantSpeechActiveTurnId);
    }

    // Loading the bundled Yui starts setEmotion('Idle') at NORMAL priority.
    // Only draw over that first unmodified idle. Never cancel its SDK operation.
    function startupIdle(manager, model) {
        const im = model?.internalModel, state = im?.motionManager?.state;
        if (im?.settings?.moc !== 'yui-lolita.moc3' || manager._actionMotionGeneration !== 1 ||
            !manager._activeActionMotionOperation || manager._userIdleAnimations?.length ||
            manager._simpleMotionActive || manager._actionMotionRequestPendingModel ||
            state?.currentGroup !== 'Idle' || state.currentPriority !== 2 || state.reservePriority) return false;
        const files = manager.emotionMapping?.motions?.Idle, motions = im.motionManager.definitions?.Idle;
        return files?.length === 4 && motions?.length === 4 && motions[state.currentIndex] &&
            files.every((file, i) => file === 'idle' + (i + 1) + '.motion3.json' && motions[i]?.File === file);
    }

    // During the gap between recordings there is no lip sync, synthetic
    // speech or second animation loop. The current Cubism frame is the clock.
    function holdCandy(signal, peek) {
        if (!signal || signal.aborted) return;
        const start = now();
        const hold = {signal, peek};
        try { return actorFor({hold}, () => now() - start); }
        catch (_) { /* An optional expression cannot block the answer. */ }
    }

    function watchFirstEdit(trigger) {
        const input = event => { if (window.isNekoFaceSeatInput?.(event)) trigger(); };
        window.document.addEventListener('input', input, true);
        let unsubscribe;
        try {
            unsubscribe = window.nekoCrossWindowBus?.subscribe('neko-face-typing', envelope => {
                if (envelope?.payload?.seat === true &&
                    ['compact-chat', 'full-chat'].includes(envelope.senderRole)) trigger();
            });
        } catch (_) { /* A quiet room gets the same peek after a short wait. */ }
        return () => {
            window.document.removeEventListener('input', input, true);
            try { if (typeof unsubscribe === 'function') unsubscribe(); }
            catch (_) { /* The renderer may have already closed its bus. */ }
        };
    }

    function actorFor({ key, line, pose, hold }, playhead, lostSpeech) {
        const manager = window.live2dManager, model = manager?.currentModel;
        const im = model?.internalModel, source = window.NekoFaceBridge?.face;
        const coordinator = window.AvatarPerformance?.getDefaultCoordinator?.();
        const seat = !!hold || /^0-160[1-6]$/.test(key);
        const capabilities = ['expression', 'motion', 'lookAt'];
        if (!im?.on || !im.off || !source || source.model !== model || !coordinator ||
            !window.NekoFace?.prototype.drawFrame || !window.NekoPresence ||
            !manager.beginLipSync || !manager.endLipSync || !manager.setMouth ||
            manager.hasActiveLipSync?.()) return null;
        const ids = manager.getAvatarPerformanceAvatarIds?.() || ['main-live2d'];
        const avatarId = ids[0];
        for (const id of ids) {
            for (const capability of capabilities) {
                const holder = coordinator.getActiveSession?.({avatarId: id, capability});
                if (holder && holder.owner !== 'neko-face') return null;
            }
        }
        const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)');
        const noPose = () => reduced?.matches || seat && window.NekoSettingsStore?.get('live2dPresenceEnabled') === false;
        function busy() {
            if (hold && (hold.signal.aborted || window.NekoYui15?.seatActive || noPose() ||
                manager.hasActiveLipSync?.() || window.appState?.voiceChatActive)) return true;
            const permitted = hold || (seat ? window.NekoYui15?.seatActive : window.isInTutorial);
            return !permitted || window.live2dManager !== manager || manager.currentModel !== model ||
                window.NekoFaceBridge?.face !== source || model.destroyed || model.internalModel !== im ||
                manager._isLoadingModel || manager._isDraggingModel || manager._currentClickEffectId ||
                (manager.hasActiveActionMotion?.(model) && !startupIdle(manager, model)) ||
                manager.hasActiveTransientExpression?.(model) ||
                window.nekoGalStage?.state?.()?.began || window.isMusicAudible?.() || speaking();
        }
        if (busy()) return null;

        const token = {}, sample = !hold && speechFrame(line), clock = !hold && score(key, line);
        const duration = !hold && clock(line.duration);
        let unwatch, peekAt = 4.5;
        const joined = playhead();
        let session, face, camera, side, blinkOwner, lips = false, closed = false;
        // The host writes its automatic blink after beforeModelUpdate, just
        // before Cubism deforms the meshes. Yield that last write to the face
        // only for frames owned by this actor, following AvatarPerformance.
        function ownBlink(active) {
            if (active) {
                if (blinkOwner || manager._avatarPerformanceEyeBlinkOwner ||
                    !face.P.eyeLOpen && !face.P.eyeROpen) return;
                blinkOwner = {model, internalModel:im, core:im.coreModel,
                    previousValue:!!manager._suspendEyeBlinkOverride};
                manager._avatarPerformanceEyeBlinkOwner = blinkOwner;
                manager._suspendEyeBlinkOverride = true;
            } else if (blinkOwner) {
                if (manager._avatarPerformanceEyeBlinkOwner === blinkOwner) {
                    if (manager.currentModel === model && !model.destroyed &&
                        model.internalModel === im && im.coreModel === blinkOwner.core) {
                        manager._suspendEyeBlinkOverride = blinkOwner.previousValue;
                    }
                    manager._avatarPerformanceEyeBlinkOwner = null;
                }
                blinkOwner = null;
            }
        }
        function close() {
            if (closed) return;
            closed = true;
            ownBlink(false);
            hold?.signal.removeEventListener('abort', close);
            unwatch?.();
            im.off('beforeModelUpdate', paint);
            model.off?.('destroy', close);
            camera?.destroy();
            face?.destroy();
            if (lips) manager.endLipSync(token);
            if (session && !session.cancelled) coordinator.release(session.id, 'line-ended');
        }
        function paint() {
            if (closed) return;
            try {
                if (busy() || session.cancelled) return close();
                const t = playhead();
                if (hold) {
                    ownBlink(true);
                    if (unwatch && t >= peekAt) {
                        unwatch();
                        unwatch = null;
                    }
                    const beat = hold.peek ? peeking(t, t - peekAt) : closedEyes();
                    window.NekoPresence.apply(face, {beat, elapsed:t});
                    return;
                }
                const frame = sample(t);
                if (manager.setMouth(frame.mouth, token) === false) { lostSpeech(); close(); return; }
                // A manually chosen looping idle still has SDK priority 1.
                // Keep that framing while its owner speaks.
                if (camera && (reduced?.matches || window.NekoSettingsStore?.get('live2dPresenceEnabled') === false ||
                    (manager._userIdleAnimations?.length && manager._userIdleAutoPicked !== true))) {
                    camera.destroy(); camera = null;
                }
                if (noPose()) { ownBlink(false); return; }
                ownBlink(true);
                face.onAudio(frame);
                face.drawFrame();
                const scoreTime = clock(t);
                const beat = seat ? seatBeat(key, t, line) : poseAt(key, pose, scoreTime, duration, line.mood);
                if (camera) {
                    const shot = lessonShot(key, line, t, scoreTime, side);
                    if (joined && shot) {
                        const blend = rise(t - joined, 0, .26);
                        for (const axis of Object.keys(shot)) shot[axis] *= blend;
                    }
                    camera.apply(shot);
                }
                if (beat) firstDays(key, t, duration, beat);
                if (beat) window.NekoPresence.apply(face, {beat, elapsed: t, voiced: frame.voiced});
            } catch (_) { close(); }
        }
        try {
            session = coordinator.acquire({avatarId, capabilities, priority: 2, owner: 'yui15', onRelease: close});
            if (!session) return null;
            if (!hold) {
                lips = manager.beginLipSync(token);
                if (!lips) { close(); return null; }
            }
            // Reuse #5286's calibrated channels, not its current mood or active utterance.
            face = new window.NekoFace(model, {
                ids: source.opts.ids, profile: source.prof, neutral: source.opts.neutral,
                drawOnly: true, getTime: playhead, preferChatGesture: () => true
            });
            if (hold) {
                hold.signal.addEventListener('abort', close, {once:true});
                if (hold.peek) unwatch = watchFirstEdit(() => { peekAt = Math.min(peekAt, playhead()); });
            }
            if (shots.has(key)) {
                const bounds = manager.getModelScreenBounds?.();
                side = (bounds?.centerX ?? model.x) < (manager.pixi_app?.renderer?.screen.width || 0) / 2 ? 1 : -1;
                camera = window.NekoLive2DPresenceMotion?.create(manager, {
                    lesson: session, canPlay: () => !closed && !busy()
                });
            }
            if (!hold) {
                const cues = line.cues?.length ? line.cues : [[0, line.text]];
                const sentences = cues.map(([start, text], i) => ({
                    start, text, end: cues[i + 1]?.[0] ?? line.duration
                }));
                face.speak({sentences}, line.mood);
            }
            im.on('beforeModelUpdate', paint);
            model.on?.('destroy', close);
            return close;
        } catch (_) {
            close();
            return null;
        }
    }

    function schedule(fn) {
        const pacing = window.nekoFramePacing;
        if (pacing?.requestPacedFrame) return pacing.requestPacedFrame(fn);
        const id = window.requestAnimationFrame(fn);
        return () => window.cancelAnimationFrame(id);
    }
    const now = () => window.performance.now() / 1000;
    const aborted = () => new DOMException('Tutorial interrupted', 'AbortError');

    function create({ signal, lang } = {}) {
        let muted = false, paused = false, disposed = false, active = null;

        function play(clip) {
            if (disposed || signal?.aborted) return Promise.reject(aborted());
            stop();
            const { src, line, onTime } = clip;
            if (!(Number.isFinite(line?.duration) && line.duration > 0)) {
                return Promise.reject(new TypeError('Invalid line duration'));
            }
            return new Promise((resolve, reject) => {
                let audio, closeActor, unsubscribe, unsubscribeSettings, cancelFrame, deadline;
                let seconds = 0, baseline, progress, generation = 0, warming;
                const voice = window.appVolume?.voice;
                const settings = window.NekoSettingsStore;
                const slot = active = {finish, volume, suspend, run};

                function volume() {
                    if (!audio) return;
                    audio.muted = muted || !!voice?.isSilent?.() || !!window.appState?.speakerMuted
                        || settings?.get?.('disableTts') === true;
                    audio.volume = clamp(voice?.gain?.() ?? 1);
                }
                function suspend() {
                    generation++;
                    cancelFrame?.();
                    cancelFrame = null;
                    window.clearTimeout(deadline);
                    audio?.pause();
                    closeActor?.();
                    closeActor = null;
                }
                function releaseAudio() {
                    if (!audio) return;
                    audio.onended = audio.onerror = null;
                    audio.pause();
                    audio.removeAttribute('src');
                    audio.load();
                    audio = null;
                }
                function finish(error) {
                    if (active !== slot) return;
                    active = null;
                    suspend();
                    unsubscribe?.();
                    unsubscribeSettings?.();
                    releaseAudio();
                    if (error) reject(error);
                    else resolve();
                }
                function silent() {
                    if (active !== slot || !audio) return;
                    releaseAudio();
                    if (seconds) baseline = now() - seconds;
                }
                function step() {
                    if (active !== slot || paused) return;
                    try {
                        const t = now();
                        if (speaking()) {
                            silent();
                            closeActor?.();
                        }
                        if (audio && audio.currentTime > seconds) progress = t;
                        if (audio && t - progress > 1.5) silent();
                        const time = audio ? audio.currentTime : t - baseline;
                        seconds = Math.min(line.duration, Math.max(seconds, time));
                        if (warming && window.NekoFaceBridge?.face) {
                            const ready = warming === window.live2dManager?.currentModel && seconds < line.duration * .6;
                            warming = null;
                            if (ready && !speaking()) attachActor();
                        }
                        onTime?.(seconds);
                        if (active !== slot || paused) return;
                        // MP3 padding can extend beyond the last cue. Keep the
                        // track intact until ended, unless the clock has stalled.
                        if (!audio && seconds >= line.duration) finish();
                        else cancelFrame = schedule(step);
                    } catch (error) { finish(error); }
                }
                function ended() {
                    if (active !== slot || paused) return;
                    seconds = line.duration;
                    try { onTime?.(seconds); finish(); } catch (error) { finish(error); }
                }
                function attachActor() {
                    try {
                        closeActor = actorFor(clip, () => seconds, silent);
                    } catch (_) { /* A missing or retiring actor still gets captions. */ }
                }
                function run() {
                    if (active !== slot || paused || cancelFrame) return;
                    const request = ++generation;
                    baseline = now() - seconds;
                    progress = now();
                    if (speaking() || window.live2dManager?.hasActiveLipSync?.()) silent();
                    // A fast first click can precede #5286 calibration. Rejoin
                    // once on the same actor and clock, without restarting speech.
                    const manager = window.live2dManager;
                    warming = !window.NekoFaceBridge?.face && startupIdle(manager, manager?.currentModel)
                        ? manager.currentModel : null;
                    if (!warming) attachActor();
                    if (audio) {
                        try {
                            Promise.resolve(audio.play()).catch(() => {
                                if (generation === request) silent();
                            });
                        } catch (_) { silent(); }
                    }
                    if (active !== slot || paused) return;
                    cancelFrame = schedule(step);
                    // A hidden window can suspend both animation frames and media callbacks.
                    deadline = window.setTimeout(ended, (line.duration - seconds + 2) * 1000);
                }
                try {
                    onTime?.(0);
                    if (active !== slot) return;
                    if (src) {
                        try {
                            const url = new URL(src, window.location.href);
                            if (url.origin === window.location.origin && ['http:', 'https:', 'blob:'].includes(url.protocol)) {
                                audio = new window.Audio();
                                audio.lang = lang || '';
                                volume();
                                unsubscribe = voice?.subscribe?.(volume);
                                unsubscribeSettings = settings?.subscribe?.(change => {
                                    if (change?.key === 'disableTts') volume();
                                });
                                audio.onended = ended;
                                audio.onerror = silent;
                                audio.src = url.href;
                            }
                        } catch (_) { silent(); }
                    }
                    run();
                } catch (error) { finish(error); }
            });
        }

        function stop() { active?.finish(aborted()); }
        function dispose() {
            if (disposed) return;
            disposed = true;
            signal?.removeEventListener('abort', dispose);
            stop();
        }
        function setMuted(value) {
            muted = !!value;
            active?.volume();
        }
        function pause() {
            if (paused) return;
            paused = true;
            active?.suspend();
        }
        function resume() {
            if (!paused) return;
            paused = false;
            active?.run();
        }

        signal?.addEventListener('abort', dispose, {once: true});
        return {play, stop, dispose, setMuted, pause, resume};
    }

    window.Yui15Performance = {create, holdCandy};
})(window);

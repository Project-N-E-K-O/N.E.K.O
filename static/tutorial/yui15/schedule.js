// Home-page controller. The renderer owns the performance and its controls.
// Progress uses the existing versioned store shared with the memory window.
(function (host) {
    'use strict';
    const progress = host.NekoSevenDayTutorialState;
    if (!progress || host.NekoYui15Schedule) return;

    const REASONS = { completed: 'complete', skipped: 'skip', cancelled: 'destroy' };
    const EVENTS = { completed: 'completed', skipped: 'skipped', cancelled: 'ended-without-completion' };
    let current = null;
    let departing = false;
    let generation = 0;

    function homeWindow() {
        return host === host.top && ['/', '/index.html'].includes(host.location.pathname)
            && !host.document.body?.dataset?.chatHostKind;
    }

    function supportsViewport() {
        // index.html stamps the pet before loading any styles. A compact chat window
        // is a separate renderer, and the pet itself may be narrower than a phone.
        return host.innerWidth > 768 || (homeWindow() && host.__NEKO_IS_ELECTRON_PET__ === true);
    }

    function allowsStartup() {
        // The profile owns one daily schedule. A character pinned to a second
        // window must not consume either its reservation or a requested replay.
        const role = host.nekoWindowRole;
        return !departing && homeWindow() && !role?.pinnedName && !role?.pinnedUid && !role?.leaving;
    }

    function eligible(manager) {
        return manager?.currentPage === 'home' && host.universalTutorialManager === manager
            && !departing && homeWindow() && !manager._isDestroyed && supportsViewport() && !host.isNekoClickGuideActive
            && !manager.isTutorialRunning && !host.isInTutorial && !host.NekoYui15?.active
            && !host.nekoTerminalControl?.isReadonly?.() && !host.nekoTerminalControl?.isHandoverPending?.()
            && !host.nekoWindowRole?.leaving && !host.appState?.isSwitchingCatgirl
            && !host.appState?.isRecording && !host.appState?.voiceChatActive
            && !host.NekoYui15?.seatActive && !host.NekoNewUserIcebreakerState?.isPeriodActive?.()
            && !host.newUserIcebreaker?.getActiveSession?.() && !host.nekoTheaterRuntime?.isActive?.()
            && !host.document.querySelector('#neko-day1-systray-intro-modal, #neko-encounter');
    }

    function ready(manager) {
        if (!manager.isI18nReady() || typeof host.NekoYui15?.run !== 'function') return false;
        // Leave avatar loading and the user's selected character entirely to the real shell.
        const live = host.live2dManager;
        if (host.lanlan_config?.model_type === 'live2d' || host.document.getElementById('live2d-floating-buttons')) {
            return !!live?.currentModel?.internalModel && !live.currentModel.destroyed
                && !manager.isLive2dModelLoadBusy() && live._isModelReadyForInteraction !== false;
        }
        return !!host.document.querySelector('#vrm-floating-buttons, #mmd-floating-buttons, #pngtuber-floating-buttons');
    }

    async function waitForHost(run) {
        const deadline = Date.now() + 60000;
        while (!run.stop && eligible(run.manager) && (!run.startup || allowsStartup())) {
            if (ready(run.manager)) {
                if (!run.replay && host.NekoYui15.prepareAfterChat) await host.NekoYui15.prepareAfterChat();
                return true;
            }
            if (Date.now() >= deadline) break;
            await run.manager.sleep(100);
        }
        return false;
    }

    function emit(name, detail) {
        host.dispatchEvent(new host.CustomEvent(name, { detail }));
    }

    function suppressFinaleInterruptions(active) {
        emit('neko:home-tutorial-features-suppressed', { active, source: 'yui15-finale' });
    }

    function open(run) {
        const { manager, day, source, replay } = run;
        run.started = true;
        run.generation = ++generation;
        if (day === 15) {
            // The theater needs ordinary chat unlocked. Pause proactive chat
            // before releasing pending, which synchronously rearms its timer.
            suppressFinaleInterruptions(true);
        } else {
            manager.isTutorialRunning = true;
            host.isInTutorial = true;
            manager.activeAvatarFloatingGuideRound = day;
        }
        manager.clearStartupGreetingRelease('yui15-start');
        emit(day === 15 ? 'neko:yui15-finale-started' : 'neko:tutorial-started',
            { page: 'home', source, day, yui15: true, replay });
    }

    function finish(run, status, afterChat) {
        const { manager, day, source, replay } = run;
        const reason = REASONS[status];
        if (day !== 15) {
            manager.isTutorialRunning = false;
            host.isInTutorial = false;
            manager.activeAvatarFloatingGuideRound = null;
        }
        const endState = {
            day, source, ended: true, outcome: reason, rawReason: reason, endedAt: Date.now(),
            completed: status === 'completed', skipped: status === 'skipped', isAngryExit: false,
        };
        const detail = { page: 'home', day, source, reason, endState, replay, yui15: true };
        if (!replay && status === 'completed' && afterChat === 'quiet') detail.quietReturn = true;
        if (!replay && status !== 'cancelled') {
            progress.markRoundOutcome(day, reason, { endState });
            host.avatarFloatingGuideEndState = endState;
            if (day === 1) manager.recordYui15FirstDayEnd();
        }
        emit('neko:avatar-floating-guide-' + reason, detail);
        emit('neko:tutorial-' + EVENTS[status], detail);
        if (day === 1 && !replay && status !== 'cancelled') {
            manager.showDay1SystrayIntroModal({ reason }, endState);
        }
    }

    function releaseReservation(run, stopAuto = false) {
        if (!run.reservedOn) return;
        progress.rollbackAutoStartReservation(run.day, {
            reservationId: run.reservationId, today: run.reservedOn, stopAuto,
        });
        run.reservedOn = '';
    }

    // The first day has its own tray handoff. The finale owns its exit.
    // Never infer a photo or countdown from a click, a draft or the DOM.
    function ending(day, line) {
        if (day === 7) return line === '1-712' ? 'photo' : line === '1-713' ? 'declined' : null;
        if (day === 13) return line === '2-1302' ? 'both' : line === '2-1303' ? 'one' : null;
        return 'default';
    }

    async function offerDayChat(run, {lastLine, afterChat}) {
        const {day, manager} = run;
        if (run.replay || run.stop || day < 2 || day > 14 || afterChat === 'quiet') return;
        const branch = ending(day, lastLine);
        if (!branch) return;
        const muted = host.NekoYui15.muted === true;
        const avatar = host.appChatAvatarState?.getIdentity?.()?.uid;
        // The runtime has closed its visit, but restoring a covered native
        // surface can finish after the ordinary startup greeting is released.
        await host.NekoYui15Cover?.settled?.();
        if (generation !== run.generation || current || !allowsStartup() || !eligible(manager)
            || host.nekoTheaterRuntime?.blocksOrdinaryChat?.()
            || (avatar && avatar !== host.appChatAvatarState?.getIdentity?.()?.uid)) return;
        const state = progress.loadState();
        if (state.lastAutoReservationId !== run.reservationId || !state.completedRounds.includes(day)) return;
        const detail = {day, branch, muted};
        if (afterChat === 'text') detail.textOnly = true;
        emit('neko:yui15-day-chat', detail);
    }

    async function play(run) {
        const { manager } = run;
        let status = 'cancelled';
        let stopAuto = false, result;
        try {
            await progress.ready();
            const state = progress.loadState();
            if (!run.replay) {
                run.day = progress.getNextAutoRound(state);
                if (!run.day) return false;
                run.replay = progress.isReplayPending(state);
            }
            const day = run.day;
            run.source = run.replay ? 'manual' : state.manualResetRound ? 'manual_reset' : 'auto';
            manager.setHomeTutorialPending(true);
            if (!await waitForHost(run) || run.stop || !eligible(manager) || (run.startup && !allowsStartup())) return false;

            const latest = progress.loadState();
            if (run.startup && (progress.getNextAutoRound(latest) !== day
                || progress.isReplayPending(latest) !== run.replay)) return false;
            if (!run.replay) {
                run.reservationId = 'yui15-' + day + '-' + Date.now() + '-' + Math.random().toString(36).slice(2);
                run.reservedOn = progress.markAutoStartReservation(day, { reservationId: run.reservationId }).lastAutoShownDate;
            } else if (run.startup) {
                // Consume just the one-shot request. A replay cannot advance or erase natural progress.
                latest.manualResetRound = null;
                latest.updatedAt = new Date().toISOString();
                progress.saveState(latest);
            }

            open(run);
            result = run.stop ? null : await host.NekoYui15.run(day, { replay: run.replay });
            // A fresh reset in another window supersedes even a late successful completion.
            if (!run.replay && progress.loadState().lastAutoReservationId !== run.reservationId) return false;
            status = run.stop || (Object.hasOwn(REASONS, result?.status) ? result.status : 'cancelled');
            stopAuto = !run.stop && !run.replay && result?.status === 'cancelled' && result.stopAuto === true;
        } catch (error) {
            console.warn('[Yui15] Unable to play tutorial:', error?.name);
            return false;
        } finally {
            try {
                if (status === 'cancelled') releaseReservation(run, stopAuto);
                if (run.started) finish(run, status, result?.afterChat);
            } finally {
                if (run.started && run.day === 15) suppressFinaleInterruptions(false);
                current = null;
                manager.dispatchStartupGreetingRelease(run.started ? 'tutorial-' + EVENTS[status] : 'no-avatar-floating-round', {
                    day: run.day || undefined, source: run.source, rawReason: REASONS[status],
                });
            }
        }
        // A failed or late chat handoff cannot change the lesson outcome.
        if (status === 'completed') void offerDayChat(run, result).catch(() => {});
        return status === 'completed';
    }

    function start(manager, day) {
        if (current || !eligible(manager)) return Promise.resolve(false);
        const run = { manager, day, startup: day == null, replay: day != null, started: false };
        current = run;
        run.done = play(run);
        return run.done;
    }

    function cancel(reason) {
        ++generation;
        const run = current;
        if (!run) return Promise.resolve(false);
        if (!run.stop) {
            run.stop = reason === 'skip' && run.started ? 'skipped' : 'cancelled';
            if (run.started) host.NekoYui15.cancel();
        }
        return run.done;
    }

    host.addEventListener('pagehide', () => {
        departing = true;
        // A closing renderer may never resume the async lesson or its finally block.
        // Drop only our own reservation before asking the real renderer to tear down.
        if (current) releaseReservation(current);
        void cancel();
    });
    host.addEventListener('pageshow', () => { departing = false; });
    host.NekoYui15Schedule = Object.freeze({
        get active() { return !!current; },
        get day() { return current?.day || null; },
        supportsViewport,
        allowsStartup,
        startup(manager) {
            if (!current && (!allowsStartup() || !eligible(manager))) {
                if (!host.isInTutorial && !manager.isTutorialRunning) manager.dispatchStartupGreetingRelease('yui15-unavailable');
                return Promise.resolve(false);
            }
            return start(manager);
        },
        replay(day) {
            return Number.isInteger(day) && progress.normalizeRound(day)
                ? start(host.universalTutorialManager, day) : Promise.resolve(false);
        },
        async requestReplay(day) {
            if (!Number.isInteger(day) || !progress.normalizeRound(day)) throw new RangeError('Invalid tutorial day');
            await progress.ready();
            progress.requestReplay(day);
            return progress.flush();
        },
        cancel,
    });
})(window);

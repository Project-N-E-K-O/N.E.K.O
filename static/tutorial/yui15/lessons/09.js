(function () {
    'use strict';

    function timetable(t) {
        const trip = t.copy.trip;
        const sheet = document.createElement('figure');
        sheet.className = 'yui15-d09-trip';
        const caption = document.createElement('figcaption');
        caption.textContent = trip.title;
        const table = document.createElement('table');
        const top = table.createTHead().insertRow();
        for (const label of trip.headings) {
            const th = document.createElement('th');
            th.scope = 'col';
            th.textContent = label;
            top.append(th);
        }
        const body = table.createTBody();
        const clock = new Intl.DateTimeFormat(t.lang, { hour: 'numeric', minute: '2-digit' });
        const times = [[9, 40], [13, 30], [18, 0]];
        trip.rows.forEach(([activity, location], i) => {
            const row = body.insertRow();
            row.insertCell().textContent = activity;
            row.insertCell().textContent = location;
            row.insertCell().textContent = clock.format(new Date(2026, 0, 15, ...times[i]));
        });
        sheet.append(caption, table);
        return sheet;
    }

    window.Yui15Lessons[9] = async function (t) {
        const manager = window.live2dManager;
        const model = manager?.currentModel;
        const desktop = window.__NEKO_DESKTOP_RUNTIME__ ||
            typeof window.electronScreen?.getCurrentDisplay === 'function';
        const available = () => desktop && model && !model.destroyed &&
            window.live2dManager === manager && manager.currentModel === model &&
            typeof manager.isLive2DPeekActive === 'function' &&
            typeof window.nekoWidgetMode?.isEnabled === 'function';
        const enabled = () => available() && window.nekoWidgetMode.isEnabled() === true;
        const peeking = () => enabled() && manager.isLive2DPeekActive() &&
            manager.getLive2DPeekHostStageInfo?.()?.phase === 'peeking';
        const edgeLocked = () => window.edgePeekLockEnabled === true ||
            window.NekoSettingsStore?.get?.('edgePeekLockEnabled') === true;
        const locked = () => manager?.isLocked === true || edgeLocked();

        async function configure() {
            if (!available() || !(await t.settings('star', 'settings'))) return false;
            if (!(await t.relay('avatar', 'settings', { target: 'avatar' }))) return false;
            const on = await t.relay('enable', 'settings', { target: 'edgePeek' });
            if (on && edgeLocked()) await t.relay('unlock', 'settings', { target: 'edgeUnlock' });
            const closed = await t.relay('close', 'settings', { target: 'close' });
            return on && closed && !!(await t.waitFor(enabled, 2200));
        }

        // A pointer release alone does not mean the avatar reached an edge.
        async function move(key, reached) {
            const hit = await t.act(key, t.anchor, { event: 'pointerup', guard: reached, until: reached });
            return hit && reached();
        }

        const sheet = timetable(t);
        const remove = t.prop(sheet);
        try {
            await t.say(904, 'ask');
            await t.say(905, 'aside');
            sheet.hidden = true;
            const ready = peeking() || await configure();
            sheet.hidden = false;
            let reached = peeking();
            if (ready && !reached && enabled() && !manager.isLocked && !window.nekoWidgetMode.isStealthEnabled?.()) {
                reached = await move('drag', peeking);
            }
            sheet.classList.add('yui15-d09-open');
            if (!reached) await t.note(available() ? 'notMoved' : 'unavailable');
            await t.say(901, 'peek');
            const answer = await t.choice('choice', ['stay', 'back']);
            if (answer === 'stay') {
                await t.say(902, 'giggle');
            } else {
                await t.say(903, 'shake');
                if (reached && peeking()) {
                    const returned = () => available() && !manager.isLive2DPeekActive();
                    if (locked() || !(await move('pull', returned))) await t.note('stillAtEdge');
                }
            }
            await t.wait(1100);
        } finally {
            remove();
        }
    };
})();

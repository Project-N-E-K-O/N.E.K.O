(function () {
    'use strict';

    async function findConsole(t) {
        const panel = '.nk-quick';
        const star = '[id$="-btn-settings"]';
        if (!t.find(panel) && !await t.act('star', star, { until: () => !!t.find(panel) })) return false;
        const go = await t.waitFor(() => t.find('.nk-quick .nk-quick__power-go'), 1400);
        if (!go) return false;

        // The quick panel also handles Enter/Space directly on keydown. The
        // lesson demonstrates the label only, without opening the console.
        const preventOpen = event => {
            if (event.key === 'Enter' || event.key === ' ') event.stopImmediatePropagation();
        };
        go.addEventListener('keydown', preventOpen, true);
        let located;
        try {
            located = await t.act('power', go, { block: true });
        } finally {
            go.removeEventListener('keydown', preventOpen, true);
        }
        if (located && t.find(panel)) await t.act('fold', star, { until: () => !t.find(panel) });
        return located;
    }

    function practicePlace(host) {
        const side = host.closest?.('#yui15-guide')?.dataset.frame;
        const width = window.innerWidth, height = window.innerHeight;
        if (!side) return { x: 72, y: Math.round(height * .35), w: 360 };
        // NekoHudView places the star 30 px inside the left edge. Centre
        // the unfolded task below its card, opposite the cup and five keys.
        const w = Math.min(360, Math.max(280, Math.round(width * .295)));
        const center = width * (side === 'right' ? .265 : .735);
        return { x: Math.round(center - w / 2 + 30), y: Math.round(height * .535), w };
    }

    function practiceHud(t) {
        if (!window.NekoHudView?.create || !window.NekoUI) return null;
        const host = document.createElement('div');
        host.className = 'yui15-d06-practice';
        host.setAttribute('role', 'region');
        host.setAttribute('aria-label', t.label('practice'));
        const remove = t.prop(host);
        let view, stopped = false, disposed = false;
        const destroy = () => {
            if (disposed) return;
            disposed = true;
            try { view?.destroy(); } finally { remove(); }
        };
        // The product renderer owns the controls. It receives one example
        // and a local callback, never the application's task store or bus.
        const sample = {
            id: 'yui15-water', kind: 'familiar', role: 'planner', who: t.label('practice'),
            title: t.label('task'), doing: t.label('line'), status: 'running',
        };
        try {
            view = window.NekoHudView.create(host, {
                storage: { load: () => practicePlace(host), save() {} },
                words: (key, vars) => key === 'panelTitle' ? t.label('practice')
                    : window.t?.('agent.taskHud.' + key, vars),
                onStop(row) {
                    if (disposed || stopped || row.id !== sample.id || t.signal.aborted) return false;
                    stopped = true;
                    view.setTasks([]);
                    return true;
                },
            });
            view.setTasks([sample], { instant: true });
        } catch {
            destroy();
            return null;
        }
        return {
            destroy,
            star: () => view.root.querySelector('.nkm-star'),
            open: () => view.isOpen() && !view.isMoving(),
            button: () => view.list.querySelector('.nkh-stop'),
            stopped: () => stopped,
        };
    }

    window.Yui15Lessons[6] = async function (t) {
        const mug = document.createElement('span');
        mug.className = 'yui15-d06-mug';
        mug.setAttribute('aria-hidden', 'true');
        const remove = t.prop(mug);
        try {
            await t.say(601, 'bounce');
            await t.say(602, 'shy');
            await t.say(603, 'peek');
            mug.hidden = true;
            await t.note(await findConsole(t) ? 'plugins' : 'withoutConsole');
            await t.say(604, 'nod');
            const hud = practiceHud(t);
            try {
                const open = hud && await t.act('sill', hud.star, { until: hud.open })
                    && await t.waitFor(hud.open, 2100);
                if (!open) hud?.destroy();
                mug.hidden = false;
                await t.say(605, 'listen');
                await t.say(606, 'surprise');
                if (open && !hud.stopped()) {
                    const clicked = await t.act('stop', hud.button, { until: hud.stopped });
                    if (clicked && hud.stopped()) await t.wait(450);
                } else if (!open) {
                    await t.note('withoutHud');
                }
            } finally {
                hud?.destroy();
            }
            await t.say(607, 'ask');
            const reply = await t.choice('choice', ['report', 'toast']);
            if (reply === 'report') {
                await t.say(613, 'bounce');
                await t.say(612, 'peek');
            } else if (reply === 'toast') {
                mug.classList.add('yui15-d06-toast');
                await t.say(610, 'giggle');
                mug.classList.add('yui15-d06-sip');
                await t.say(611, 'nod');
            }
        } finally {
            remove();
        }
    };
})();

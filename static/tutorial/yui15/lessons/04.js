(function () {
    'use strict';

    const lock = '[id$="-lock-icon"][data-nk-locked]';
    const rest = '[id$="-btn-goodbye"]';
    const recall = '[id$="-btn-return"]';
    const planet = '[id$="-btn-social"]';
    const panel = '.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel';

    async function box(t) {
        const sign = document.createElement('div');
        sign.className = 'yui15-d04-box';
        const name = document.createElement('strong');
        name.textContent = t.label('home');
        const tenant = document.createElement('b');
        tenant.textContent = t.label('kitten');
        sign.append(name, tenant);
        const remove = t.prop(sign);
        // A framed Live2D actor can actually hide the lettering. Put the box
        // above the room and below the canvas, keeping it out of hit testing.
        const room = document.querySelector('#yui15-guide[data-frame]')
            && document.querySelector('body > .y15-room');
        if (room) {
            room.after(sign);
            t.signal?.addEventListener('abort', remove, { once: true });
        }
        try {
            await t.say(402, 'peek');
            // A lock already set by the user is theirs to keep.
            const locked = () => t.find(lock)?.dataset.nkLocked === 'true';
            const initial = t.find(lock)?.dataset.nkLocked;
            const changed = initial === 'false' && await t.act('lock', lock, { until: locked });
            if (locked()) {
                if (room) sign.classList.add('yui15-d04-reveal');
                t.caption('fade');
                await t.wait(2200);
                t.caption(null);
            }
            sign.classList.add('yui15-d04-open');
            await t.say(403, 'bounce');
            if (changed && locked()) {
                await t.act('unlock', lock, {
                    until: () => t.find(lock)?.dataset.nkLocked === 'false'
                });
            }
        } finally {
            if (room) t.signal?.removeEventListener('abort', remove);
            remove();
        }
    }

    function canRest() {
        const state = window.appState;
        const session = window.nekoSessionControl;
        return !!state && session?.isMicActive?.() === false && session.isScreenSharing?.() === false
            && !window.isMicStarting && !window.isRecording && !state.isRecording
            && !state.voiceStartPending && !state.voiceChatActive;
    }

    async function hide(t) {
        // Rest changes the real avatar. Only its own recall control can end it.
        if (t.find(lock)?.dataset.nkLocked === 'true' || !canRest()) {
            await t.note('busy');
            return;
        }
        const asleep = () => !!t.find(recall);
        if (!await t.act('rest', () => canRest() ? t.find(rest) : null, { until: asleep })) return;
        if (!asleep()) return;
        await t.say(404, 'bounce');
        if (asleep()) {
            await t.act('kitty', recall, { until: () => !asleep() && !!t.find(rest) && !window.appState?.voiceChatActive, timeout: 9000 });
        }
    }

    async function visit(t) {
        await t.say(408, 'peek');
        const entry = t.find(planet);
        if (!entry) return;
        if (entry.dataset.socialLocked === 'true' || entry.getAttribute('aria-disabled') === 'true') {
            await t.note('charging');
            return;
        }
        // Without the native inline hub the old fallback may start a login flow.
        const available = () => entry.dataset.socialLocked === 'false'
            && !window.__nekoOpenFullCommunityOnce && typeof window.nekoSocialHub?.handlePrimaryClick === 'function';
        if (!available()) return;
        const open = () => !!t.find(panel);
        if (!open() && !await t.act('offer', () => available() ? t.find(planet) : null, { until: open })) return;
        if (!open()) return;
        const status = await t.waitFor(() => {
            if (!open()) return 'closed';
            if (t.find(panel + ' .neko-social-hub-empty.is-login')) return 'login';
            if (t.find(panel + ' .neko-social-hub-empty.is-offline')) return 'offline';
            if (t.find(panel + ' .neko-social-hub-self')) return 'account';
            return null;
        }, 5500);
        if (status === 'closed' || !open()) return;
        if (status === 'login') {
            t.caption('login');
            await t.say(411, 'surprise');
            await t.say(412, 'shy');
        } else {
            t.caption(status === 'account' ? 'community' : 'offline');
            await t.wait(3500);
        }
        t.caption(null);
        if (open()) await t.act('closeSocial', planet, { until: () => !open() });
    }

    window.Yui15Lessons[4] = async function (t) {
        await t.say(401, 'bounce');
        await box(t);
        await hide(t);
        if (t.find(recall)) return;
        // A tap during 404 removes the return ball before the composer is
        // usable. Give that same return a bounded wait, even without kitty.
        if (window.appState?.voiceChatActive &&
            !await t.waitFor(() => !window.appState?.voiceChatActive, 9000)) return;
        await t.say(405, 'ask');
        let reply;
        try {
            reply = await t.practice('choice', {
                action: 'choice',
                messages: [{ role: 'assistant', text: t.line(405) }],
                choices: ['meow', 'tail'].map(id => ({ id, text: t.label(id) }))
            });
        } finally {
            await t.closeChat();
        }
        if (reply?.ok && reply.choiceId === 'meow') await t.say(407, 'shy');
        if (reply?.ok && reply.choiceId === 'tail') await t.say(406, 'surprise');
        await visit(t);
    };
})();

(function () {
    'use strict';

    const arrow = '[class$="-trigger-btn"]:has([class$="-trigger-icon-mic"])';
    const screen = '.neko-mic-popup-surface [data-neko-mic-main-action="screen"]:disabled';
    const settings = '.nk-quick [id$="-menu-all-settings"]';

    async function callMenu(t) {
        await t.say(303, 'surprise');
        const opened = t.find(screen) || await t.act('mic', arrow, { until: () => !!t.find(screen) });
        if (opened && t.find(screen)) t.caption('showMic');
        await t.say(304, 'shy');
        if (opened && t.find(screen)) {
            await t.act('closeMic', arrow, { until: () => !t.find(screen) });
        }
        t.caption(null);
    }

    async function conversation(t) {
        const quick = t.find(settings) || await t.act('star', '[id$="-btn-settings"]', {
            until: () => !!t.find(settings)
        });
        if (quick && t.find('.nk-quick [id$="-toggle-proactive-chat"]')) t.caption('proactive');
        await t.say(305, 'aside');
        t.caption(null);
        if (!quick || !await t.act('settings', settings)) return;

        if (await t.relay('chat', 'settings', { target: 'chat' })) {
            // These two views highlight existing controls. No toggles or sliders are changed.
            await t.relay('few', 'settings', { target: 'frequencyLow' });
            await t.relay('topics', 'settings', { target: 'topics' });
        }
        await t.relay('back', 'settings', { target: 'close' });
    }

    window.Yui15Lessons[3] = async function (t) {
        await t.say(309, 'nod');
        await t.say(302, 'bounce');
        await callMenu(t);
        await conversation(t);
        await t.say(306, 'ask');
        let reply;
        try {
            reply = await t.practice('choice', {
                action: 'choice',
                messages: [{ role: 'assistant', text: t.line(306) }],
                choices: ['cheer', 'hush'].map(id => ({ id, text: t.label(id) }))
            });
        } finally {
            await t.closeChat();
        }
        if (!reply?.ok) return;
        if (reply.choiceId === 'cheer') {
            await t.say(307, 'bounce');
            await t.say(308, 'giggle');
        } else if (reply.choiceId === 'hush') {
            await t.wait(3300);
            return {afterChat:'text'};
        }
    };
})();

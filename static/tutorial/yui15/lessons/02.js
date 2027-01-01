(function () {
    'use strict';

    window.Yui15Lessons[2] = async function (t) {
        const { useTool, reply } = window.Yui15AvatarPractice;
        await t.say(201, 'peek');
        const messages = ['mind', 'guess'].map(id => ({ role: 'assistant', text: t.label(id) }));
        await t.say(202, 'ask');
        const history = await t.practice('openHistory', { action: 'history', messages });
        const fullHistory = history?.method === 'visible' || history?.reason === 'unavailable';
        if (fullHistory) {
            // Full chat keeps the messages in view instead of using a blue handle.
            if (history?.method !== 'visible') await t.practice('readRules', { action: 'view', messages });
            await t.note('readRules');
        } else if (history && history.ok !== false) {
            await t.practice('foldHistory', { action: 'fold' });
        }
        const pats = await useTool(t, false);
        if (!pats) await t.note('mindRule');
        await t.say(205, 'giggle');
        const answer = await reply(t, 205, fullHistory ? 'inspireFull' : 'inspire');
        if (answer === 'A') await t.say(211, 'blush');
        if (answer === 'B') {
            await t.say(212, 'ask');
            if (pats) await t.say(208, 'lean');
        }
        await t.closeChat();
    };
})();

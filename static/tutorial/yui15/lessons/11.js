(function () {
    'use strict';

    // The memory window owns the rows and their contents. Only a control
    // activation crosses back, never the selected entry or its source.
    async function visitMemory(t) {
        const tile = '.nk-quick [id$="-menu-memory"]';
        const wasOpen = !!t.find(tile);
        if (!wasOpen && !await t.act('quick', '[id$="-btn-settings"]', {
            until: () => !!t.find(tile)
        })) return;
        const opened = !wasOpen && t.find(tile);
        try {
            if (!await t.act('memory', tile)) return;
            for (const target of ['profile', 'aboutYou', 'impression', 'why', 'sourceClose']) {
                if (!await t.relay(target, 'memory', { target, timeout: 6000 })) break;
            }
            // A window can still be open after skipping an entry or finding an
            // empty profile. Its owner decides whether to close it.
            await t.relay('back', 'memory', { target: 'close', timeout: 1500 });
        } finally {
            // Restore the original quick menu state before showing chat choices.
            if (opened && t.find(tile) === opened) {
                await window.YuiGuideHomeInteractionApi?.closeSettingsPanel?.();
            }
        }
    }

    window.Yui15Lessons[11] = async function (t) {
        const candy = document.createElement('span');
        candy.className = 'yui15-d11-candy';
        candy.setAttribute('aria-hidden', 'true');
        const remove = t.prop(candy);
        try {
            await t.say(1104, 'ask');
            await t.say(1105, 'surprise');
        } finally {
            remove();
        }
        await visitMemory(t);

        // This clue is fixed story copy in every branch, including an empty
        // profile. Never ask the user to change a real memory for the lesson.
        await t.note('candy');
        await t.say(1101, 'listen');
        const ids = ['one', 'two'];
        const answer = await t.practice('choice', {
            action: 'choice',
            messages: [{ role: 'assistant', text: t.line(1101) }],
            choices: ids.map(id => ({ id, text: t.label(id) }))
        });
        const selected = answer?.reason === 'unavailable' ? await t.choice('choice', ids)
            : answer?.ok ? answer.choiceId : null;
        try {
            if (selected === 'one') await t.say(1102, 'shy');
            else if (selected === 'two') await t.say(1103, 'giggle');
        } finally {
            await t.closeChat();
        }
        if (selected === 'one') await t.note('correction');
    };
})();

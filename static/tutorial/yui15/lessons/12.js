(function () {
    'use strict';

    // The draft, question and choices are localized story copy. Practice
    // reports button ids only. No session, bookmark or task is opened.
    async function choose(t, key, question, ids) {
        const result = await t.practice(key, {
            action: 'choice',
            messages: [{ role: 'assistant', text: question }],
            choices: ids.map(id => ({ id, text: t.label(id) }))
        });
        if (key === 'choice' && result?.reason === 'unavailable') return await t.choice(key, ids);
        return result?.ok ? result.choiceId : null;
    }

    window.Yui15Lessons[12] = async function (t) {
        const bag = document.createElement('span');
        bag.className = 'yui15-d12-bag';
        bag.setAttribute('aria-hidden', 'true');
        const remove = t.prop(bag);
        try {
            await t.say(1204, 'nod');
            await t.say(1201, 'bounce');
        } finally {
            remove();
        }
        const sent = await t.practice('send', {
            action: 'send', fixedDraft: true,
            messages: [
                { role: 'user', text: t.copy.start },
                { role: 'assistant', text: t.copy.reply }
            ],
            draft: t.copy.draft
        });
        const confirm = sent?.ok ? await choose(t, 'confirm', t.copy.question, ['yes', 'no']) : null;
        await t.closeChat();
        if (confirm === 'no') {
            await t.note('declined');
            return {afterChat:'quiet'};
        }
        if (confirm !== 'yes') await t.note('skipped');
        await t.say(1205, 'ask');
        const answer = await choose(t, 'choice', t.line(1205), ['one', 'two']);
        try {
            if (answer === 'one') await t.say(1202, 'nod');
            else if (answer === 'two') await t.say(1203, 'lean');
        } finally {
            await t.closeChat();
        }
    };
})();

(function () {
    'use strict';

    // This is a blank postcard, including on a replay or a standalone day 8.
    // It never reads a photo, yesterday's answer or a real profile field.
    function postcard(t) {
        const card = document.createElement('figure');
        card.className = 'yui15-d08-card';
        const title = document.createElement('figcaption');
        title.textContent = t.label('card');
        const first = document.createElement('span');
        first.textContent = t.label('actor');
        const second = document.createElement('span');
        second.className = 'yui15-d08-sign';
        card.append(title, first, second);
        return {remove:t.prop(card), sign: () => { second.textContent = t.label('sample'); }};
    }

    async function profile(t, showNickname) {
        const alreadyOpen = Boolean(t.find('#neko-settings-window'));
        if (!await t.settings('quick', 'settings')) return false;
        const relay = (route, target) => t.relay(target, route, {target, timeout:6000});
        let opened = false, missing = false;
        if (await relay('settings', 'character') && await relay('settings', 'card')) {
            opened = await relay('character', 'profile');
            missing = opened && showNickname && !await relay('character', 'nickname');
            // No autosave or value is inferred from the window closing.
            await t.relay('back', 'character', {target:'close'});
        }
        if (!alreadyOpen && t.find('#neko-settings-window')) {
            await t.relay('closeSettings', 'settings', {target:'close'});
        }
        if (missing) await t.note('missing');
        return opened;
    }

    window.Yui15Lessons[8] = async function (t) {
        const card = postcard(t);
        let choice;
        try {
            await t.say(801, 'ask');
            const answer = await t.practice('choice', {
                action:'choice', messages:[{role:'assistant',text:t.line(801)}],
                choices:['one','two'].map(id => ({id, text:t.label(id)}))
            });
            await t.closeChat();
            choice = answer?.ok !== false && answer?.choiceId;
            if (choice === 'one') {
                card.sign();
                await t.say(802, 'giggle');
                await t.say(804, 'shy');
            } else if (choice === 'two') {
                await t.say(803, 'lean');
                await t.say(805, 'nod');
            }
        } finally {
            card.remove();
        }
        if (await t.choice('visit', ['open','later']) !== 'open') return;
        if (!await profile(t, choice === 'one')) await t.note('route');
    };
})();

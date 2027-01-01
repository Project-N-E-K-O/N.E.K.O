(function () {
    'use strict';

    async function audition(t) {
        const settings = '.nk-quick [id$="-menu-all-settings"]';
        if (!t.find(settings) && !await t.act('star', '[id$="-btn-settings"]', {
            until: () => !!t.find(settings),
        })) return false;
        if (!await t.act('settings', settings)) return false;
        if (!await t.relay('character', 'settings', { target: 'character' })) return false;
        if (!await t.relay('model', 'settings', { target: 'model' })) return false;
        if (!await t.relay('modelSettings', 'model', { target: 'modelSettings' })) return false;
        if (!await t.relay('chooseExpr', 'model', { target: 'expression' })) return false;
        return t.relay('pickExpression', 'model', { target: 'pickExpression' });
    }

    window.Yui15Lessons[5] = async function (t) {
        const gem = document.createElement('span');
        gem.className = 'yui15-d05-gem';
        gem.setAttribute('aria-hidden', 'true');
        await t.say(501, 'bounce');
        const remove = t.prop(gem);
        try {
            await t.say(502, 'lean');
            await t.say(503, 'surprise');
            gem.hidden = true;
            const choosing = await audition(t);
            await t.say(504, 'bounce');
            const playing = choosing && await t.relay('play', 'model', { target: 'preview' });
            gem.hidden = false;
            gem.classList.add('yui15-d05-spark');
            await t.say(505, 'surprise');
            if (playing) {
                // Keep the real settings navigation clear as the preview closes.
                gem.hidden = true;
                // Leave the original five-second preview in charge of restoration.
                await t.relay('revert', 'model', { target: 'close' });
                await t.relay('back', 'settings', { target: 'close', timeout: 1200 });
                gem.hidden = false;
            } else {
                await t.note('withoutPreview');
            }
            await t.say(506, 'ask');
            const answer = await t.choice('choice', ['lend', 'reject']);
            if (answer === 'lend') {
                gem.classList.add('yui15-d05-touch');
                await t.say(507, 'shy');
                await t.say(508, 'surprise');
            } else if (answer === 'reject') {
                await t.say(509, 'shy');
                gem.classList.add('yui15-d05-shine');
                await t.say(510, 'bounce');
            }
        } finally {
            remove();
        }
    };
})();

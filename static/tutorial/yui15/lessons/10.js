(function () {
    'use strict';

    window.Yui15Lessons[10] = async function (t) {
        // A second renderer must load the portrait and sticker grid. The
        // first control can appear after the usual six-second window timeout.
        const card = (key, target) => t.relay(key, 'card_maker',
            target === 'lollipop' ? { target, timeout: 24000 } : { target });
        // Existing settings belong to the player. A separate PC settings
        // window is discovered by the relay rather than the home DOM.
        let openedSettings = false, remoteSettings = false;
        async function openEditor() {
            const existing = t.find('#neko-settings-window');
            const started = Date.now();
            if (!(await t.settings('star', 'settings'))) return false;
            openedSettings = !existing;
            if (!(await t.relay('character', 'settings', {
                target: 'character', onRemote: born => { remoteSettings = born >= started; }
            }))) return false;
            if (!(await t.relay('card', 'settings', { target: 'card', cardVisit: true }))) return false;
            const guide = t.find('#yui15-guide');
            if (guide) guide.setAttribute('data-card-window', '');
            if (!(await t.relay('select', 'character', { target: 'currentCard' }))) return false;
            return t.relay('edit', 'character', { target: 'maker' });
        }

        await t.say(1004, 'ask');
        const editor = await openEditor();
        const added = editor && await card('sugar', 'lollipop');
        if (!added) await t.note('unavailable');
        await t.say(1006, 'lean');
        if (added && !(await card('drag', 'drag'))) await t.note('placement');
        await t.say(1005, 'nod');
        const changed = added && await card('bite', 'variant');
        if (added && !changed) await t.note('unchanged');
        // Inline settings blur the desktop actor. Keep the editor available for the second variant.
        if (openedSettings && (remoteSettings || t.find('#neko-settings-window'))) {
            await t.relay('returnHome', 'settings', { target: 'close', timeout: 1500 });
        }
        await t.say(1001, 'shy');
        const answer = await t.choice('choice', ['restore', 'keep']);
        if (answer === 'restore') {
            if (changed && !(await card('repair', 'variant'))) await t.note('unchanged');
            await t.say(1002, 'giggle');
        } else {
            await t.say(1003, 'ask');
        }
        // An ignored/rejected × keeps the editor and its parent intact.
        if (editor && await card('leave', 'close')) {
            const closed = await window.NekoYui15Relay?.returnFromCard?.(t.signal);
            if (closed) t.find('#yui15-guide')?.removeAttribute('data-card-window');
        }
    };
})();

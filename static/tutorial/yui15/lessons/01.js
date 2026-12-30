(function () {
    'use strict';

    async function zoom(t) {
        const manager = window.live2dManager;
        const model = manager?.currentModel;
        const canvas = manager?.pixi_app?.view;
        const before = model?.scale?.x;
        if (!canvas || !before || !canvas.isConnected || !canvas.lastWheelListener ||
            (manager.isLive2DEffectiveLocked?.() ?? manager.isLocked) || manager.isLive2DPeekActive?.()) {
            await t.note('noZoom');
            return;
        }
        // Leave zoom and persistence to setupWheelZoom. A wheel over a
        // transparent canvas pixel is not evidence of an actual scale change.
        const smaller = () => manager.currentModel === model && model.scale.x < before;
        const attempt = await t.act('zoom', canvas, {
            event: 'wheel',
            guard: event => event.deltaY > 0 && !event.ctrlKey,
            until: smaller
        });
        if (attempt && !(await t.waitFor(smaller, 350))) await t.note('noZoom');
    }

    window.Yui15Lessons[1] = async function (t) {
        const { useTool, reply } = window.Yui15AvatarPractice;
        await t.say(101, 'bounce');
        const sent = await t.practice('send', {
            action: 'send', fixedDraft: true, draft: t.label('draft'),
            messages: [{ role: 'assistant', text: t.line(101) }]
        });
        if (sent && sent.ok !== false) {
            await t.say(102, 'ask');
            const bites = await useTool(t, true);
            // Answer the original call while the candy is still on her mind.
            // Keep the same chat visit when she puts the tool away.
            await t.showBar();
            await t.say(112, 'shy');
            const answer = await reply(t, 112, false);
            if (answer === 'A' && bites) await t.say(108, 'giggle');
            else if (answer === 'A' || answer === 'B') await t.say(109, 'bounce');
        }
        await t.closeChat();
        await t.releaseCamera?.();
        await zoom(t);
        // Let the real wheel gesture finish before framing the handoff.
        const manager = window.live2dManager;
        if (manager?._live2DPendingWheelSave) {
            await t.waitFor(() => !manager._live2DPendingWheelSave, 850);
        }
    };
})();

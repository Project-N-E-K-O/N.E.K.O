(function () {
    'use strict';

    // Both native panels open outwards from the toolbar. Settle before the
    // first click and hold the same frame until the panel is dismissed.
    const controls = {
        actor: { x: .594, y: .307, k: 1.32 },
        bar: { x: .647, y: .737 },
        card: { x: .323, y: .121 }
    };
    const settings = { ...controls, card: null };
    const reply = { actor: { x: .469, y: .327, k: 1.52 } };
    window.Yui15Layouts[3] = {
        base: {
            actor: { x: .481, y: .32, k: 1.43 },
            bar: { x: .679, y: .709 },
            card: { x: .699, y: .143 }
        },
        steps: {
            mic: controls, showMic: controls, closeMic: controls,
            star: controls, proactive: controls, settings: controls,
            chat: settings, few: settings, topics: settings, back: settings,
            choice: reply
        },
        lines: {
            303: controls, 304: controls, 305: controls, 306: reply,
            307: { actor: { x: .466, y: .351, k: 1.735 } },
            308: reply
        }
    };
})();

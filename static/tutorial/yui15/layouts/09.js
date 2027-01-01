(function () {
    'use strict';

    // Frame only the opening and the shortcut panel. The user's saved
    // anchor must be back before the native edge drag and stay in control
    // through both the peek and the optional pull back.
    const opening = {
        actor: { x: .582, y: .329, k: 1.34 },
        bar: { x: .659, y: .753 },
        card: { x: .335, y: .158 }
    };
    const table = { actor: opening.actor, bar: opening.bar, card: { x: .345, y: .566 } };
    const menu = { actor: opening.actor, card: { x: .315, y: .12 } };
    const settings = { actor: null, card: { x: .139, y: .158 } };
    const desktop = { actor: null, card: { x: .413, y: .558 } };
    window.Yui15Layouts[9] = {
        base: { actor: null, bar: null, card: { x: .397, y: .17 } },
        steps: {
            intro: opening, star: menu, settings: menu,
            avatar: settings, enable: settings, unlock: settings, close: settings,
            drag: desktop, notMoved: desktop, unavailable: desktop,
            choice: desktop, pull: desktop, stillAtEdge: desktop
        },
        lines: { 904: table, 905: table, 901: desktop, 902: desktop, 903: desktop }
    };
})();

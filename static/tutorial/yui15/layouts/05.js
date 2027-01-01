(function () {
    'use strict';

    // Keep the star and its quick menu stationary as the player reaches for
    // Settings. The model manager owns its own preview and expression controls.
    const audition = {
        actor: { x: .533, y: .316, k: 1.41 },
        bar: { x: .548, y: .795 },
        card: { x: .729, y: .154 },
    };
    const settings = { card: { x: .153, y: .132 } };
    const close = { actor: { x: .524, y: .331, k: 1.66 } };
    window.Yui15Layouts[5] = {
        base: audition,
        steps: {
            star: audition,
            settings: audition,
            character: settings,
            model: settings,
            modelSettings: settings,
            chooseExpr: settings,
            pickExpression: settings,
            play: settings,
            revert: settings,
            back: settings,
            withoutPreview: audition,
            choice: close,
            outro: audition,
        },
        lines: {
            501: audition,
            502: { actor: { x: .541, y: .324, k: 1.53 } },
            503: audition,
            504: settings,
            505: settings,
            506: close,
            507: close,
            508: audition,
            509: close,
            510: audition,
        },
    };
})();

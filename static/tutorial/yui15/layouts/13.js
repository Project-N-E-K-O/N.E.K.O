(function () {
    'use strict';

    // The preview opens above the same bar all the way through her blush.
    // Keep the turn of the clock in view after the last line of either ending.
    const preview = { bar: { x: .312, y: .725 }, card: { x: .312, y: .115 } };
    const greeting = { bar: preview.bar };
    window.Yui15Layouts[13] = {
        base: {
            actor: { x: .634, y: .331, k: 1.38 },
            bar: null,
            card: { x: .318, y: .205 }
        },
        steps: {
            intro: greeting,
            export: preview,
            choice: { card: { x: .321, y: .31 } }
        },
        lines: {
            1304: greeting, 1305: greeting,
            1301: preview,
            1302: { actor: { x: .551, y: .346, k: 1.455 } },
            1303: { actor: { x: .62, y: .338, k: 1.43 } }
        }
    };
})();

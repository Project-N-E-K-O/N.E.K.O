(function () {
    'use strict';

    // One continuous shot from the first stroke to Done. The native iframe
    // stays in place even when she peeks, so a stroke can cross a voice cue.
    const drawing = {
        actor: { x: .683, y: .334, k: 1.27 },
        card: { x: .296, y: .716 }
    };
    // Make room during her opening line so even a tall choice card can
    // appear at its final position, clear of the toolbar on small screens.
    const ready = { actor: drawing.actor };
    const greeting = { ...ready, bar: { x: .663, y: .774 } };
    const paper = {
        actor: { x: .649, y: .346, k: 1.4 },
        card: { x: .296, y: .625 }
    };
    window.Yui15Layouts[14] = {
        base: {
            actor: { x: .617, y: .325, k: 1.42 },
            bar: null,
            card: { x: .304, y: .193 }
        },
        steps: {
            intro: greeting,
            start: ready,
            draw: drawing, done: drawing,
            sample: paper, choice: paper
        },
        lines: {
            1404: greeting, 1405: drawing,
            1401: paper, 1402: paper, 1403: paper
        }
    };
})();

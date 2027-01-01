(function () {
    'use strict';

    // Anchor both menu actions to the same pose. Once the quick panel closes,
    // the practice task opens below the card, across from the cup.
    const desk = {
        actor: { x: .516, y: .315, k: 1.42 },
        bar: { x: .535, y: .795 },
        card: { x: .721, y: .15 },
    };
    const task = {
        actor: { x: .49, y: .307, k: 1.36 },
        card: { x: .735, y: .104 },
    };
    const reply = { actor: { x: .517, y: .33, k: 1.57 } };
    window.Yui15Layouts[6] = {
        base: desk,
        steps: {
            star: desk,
            power: desk,
            fold: desk,
            plugins: desk,
            withoutConsole: desk,
            sill: task,
            stop: task,
            withoutHud: desk,
            choice: reply,
            outro: desk,
        },
        lines: {
            601: desk,
            602: reply,
            603: desk,
            604: task,
            605: task,
            606: task,
            607: reply,
            613: reply,
            612: desk,
            610: { actor: { x: .494, y: .322, k: 1.51 } },
            611: { actor: { x: .47, y: .313, k: 1.55 } },
        },
    };
})();

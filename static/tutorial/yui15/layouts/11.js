(function () {
    'use strict';

    // Leave room to the left of the five buttons for the real quick menu.
    // Its trigger and the memory tile share a frame so the open menu stays put.
    const menu = {
        actor: { x: .615, y: .31, k: 1.24 },
        card: { x: .328, y: .105 },
        bar: { x: .766, y: .78 }
    };
    // The centred memory window supplies its own instruction and skip button.
    // Keep the home card behind it, with the actor just outside the right edge.
    const memory = {
        actor: { x: .895, y: .374, k: .955 },
        card: { x: .5, y: .156 },
        bar: null
    };
    const question = { actor: { x: .458, y: .331, k: 1.57 } };
    window.Yui15Layouts[11] = {
        base: {
            actor: { x: .469, y: .317, k: 1.42 },
            bar: { x: .699, y: .706 },
            card: { x: .699, y: .142 }
        },
        steps: {
            quick: menu, memory: menu,
            profile: memory, aboutYou: memory, impression: memory,
            why: memory, sourceClose: memory, back: memory,
            candy: { actor: { x: .478, y: .315, k: 1.39 } },
            choice: question
        },
        lines: {
            1101: question, 1102: question, 1103: question
        }
    };
})();

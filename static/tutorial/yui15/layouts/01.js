(function () {
    'use strict';

    // The candy target follows the same PIXI stage as the face. Keep the
    // close-up through every bite, then pull back when the tool is put down.
    const feeding = { close: { k: 2.025, dx: -.012, dy: .064 } };
    // Hand back the wheel and let the user see the new size first.
    const desktop = { actor: null, bar: { followActor: true } };
    const reply = {
        actor: { x: .492, y: .328, k: 1.56 },
        bar: { x: .62, y: .736 },
        card: { x: .708, y: .158 }
    };
    window.Yui15Layouts[1] = {
        base: {
            actor: { x: .526, y: .317, k: 1.42 },
            bar: { x: .536, y: .79 },
            card: { x: .719, y: .165 }
        },
        steps: {
            feed: feeding, eat: feeding, lastBite: feeding,
            zoom: desktop, noZoom: desktop, choice: reply, outro: reply
        },
        lines: { 108: reply, 109: reply, 112: reply }
    };
})();

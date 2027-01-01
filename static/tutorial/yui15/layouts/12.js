(function () {
    'use strict';

    // Keep both steps of the bookmark exercise over the same input. Reserve
    // the space above it for the two practice bubbles and below it for replies.
    const bookmark = {
        actor: { x: .445, y: .315, k: 1.38 },
        bar: { x: .703, y: .739 },
        card: { x: .703, y: .101 }
    };
    const returnVisit = { actor: { x: .451, y: .344, k: 1.62 } };
    window.Yui15Layouts[12] = {
        base: {
            actor: { x: .466, y: .321, k: 1.46 },
            bar: { x: .703, y: .705 },
            card: { x: .703, y: .136 }
        },
        steps: {
            send: bookmark, confirm: bookmark,
            choice: returnVisit
        },
        lines: {
            1205: returnVisit, 1202: returnVisit,
            1203: { actor: { x: .452, y: .364, k: 1.835 } }
        }
    };
})();

(function () {
    'use strict';

    // Leave the history and reply menu to her right. Lower her head before
    // the paw is picked up so the live target stays put through both taps.
    const petting = { actor: { x: .446, y: .389, k: 1.82 } };
    window.Yui15Layouts[2] = {
        base: {
            actor: { x: .456, y: .327, k: 1.47 },
            bar: { x: .649, y: .739 },
            card: { x: .69, y: .145 }
        },
        steps: { paw: petting, pet: petting, againPet: petting, pawDrop: petting },
        lines: { 203: petting, 204: petting }
    };
})();

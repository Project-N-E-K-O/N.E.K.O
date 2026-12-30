(function () {
    'use strict';

    // Keep both names above the chat history. Route the guide to the opposite
    // side and leave the actor in place until the last line about the signature.
    const signing = {
        actor: { x: .442, y: .333, k: 1.52 },
        bar: { x: .652, y: .705 },
        card: { x: .228, y: .108 }
    };
    const menu = {
        actor: { x: .484, y: .321, k: 1.41 },
        bar: null,
        card: { x: .707, y: .137 }
    };
    // Reserve the wider 1240px manager as soon as Settings opens. The
    // narrower settings panel can then give way without moving her again.
    const margin = () => Math.min(.275, Math.max(.07, .5 - 620 / (window.innerWidth || 1920)));
    const profile = {
        get actor() { return { x: 1 - .47 * margin(), y: .326, k: 3.75 * margin() }; },
        get card() { return { x: .5 * margin(), y: .112 }; },
        bar: null
    };
    window.Yui15Layouts[8] = {
        base: {
            actor: { x: .453, y: .324, k: 1.45 },
            bar: { x: .639, y: .733 },
            card: { x: .683, y: .14 }
        },
        steps: {
            choice: signing, visit: menu, quick: menu, settings: menu,
            character: profile, card: profile, profile, nickname: profile,
            back: profile, closeSettings: profile
        },
        lines: { 801: signing, 802: signing, 803: signing, 804: signing, 805: signing }
    };
})();

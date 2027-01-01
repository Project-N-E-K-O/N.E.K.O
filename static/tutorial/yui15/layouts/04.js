(function () {
    'use strict';

    // The real kitten uses the centre of the avatar bounds at goodbye.
    // Keep a full-length frame throughout its appearance and recall.
    const kitten = { actor: { x: .529, y: .326, k: 1.025 } };
    const reply = {
        actor: { x: .463, y: .324, k: 1.47 },
        bar: { x: .679, y: .7 },
        card: { x: .696, y: .135 }
    };
    // Let the hub expand on the toolbar side without moving the planet.
    const planet = {
        actor: { x: .598, y: .303, k: 1.335 },
        bar: { x: .65, y: .726 },
        card: { x: .326, y: .118 }
    };
    window.Yui15Layouts[4] = {
        base: {
            actor: { x: .526, y: .32, k: 1.42 },
            bar: { x: .532, y: .803 },
            card: { x: .737, y: .142 }
        },
        steps: {
            rest: kitten, kitty: kitten, choice: reply,
            offer: planet, charging: planet, login: planet, community: planet,
            offline: planet, closeSocial: planet
        },
        lines: {
            404: kitten, 405: reply, 406: reply, 407: reply,
            408: planet, 411: planet, 412: planet
        }
    };
})();

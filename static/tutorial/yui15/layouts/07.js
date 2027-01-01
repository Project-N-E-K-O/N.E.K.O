(function () {
    'use strict';

    // Keep the editable page and the resulting print across from the five
    // avatar controls. The guide and the input bar sit below different subjects.
    const menu = {
        actor: { x: .485, y: .325, k: 1.43 },
        bar: { x: .613, y: .762 },
        card: { x: .708, y: .145 }
    };
    const edit = {
        actor: { x: .366, y: .332, k: 1.49 },
        bar: { x: .37, y: .768 },
        card: { x: .68, y: .595 }
    };
    const pose = {
        actor: { x: .438, y: .34, k: 1.65 },
        bar: { x: .61, y: .753 },
        card: { x: .679, y: .156 }
    };
    const print = {
        actor: { x: .373, y: .335, k: 1.55 },
        bar: { x: .375, y: .772 },
        card: { x: .666, y: .602 }
    };
    window.Yui15Layouts[7] = {
        base: {
            actor: { x: .437, y: .321, k: 1.47 },
            bar: { x: .637, y: .704 },
            card: { x: .68, y: .139 }
        },
        steps: {
            quick: menu, memory: menu,
            recent: edit, edit,
            choice: { bar: { x: .637, y: .658 } },
            count: pose, photo: print, noSave: print
        },
        lines: {
            709: pose, 715: pose, 710: pose,
            711: print, 714: print, 712: print
        }
    };
})();

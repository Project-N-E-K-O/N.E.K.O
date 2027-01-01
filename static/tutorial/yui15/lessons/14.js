(function () {
    'use strict';

    async function draw(t, paper, peek) {
        // Only this explicit opt-in mounts the game's board-only Jinja branch.
        // The game owns all pen and button events. No gameplay commands cross
        // this boundary, and the drawing stays in memory for the final scene.
        // A fast choice can arrive while she is still stepping to one side.
        await t.frameStep('draw');
        const frame = document.createElement('iframe');
        frame.className = 'yui15-d14-board';
        frame.title = t.copy.title;
        frame.lang = t.lang;
        frame.src = '/drawing_guess_demo?yui15_practice=1';
        const remove = t.prop(frame);
        try {
            const canvas = await t.waitFor(() => frame.contentDocument?.querySelector(
                'body[data-drawing-practice] #user-canvas[data-practice-state]'
            ), 5000);
            if (!canvas) return false;
            const state = () => canvas.dataset.practiceState;
            const drawn = () => state() === 'drawn' || state() === 'finished';
            const done = () => state() === 'finished';
            if (!await t.act('draw', frame, { until: drawn }) || !drawn()) return false;
            await peek();
            if (!done() && !await t.act('done', frame, { until: done })) return false;
            if (!done()) return false;
            paper.getContext('2d').drawImage(canvas, 0, 0);
            return true;
        } finally {
            remove();
        }
    }

    // The original story's paper prop also works when practice was skipped.
    // It is never inserted into a playable canvas or presented as user input.
    function sample(paper) {
        const pen = paper.getContext('2d');
        pen.strokeStyle = '#274966';
        pen.lineWidth = 8;
        pen.lineCap = 'round';
        pen.lineJoin = 'round';
        pen.stroke(new Path2D(
            'M153 380 C140 344 132 248 143 182 Q148 150 171 161 C233 185 296 239 321 274 ' +
            'M191 311 Q180 244 187 221 Q222 236 252 272 M326 275 Q391 257 458 272 ' +
            'M455 273 C504 221 565 180 617 163 Q644 154 650 184 C662 251 648 335 632 375 ' +
            'M529 269 Q570 228 606 219 Q611 249 597 310'
        ));
    }

    window.Yui15Lessons[14] = async function (t) {
        await t.say(1404, 'bounce');
        const mode = await t.choice('start', ['draw', 'watch']);
        const paper = document.createElement('canvas');
        paper.width = 800;
        paper.height = 600;
        const sheet = document.createElement('figure');
        sheet.className = 'yui15-d14-sheet';
        sheet.append(paper);

        let peeked = false;
        const peek = async () => {
            await t.say(1405, 'peek');
            peeked = true;
        };
        const own = mode === 'draw' && await draw(t, paper, peek);
        if (!own) {
            sample(paper);
            if (mode === 'draw') await t.note('sample');
        }
        const remove = t.prop(sheet);
        try {
            if (!peeked) {
                await t.wait(670);
                await peek();
            }
            await t.wait(280);
            await t.say(1401, 'surprise');
            await t.wait(500);
            const answer = await t.choice('choice', ['tails', 'you']);
            if (answer === 'tails') {
                sheet.classList.add('yui15-d14-turn');
                await t.say(1402, 'giggle');
            } else if (answer === 'you') {
                sheet.classList.add('yui15-d14-room');
                await t.say(1403, 'lean');
            }
            await t.wait(750);
            sheet.classList.add('yui15-d14-keepsake');
            await t.wait(3420);
        } finally {
            remove();
        }
    };
})();

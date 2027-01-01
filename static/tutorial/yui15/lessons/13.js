(function () {
    'use strict';

    // This is the story's desk clock, independent of wall time and how long
    // the reader spends selecting the two messages in the chat window.
    function deskClock(t, remaining) {
        const clock = document.createElement('time');
        clock.className = 'yui15-d13-clock';
        const strip = document.createElement('span');
        const face = document.createElement('span');
        clock.append(strip, face);
        const formatter = new Intl.DateTimeFormat(t.lang, {
            hour: '2-digit', minute: '2-digit', second: '2-digit'
        });
        const tiles = ['hour', 'minute', 'second'].map(() => {
            const tile = document.createElement('b');
            face.append(tile);
            return tile;
        });
        function setTime(seconds) {
            const date = new Date(2026, 0, 15, 18, 0, -seconds);
            const parts = Object.fromEntries(formatter.formatToParts(date).map(p => [p.type, p.value]));
            clock.dateTime = date.toTimeString().slice(0, 8);
            clock.setAttribute('aria-label', formatter.format(date));
            strip.textContent = parts.dayPeriod || '';
            [parts.hour, parts.minute, parts.second].forEach((value, i) => {
                const tile = tiles[i];
                if (tile.textContent === value) return;
                if (tile.textContent && !window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
                    tile.animate?.([{transform: 'rotateX(-65deg)'}, {transform: 'rotateX(0)'}], 175);
                }
                tile.textContent = value;
            });
        }
        setTime(remaining);
        const remove = t.prop(clock);
        return { setTime, remove };
    }

    window.Yui15Lessons[13] = async function (t) {
        const start = deskClock(t, 10);
        try {
            await t.wait(460);
            await t.say(1304, 'shy');
            await t.wait(320);
            await t.say(1305, 'aside');
            await t.wait(670);
        } finally {
            start.remove();
        }

        // The preview contains only this pair. The game neither exports a
        // file nor takes a screenshot when she asks about keeping the moment.
        const messages = [1304, 1305].map(id => ({ role: 'assistant', text: t.line(id), time: '17:59:50' }));
        const preview = await t.practice('export', { action: 'export', messages });
        const visible = preview?.ok && preview.action === 'export' && preview.method === 'preview';
        if (!visible) {
            await t.closeChat();
            await t.note('miss');
        }
        try {
            if (visible) await t.wait(1260);
            await t.say(1301, 'blush');
            await t.wait(520);
        } finally {
            if (visible) await t.closeChat();
        }

        const answer = await t.choice('choice', ['both', 'count']);
        await t.wait(330);
        if (answer === 'both') await t.say(1302, 'lean');
        const end = deskClock(t, answer === 'count' ? 3 : 0);
        try {
            if (answer === 'count') {
                // 1303 has an introduction, three numbers and the release.
                // Use this language's voice cues, including when muted.
                let previous = 3;
                await t.say(1303, 'bounce', (seconds, cues) => {
                    const remaining = seconds >= cues[4] ? 0 : seconds >= cues[3] ? 1 : seconds >= cues[2] ? 2 : 3;
                    if (remaining !== previous) end.setTime(remaining);
                    previous = remaining;
                });
                end.setTime(0);
            }
            await t.wait(1310);
        } finally {
            end.remove();
        }
    };
})();

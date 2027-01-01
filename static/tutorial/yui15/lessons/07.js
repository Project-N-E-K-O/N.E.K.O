(function () {
    'use strict';

    // Only the synthetic line and localized control captions enter this page.
    // The page returns two booleans. Neither the editor nor its draft is mirrored.
    async function correction(t) {
        const tile = '.nk-quick [id$="-menu-memory"]';
        if (!t.find(tile) && !await t.act('quick', '[id$="-btn-settings"]', {
            until: () => Boolean(t.find(tile))
        })) return false;
        if (!await t.act('memory', tile, {block:true})) return false;
        // Close only the quick menu whose real navigation was intercepted.
        const prefix = t.find(tile)?.closest?.('.nk-quick')?.getAttribute('data-nk-quick');
        const owner = {live2d:window.live2dManager, vrm:window.vrmManager, mmd:window.mmdManager}[prefix];
        owner?.closePopupById?.('settings');

        const frame = document.createElement('iframe');
        frame.title = t.copy.steps.recent[0];
        frame.className = 'yui15-d07-editor';
        frame.src = '/memory_browser?yui15_practice=1';
        const remove = t.prop(frame);
        try {
            const mount = await t.waitFor(() => frame.contentWindow?.mountRecentPractice, 6000);
            if (!mount) return false;
            const progress = mount({
                before: t.label('before'), after: t.label('after'), lang: t.lang,
                strings: t.copy.editor, hint: t.copy.steps.edit[1]
            });
            const step = (key, flag) => t.act(key, frame, {
                until: () => progress()[flag], guard: () => false
            });
            if (!await step('recent', 'opened')) return false;
            if (!await step('edit', 'saved')) return false;
            return progress().saved;
        } finally {
            remove();
        }
    }

    function imageFrom(src, signal) {
        const image = new Image();
        return new Promise(resolve => {
            function finish(value) {
                clearTimeout(timer);
                signal.removeEventListener('abort', stop);
                image.onload = image.onerror = null;
                if (!value) image.removeAttribute('src');
                resolve(value);
            }
            const stop = () => finish(null);
            const timer = setTimeout(stop, 4000);
            if (signal.aborted) return stop();
            signal.addEventListener('abort', stop, { once:true });
            image.onerror = stop;
            image.onload = () => finish(image.naturalWidth && image.naturalHeight ? image : null);
            image.src = src;
        });
    }

    // Only the active choice from the app's existing My Profile resolver.
    // In particular, do not load a previously uploaded but unselected picture.
    async function profileImage(t) {
        const api = window.appUserAvatar;
        if (!api?.getUrl) return null;
        const url = api.getUrl() ?? await t.waitFor(() => api.getUrl(), 1500);
        if (!url || !/^\/(?:static\/assets\/user-avatars\/cartoon-(?:girl|boy)\.webp|api\/characters\/master\/avatar\/image\?v=[0-9a-f]{32})$/.test(url)) return null;
        const image = await imageFrom(url, t.signal);
        return image && url === api.getUrl() ? image : null;
    }

    // Extract the performing model alone. Never read the desktop, page, chat,
    // camera or whole PIXI stage. Trim transparent padding before framing.
    function portrait(t) {
        const manager = window.live2dManager;
        const app = manager?.pixi_app;
        const model = manager?.currentModel;
        if (!model || !app?.renderer || (app.view || app.renderer.view) !== t.anchor) return null;
        const extract = app.renderer.extract || app.renderer.plugins?.extract;
        try {
            const canvas = extract?.canvas?.(model);
            if (!canvas?.width || !canvas.height) return null;
            const probe = document.createElement('canvas');
            probe.width = probe.height = 128;
            const pen = probe.getContext('2d');
            pen.drawImage(canvas, 0, 0, 128, 128);
            const pixels = pen.getImageData(0, 0, 128, 128).data;
            let x0 = 128, y0 = 128, x1 = 0, y1 = 0;
            for (let y = 0; y < 128; ++y) {
                for (let x = 0; x < 128; ++x) {
                    if (pixels[(y * 128 + x) * 4 + 3] < 40) continue;
                    x0 = Math.min(x, x0); x1 = Math.max(x, x1);
                    y0 = Math.min(y, y0); y1 = Math.max(y, y1);
                }
            }
            if (x1 <= x0 || y1 <= y0) return null;
            const w = (x1 - x0 + 1) * canvas.width / 128;
            const h = (y1 - y0 + 1) * canvas.height / 128;
            const side = Math.min(Math.max(w, h * .48), h * .84);
            const crop = document.createElement('canvas');
            crop.width = crop.height = 640;
            crop.getContext('2d').drawImage(canvas,
                x0 * canvas.width / 128 + (w - side) / 2, y0 * canvas.height / 128 - side * .03,
                side, side, 0, 0, 640, 640);
            return crop;
        } catch (_) { return null; }
    }

    function print(t, user, actor, heart) {
        const card = document.createElement('canvas');
        card.className = 'yui15-d07-photo';
        card.width = 1200;
        card.height = 840;
        const g = card.getContext('2d');
        const caption = t.label(heart ? 'captionA' : 'captionB');
        card.setAttribute('role', 'img');
        card.setAttribute('aria-label', caption);
        g.fillStyle = '#fffdf9';
        g.fillRect(0, 0, 1200, 840);
        const wash = g.createLinearGradient(0, 0, 1120, 600);
        wash.addColorStop(0, '#d3edff');
        wash.addColorStop(1, '#ffe5ee');
        g.fillStyle = wash;
        g.fillRect(36, 36, 1128, 646);
        function circle(x,y,r,color) {
            g.beginPath(); g.arc(x,y,r,0,Math.PI*2); g.fillStyle=color; g.fill();
        }
        // A white rim keeps even a dark, square user photo legible.
        circle(360, 360, 247, '#ffffff');
        g.save();
        circle(360, 360, 232, '#eef8ff');
        g.clip();
        const side = Math.min(user.naturalWidth, user.naturalHeight);
        g.drawImage(user, (user.naturalWidth-side)/2, (user.naturalHeight-side)/2,
            side, side, 128, 128, 464, 464);
        g.restore();
        g.drawImage(actor, 520, 62, 620, 620);
        g.fillStyle = heart ? '#ee749a' : '#487cac';
        const stamp = new Path2D(heart
            ? 'M0 30 C-78 -18 -21 -52 0 -25 C21 -52 78 -18 0 30 Z'
            : 'M-22 -48 L22 -48 L0 -7 L32 -7 L-22 54 L-7 13 L-35 13 Z');
        for (const [x,y,scale] of [[550,130,1.1],[620,82,.61],[108,570,.7]]) {
            g.save(); g.translate(x,y); g.scale(scale,scale); g.rotate(-.19); g.fill(stamp); g.restore();
        }
        g.textAlign = 'center';
        g.fillStyle = '#2f4d6c';
        g.font = '600 42px "Segoe Print", "KaiTi", sans-serif';
        g.fillText(caption, 600, 773, 1070);
        return card;
    }

    async function photo(t, pose) {
        let user;
        try { user = await profileImage(t); }
        catch (error) { if (t.signal.aborted) throw error; }
        if (!user) {
            if (!t.signal.aborted) await t.note('noAvatar');
            return false;
        }
        const heart = pose === 'heart';
        await t.say(heart ? 715 : 709, heart ? 'bounce' : 'shake');
        if (await t.choice('count', ['shoot','skip']) !== 'shoot') return false;
        await t.say(710, 'lean');
        if (t.signal.aborted) return false;
        if (user.getAttribute('src') !== window.appUserAvatar?.getUrl()) {
            await t.note('noAvatar');
            return false;
        }
        const actor = portrait(t) || await imageFrom('/static/assets/ui/yui-lean.png', t.signal);
        if (!actor || t.signal.aborted) return false;
        let card;
        try { card = print(t, user, actor, heart); } catch (_) { return false; }
        const remove = t.prop(card);
        try {
            await t.say(heart ? 711 : 714, heart ? 'blush' : 'giggle');
            await t.say(712, 'shy');
            if (await t.choice('photo', ['save','done']) === 'save' && !t.signal.aborted) {
                try {
                    const link = document.createElement('a');
                    link.download = t.label('download');
                    link.href = card.toDataURL('image/png');
                    link.click();
                } catch (_) { await t.note('noSave'); }
            }
        } finally {
            remove();
            card.width = card.height = 0;
        }
        return true;
    }

    window.Yui15Lessons[7] = async function (t) {
        await t.practice('text', {action:'view', messages:[{role:'user', text:t.label('before')}]});
        await t.say(716, 'ask');
        await t.say(702, 'bounce');
        await t.say(703, 'surprise');
        await t.say(704, 'listen');
        await t.closeChat();
        if (await correction(t)) {
            await t.say(705, 'nod');
            await t.say(706, 'lean');
        } else {
            await t.note('compare');
        }
        await t.say(707, 'ask');
        const result = await t.practice('choice', {
            action:'choice', messages:[{role:'assistant',text:t.line(707)}],
            choices:['heart','fierce','skip'].map(id => ({id, text:t.label(id)}))
        });
        await t.closeChat();
        const pose = result?.ok !== false && result?.choiceId;
        if (!['heart','fierce'].includes(pose) || !await photo(t, pose)) {
            if (!t.signal.aborted) await t.say(713, 'nod');
        }
    };
})();

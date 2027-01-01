'use strict';

const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../static');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');

function installLessonHighlight() {
    const layer = document.createElement('div');
    layer.className = 'click-guide-layer lesson-highlight';
    layer.setAttribute('aria-hidden', 'true');
    const ring = window.NekoClickGuide.createHighlight(layer);
    function mount() {
        const host = document.fullscreenElement || document.body;
        if (layer.parentNode !== host) host.appendChild(layer);
    }
    function clear() {
        ring.update(null);
        layer.remove();
    }
    document.addEventListener('fullscreenchange', () => {
        if (layer.isConnected) mount();
    });
    window.lessonHighlight = {
        point(rect, shape, target) {
            if (!rect || rect.width <= 0 || rect.height <= 0) return clear();
            // The caller already mapped the iframe's bounds into the outer viewport.
            // Only use its element for the original guide's border-radius lookup.
            const element = target?.ownerDocument?.defaultView ? target : null;
            // Keep the 32px animated paw off the icon or label it points at.
            const circle = shape === 'circle';
            const cursor = circle
                ? { x: rect.width * .85 + 8, y: rect.height * .85 + 8 }
                : { x: rect.width / 2, y: rect.height + 9 };
            mount();
            ring.update(rect, circle ? 'circle' : 'rect', element, true, true, 'target', true, cursor);
        },
        clear
    };
}

function bundleGuide() {
    const css = [read('css/yui-guide.css'), read('tutorial/click-guide/click-guide.css')]
        .join('\n')
        .replace(/url\(['"]?\/static\/(assets\/[\w./-]+\.png)['"]?\)/g, (_, file) => {
            const png = fs.readFileSync(path.join(root, file));
            return 'url("data:image/png;base64,' + png.toString('base64') + '")';
        });
    // No mask, interaction takeover, or storage. Keep the player's own controls live.
    const script = read('tutorial/click-guide/highlight.js') + '\n;(' + installLessonHighlight + ')();';
    return [
        '<style>', css,
        '.lesson-highlight, .lesson-highlight * { pointer-events: none !important; }',
        '</style>',
        '<script>', script.replace(/<\/script/gi, '<\\/script'), '</script>'
    ].join('\n');
}

module.exports = { bundleGuide };

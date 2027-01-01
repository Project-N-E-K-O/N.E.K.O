'use strict';

const {transformSync} = require('esbuild');

// Reuse the original voice popover only. Device discovery, recording, screen
// capture, and audio settings persistence are deliberately *not* bundled.
function part(source, begin, end) {
    const start = source.indexOf(begin);
    const stop = source.indexOf(end, start + begin.length);
    if (start < 0 || stop < 0) throw new Error('Missing component ' + begin);
    return source.slice(start,stop);
}

module.exports = read => {
    const audio = read('../frontend/app-shell/src/media/app-audio-capture.ts');
    const popup = read('avatar/avatar-ui-popup.js');
    const source = [
        part(popup,'function createPopup(manager, prefix, buttonId)', 'function finalizePopupClosedState'),
        part(audio,'function ensureMicPopupScrollbarStyle()', 'async function enumerateAndCacheMediaDevices'),
        part(audio,'function formatGainDisplay(db: number)', 'let settingsMicVolumeTest'),
        part(audio,'window.renderFloatingMicList = async function (popupArg)', 'function updateMicListSelection()')
    ].join('\n;\n');
    const css = part(popup, '.${prefix}-popup {', '.${prefix}-popup.is-positioning')
        .replace('.${prefix}-popup', ':where([data-week-controls] #live2d-popup-mic).live2d-popup');
    // The inert practice panel cannot reveal long device names via the native
    // hover marquee. Keep their original labels and wrap inside the same row.
    const wrap = '[data-week-controls] #live2d-popup-mic .neko-mic-action-sub-label' +
        '{white-space:normal!important;overflow-wrap:anywhere}';
    return {css:css+'\n'+wrap, js:transformSync(source,{loader:'ts', target:'es2022'}).code};
};

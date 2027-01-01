'use strict';

const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../static');
const read = file => fs.readFileSync(path.resolve(__dirname, file), 'utf8');
const script = code => '<script>\n' + code.replace(/<\/script/gi, '<\\/script') + '\n</script>';
const langs = ['zh-CN', 'zh-TW', 'ja', 'ko', 'en', 'es', 'pt', 'ru'];

function assemble({ app = false } = {}) {
    const css = read('../../static/css/neko-ui.css').replace(/url\(["']?\.\.\/(assets\/ui\/[\w.-]+\.webp)["']?\)/g, (_, asset) =>
        'url("data:image/webp;base64,' + fs.readFileSync(path.join(root, asset), 'base64') + '")');
    const components = [
        '<style>' + css + '</style>',
        script(read('../../static/neko-ui.js')),
        require('./guide-kit.cjs').bundleGuide(),
        require('./theater/part.cjs')()
    ];
    if (app) components.push(require('./chat/part.cjs').app());
    if (!app) components.push(script(read('../../static/tutorial/yui15/sofa.js')));
    const entries = ['sounds.js', 'theme.js', 'closeness-audio.js', 'rig.js', 'boing.js', 'closer.js',
        'art/props.js', 'art/seat.js', 'art/platform.js', 'daily-art.js',
        'shelter-audio.js', 'theater/rain-timing.js', 'epilogue.js', 'meet.js', 'stage.js'];
    const reviewOnly = new Set(['art/props.js', 'art/seat.js', 'daily-art.js', 'meet.js', 'closer.js']);
    const error = lang => JSON.parse(read('locales/' + lang + '.json')).ui.error;
    const html = read('stage.template.html')
        .replace('<!--LOADERROR-->', () => JSON.stringify(Object.fromEntries(langs.map(lang => [lang, error(lang)]))))
        .replace('<!--WIDGETS-->', () => components.join('\n'))
        .replace('<!--PLAYER-->', () => entries.filter(f => !app || !reviewOnly.has(f)).map(f => script(read(f))).join('\n'));
    return require('./pack.cjs').bundle(html, { app });
}

module.exports = { assemble, langs };

'use strict';

// Build a live, offline slice of the app's model manager. The shared controls
// bundle already provides NekoUI, NekoIcons and their base stylesheet.
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../..');
const read = name => fs.readFileSync(path.join(root, name), 'utf8').replace(/\r\n/g, '\n');
const yui = require('../yui-everyday/paths.cjs').model;
const {lang, name, locale} = require('./box-ui/index.cjs');

function between(source, first, last) {
    const from = source.indexOf(first);
    const until = source.indexOf(last, from + 1);
    if (from < 0 || until < 0) throw new Error('Missing model-manager fragment: ' + first);
    return source.slice(from, until);
}

module.exports = function bundleModel(modelFiles) {
    const page = read('templates/model_manager.html');
    const controller = read('static/js/model_manager/page-controller.js');
    const dropdown = read('static/js/model_manager/dropdown-manager.js');
    const menuClass = dropdown.slice(dropdown.indexOf('class DropdownManager {'));
    if (!menuClass.startsWith('class DropdownManager {')) throw new Error('Missing DropdownManager');

    const html = (between(page, '<header class="nk-page-header', '<!-- 分区 4A') +
        between(page, '</div><!-- /sidebar-controls -->', '<!-- 全窗口模型预览舞台'))
        .replace(/{% if[\s\S]*?{% endif %}/g, '')
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/<input\b[^>]*\btype="file"[^>]*>/g, '')
        .replace(/\shref="[^"]*"/g, '');
    const keys = Array.from(html.matchAll(/\bdata-i18n(?:-title|-aria)?="([^"]+)"/g), m=>m[1]);
    keys.push('live2d.noExpression','live2d.noMotion','live2d.modelLoaded','live2d.playingExpression','common.close');
    const messages = Object.fromEntries(keys.map(key => [key, key.split('.').reduce((v,k)=>v?.[k],locale)]));
    for (const [key, text] of Object.entries(messages)) {
        if (typeof text !== 'string' || !text) throw new Error(lang+': missing model label '+key);
    }
    const files = modelFiles ?? {
        motion: fs.readdirSync(yui).filter(name=>name.endsWith('.motion3.json')),
        expression: fs.readdirSync(path.join(yui,'expressions')).filter(name=>name.endsWith('.exp3.json'))
            .map(name=>'expressions/'+name),
    };
    if (!files.expression.includes('expressions/xxy.exp3.json')) throw new Error('YUI expression missing');

    // Map html/body selectors to the embedded window, without touching the
    // product CSS outside this instance. No separate avatar or canvas here.
    const css = [read('static/css/neko-page.css'), read('static/css/model_manager.css')]
        .join('\n').replace(/:root|\bbody(?=\.nk-standalone-page|\.model-manager-page|\.nk\.)/g, ':scope');
    // Include just the production config objects. This template creates a fresh
    // pair for each replay and never needs the page's conditional re-init logic.
    function pickerConfig(key) {
        const start = key + ' = new DropdownManager(';
        const config = between(controller, start, ');\n        }').slice(start.length);
        if (!config.startsWith('{') || !config.includes("selectId: '" + key.replace('Manager','') + "-select'")) {
            throw new Error('Missing model-manager control: ' + key);
        }
        return config;
    }
    const script = read('experiments/yui-week/model.js')
        .replace('/* BUNDLE */', () => JSON.stringify({lang,name,html,messages,files}))
        .replace('/* MOTION_OPTIONS */', () => pickerConfig('motionManager'))
        .replace('/* EXPRESSION_OPTIONS */', () => pickerConfig('expressionManager'))
        .replace('/* POPULATE */', () => between(controller, 'function updateSelectWithOptions(select, options, defaultText, type) {', '// 情绪映射加载'))
        .replace('/* BACK */', () => between(controller, 'function updateBackToMainButtonText() {','// 检测页面来源，设置返回按钮文本'));
    // Create the stock class inside each scene's DOM scope. Its static instance
    // list and document listeners must not leak across replays.
    const bundled = `${script}
function createDropdownManager(window, document) {
    ${menuClass}
    return DropdownManager;
}
window.WeekParts ||= {};
window.WeekParts.model = model.bind(null, createDropdownManager);`;
    return '<style>\n@scope (.week-model) {\n' + css + '\n}\n</style>\n<script>\n(()=>{\n' +
        bundled.replace(/<\/script/gi,'<\\/script') + '\n})();\n</script>';
};

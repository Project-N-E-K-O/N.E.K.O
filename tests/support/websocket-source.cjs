const { readJsParts, runMigratedPartInContext } = require('../../static/app-part-test-utils.cjs');

const LEGACY_PATH = 'static/app/app-websocket.js';

// Use the registered, ordered TS modules for source contracts and short JS
// fragments. To exercise the socket as a whole, run the actual module graph.
function readWebSocketSource() {
    return readJsParts(LEGACY_PATH, { stripTypes: true, contractView: false });
}

// Isolate a single table method for focused VM tests. The eight-space
// boundary excludes nested callbacks and requires one unique definition.
function handlerBody(source, name) {
    const signature = new RegExp('^        ' + name + '\\([^)]*\\) \\{', 'gm');
    const [match, duplicate] = source.matchAll(signature);
    if (!match || duplicate) throw new Error('Expected a unique WebSocket handler: ' + name);
    const start = match.index + match[0].length;
    const end = source.indexOf('\n        },', start);
    if (end < 0) throw new Error('Unclosed WebSocket handler: ' + name);
    return source.slice(start, end);
}

function initWebSocketInContext(context) {
    return runMigratedPartInContext(LEGACY_PATH, context).initWebSocketDomain();
}

module.exports = { readWebSocketSource, handlerBody, initWebSocketInContext };

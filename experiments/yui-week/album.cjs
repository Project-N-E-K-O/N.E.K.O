'use strict';

// The print is made from the current in-memory canvas only. No sample
// pictures, previous-day state or external assets are included.
const fs = require('node:fs');
const path = require('node:path');
const {photo} = require('./memory-copy.cjs');

module.exports = function album() {
  const source = fs.readFileSync(path.join(__dirname, 'album.js'), 'utf8');
  const script = 'const printCopy = ' + JSON.stringify(photo) + ';\n' + source;
  return '<script>\n(() => {\n' + script.replace(/<\/script/gi, '<\\/script') + '\n})();\n</script>\n';
};

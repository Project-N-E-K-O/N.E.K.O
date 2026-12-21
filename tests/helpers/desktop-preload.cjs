'use strict';

const fs = require('node:fs');
const path = require('node:path');

// An older desktop checkout stores bridge implementations directly in bridges/.
// Once its domain directory exists, missing files must fail the test.
function desktopBridgePath(root, domain, file) {
  const base = path.resolve(root, 'src/preload/bridges');
  const group = path.join(base, domain);
  return path.join(fs.existsSync(group) ? group : base, file);
}

module.exports = { desktopBridgePath };

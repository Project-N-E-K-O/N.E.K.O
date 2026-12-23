'use strict';

const { createRequire } = require('node:module');
const path = require('node:path');

// Resolve the plugin manager's direct dependency whether npm hoists it or keeps it local.
const pluginRequire = createRequire(path.resolve(__dirname, '../../../../frontend/plugin-manager/package.json'));
module.exports = pluginRequire('@playwright/test');

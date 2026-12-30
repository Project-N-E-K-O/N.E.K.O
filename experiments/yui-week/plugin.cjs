'use strict';

const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const file = name => path.resolve(__dirname,name);
const {out,source:dictionary,copy} = require('./d6/config.cjs');
const frame=path.join(out,'frame.html');
module.exports = function bundlePowerWindow() {
  if (!fs.existsSync(frame) || ['plugin-build.mjs','plugin-entry.js','d6/config.cjs',dictionary].some(
    name => fs.statSync(file(name)).mtimeMs > fs.statSync(frame).mtimeMs
  )) {
    execFileSync(process.execPath,[file('plugin-build.mjs')],{cwd:__dirname,windowsHide:true});
  }
  // A cached SFC frame may have been compiled in another checkout.
  const prefix = path.resolve(__dirname,'../..').split(path.sep).join('/') + '/';
  const portable = fs.readFileSync(frame,'utf8').replaceAll(prefix,'')
    .replace(/(`__file`,`)[^`]+?\/(frontend\/plugin-manager\/src\/)/g,'$1$2');
  const source = '(() => {const copy = '+JSON.stringify(copy)+';const pluginWindow = ' + JSON.stringify(portable)
    + ';\n' + fs.readFileSync(file('plugin.js'),'utf8') + '\n})();';
  return '<script>\n' + source.replace(/<\/script/gi,'<\\/script') + '\n</script>';
};

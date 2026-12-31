'use strict';
const fs = require('node:fs');
const path = require('node:path');

module.exports = function bundleWeekCat() {
  const read = rel => fs.readFileSync(path.resolve(__dirname, '../../static/assets', rel));
  const base = 'cat-resources/appearance/dev_neko/';
  const { slots } = JSON.parse(read(base + 'manifest.json').toString('utf8'));
  const image = file => 'data:image/' + path.extname(file).slice(1) + ';base64,' + read(file).toString('base64');
  const slot = key => image(slots[key].resources[0].path.replace(/^\/static\/assets\//, ''));
  const {box} = require('./box-ui/index.cjs');
  const art = {
    label: box,
    walk: slot('movement.cat1.walking'),
    stretch: slot('movement.cat1.stretch'),
    startled: slot('action.cat1.scared'),
    sulk: slot('action.cat1.sad'),
    paw: slot('action.cat1.touch'),
    sit: slot('idle.cat1'),
    cloud: image('neko-idle/cat_model_change.gif'),
  };
  const fn = fs.readFileSync(path.join(__dirname,'cat.js'), 'utf8').trim();
  return '<script>\n(' + fn.replace(/<\/script/gi, '<\\/script') + ')(' + JSON.stringify(art) + ');\n</script>';
};

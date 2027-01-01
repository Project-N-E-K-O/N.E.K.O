'use strict';

const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../static/assets/avatar-tools');

function png(tool, name) {
  return 'data:image/png;base64,' + fs.readFileSync(path.join(root, tool, name + '.png')).toString('base64');
}

module.exports = () => {
  // Preserve the actual icon and pointer variants from the React catalog.
  const art = {};
  for (const [key, tool] of [['sugar', 'lollipop'], ['paw', 'fist']]) {
    const stages = ['primary', 'secondary'];
    art[key] = {
      pointer: stages.map(name => png(tool, name + '-pointer')),
      icon: stages.map(name => png(tool, name + '-icon'))
    };
  }
  art.sugar.icon.push(png('lollipop', 'tertiary-icon'));
  const src = fs.readFileSync(path.join(__dirname, 'props.js'), 'utf8')
    .replace('/* WEEK_ART */', () => JSON.stringify(art));
  return '<script>\n' + src.replace(/<\/script/gi, '<\\/script') + '\n</script>';
};

'use strict';

// Keep the production task view and its styles in a separate frame. No AgentHUD
// provider, preferences, polling or network mutation code enters this bundle.
const fs = require('node:fs');
const path = require('node:path');
const base = path.resolve(__dirname, '../../static');
const read = file => fs.readFileSync(path.join(base, file), 'utf8');
const webp = file => 'data:image/webp;base64,' + fs.readFileSync(path.join(base, file)).toString('base64');
const inline = source => '<script>\n' + source.replace(/<\/script/gi, '<\\/script') + '\n</script>';

module.exports = function bundleHud() {
  const {lang,copy}=require('./d6/config.cjs');
  const words = JSON.parse(read('locales/'+lang+'.json')).agent.taskHud;
  const styles = ['neko-ui', 'neko-avatar-menu', 'agent-task-hud']
    .map(name => read('css/' + name + '.css')).join('\n')
    .replaceAll('../assets/ui/refract-day.webp', webp('assets/ui/refract-day.webp'))
    .replaceAll('../assets/ui/familiar-boss.webp', webp('assets/ui/familiar-boss.webp'));
  // This one local job uses only the product's working planner sprite.
  const source = read('agent-hud/agent-hud-view.js');
  const sprite = "ART_BASE + roleOf(role) + '-' + pose + '.webp'";
  if (!source.includes(sprite)) throw new Error('Check the HUD sprite loader before bundling');
  const view = source.replace(sprite, JSON.stringify(webp('assets/familiars/hud/planner-working.webp')));
  const frame = `<!doctype html><html lang="${lang}" data-theme="light"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; connect-src 'none'; font-src data:; form-action 'none'">
<style>${styles}
html,body{margin:0;background:transparent!important;overflow:hidden;font-family:var(--nk-font)}
</style></head><body>
<div id="agent-task-hud"></div>
${inline(read('neko-tooltip.js'))}
${inline(read('avatar/avatar-ui-icons.js'))}
${inline(read('neko-ui.js'))}
${inline(view)}
</body></html>`;
  const setup = fs.readFileSync(path.join(__dirname, 'hud.js'), 'utf8');
  return inline(`(() => {
    const hudDocument = ${JSON.stringify(frame)};
    const copy = ${JSON.stringify(copy)};
    const hudWords = ${JSON.stringify(words)};
    ${setup}
  })();`);
};

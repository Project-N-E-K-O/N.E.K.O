// Embedded by plugin.cjs. The target nodes are live Vue controls in srcdoc.
window.WeekParts ||= {};
window.WeekParts.plugin = async function plugin(host, send, opts = {}) {
  const frame = document.createElement('iframe');
  frame.title = copy.powerFrame;
  frame.style.cssText = 'position:absolute;left:580px;top:75px;width:990px;height:705px;border:0;border-radius:18px;pointer-events:auto;box-shadow:0 10px 40px #284d772a,0 0 0 1px #c1d8ea;background:#fff';
  const loaded = new Promise(resolve => frame.addEventListener('load',resolve,{once:true}));
  frame.srcdoc = pluginWindow;
  host.appendChild(frame);
  let disposed = false, closed = false, navigating = false, api;
  const find = selector => frame.contentDocument?.querySelector(selector);
  function targets() {
    if (disposed || closed) return {};
    return {
      plugins:find('[data-yui-guide-id="sidebar-plugins"]'),
      // Some Vue builds do not forward attributes through the card's
      // fragment. Its original router link still contains the plugin ID.
      status:find('[data-plugin-id="water_reminder"] .plugin-tile__state') ||
        find('[data-card-open][href$="/plugins/water_reminder"]')?.closest('.console-card')?.querySelector('.plugin-tile__state'),
      installed:find('.console-tabs__tab[data-tab="installed"]'),
      close:find('.titlebar-control--close'),
    };
  }
  const allowed = '[data-yui-guide-id="sidebar-plugins"], .console-tabs__tab[data-tab="installed"], .titlebar-control--close';
  function eventGate(e) {
    const hit = e.target.closest?.(allowed);
    if (closed || disposed || !hit || e.type === 'contextmenu' || e.type === 'auxclick' ||
      (e.type === 'keydown' && !['Enter',' '].includes(e.key))) {
      e.preventDefault();
      e.stopImmediatePropagation();
      return;
    }
    if (e.type !== 'click') return;
    if (hit.matches('.titlebar-control--close')) {
      e.preventDefault();
      e.stopImmediatePropagation();
      closed = true;
      frame.style.visibility = 'hidden';
      send('close',true);
    } else if (hit.matches('[data-tab="installed"]')) {
      // The current tab is an anchor to this same memory route.
      e.preventDefault();
      if (api.path() === '/plugins') send('installed',true);
    } else {
      // Vue Router commits asynchronously. Notify only after the real installed
      // tab and list component have mounted, with no extra confirmation screen.
      if(navigating) return;
      navigating = true;
      let frames = 0;
      const ready = () => {
        if (disposed || closed) return;
        if (api.path() === '/plugins' && targets().installed && targets().status && find('[data-yui-guide-id="plugin-list-workbench"]')) {
          navigating = false;
          send('plugins',true);
        } else if (++frames < 120) {
          requestAnimationFrame(ready);
        } else navigating = false;
      };
      requestAnimationFrame(ready);
    }
  }
  function command(cmd,arg) {
    if (disposed || closed) return;
    if (cmd === 'visible') frame.style.visibility = arg ? 'visible' : 'hidden';
  }
  function destroy() {
    if (disposed) return;
    disposed = true;
    try { api?.destroy(); } finally { frame.remove(); }
  }
  try {
    await loaded;
    api = await frame.contentWindow.weekPluginReady;
    if (!api || !targets().plugins || !targets().close) throw new Error(copy.powerError);
    for (const type of ['pointerdown','mousedown','click','keydown','contextmenu','auxclick','drop']) {
      frame.contentDocument.getElementById('app').addEventListener(type,eventGate,true);
    }
    return {frame,targets,do:command,destroy};
  } catch(error) {
    destroy();
    throw error;
  }
};

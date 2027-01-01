// The planet belongs to the avatar controls. Its original panel runs in a
// local iframe so it cannot read the main window's chat, social or login state.
window.WeekParts ||= {};
window.WeekParts.social = async function social(host,send,opts={}) {
  const planet = opts.anchor || document.querySelector('[id$="-btn-social"]');
  const bar = planet?.closest('[id$="-floating-buttons"]');
  const frame = document.createElement('iframe');
  frame.title = panelText.name + ' · ' + panelText.preview;
  frame.style.cssText = 'position:absolute;inset:0;width:1600px;height:900px;border:0;pointer-events:auto;clip-path:inset(100%);background:transparent';
  const loaded = new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
  frame.srcdoc = hubDocument;
  host.appendChild(frame);
  const abort = new AbortController();
  const signal = abort.signal;
  let closed=false, disposed=false, visible=true, hub, parentArea, observer;
  const query = selector => frame.contentDocument?.querySelector(selector);
  function targets() {
    if (disposed || closed) return {};
    return {
      community:query('.neko-social-hub-community-link'),
      friends:query('.neko-social-hub-empty'),
      close:planet?.getBoundingClientRect().width ? planet : parentArea,
    };
  }
  function highlight(value) {
    if (planet) planet.dataset.active = String(value);
    if (bar && value) bar.dataset.nkOpen = 'social';
    if (bar && !value && bar.dataset.nkOpen === 'social') delete bar.dataset.nkOpen;
  }
  function hide() {
    if (closed || disposed) return;
    closed=true;
    highlight(false);
    frame.style.pointerEvents='none';
    hub?.close();
    abort.abort();
    send('close',true);
  }
  function command(cmd,arg) {
    if (disposed || closed) return;
    if (cmd==='visible') {
      visible=!!arg;
      highlight(visible);
      frame.style.visibility=visible?'visible':'hidden';
      if(parentArea) parentArea.hidden=!visible;
    }
    if(cmd==='close') hide();
  }
  function destroy() {
    if (disposed) return;
    disposed=true;
    observer?.disconnect();
    abort.abort();
    highlight(false);
    frame.remove();
    parentArea?.remove();
  }
  try {
    await loaded;
    const win = frame.contentWindow;
    const doc = frame.contentDocument;
    hub=win.nekoSocialHub;
    if (!hub) throw new Error(panelText.name + ' · ' + panelText.pending);
    // Pass the live anchor geometry into the panel's own placement algorithm.
    // This marker has no paint or hit area; only the real planet gets clicks.
    const box = planet?.getBoundingClientRect();
    const outer = frame.getBoundingClientRect();
    const marker = doc.createElement('span');
    marker.id='lesson-btn-social';
    const x=box?.width ? (box.left-outer.left)*1600/outer.width : 1346;
    const y=box?.height ? (box.top-outer.top)*900/outer.height : 382;
    marker.style.cssText='position:fixed;opacity:0;pointer-events:none;width:48px;height:48px;left:'+x+'px;top:'+y+'px';
    doc.body.appendChild(marker);
    if (!box?.width) {
      // If the parent has put the toolbar away, use a patch of bare desk.
      parentArea=document.createElement('span');
      parentArea.style.cssText='position:absolute;left:1432px;top:375px;width:80px;height:80px;pointer-events:auto';
      host.appendChild(parentArea);
    }
    // The product starts one read at boot and another on open. Let the
    // built-in boot refresh finish before starting the user-initiated one.
    await new Promise(resolve=>win.requestAnimationFrame(resolve));
    hub.open();
    for(let i=0;i<60;i++) {
      await new Promise(resolve=>requestAnimationFrame(resolve));
      const live = query('.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel');
      if (live?.offsetWidth && live.style.left && live.querySelector('.neko-social-hub-empty.is-login')) break;
    }
    const panel=query('.neko-social-hub-panel');
    if (!panel || !targets().community || !targets().friends) throw new Error(panelText.name + ' · ' + panelText.missing);
    function fitPanel() {
      if (closed || disposed) return;
      const l=panel.offsetLeft, t=panel.offsetTop;
      const r=1600-l-panel.offsetWidth, b=900-t-panel.offsetHeight;
      frame.style.clipPath='inset('+[t-26,r-12,b-40,l-36].map(v=>v+'px').join(' ')+')';
    }
    fitPanel();
    observer=new ResizeObserver(fitPanel);
    observer.observe(panel);
    highlight(true);
    // Keep the authentic actions visible without opening an external community,
    // inviting anyone, or starting a login flow. Only the exercise is notified.
    doc.addEventListener('click',e=>{
      if (!visible || closed) return;
      e.preventDefault();
      e.stopImmediatePropagation();
      if (e.target.closest('.neko-social-hub-community-link')) send('community',true);
      else if(e.target.closest('.neko-social-hub-empty')) send('friends',true);
      else if(!panel.contains(e.target)) hide();
    },true);
    doc.addEventListener('contextmenu',e=>e.preventDefault(),true);
    const escape=e=>{
      if(!visible||closed||e.key!=='Escape')return;
      e.preventDefault();e.stopImmediatePropagation();hide();
    };
    win.addEventListener('keydown',escape,true);
    win.addEventListener('neko-avatar-overlay-visibility-changed',()=>{
      if(!hub._state.open)hide();
    });
    window.addEventListener('keydown',escape,{capture:true,signal});
    document.addEventListener('click',e=>{
      if(!visible || closed || disposed || !e.target || e.target===frame) return;
      if (planet?.contains(e.target)||parentArea?.contains(e.target)) {
        e.preventDefault();
        e.stopImmediatePropagation();
      }
      hide();
    },{capture:true,signal});
    return {targets,do:command,destroy};
  } catch(error) {
    destroy();
    throw error;
  }
};

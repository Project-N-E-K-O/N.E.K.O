// The page supplies the 1600 x 900 stage. The original view owns the sill,
// star, task row, stop button, and their opening and departure transitions.
window.WeekParts ||= {};
window.WeekParts.hud = async function hud(host, send, opts = {}) {
  const frame = document.createElement('iframe');
  frame.title = copy.hudFrame;
  frame.style.cssText = 'position:absolute;left:42px;top:141px;width:560px;height:402px;' +
    'border:0;transform-origin:0 0;transform:scale(1.35);visibility:hidden;pointer-events:auto';
  const loaded = new Promise(resolve => frame.addEventListener('load', resolve, {once:true}));
  frame.srcdoc = hudDocument;
  host.append(frame);
  await loaded;
  const win = frame.contentWindow;
  const doc = frame.contentDocument;
  const panel = doc?.getElementById('agent-task-hud');
  if (!panel || !win?.NekoHudView) {
    frame.remove();
    throw new Error(copy.hudError);
  }

  const task = {
    id:'week6-example', kind:'familiar', role:'planner', who:hudWords.roles.planner,
    title:copy.task, status:'running', doing:copy.line
  };
  let view, observer, expanded = false, stopped = false, visible = false, disposed = false;
  const targets = () => {
    if (!view || !visible || stopped || disposed) return {};
    return {
      sill:panel.querySelector('.nkm-star'),
      stop:expanded ? view.list.querySelector('.nkh-stop') : null
    };
  };
  // Follow the component's measured footprint. Empty areas of a full iframe
  // would intercept the main lesson's controls, even where it is transparent.
  function sync() {
    if (disposed || !visible || stopped || !view) return;
    const box = panel.getBoundingClientRect();
    const top = Math.max(40, box.top - 36);
    const right = Math.max(0, win.innerWidth - box.right - 36);
    const bottom = Math.max(0, win.innerHeight - box.bottom - 44);
    const left = Math.max(0, box.left - 36);
    const clip = `inset(${top}px ${right}px ${bottom}px ${left}px)`;
    if (frame.style.clipPath !== clip) frame.style.clipPath = clip;

    // Wait for the component's real transition before moving the guide to ×.
    if (view.root.dataset.state !== 'open' || expanded) return;
    expanded = true;
    const {stop} = targets();
    if (stop) {
      win.NekoTooltip.attach(stop,{text:stop.title,onlyIfOverflow:false,delay:130});
      // Only the pointer approaching this row should trigger its native tooltip.
    }
    send('sill',true);
  }
  function start() {
    view = win.NekoHudView.create(panel, {
      storage:{load:()=>({x:100,y:180,w:420}), save(){}},
      words:key=>hudWords[key],
      onStop(row) {
        if (stopped || disposed || !visible || !expanded || row.id !== task.id) return false;
        stopped = true;
        win.NekoTooltip.hide();
        frame.style.pointerEvents = 'none';
        view.setTasks([]);
        send('stop',true);
        return true;
      }
    });
    observer = new win.MutationObserver(sync);
    observer.observe(panel,{attributes:true,attributeFilter:['style']});
    observer.observe(view.root,{attributes:true,attributeFilter:['data-state']});
    view.setTasks([task],{instant:true});
  }
  // Leave the original controls on screen, but only this one example can run.
  // The rest of the panel cannot dispatch jobs, change settings or move away.
  function guard(e) {
    const {sill,stop} = targets();
    if ((!expanded && sill?.contains(e.target) && !view.isMoving()) || stop?.contains(e.target)) {
      if (e.type === 'pointerdown' && sill?.contains(e.target)) e.stopPropagation();
      return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
  }
  const guarded = ['pointerdown','click','dblclick'];
  for (const type of guarded) doc.addEventListener(type,guard,true);
  function command(cmd,arg) {
    if (cmd !== 'visible' || disposed) return;
    visible = !!arg;
    frame.style.visibility = visible ? 'visible' : 'hidden';
    if (visible && !view) start();
    if (visible) sync();
    else win.NekoTooltip.hide();
  }
  function destroy() {
    if (disposed) return;
    disposed = true;
    observer?.disconnect();
    for (const type of guarded) doc.removeEventListener(type,guard,true);
    win.NekoTooltip.hide();
    view?.destroy();
    frame.remove();
  }
  command('visible',opts.visible !== false);
  return {frame, targets, do:command, destroy};
};

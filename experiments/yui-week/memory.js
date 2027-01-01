// Embedded by memory.cjs in the standalone lesson.
window.WeekParts ||= {};
window.WeekParts.memory = async function memory(host, send, opts = {}) {
  const frame = document.createElement('iframe');
  frame.title = photo.title;
  frame.style.cssText = 'position:absolute;left:600px;top:80px;width:970px;height:700px;pointer-events:auto;border:0;border-radius:22px;box-shadow:0 16px 50px #31598429,0 0 0 1px #bad8ef;background:#fff';
  const loaded = new Promise(resolve => frame.addEventListener('load',resolve,{once:true}));
  frame.style.visibility = 'hidden';
  frame.srcdoc = memoryDocument;
  host.append(frame);
  await loaded;
  const doc = frame.contentDocument;
  const win = frame.contentWindow;
  const find = selector => doc?.querySelector(selector);
  let disposed = false, dismissed = false, responded = false;
  let edited = false, filled = false, confirmed = false, saved = false;
  const {after} = photo;
  const emit = (key, value = true) => { if (!disposed) send(key, value); };
  const targets = () => {
    if (disposed) return {};
    const row = find('#memory-chat-edit [data-role="human"]');
    return {
      guide: find('#memory-guide-trigger'),
      expand: find('#memory-guide-week-toggle'),
      numbers: find('#memory-guide-days .memory-guide-days'),
      dismiss: find('#memory-guide-panel [data-memory-panel-close]'),
      recent: find('#memory-tab-recent'),
      response: row?.querySelector('.chat-bubble'),
      edit: row?.querySelector('.edit-btn'),
      fill: row?.querySelector('textarea.chat-bubble-inline-input'),
      confirm: row?.querySelector('.recent-edit-acts [data-recent-focus$=":done"]'),
      saveMemory: find('#save-memory-btn'),
      close: find('.close-page-btn')
    };
  };
  const isOpen = () => targets().guide?.getAttribute('aria-expanded') === 'true';
  const inRecent = () => targets().recent?.getAttribute('aria-selected') === 'true';
  const capture = event => {
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  function respond() {
    if (disposed || responded || edited || isOpen() || !inRecent()) return;
    const item = targets().response?.closest('.chat-item');
    if (!item) return;
    // Preserve the same action row for touch, keyboard and the recording's
    // synthetic pointer, even after the player moves to the close button.
    item.classList.add('week-answer');
    responded = true;
    emit('response');
  }
  function close() {
    if (disposed || frame.hidden) return;
    // The host can ignore a premature exit without leaving the player
    // looking at a blank lesson. A finished step can close immediately.
    if (saved || (dismissed && !inRecent()) || (responded && !edited)) frame.hidden = true;
    emit('close');
  }
  // The two translated requests may differ in more than one word. Select
  // the full sentence so that either a click or typing can supply the edit.
  function supply(input) {
    if (!input) return;
    // A fast IME can finish while the previous cue is still speaking.
    // A second tap then acknowledges the existing text without changing it.
    if (filled) { emit('fill'); return; }
    input.focus({preventScroll:true});
    input.setRangeText(after,0,input.value.length,'end');
    input.dispatchEvent(new win.InputEvent('input',{bubbles:true,inputType:'insertReplacementText',data:after}));
  }
  function readEdit(event) {
    const input = targets().fill;
    if (disposed || filled || event.isComposing || !input || event.target !== input || input.value !== after) return;
    filled = true;
    input.readOnly = true;
    emit('fill');
  }
  function keepOpen(event) {
    // Clicking a lesson control elsewhere must not commit a half-typed line
    // and remove the highlighted field before the learner can finish it.
    if (event.target.closest?.('.recent-edit')) event.stopPropagation();
  }
  const status = new MutationObserver(() => {
    if (disposed || !confirmed || saved || !find('#save-status.is-success.is-visible')) return;
    if (!find('#memory-save-bar')?.hidden || targets().response?.textContent !== after) return;
    saved = true;
    emit('saveMemory');
  });
  function handle(event) {
    if (disposed) return;
    const t = targets();
    if (t.fill && event.target === t.fill) {
      if (event.type === 'click') { capture(event); supply(t.fill); return; }
      if (event.type === 'keydown' && !event.isComposing && event.key==='Enter') {
        capture(event);
        if (filled && !event.repeat) t.confirm?.click();
        else supply(t.fill);
        return;
      }
      if (event.type === 'keydown' && event.key==='Escape') { capture(event);return; }
      if (['input','beforeinput','paste','keydown','pointerdown','mousedown'].includes(event.type)) return;
    }
    if (event.type === 'keydown') {
      if (event.key === 'Tab') return;
      if (event.key === 'Escape') {
        capture(event);
        if (isOpen()) t.dismiss.click();
        else close();
        return;
      }
      if ((event.key === 'Enter' || event.key === ' ') && event.target.tagName === 'BUTTON') return;
      if (event.key === 'Enter' || event.key === ' ') {
        capture(event);
        event.target.click?.();
        return;
      }
      return capture(event);
    }
    if (!['click','pointerdown','mousedown'].includes(event.type)) return capture(event);
    const key = Object.keys(t).find(k => t[k]?.contains(event.target));
    const allowed = isOpen() ? ['expand','dismiss'] : ['guide','recent','response','close'];
    if (responded && !edited) allowed.push('edit');
    if (filled && !confirmed) allowed.push('confirm');
    if (confirmed && !saved) allowed.push('saveMemory');
    if (!allowed.includes(key)) return capture(event);
    if (event.type !== 'click') return;
    if (key === 'close' || key === 'response') {
      capture(event);
      if (key === 'close') close();
      else respond();
      return;
    }
  }
  // Follow the real button's bubbling event. On a trusted click Chromium
  // may run microtasks between the capture handler and the target itself.
  function afterClick(event) {
    if (disposed) return;
    const t = targets();
    if (!edited && t.fill && event.target.closest?.('.edit-btn')) {
      edited = true;
      t.fill.focus({preventScroll:true});
      t.fill.setSelectionRange(0,t.fill.value.length);
      emit('edit');
    } else if (filled && !confirmed && t.response?.textContent === after &&
               event.target.closest?.('[data-recent-focus$=":done"]')) {
      confirmed = true;
      emit('confirm');
    } else if (t.guide.contains(event.target)) {
      responded = false;
      t.response?.closest('.chat-item')?.classList.remove('week-answer');
      emit('guide', isOpen());
    }
    else if (t.expand.contains(event.target)) emit('expand', t.expand.getAttribute('aria-expanded') === 'true');
    else if (t.dismiss.contains(event.target)) {
      dismissed = !isOpen();
      emit('dismiss', dismissed);
    }
    else if (t.recent.contains(event.target)) emit('recent', inRecent());
  }
  const events = ['click','pointerdown','mousedown','keydown','beforeinput','paste','drop','contextmenu','dblclick','submit','auxclick'];
  function hover(event) {
    if (targets().response?.contains(event.target)) respond();
  }
  function command(cmd,arg) {
    if (disposed) return;
    if (cmd === 'visible') { frame.hidden = !arg; return; }
    if (['guide','expand','dismiss','recent','response','edit','fill','confirm','saveMemory','close'].includes(cmd)) targets()[cmd]?.click();
  }
  function destroy() {
    if (disposed) return;
    disposed = true;
    status.disconnect();
    for (const type of events) doc?.body.removeEventListener(type,handle,true);
    win?.removeEventListener('focusout',keepOpen,true);
    doc?.removeEventListener('input',readEdit);
    doc?.removeEventListener('compositionend',readEdit);
    win?.removeEventListener('pointerover',hover,true);
    doc?.removeEventListener('click',afterClick);
    frame.remove();
  }
  try {
    for (let tries = 0; tries < 90 && !targets().response; tries++) {
      await new Promise(resolve => requestAnimationFrame(resolve));
    }
    if (!win || !targets().response) throw new Error(photo.error);
    const style = doc.createElement('style');
    style.textContent = '.chat-item.week-answer>.recent-acts{visibility:visible;opacity:1;transition:none}';
    doc.head.append(style);
    // The parent guide's document capture gate must run before this frame's
    // actions, in particular when someone clicks the window close button early.
    for (const type of events) doc.body.addEventListener(type,handle,true);
    win.addEventListener('focusout',keepOpen,true);
    doc.addEventListener('input',readEdit);
    doc.addEventListener('compositionend',readEdit);
    status.observe(find('#save-status'),{attributes:true,attributeFilter:['class','hidden']});
    win.addEventListener('pointerover',hover,true);
    doc.addEventListener('click',afterClick);
    // Keep unrelated settings and destructive actions out of the tab order.
    const t = targets();
    const stops = [t.guide,t.expand,t.dismiss,t.recent,t.response,t.edit,t.saveMemory,t.close];
    for (const el of doc.querySelectorAll('button,[tabindex],input,select,textarea,a[href]')) {
      if (!stops.includes(el)) el.tabIndex = -1;
    }
    frame.hidden = opts.visible === false;
    frame.style.visibility = '';
    return {frame,targets,do:command,destroy};
  } catch (error) {
    destroy();
    throw error;
  }
};

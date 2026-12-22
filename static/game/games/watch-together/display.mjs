// Fullscreen the composition, so both avatar providers remain over the video.
// Maximize and fullscreen are always the viewer's choice; selecting or playing never forces them.
// Returns restore(), which leaves either mode so the page around the stage is reachable again.
export function initializeDisplay() {
  const stage=document.getElementById('stage'), video=document.getElementById('video');
  const size=document.getElementById('stage-size'), fullscreen=document.getElementById('stage-fullscreen');
  let expanded=false, wasFullscreen=false, idleTimer=0;
  const dock=stage.querySelector('.dock');
  // Long translations or a narrow window would push the last button to a second row and the up-next strip off screen.
  // Give way step by step: close up the gaps and hide the word "Speed", then keep only the icons of the last two buttons
  // (both at once, with the usual gaps back if they fit); when even that is too wide they wrap to a second row, labels and all.
  const labels=[size,fullscreen].map(button=>button.querySelector('.wt-icon-btn__label')).filter(Boolean);
  // Compare against the last button itself: an open speed list is parked in the dock as its last child (data-nk-menu-host).
  const wraps=()=>{
    const first=dock.firstElementChild;
    return fullscreen.offsetTop>=first.offsetTop+first.offsetHeight;
  };
  const fitDock=()=>{
    // Reduced motion turns every property into a near-zero transition, and a transition still reports its start value here.
    dock.classList.add('is-measuring');
    dock.classList.remove('is-snug','is-squeezed','is-tight');
    if(wraps())dock.classList.add('is-snug');
    if(wraps())dock.classList.add('is-squeezed');
    if(wraps()){
      dock.classList.remove('is-snug','is-squeezed');
      dock.classList.add('is-tight');
      if(wraps())dock.classList.add('is-snug');
    }
    if(dock.classList.contains('is-tight') && wraps()){
      // Hiding the labels did not save the row, so show them again as long as that costs no further row.
      const height=dock.offsetHeight;
      dock.classList.remove('is-tight');
      if(dock.offsetHeight>height || labels.some(label=>!label.offsetWidth))dock.classList.add('is-tight');
    }
    for(const button of [size,fullscreen]){
      // A narrow window hides the labels too (watch-together.css), without is-tight.
      const label=button.querySelector('.wt-icon-btn__label');
      const name=label && label.offsetWidth===0?button.textContent.trim():'';
      for(const attribute of ['title','aria-label']){
        if(name)button.setAttribute(attribute,name);
        else button.removeAttribute(attribute);
      }
    }
    dock.classList.remove('is-measuring');
  };
  // Measure on the next frame: changing layout inside the observer callback makes the browser report a ResizeObserver loop.
  let dockFrame=0;
  const queueFitDock=()=>{
    if(!dockFrame)dockFrame=requestAnimationFrame(()=>{dockFrame=0;fitDock();});
  };
  const dockObserver=new ResizeObserver(queueFitDock);
  for(const element of [dock,...dock.children])dockObserver.observe(element);
  // A window resize is announced before its frame is drawn: queued here, the dock is fitted in that same frame
  // instead of showing two rows until the next one.
  window.addEventListener('resize',queueFitDock);
  window.addEventListener('localechange',queueFitDock);
  const immersive=()=>expanded || document.fullscreenElement===stage;
  // While playing immersively, the title row and dock fade out after a short pause in pointer/keyboard use.
  const wake=()=>{
    stage.classList.remove('idle');clearTimeout(idleTimer);
    idleTimer=setTimeout(()=>{
      if(immersive() && !video.paused && !stage.querySelector('.stage-head:hover,.dock:hover,.dock:focus-within'))stage.classList.add('idle');
    },2500);
  };
  const setExpanded=value=>{
    expanded=value;
    stage.classList.toggle('expanded',value);
    document.body.classList.toggle('watch-expanded',value);
    const key=value?'common.restore':'common.maximize';
    // The label lives in its own span so the registry icon beside it survives: expand ↔ shrink.
    const label=size.querySelector('.wt-icon-btn__label') || size;
    label.dataset.i18n=key;label.textContent=window.i18n?.t(key) || key;
    const icon=size.querySelector('svg[data-nk-icon]');
    if(icon && window.NekoIcons)window.NekoIcons.set(icon,value?'shrink':'expand');
    size.setAttribute('aria-expanded',String(value));
    fitDock();
    wake();
  };
  const enterFullscreen=()=>{
    setExpanded(true);
    // A user gesture is required. Window-filling layout remains the fallback.
    return stage.requestFullscreen?.().catch(()=>{});
  };
  size.onclick=async()=>{
    const next=!expanded;
    if(document.fullscreenElement)await document.exitFullscreen();
    setExpanded(next);
  };
  fullscreen.onclick=async()=>{
    if(document.fullscreenElement)await document.exitFullscreen();
    else await enterFullscreen();
  };
  document.addEventListener('fullscreenchange',()=>{
    if(!document.fullscreenElement && wasFullscreen)setExpanded(false);
    wasFullscreen=document.fullscreenElement===stage;
    wake();
  });
  document.addEventListener('keydown',event=>{
    // Escape inside the confirmation dialog only closes the dialog.
    if(event.key==='Escape' && !document.fullscreenElement && !document.querySelector('dialog[open]'))setExpanded(false);
  });
  for(const type of ['pointermove','pointerdown','keydown','focusin'])stage.addEventListener(type,wake,{passive:true});
  for(const type of ['play','pause','ended'])video.addEventListener(type,wake);
  const restore=async()=>{
    if(document.fullscreenElement)await document.exitFullscreen().catch(()=>{});
    setExpanded(false);
  };
  return {restore};
}

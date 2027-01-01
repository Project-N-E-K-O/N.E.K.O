function registerD13(inner,copy) {
  'use strict';
  window.WeekParts ||= {};
  window.WeekParts.next13=async function(host,send,opts={}) {
    const frame=document.createElement('iframe');
    frame.title=copy.title;
    frame.style.cssText='position:absolute;left:574px;top:63px;width:980px;height:713px;pointer-events:auto;background:transparent;border:0;visibility:hidden';
    const {left=574,top=63,width=980,height=713}=opts;
    Object.assign(frame.style,{left:left+'px',top:top+'px',width:width+'px',height:height+'px'});
    const loaded=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
    frame.srcdoc=inner;
    host.appendChild(frame);
    await loaded;
    const w=frame.contentWindow, d=frame.contentDocument;
    const app=w.NekoChatWindow, root=d.getElementById('react-chat-window-root');
    const time=new Intl.DateTimeFormat(d.documentElement.lang,{hour:'numeric',minute:'2-digit'}).format(w.lessonClock);
    const rows=copy.messages.map((text,i)=>({
      id:'lesson-13-'+i,role:'assistant',author:copy.name,time,createdAt:w.lessonClock+i,
      blocks:[{type:'text',text}],status:'sent',sortKey:i+1
    }));
    w.reactChatWindowHost={getState:()=>({messages:rows})};
    let disposed=false, stage=0;
    const keys=['export','all','preview'];
    const select=s=>root.querySelector(s);
    function targets(){
      if(disposed)return {};
      return {
        export:select('[data-compact-tool-id="export"]'),
        all:select('.compact-export-history-controls-content .compact-export-history-control'),
        preview:select('button.compact-export-history-export'),
        image:select('img.compact-export-preview-image')
      };
    }
    let clicked=null;
    function emit(key){
      if(disposed||clicked!==key||key!==keys[stage])return;
      clicked=null;
      stage++;
      send(key,true);
    }
    function changed(){
      if(disposed)return;
      const t=targets();
      const count=select('[data-compact-export-selected-count]')?.dataset.compactExportSelectedCount;
      if(t.all&&!t.all.disabled)emit('export');
      if(count==='2')emit('all');
      if(t.image?.complete && t.image.naturalWidth>0)emit('preview');
      for(const b of root.querySelectorAll('.compact-export-preview-actions button')) b.disabled=true;
    }
    function block(e){
      e.preventDefault();
      e.stopImmediatePropagation();
    }
    function event(e){
      if(disposed)return;
      const key=keys[stage];
      const target=targets()[key];
      if(e.type==='keydown'&&e.key==='Tab')return;
      if(!target || !target.contains(e.target))return block(e);
      if(e.type==='click')clicked=key;
    }
    const gated=['pointerdown','mousedown','click','keydown','beforeinput','paste','drop','dblclick','contextmenu','submit','copy','cut','dragstart'];
    const observer=new w.MutationObserver(changed);
    // Zoom only the original image inside its native clipped preview. No second renderer.
    // Boolean uses a short ease; a 0..1 progress value is deterministic for film capture.
    function zoom(arg) {
      const image=targets().image;
      if(!image?.naturalHeight)return;
      const p=typeof arg==='number'?Math.max(0,Math.min(1,arg)):(arg?1:0);
      const w=image.clientWidth,h=image.clientHeight;
      const from=Math.min(w/image.naturalWidth,h/image.naturalHeight);
      const to=h/306; // allow a third line in the native 2x PNG
      const z=to/from;
      const x=Math.max(0,image.naturalWidth*to/2-w/2);
      const y=(image.naturalHeight/2-330)*to;
      image.style.transition=typeof arg==='number'?'none':'transform .42s cubic-bezier(.22,.61,.36,1)';
      image.style.transform='translate('+x*p+'px,'+y*p+'px) scale('+(1+(z-1)*p)+')';
    }
    function command(name,arg) {
      if(disposed)return;
      if(name==='visible')frame.style.visibility=arg?'visible':'hidden';
      else if(name==='zoom')zoom(arg);
      else if(name===keys[stage])targets()[name]?.click();
    }
    function destroy(){
      if(disposed)return;
      disposed=true;
      observer.disconnect();
      for(const name of gated)w.removeEventListener(name,event,true);
      d.removeEventListener('load',changed,true);
      app?.unmount(root);
      frame.remove();
    }
    try{
      for(const name of gated)w.addEventListener(name,event,true);
      d.addEventListener('load',changed,true);
      observer.observe(root,{childList:true,subtree:true,attributes:true,attributeFilter:['data-compact-export-selected-count','data-compact-export-controls-open','src','aria-disabled']});
      app.mount(root,{
        assistantName:copy.name,chatSurfaceMode:'compact',compactChatState:'input',messages:rows,
        compactHistoryOpenRequest:{id:'d13-history',open:true,reason:'lesson'},
        compactToolDrawerOpenRequest:{id:'d13-tools',open:true,reason:'lesson'},
        onComposerSubmit:()=>false
      });
      for(let i=0;i<120;i++){
        await new Promise(resolve=>requestAnimationFrame(resolve));
        if(targets().export?.getBoundingClientRect().width && select('.compact-export-history-bubble')){
          frame.style.visibility=opts.visible===false?'hidden':'visible';
          return {frame,targets,do:command,destroy};
        }
      }
      throw Error(copy.exportError);
    } catch(error) {destroy();throw error}
  };
}

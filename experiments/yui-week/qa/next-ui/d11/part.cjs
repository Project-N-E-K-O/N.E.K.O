'use strict';

// The same bundled /memory_browser document as week one, including its real
// template, localized strings, isolated browser storage and in-frame HTTP fixture.
const bundleMemory = require('../../../memory.cjs');
const {candy:example} = require('../../../memory-copy.cjs');
const inline = code => '<script>\n' + code.replace(/<\/script/gi,'<\\/script') + '\n</script>';

// This runs after the shared fixture but before any memory browser code.
function practice(data) {
  const person = data.name;
  const sample = {id:'candy', kind:'persona', entity:'user', text:data.original, strength:4};
  const local = window.fetch;
  window.fetch = async (input, init={}) => {
    const url = decodeURIComponent(String(input).split('?')[0]);
    const method = init.method || 'GET';
    if (method === 'GET') {
      if (url === '/api/memory/overview/' + person) return Response.json({
        success:true, character_name:person,
        imprint:{stats:{companion_days:11, total_messages:1, facts_total:1, imprint_persona_count:1, confirmed_reflections_count:0}},
        memories:{groups:{about_you:[sample], relationship:[], growth:[]}}
      });
      if (url === '/api/memory/lineage/' + person) return Response.json({
        success:true, target:sample,
        steps:{conversations:[{role:'human',text:data.quote}], facts:[], reflections:[]}
      });
      if (url === '/api/config/page_config') return Response.json({});
      if (url === '/api/memory/recent_file') return Response.json({
        content:JSON.stringify([{type:'human',data:{type:'human',content:data.quote,additional_kwargs:{},response_metadata:{}}}]),
        fingerprint:'practice',identity_token:'demo'
      });
      return local(input,init);
    }
    if (method === 'POST' && url === '/api/memory/persona/edit') {
      const body = JSON.parse(init.body);
      if (body.character_name === person && body.entry_id === sample.id &&
          body.entity === sample.entity && body.text === data.correction) {
        sample.text = data.correction;
        return Response.json({success:true});
      }
    }
    if (method === 'POST' && url === '/api/memory/related/' + person) {
      return Response.json({success:true, related:[]});
    }
    return Response.json({success:false},{status:403});
  };
  window.open=()=>null;
}

function mount(html,data) {
  window.WeekParts ||= {};
  window.WeekParts.next11 = async function next11(host,send=()=>{},opts={}) {
    const {left=574,top=63,width=980,height=713} = opts;
    const frame = document.createElement('iframe');
    frame.title=data.title;
    Object.assign(frame.style,{position:'absolute',left:left+'px',top:top+'px',width:width+'px',
      height:height+'px',border:'0',borderRadius:'22px',boxShadow:'0 12px 36px #31598430',
      background:'#fff',pointerEvents:'auto',visibility:'hidden'});
    const load = new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
    frame.srcdoc=html;
    host.append(frame);
    await load;
    const doc=frame.contentDocument, win=frame.contentWindow;
    const one=sel=>doc.querySelector(sel);
    let disposed=false;
    const drawerOpen=()=>!one('#memory-lineage-drawer').hidden;
    function targets() {
      if (disposed) return {};
      return {
        profile:one('#memory-tab-profile'),
        entry:one('[data-entry-key="persona:candy"] .profile-row'),
        why:one('[data-profile-focus$=":candy:why"]'),
        source:one('#memory-lineage-drawer .lineage-words'),
        dismiss:one('#memory-lineage-drawer-close'),
        edit:one('[data-profile-focus$=":candy:edit"]'),
        fill:one('textarea.profile-edit'),
        save:one('[data-profile-focus$=":candy:save"]'),
        close:one('.close-page-btn')
      };
    }
    function center(key) {
      const el=targets()[key];
      if(!el || !el.getClientRects().length) return;
      for(let box=el.parentElement; box && box!==doc.body; box=box.parentElement){
        if(box.scrollHeight<=box.clientHeight || !/auto|scroll/.test(win.getComputedStyle(box).overflowY)) continue;
        const r=el.getBoundingClientRect(), area=box.getBoundingClientRect();
        if(r.top<area.top+10 || r.bottom>area.bottom-10)
          box.scrollTop += r.top + r.height/2 - area.top - area.height/2;
      }
    }
    const emit = key=>{ if(!disposed)send(key,true); };
    function stop(event) {event.preventDefault(); event.stopImmediatePropagation();}
    let pending='';
    function check() {
      if(!pending||disposed)return;
      const t=targets();
      const ready={
        profile:t.profile?.getAttribute('aria-selected')==='true' && t.entry,
        entry:t.why,
        why:drawerOpen() && t.source?.textContent===data.quote,
        dismiss:!drawerOpen(),
        edit:t.fill,
        save:!t.fill && t.entry?.textContent.includes(data.correction)
      };
      if(!ready[pending])return;
      const key=pending;
      pending='';
      center(({profile:'entry',entry:'why',why:'source',dismiss:'edit',edit:'fill',save:'entry'})[key]);
      emit(key);
    }
    const changes=new win.MutationObserver(check);
    function handle(event){
      const t=targets();
      const key=Object.keys(t).find(k=>t[k]?.contains(event.target));
      const allowed=drawerOpen()?['dismiss']:['profile','entry','why','edit','fill','save','close'];
      if (event.type==='keydown' && event.key==='Tab') return;
      if (!allowed.includes(key))return stop(event);
      if (key==='save' && t.fill?.value!==data.correction) return stop(event);
      if (key==='entry' && (t.why || t.fill)) return stop(event);
      if (key==='profile' && t.profile.getAttribute('aria-selected')==='true') return stop(event);
      if(event.type==='keydown'){
        if(event.key==='Enter'||event.key===' '){
          if(key==='fill'||key==='entry'){stop(event);if(!event.repeat)t[key].click();}
          return;
        }
        return stop(event);
      }
      if(['mousedown','pointerdown'].includes(event.type))return;
      if(event.type!=='click')return stop(event);
      if(key==='close'){stop(event);emit(key);return;}
      if(key==='fill'){
        stop(event);
        t.fill.focus({preventScroll:true});
        t.fill.setRangeText(data.correction,0,t.fill.value.length,'end');
        t.fill.dispatchEvent(new win.InputEvent('input',{bubbles:true,inputType:'insertReplacementText',data:data.correction}));
        emit(key);
        return;
      }
      pending=key;
      win.requestAnimationFrame(check);
    }
    const types=['pointerdown','mousedown','click','keydown','contextmenu','beforeinput','paste','drop','dblclick'];
    const command=(name,arg)=>{
      if(disposed)return;
      if(name==='visible')frame.style.visibility=arg?'visible':'hidden';
      if(name==='center')center(arg);
    };
    function destroy(){
      if(disposed)return;
      disposed=true;
      changes.disconnect();
      for(const type of types)doc.body.removeEventListener(type,handle,true);
      frame.remove();
    }
    try{
      for(let i=0;i<120&&!targets().entry;i++)await new Promise(resolve=>requestAnimationFrame(resolve));
      if(!targets().entry)throw Error(data.error);
      for(const type of types)doc.body.addEventListener(type,handle,true);
      changes.observe(doc.body,{childList:true,subtree:true,attributes:true,attributeFilter:['hidden','aria-selected']});
      command('visible',opts.visible!==false);
      return {frame,targets,do:command,destroy};
    }catch(e){ destroy();throw e; }
  };
}

module.exports=()=>{
  const payload=JSON.stringify(example);
  const init=inline('('+practice.toString()+')('+payload+');');
  // The product normally notifies the parent after a write. In this isolated
  // example only the iframe's in-memory object changes; no desktop notification.
  const doc=bundleMemory.document(init)
    .replace(/function notifyMainWindowMemoryEdited\(characterName\) \{[\s\S]*?^    \}/m,
      'function notifyMainWindowMemoryEdited() {}');
  if(!doc.includes('function notifyMainWindowMemoryEdited() {}')) throw Error('Memory fixture hook unavailable');
  return inline('('+mount.toString()+')('+JSON.stringify(doc)+','+payload+');');
};

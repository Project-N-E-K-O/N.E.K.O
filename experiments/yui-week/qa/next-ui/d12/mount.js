function install(offlineChat,copy){
  window.WeekParts ||= {};
  window.WeekParts.next12=async function next12(host,send=()=>{},opts={}) {
    const {left=574,top=63,width=980,height=713}=opts;
    const scale=Math.min(width/620,height/451);
    const frame=document.createElement('iframe');
    frame.title=copy.title;
    Object.assign(frame.style,{
      position:'absolute',left:left+'px',top:top+'px',width:'620px',height:'451px',
      transformOrigin:'0 0',transform:'scale('+scale+')',
      border:'0',background:'transparent',pointerEvents:'auto',visibility:'hidden'
    });
    const ready=new Promise(resolve=>frame.addEventListener('load',resolve,{once:true}));
    frame.srcdoc=offlineChat;
    host.append(frame);
    await ready;
    const win=frame.contentWindow,doc=frame.contentDocument;
    const app=win?.NekoChatWindow, root=doc?.getElementById('react-chat-window-root');
    if(!app||!root){frame.remove();throw Error(copy.chatError);}
    const request=copy.request;
    const saved=win.t('workNote.saved');
    const taskId='role-action:lesson-worknote';
    const questionId='demo-save-note';
    const ask={
      type:'nekopower_ask',taskId,questionId,title:win.t('common.confirm'),
      question:{id:questionId,kind:'confirmation',title_key:'common.confirm',question:win.t('workNote.confirmSave')},
      state:'pending',noNote:false
    };
    function line(role,body,index) {
      const author={assistant:copy.name,user:copy.user,system:'N.E.K.O.'}[role];
      return {id:'example-'+index,role,author,time:'',createdAt:index,sortKey:index,status:'sent',
        blocks:[{type:'text',text:body,plain_text:true}]};
    }
    const prelude=[line('user',copy.start,1),line('assistant',copy.reply,2)];
    const note=line('user',request,3);
    const confirm={id:'nekopower-ask-'+taskId+'-'+questionId,role:'system',author:win.t('agent.ask.title'),
      time:'',createdAt:4,sortKey:4,blocks:[ask]};
    const receipt=line('system',saved,5);
    let phase='draft',serial=0,disposed=false,visible=opts.visible!==false;
    const uid=()=>'note-practice-'+ ++serial;
    const history=open=>({id:uid(),open,reason:'lesson'});
    const targets=()=>{
      if (disposed || !visible) return {};
      const answer=key=>phase==='confirm'
        ? doc.querySelector('#compact-nekopower-ask-prompt [data-confirm="'+key+'"]')
          || root.querySelector('[data-confirm="'+key+'"]')
        : null;
      return {
        send:phase==='draft'?root.querySelector('button.compact-input-tool-toggle[data-face="send"]'):null,
        confirm:answer('yes'),decline:answer('no'),
        saved:phase==='saved'?root.querySelector('[data-compact-export-history-message-id="'+receipt.id+'"] .compact-export-history-bubble'):null
      };
    };
    const props={
      chatSurfaceMode:'compact',compactChatState:'input',assistantName:copy.name,
      messages:prelude,rollbackDraft:request,_rollbackKey:uid(),compactHistoryOpenRequest:history(true),
      onComposerSubmit({text}){
        if(disposed||phase!=='draft'||!visible||text!==request)return false;
        phase='confirm';
        mount({messages:[note,confirm],rollbackDraft:'',_rollbackKey:uid(),
          compactHistoryOpenRequest:history(true)});
        send('send',true);
        return false;
      },
      onMessageAction(message,action){
        const p=action?.payload;
        if(disposed||phase!=='confirm'||!visible||message.id!==confirm.id||
          action.action!=='nekopower_ask_answer'||p?.taskId!==taskId||
          p.questionId!==questionId||!['yes','no'].includes(p.choice))return;
        const accepted=p.choice==='yes';
        phase=accepted?'saved':'declined';
        mount({messages:accepted?[note,receipt]:[note],compactHistoryOpenRequest:history(true)});
        send(accepted?'confirm':'decline',true);
      }
    };
    function mount(patch){
      if(!disposed) app.mount(root,Object.assign(props,patch));
    }
    function guard(e){
      const t=targets();
      const button=e.target.closest?.('button');
      if(button && (button===t.send||button===t.confirm||button===t.decline))return;
      if(e.type==='keydown' && e.key==='Tab')return;
      e.preventDefault();e.stopImmediatePropagation();
    }
    const gated=['pointerdown','mousedown','keydown','click','beforeinput','paste','drop','contextmenu'];
    for (const k of gated)doc.addEventListener(k,guard,true);
    function destroy(){
      if(disposed)return;
      disposed=true;
      for (const k of gated)doc.removeEventListener(k,guard,true);
      app.unmount(root);
      frame.remove();
    }
    function command(name,arg){
      if(disposed)return;
      if(name==='visible'){
        visible=!!arg;
        frame.style.visibility=visible?'visible':'hidden';
      } else if(name==='send'||name==='confirm'||name==='decline')targets()[name]?.click();
    }
    try {
      mount({});
      for(let i=0;i<90;i++){
        if(root.querySelector('button.compact-input-tool-toggle[data-face="send"]')){
          frame.style.visibility=visible?'visible':'hidden';
          return {targets,do:command,destroy,frame};
        }
        await new Promise(resolve=>requestAnimationFrame(resolve));
      }
      throw Error(copy.sendError);
    } catch(e){destroy();throw e;}
  };
}

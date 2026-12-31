function registerCandy(doc, defaultPhoto, copy) {
  window.WeekParts ||= {};
  window.candyWords=copy;
  window.WeekParts.candy=async function(host,send=()=>{},opts={}) {
    const frame=document.createElement('iframe');
    frame.title=copy.frameTitle;
    const {left=574,top=48,width=980,height=724,readySugar=false,animated=false}=opts;
    Object.assign(frame.style,{position:'absolute',left:left+'px',top:top+'px',width:width+'px',height:height+'px',
      boxSizing:'border-box',border:'0',borderRadius:'24px',boxShadow:'0 9px 32px rgba(44,87,130,.16)',
      background:'transparent',pointerEvents:'auto',visibility:'hidden'});
    const photo=source=>source?.toDataURL?.('image/png')||source||defaultPhoto;
    const loaded=new Promise((resolve,reject)=>{
      frame.addEventListener('load',resolve,{once:true});
      frame.addEventListener('error',reject,{once:true});
    });
    frame.srcdoc=doc;
    host.appendChild(frame);
    await loaded;
    const view=frame.contentWindow, page=frame.contentDocument;
    if(!view?.candyReady)throw Error('Offline card maker did not initialise');
    view.candySend=send;
    const api=await view.candyInit(photo(opts.portrait),readySugar,animated);
    frame.style.visibility='visible';
    const targets=()=>({
      sugar:api.sugar(), variant:api.change(),close:page.querySelector('#back-btn'),
      placed:page.querySelector('.sticker-placed'), preview:page.querySelector('#card-portrait-area')
    });
    return {frame,targets, state:api.state,
      do(cmd,arg){
        if(cmd==='visible')frame.style.visibility=arg?'visible':'hidden';
        else if(cmd==='portrait')return api.portrait(photo(arg));
        else if(cmd==='center')api.center();
        else if(cmd==='align')api.align();
        else if(cmd==='place' && animated)api.place(arg);
        else if(cmd==='clean')api.clean();
        else if(cmd==='focus')api.focus();
        else if(cmd==='sugar'||cmd==='variant'||cmd==='close')targets()[cmd]?.click();
      },
      destroy(){view.candySend=()=>{};frame.remove();}
    };
  };
}

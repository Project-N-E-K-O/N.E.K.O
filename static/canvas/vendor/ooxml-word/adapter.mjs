import {registerDocxEditor,normalizeEditorLocale} from 'ooxml-ui/docx';
import {createDocument,saveDocx} from 'ooxml-core/docx';
import {detectDocumentFormat,loadDocument} from 'ooxml-core/docx/load';
import {TextSelection} from 'prosemirror-state';

const mime='application/vnd.openxmlformats-officedocument.wordprocessingml.document';
if (!customElements.get('docx-editor')) registerDocxEditor();
const bytesOf=async input=>{
  const value=typeof input?.arrayBuffer==='function' ? await input.arrayBuffer() : input;
  if (ArrayBuffer.isView(value)) return new Uint8Array(value.buffer,value.byteOffset,value.byteLength).slice();
  if (Object.prototype.toString.call(value)==='[object ArrayBuffer]') return new Uint8Array(value).slice();
  throw new TypeError('Word document bytes are required');
};
const docxName=name=>(name || 'Document').replace(/\.[^.]+$/,'')+'.docx';

async function convert(input,title='Document.docx') {
  const bytes=await bytesOf(input), format=detectDocumentFormat(bytes);
  if (format==='docx') return {bytes,format,converted:false,title};
  // The library owns detection, parsing and conversion. Keep its complete loaded
  // session so headers, media and unsupported package parts use the native writer.
  const session=await loadDocument(bytes);
  const output=await (session.saveDocx ? session.saveDocx() : session.save());
  if (detectDocumentFormat(output)!=='docx') throw new Error('This document cannot be safely converted to DOCX');
  return {bytes:new Uint8Array(output),format,converted:true,title:docxName(title)};
}

function mount(container,{bytes,title='Document.docx',readOnly=false,focused=false,locale='en',newDocumentName='Document.docx',
  onReady,onChange,onError,onSave,onSaveAs,onOpen,onNew}={}) {
  const element=document.createElement('docx-editor');
  element.locale=normalizeEditorLocale(locale);
  element.googleFonts=false;
  element.reviewAuthor='NEKO';
  element.fileName=title;
  element.readOnly=readOnly;
  element.style.cssText='display:block;width:100%;height:100%';
  element.toggleAttribute('data-neko-focused',!!focused);
  let disposed=false,loading=true,settled=false,resolve,reject;
  const ready=new Promise((res,rej)=>{resolve=res;reject=rej;});
  ready.catch(()=>{});
  const report=reason=>{
    if (disposed) return;
    const error=reason instanceof Error ? reason : new Error(String(reason));
    if (!settled) reject(error);
    onError?.(error);
  };
  const perform=callback=>Promise.resolve().then(callback).catch(report);
  function closeBackstage() {
    element.shadowRoot?.querySelector('office-ui-backstage')?.close();
  }
  const fileCommand=event=>{
    const command=event.detail?.command;
    const action=command==='save' ? onSave : command==='saveAs' ? onSaveAs :
      command==='open' ? onOpen : command==='new' ? onNew : null;
    if (!action) return;
    event.preventDefault();
    closeBackstage();
    perform(async()=>{
      if (command==='new') {
        const data=await saveDocx(createDocument());
        return action(new File([data],newDocumentName,{type:mime}));
      }
      return action();
    });
  };
  const change=event=>{if (!loading && !disposed) onChange?.(event.detail);};
  const error=event=>report(event.detail);
  element.addEventListener('file-command',fileCommand);
  element.addEventListener('document-change',change);
  element.addEventListener('document-error',error);
  container.replaceChildren(element);
  const handle={
    element,ready,
    exportDocx:async()=>{await ready;if(disposed)throw new Error('Editor closed');return new Blob([await element.saveBytes()],{type:mime});},
    setZoom:n=>ready.then(()=>{if (!disposed) element.getStatusProps().onZoomChange(n*100);}),
    getZoom:()=>element.getStatusProps().zoom/100 || 1,
    currentPage:()=>element.getNavigationProps().page || 1,
    goToPage:page=>element.getNavigationProps().onGoToPage(page),
    viewport:()=>element.shadowRoot?.querySelector('.dve-canvas'),
    pages:()=>[...element.shadowRoot?.querySelectorAll('.dve-print-page') || []],
    getSession:()=>{
      const viewport=handle.viewport(), range=element.getTextSelection();
      const selection=element.core?.view?.state.selection;
      return {version:1,zoom:handle.getZoom(),page:handle.currentPage(),
        scroll:{top:viewport?.scrollTop || 0,left:viewport?.scrollLeft || 0},
        selection:range&&Number.isFinite(selection?.anchor)&&Number.isFinite(selection.head)
          ? {...range,anchor:selection.anchor,head:selection.head} : range,undoTransfer:false};
    },
    restoreSession:async(session,{focus=false}={})=>{
      await ready;
      if(disposed)throw new Error('Editor closed');
      if(session?.version!==1)throw new Error('Invalid editor state');
      if(Number.isFinite(session.zoom)&&session.zoom>0)await handle.setZoom(session.zoom);
      if(Number.isSafeInteger(session.page)&&session.page>0)handle.goToPage(session.page);
      await element.updateComplete;
      const view=element.core?.view;
      if(session.selection&&view){
        const doc=view.state.doc, at=position=>doc.resolve(Math.max(0,Math.min(position,doc.content.size)));
        const {from,to,anchor,head}=session.selection;
        const directed=Number.isFinite(anchor)&&Number.isFinite(head);
        view.dispatch(view.state.tr.setSelection(TextSelection.between(at(directed?anchor:from),at(directed?head:to))));
      }
      if(focus)element.focusText();
      const viewport=handle.viewport();
      if(viewport){
        if(Number.isFinite(session.scroll?.top))viewport.scrollTop=Math.max(0,session.scroll.top);
        if(Number.isFinite(session.scroll?.left))viewport.scrollLeft=Math.max(0,session.scroll.left);
      }
    },
    fit:mode=>ready.then(()=>{
      if (disposed) return;
      const viewport=handle.viewport(),page=handle.pages()[0];
      if (!viewport || !page) return;
      const rect=page.getBoundingClientRect(),current=handle.getZoom();
      const scale=(viewport.clientWidth-16)/rect.width;
      const factor=mode==='page' ? Math.min(scale,(viewport.clientHeight-16)/rect.height) : scale;
      if (Number.isFinite(factor) && factor>0) element.getStatusProps().onZoomChange(current*factor*100);
    }),
    setFocused:flag=>{if(!disposed)element.toggleAttribute('data-neko-focused',!!flag);},
    focus:()=>{if(!disposed)element.focusText();},
    markClean:()=>{if(!disposed)element.markClean();},
    get dirty(){return element.dirty;},
    getTrackChanges:()=>!!element.documentModel?.trackChanges || !!(element.documentModel?.protection?.enforced && element.documentModel.protection.edit==='trackedChanges'),
    setTrackChanges:async(flag,author)=>{
      await ready;if(disposed)return;
      if (author) element.reviewAuthor=author;
      if (!!flag===handle.getTrackChanges()) return;
      // Use the native ribbon command, which records this setting in ProseMirror
      // history and enforces document protection. Never replace documentModel.
      element.shadowRoot.querySelector('.dve-ribbon').dispatchEvent(new CustomEvent('ribbon-action',{
        detail:{type:'review',key:'trackChanges'},bubbles:true}));
    },
    destroy(){
      if(disposed)return;disposed=true;
      element.removeEventListener('file-command',fileCommand);
      element.removeEventListener('document-change',change);
      element.removeEventListener('document-error',error);element.remove();
      if(!settled)reject(new DOMException('Editor closed','AbortError'));
    }
  };
  (async()=>{
    const input=await bytesOf(bytes);if(disposed)return;
    await element.load(input,title);if(disposed)return;
    await element.updateComplete;
    const style=document.createElement('style');
    style.textContent=`
      *{scrollbar-width:none}*::-webkit-scrollbar{display:none;width:0;height:0}
      .dve-frame{border:0;box-shadow:none;background:transparent}
      .dve-canvas{padding:8px;background:transparent}
      .dve-print-page,.dve-paper{box-shadow:none!important}
      :host(:not([data-neko-focused])) .dve-frame>:is(.dve-titlebar,.dve-ribbon,[data-quick-access-row],.dve-status){display:none!important}
      :host(:not([data-neko-focused])) .dve-body>:not(.dve-canvas){display:none!important}
      :host(:not([data-neko-focused])) .dve-canvas>:is(.dve-header,.dve-footer){display:none!important}
    `;
    element.shadowRoot.append(style);
    element.getNavigationProps().onViewModeChange('print');
    loading=false;settled=true;resolve(handle);onReady?.(handle);
  })().catch(report);
  return handle;
}
window.WordEditorKit={mount,convert,mime};

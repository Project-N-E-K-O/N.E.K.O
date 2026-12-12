import {EditorView, lineNumbers, drawSelection, keymap} from '@codemirror/view';
import {history, historyField, historyKeymap, defaultKeymap, indentWithTab} from '@codemirror/commands';
import {EditorState, Compartment} from '@codemirror/state';
import {defaultHighlightStyle, syntaxHighlighting, StreamLanguage} from '@codemirror/language';
import {search, searchKeymap} from '@codemirror/search';
import {javascript} from '@codemirror/lang-javascript';
import {python} from '@codemirror/lang-python';
import {json} from '@codemirror/lang-json';
import {html} from '@codemirror/lang-html';
import {css} from '@codemirror/lang-css';
import {xml} from '@codemirror/lang-xml';
import {yaml} from '@codemirror/lang-yaml';
import {sql} from '@codemirror/lang-sql';
import {shell} from '@codemirror/legacy-modes/mode/shell';
const languages = {
  js:javascript, javascript, jsx:()=>javascript({jsx:true}), ts:()=>javascript({typescript:true}),
  tsx:()=>javascript({typescript:true,jsx:true}), py:python, python, json, html, css, xml, yaml, yml:yaml,
  sql, sh:()=>StreamLanguage.define(shell), bash:()=>StreamLanguage.define(shell),
};
class CodeMaterial extends HTMLElement {
  get readOnly() { return this.hasAttribute('readonly'); }
  set readOnly(value) {
    if (!!value === this.readOnly) return;
    this.toggleAttribute('readonly', !!value); this.configureEditing();
  }
  configureEditing() {
    if (this.view) this.view.dispatch({effects:this.editing.reconfigure(this.editingExtensions())});
  }
  editingExtensions() {
    return [
      EditorState.readOnly.of(this.readOnly), EditorView.editable.of(!this.readOnly),
    ];
  }
  focusEditor() { this.view?.focus(); }
  connectedCallback() {
    const source = this.querySelector('textarea');
    if (!source || this.view) return;
    const extension = this.dataset.lang?.toLowerCase();
    const language = Object.hasOwn(languages, extension) ? languages[extension] : undefined;
    this.editing = new Compartment();
    this.extensions = [
        lineNumbers(), drawSelection(), history(), search(),
        keymap.of([indentWithTab,...searchKeymap,...historyKeymap,...defaultKeymap]),
        syntaxHighlighting(defaultHighlightStyle), language?.() || [],
        EditorView.contentAttributes.of({'data-code-editor':'','aria-label':source.getAttribute('aria-label'),'aria-multiline':'true'}),
        EditorView.updateListener.of(update=>{
          if (this.applyingSession) return;
          if (update.docChanged) {
            source.value = update.state.doc.toString();
            this.dispatchEvent(new Event('input', {bubbles:true}));
          }
          // Configuration-only transactions (such as the read-only toggle) are not reading-state changes.
          if (update.docChanged || update.selectionSet)
            this.dispatchEvent(new Event('sessionchange', {bubbles:true}));
        }),
      ];
    this.view = new EditorView({
      parent:this, doc:source.value, extensions:[...this.extensions,this.editing.of(this.editingExtensions())],
    });
    this.scrolled = () => {
      const quiet=this.restoredScroll;
      this.restoredScroll=null;
      if(quiet&&this.view.scrollDOM.scrollTop===quiet.top&&this.view.scrollDOM.scrollLeft===quiet.left)return;
      if (!this.applyingSession) this.dispatchEvent(new Event('sessionchange', {bubbles:true}));
    };
    this.view.scrollDOM.addEventListener('scroll',this.scrolled,{passive:true});
  }
  get value() { return this.querySelector('textarea').value; }
  getSession() {
    if (!this.view) throw new Error('Code editor unavailable');
    return {version:1,state:this.view.state.toJSON({history:historyField}),
      scroll:{top:this.view.scrollDOM.scrollTop,left:this.view.scrollDOM.scrollLeft}};
  }
  setSession(session) {
    if (!this.view || session?.version!==1 || typeof session.state?.doc!=='string')
      throw new Error('Invalid code editor session');
    const json={...session.state,selection:session.state.selection || {ranges:[{anchor:0,head:0}],main:0}};
    const state=EditorState.fromJSON(json,{extensions:[...this.extensions,this.editing.of(this.editingExtensions())]},{history:historyField});
    this.applyingSession=true;
    try {
      this.view.setState(state);
      this.querySelector('textarea').value=state.doc.toString();
      const restoreScroll=()=>{
        if(this.view?.state!==state)return;
        const before={top:this.view.scrollDOM.scrollTop,left:this.view.scrollDOM.scrollLeft};
        this.view.scrollDOM.scrollTop=Number.isFinite(session.scroll?.top)?Math.max(0,session.scroll.top):0;
        this.view.scrollDOM.scrollLeft=Number.isFinite(session.scroll?.left)?Math.max(0,session.scroll.left):0;
        const after={top:this.view.scrollDOM.scrollTop,left:this.view.scrollDOM.scrollLeft};
        if(before.top!==after.top||before.left!==after.left)this.restoredScroll=after;
      };
      restoreScroll();
      this.view.requestMeasure({read:()=>null,write:restoreScroll});
    } finally { this.applyingSession=false; }
  }
  disconnectedCallback() {
    this.view?.scrollDOM.removeEventListener('scroll',this.scrolled);
    this.view?.destroy(); this.view=null;
  }
}
customElements.define('neko-inline-code',CodeMaterial);

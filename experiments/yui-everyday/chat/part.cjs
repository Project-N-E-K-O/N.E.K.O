'use strict';

// The lesson uses the same production React compact composer and its choice
// portal. It receives a private srcdoc instead of the app's chat session.
const fs = require('node:fs');
const path = require('node:path');
const base = path.resolve(__dirname, '../../../static');
const read = name => fs.readFileSync(path.join(base, name), 'utf8');
const data = name => 'data:image/' + path.extname(name).slice(1) + ';base64,' +
  fs.readFileSync(path.join(base, name), 'base64');
const inline = source => '<script>\n' + source.replace(/<\/script/gi, '<\\/script') + '\n</script>\n';

function isolate(words) {
  const empty = { length:0, key:()=>null, getItem:()=>null, setItem(){}, removeItem(){}, clear(){} };
  for (const key of ['localStorage','sessionStorage'])
    Object.defineProperty(window, key, {value:empty});
  for (const key of ['indexedDB','BroadcastChannel'])
    Object.defineProperty(window, key, {value:undefined});
  window.i18next = {language:document.documentElement.lang};
  window.__NEKO_MULTI_WINDOW__ = true;
  window.__nekoDesktopCompactLayout = {compactChoicePlacement:'above'};
  window.open = () => null;
  // Never initialize backend services. Native catalog refresh already tolerates
  // being offline, and a text submission goes straight to the host callback.
  window.fetch = () => Promise.reject(new TypeError('Offline practice'));
  window.t = (key,opts={}) => {
    const text = key.split('.').reduce((node,k)=>node?.[k], words);
    if (typeof text !== 'string') return typeof opts === 'string' ? opts : opts?.defaultValue ?? key;
    return text.replace(/\{\{(\w+)\}\}/g, (match,k)=>opts?.[k] ?? match);
  };
}

function register(sourceDoc, userLabel, assistant, title) {
  const keys = ['one','two','three'];
  const source = 'new_user_icebreaker';
  const text = v => typeof v === 'string' && !!v.trim();
  window.WeekParts ||= {};
  window.WeekParts.chat = async function chat(host, send, opts={}) {
    const {day,question,choices,history=[],compose=false} = opts;
    if (compose && choices!=null) throw new TypeError('Use compose or choices, not both.');
    if (!compose && (!text(question) || !Array.isArray(choices) || ![2,3].includes(choices.length) || !choices.every(text)))
      throw new TypeError('Expected a question and 2 or 3 nonempty choices.');
    const name = text(opts.name) ? opts.name.trim() : assistant;
    const options = compose ? [] : choices.map((label,i)=>({choice:keys[i],label:label.trim()}));
    const frame = document.createElement('iframe');
    frame.title = title;
    frame.setAttribute('allow', "camera 'none'; microphone 'none'; display-capture 'none'");
    // At desktop scale the visible rectangle is (70,225)–(710,760).
    frame.style.cssText = 'position:absolute;inset:0;width:1600px;height:900px;border:0;pointer-events:auto;transform-origin:0 0;transform:scale(1.12);clip-path:inset(201px 966px 221px 62.5px)';
    const loaded = new Promise(resolve=>frame.addEventListener('load', resolve, {once:true}));
    frame.srcdoc = sourceDoc;
    host.append(frame);
    await loaded;
    const win = frame.contentWindow;
    const doc = frame.contentDocument;
    const app = win?.NekoChatWindow;
    const root = doc?.getElementById('react-chat-window-root');
    if (!app || !root) {
      frame.remove();
      throw new Error('Compact chat component did not load.');
    }

    // Choice buttons mount in React's portal. Local text mode instead uses
    // the original composer with browser pairing and all attachments disabled.
    root.inert = !compose;
    let disposed=false, selected=false, replied=false, serial=0;
    const request = () => ({id:'open-'+(++serial),open:true,reason:'lesson'});
    function line(role, label) {
      const index = ++serial;
      return {
        id:'everyday-'+index, role, author:role==='user'?userLabel:name,
        avatarLabel:Array.from(role==='user'?userLabel:name)[0].toUpperCase(),
        time:'', createdAt:index, blocks:[{type:'text',text:label.trim()}],
        status:'sent', sortKey:index
      };
    }
    // Plain strings are her previous words. A user line can be passed as
    // {role:'user',text:'...'} without importing any real chat history.
    const prior = (Array.isArray(history)?history:[history]).slice(-2)
      .map(item=>typeof item==='string'?{text:item}:item).filter(item=>text(item?.text))
      .map(item=>line(item.role==='user'?'user':'assistant',item.text));
    if (prior.length===2) {
      // Two lead-in messages need the full desktop width above the choices.
      frame.style.transform = 'none';
      frame.style.clipPath = 'inset(225px 890px 140px 70px)';
      const style = doc.documentElement.style;
      style.setProperty('--compact-surface-left','95px');
      style.setProperty('--compact-surface-top','682px');
      style.setProperty('--compact-surface-width','590px');
    }
    const prompt = text(question) ? line('assistant',question) : null;
    const props = {
      chatSurfaceMode:'compact',compactChatState:'input',assistantName:name,
      catLocalTextOnly:!!compose,
      messages:prompt?[...prior,prompt]:prior,compactHistoryOpenRequest:request(),
      choicePrompt:compose ? null : {source,gameType:source,sessionId:'everyday-'+(day ?? 15),options},
      onChoiceSelect(option,kind) {
        const choice = options.find(x=>x.choice===option.choice);
        if (kind!==source || disposed || selected || !choice) return;
        selected = true;
        props.choicePrompt = null;
        update([...props.messages.slice(-1),line('user',choice.label)]);
        send(choice.choice,true);
      },
      onComposerSubmit({text:value}) {
        if (!compose || disposed || selected || !text(value)) return false;
        selected=true;
        const submitted=value.trim();
        root.inert=true;
        update([...props.messages.slice(-1),line('user',submitted)]);
        send('input',submitted);
        return false; // No remote response or pending-send timer.
      }
    };
    function update(messages) {
      props.messages=messages;
      props.compactHistoryOpenRequest=request();
      app.mount(root,props);
    }
    function input() {
      return compose && !disposed ? root.querySelector('textarea.composer-input[data-compact-hit-region-id="input:text"]') : null;
    }
    function targets() {
      if (disposed || selected) return {};
      if (compose) return {
        input:input(),
        send:root.querySelector('button.compact-input-tool-toggle[data-face="send"][type="submit"]')
      };
      const [one,two,three] = doc.querySelectorAll('.compact-chat-choice-anchor .composer-choice-option');
      return {one,two,three};
    }
    function command(cmd,arg) {
      if (disposed) return;
      if (cmd==='visible') frame.style.visibility = arg ? 'visible' : 'hidden';
      if (cmd==='reply' && selected && !replied && text(arg)) {
        replied=true;
        const response=line('assistant',arg);
        update([...props.messages,response]);
        win.dispatchEvent(new win.CustomEvent('neko-assistant-turn-end',{detail:{turnId:response.id}}));
      }
    }
    function destroy() {
      if (disposed) return;
      disposed=true;
      try {app.unmount(root);} finally {
        props.messages=[];
        frame.remove();
      }
    }
    try {
      app.mount(root,props);
      for (let i=0;i<100;i++) {
        await new Promise(resolve=>requestAnimationFrame(resolve));
        const buttons=targets();
        const ready = compose ? buttons.input?.getBoundingClientRect().height>0
          : options.every(({choice})=>buttons[choice]?.getBoundingClientRect().height>0);
        if (ready) {
          if (compose) {
            // Keep the local exercise focused on its text and paw button.
            for (const item of doc.querySelectorAll(
              '.chat-clear-screen-button,.compact-history-visibility-handle,.compact-chat-minimize-ball,.compact-chat-resize-handle'
            )) item.inert=true;
            buttons.input.autocomplete='off';
            buttons.input.setAttribute('autocorrect','off');
            buttons.input.spellcheck=false;
            buttons.input.enterKeyHint='send';
          }
          return {frame,targets,input,do:command,destroy};
        }
      }
      throw new Error('Compact choices are missing.');
    } catch (e) {
      destroy();
      throw e;
    }
  };
}

const languages = ['zh-CN','zh-TW','ja','ko','en','es','pt','ru'];
const layout =
  'html,body{background:transparent!important;overflow:hidden}'+
  ':root{--compact-surface-left:98px;--compact-surface-top:580px;--compact-surface-width:500px}'+
  '.compact-chat-surface-shell{position:fixed;left:var(--compact-surface-left);top:var(--compact-surface-top);margin:0}'+
  // A recording cannot rely on hover to read the end of a translated line.
  '.compact-chat-choice-anchor .composer-choice-option-text{white-space:normal;overflow-wrap:anywhere}';

module.exports = function bundle(locale='zh-CN') {
  if (!languages.includes(locale))
    throw new RangeError('Unsupported compact chat locale');
  const words = JSON.parse(read('locales/'+locale+'.json'));
  const {name} = JSON.parse(fs.readFileSync(path.join(__dirname,'../locales',locale+'.json'),'utf8'));
  const ui = read('css/neko-ui.css').replaceAll('../assets/ui/refract-day.webp',data('assets/ui/refract-day.webp'));
  const css = read('react/neko-chat/neko-chat-window.css')
    .replace(/@font-face\s*\{[^}]+\}/g,'')
    .replaceAll('/static/assets/neko-idle/chat-minimized-yarn-ball-body.png',data('assets/neko-idle/chat-minimized-yarn-ball-body.png'));
  const component = read('react/neko-chat/neko-chat-window.iife.js')
    .replaceAll('/static/icons/chat_icon.png',data('icons/chat_icon.png'));
  const frame = '<!doctype html><html lang="'+locale+'" data-theme="light" data-neko-chat-font-preset="system"><head>'+
    '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">'+
    '<style>'+ui+'\n'+css+'\n'+
    layout+
    '</style></head><body><div id="react-chat-window-root"></div>'+
    inline('('+isolate.toString()+')('+JSON.stringify(words)+');')+
    inline(read('avatar/avatar-ui-icons.js'))+inline(component)+'</body></html>';
  const args=[frame,words.chat.exportUser,name,words.chat.reactWindowAriaLabel].map(v=>JSON.stringify(v));
  return inline('('+register.toString()+')('+args.join(',')+');');
};

// The app already ships the React bundle and styles. Only this stage's
// language is needed, and no app-shell code runs in the practice frame.
function installAppChat(isolate, register, languages, layout) {
  window.prepareYuiChat = async (lang, actorName) => {
    if (!languages.includes(lang)) throw new RangeError('Unsupported compact chat locale');
    const response = await fetch('/static/locales/'+lang+'.json', {
      mode:'same-origin', credentials:'omit', redirect:'error'
    });
    if (!response.ok) throw new Error('Could not load compact chat locale');
    const words = await response.json();
    // Neither a literal closing tag nor an HTML comment can break out of
    // the srcdoc script. The actor name is passed to React as plain data.
    const dictionary = JSON.stringify(words).replaceAll('<','\\u003c')
      .replaceAll('\u2028','\\u2028').replaceAll('\u2029','\\u2029');
    const frame = '<!doctype html><html lang="'+lang+'" data-theme="light" data-neko-chat-font-preset="system"><head>'+
      '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'self\' \'unsafe-inline\'; style-src \'self\' \'unsafe-inline\'; img-src \'self\' data:; font-src \'self\' data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">'+
      '<link rel="stylesheet" href="/static/css/neko-ui.css">'+
      '<link rel="stylesheet" href="/static/react/neko-chat/neko-chat-window.css">'+
      '<style>'+layout+'</style></head><body><div id="react-chat-window-root"></div>'+
      '<script>('+isolate.toString()+')('+dictionary+');</script>'+
      '<script src="/static/avatar/avatar-ui-icons.js"></script>'+
      '<script src="/static/react/neko-chat/neko-chat-window.iife.js"></script></body></html>';
    register(frame, words.chat.exportUser, actorName, words.chat.reactWindowAriaLabel);
  };
}

module.exports.app = function app() {
  return inline('('+installAppChat.toString()+')('+isolate.toString()+','+register.toString()+','+
    JSON.stringify(languages)+','+JSON.stringify(layout)+');');
};

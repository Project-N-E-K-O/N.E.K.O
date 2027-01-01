// Embedded in chat.cjs. The original React composer owns the tool states and
// its normal animations. All host responses come from this isolated lesson.
window.WeekParts ||= {};
window.WeekParts.chat = async function chat(host, send, opts = {}) {
  const day = Number(opts.day);
  const icebreaker = opts.question != null;
  const firstDay = day === 1 && !icebreaker;
  const ideasDay = day === 2 && !icebreaker;
  const valid = text => typeof text === 'string' && !!text.trim();
  if (icebreaker ? !valid(opts.question) : !firstDay && !ideasDay) {
    throw new Error(practice.missingQuestion);
  }
  if (!firstDay && (!Array.isArray(opts.choices) || opts.choices.length !== 2 || !opts.choices.every(valid))) {
    throw new Error(practice.missingChoices);
  }
  const keys = icebreaker ? ['one','two'] : ['A','B'];
  const answers = firstDay ? [] : opts.choices.map(text => text.trim());
  const frame = document.createElement('iframe');
  frame.title = practice.title;
  frame.setAttribute('allow', "camera 'none'; microphone 'none'; display-capture 'none'");
  frame.style.cssText = 'position:absolute;inset:0;width:1600px;height:900px;border:0;pointer-events:auto;clip-path:inset(225px 930px 140px 90px)';
  const loaded = new Promise(resolve => frame.addEventListener('load', resolve, { once: true }));
  // The original compact chat at desktop readability scale. Its hit targets
  // stay inside the iframe and the host maps them back to stage coordinates.
  frame.style.transformOrigin = '362px 366px';
  frame.style.transform = 'scale(1.16)';
  if (firstDay) frame.style.opacity = '0';
  frame.srcdoc = chatDocument;
  host.append(frame);
  await loaded;
  const doc = frame.contentDocument;
  const win = frame.contentWindow;
  const root = doc?.getElementById('react-chat-window-root');
  const app = win?.NekoChatWindow;
  if (!app || !root) {
    frame.remove();
    throw new Error(practice.loadFailed);
  }
  if (firstDay) doc.documentElement.dataset.lessonPrefill = '';

  // No plugins, saved drafts, uploads, messages or API calls escape this frame.
  win.__nekoDesktopCompactLayout = {compactChoicePlacement:'above'};
  win.fetch = async resource => {
    if (resource === '/api/avatar-tools') {
      const names = 'maxTools maxNameChars maxMeaningChars maxChangeImages maxImages maxInteractions maxLinks maxDelayMs maxImageBytes maxAudioBytes maxTotalBytes maxImagePixels maxAudioDurationMs';
      const limits = Object.fromEntries(names.split(' ').map(k => [k,1]));
      return win.Response.json({ok:true,items:[],limits});
    }
    return win.Response.json({plugins:[],items:[]});
  };
  const source = 'new_user_icebreaker';
  const choicePrompt = icebreaker ? {
    source, gameType:source, sessionId:'lesson-icebreaker-'+day,
    options:answers.map((label,i)=>({choice:keys[i],label}))
  } : null;
  function line(role,text,index) {
    const user = role === 'user';
    return {
      id:'icebreaker-'+role+'-'+index, role, author:user ? practice.user : practice.name,
      avatarUrl:user&&window.profilePortrait ? window.profilePortrait : undefined,
      time:'', createdAt:index, blocks:[{type:'text',text}], status:'sent', sortKey:index
    };
  }
  const opening = icebreaker ? [opts.question.trim()] : firstDay ? [practice.greeting] :
    [practice.mind,practice.guess];
  const initialMessages = opening.map((text,i)=>line('assistant', text, i+1));
  const names = {lollipop:'sugar',fist:'paw'};
  let sent = !firstDay, held = null, opened = false, history = firstDay || icebreaker;
  let disposed = false, serial = 0, selected = false, guessed = false, replied = false;
  const uid = () => 'lesson-' + ++serial;
  const request = open => ({id:uid(),open,reason:'lesson'});
  const emit = (key, value) => { if (!disposed) send(key, value); };
  const find = selector => root.querySelector(selector);
  function targets() {
    if (disposed) return {};
    const [A,B] = doc.querySelectorAll('.composer-galgame-option');
    if (icebreaker) return {one:A,two:B};
    return {
      send:find('button.compact-input-tool-toggle[data-face="send"]'),
      plus:find('button.compact-input-tool-plus[data-out="true"]') || find('button.compact-input-tool-toggle[type="button"]:not([data-face="send"])'),
      history:find('.compact-history-visibility-handle'),
      first:find('.compact-export-history-bubble'),
      sugar:find('[data-avatar-tool-id="lollipop"]'),
      paw:find('[data-avatar-tool-id="fist"]'),
      inspire:find('[data-compact-tool-id="galgame"]'),
      A,B
    };
  }
  function mount(patch) {
    if (disposed) return;
    Object.assign(props,patch);
    app.mount(root,props);
  }
  function showHistory(open) {
    mount({compactHistoryOpenRequest:request(open)});
  }
  function append(role,text,patch={}) {
    const next = line(role,text,props.messages.at(-1).sortKey+1);
    mount({...patch,messages:[...(role==='assistant'&&selected ? props.messages.slice(-2) : props.messages),next]});
    if (role==='assistant') {
      win.dispatchEvent(new win.CustomEvent('neko-assistant-turn-end',{detail:{turnId:next.id}}));
    }
  }
  // Both the real icebreaker and the real GalGame picker echo a choice as a
  // local bubble. The director appends her answer when its voice starts.
  function select(key) {
    const index = keys.indexOf(key);
    if (disposed || selected || index<0 || (!icebreaker && !props.galgameModeEnabled)) return;
    selected = true;
    append('user',answers[index],{
      choicePrompt:null,galgameModeEnabled:false,galgameOptions:[],
      compactHistoryOpenRequest:request(true)
    });
    emit(key,true);
  }
  const props = {
    chatSurfaceMode:'compact', compactChatState:'input', assistantName:practice.name,
    messages:initialMessages,choicePrompt,
    onChoiceSelect(option,kind) {
      if (icebreaker && kind===source) select(option.choice);
    },
    rollbackDraft:firstDay ? practice.draft : '', _rollbackKey:uid(),
    compactHistoryOpenRequest:request(history),
    galgameModeEnabled:false, galgameOptions:[],
    onComposerSubmit({text}) {
      if (disposed || sent || text !== practice.draft) return false;
      sent = true;
      delete doc.documentElement.dataset.lessonPrefill;
      append('user',text,{rollbackDraft:'',compactHistoryOpenRequest:request(true)});
      emit('send',true);
      return false; // Local practice, no server reply to await.
    },
    onAvatarToolStateChange({toolId}) {
      const key = names[toolId] || null;
      if (held === key) return;
      const before = held;
      held = key;
      if (before) emit(before,false);
      if (key) emit(key,true);
    },
    onGalgameModeToggle() {
      if (!ideasDay || selected) return;
      mount({
        // The closed history belongs to the previous exercise. With the
        // choices up, keep the current question and both replies in frame.
        messages:props.messages.slice(-1),
        galgameModeEnabled:true,galgameOptions:answers.map((text,i)=>({label:keys[i],text})),
        compactToolDrawerOpenRequest:request(false),
        compactHistoryOpenRequest:request(true)
      });
      emit('inspire',true);
    },
    onGalgameOptionSelect({label}) {
      if (ideasDay) select(label);
      return false; // Local practice, no server reply to await.
    }
  };
  const watch = new win.MutationObserver(() => {
    const {plus, history:bar} = targets();
    const nowOpen = plus?.getAttribute('aria-expanded') === 'true';
    if (plus && opened !== nowOpen) {
      opened = nowOpen;
      if (opened && history) showHistory(false);
      emit('plus',opened);
    }
    const nowHistory = bar?.getAttribute('aria-expanded') === 'true';
    if (bar && nowHistory !== history) {
      history = nowHistory;
      emit('history',history);
    }
  });
  // The rest of the toolbar is shown in its original layout, but is inert.
  const block = event => {
    const t = targets();
    const button = event.target.closest?.('button');
    const allowed = icebreaker ? (selected ? [] : keys) :
      firstDay ? (sent ? ['plus','sugar','paw','history'] : ['send']) :
      ['history','plus','sugar','paw','inspire','A','B'];
    if (button && allowed.some(k => t[k] === button)) return;
    if (event.type === 'keydown') {
      if (event.key === 'Escape' && (held || opened)) return;
      if (event.key === 'Enter' && firstDay && !sent && event.target.matches?.('textarea')) return;
      if (event.key === 'Tab') return;
    }
    event.preventDefault();
    event.stopImmediatePropagation();
  };
  const blocked = ['pointerdown','mousedown','click','keydown','beforeinput','paste','drop','contextmenu'];
  for (const type of blocked) doc.addEventListener(type,block,true);
  const move = e => emit('move',{x:e.clientX,y:e.clientY});
  doc.addEventListener('pointermove',move,true);

  function command(cmd,arg) {
    if (disposed) return;
    if (cmd === 'appendGuess' && ideasDay && !guessed && !selected && valid(arg)) {
      guessed = true;
      append('assistant',arg.trim());
    }
    if (cmd === 'reply' && selected && valid(arg) && replied !== arg) {
      replied = arg;
      append('assistant',arg.trim());
    }
    if (cmd === 'drop') mount({_avatarToolDeactivationKey:uid()});
    if (cmd === 'hideTools') mount({compactToolDrawerOpenRequest:request(false)});
    if (cmd === 'hideHistory') showHistory(false);
    if (cmd === 'showHistory') showHistory(true);
    if (cmd === 'visible') frame.style.visibility = arg ? 'visible' : 'hidden';
  }
  function destroy() {
    if (disposed) return;
    disposed = true;
    watch.disconnect();
    for (const type of blocked) doc.removeEventListener(type,block,true);
    doc.removeEventListener('pointermove',move,true);
    app.unmount(root);
    frame.remove();
  }
  try {
    mount({});
    for (let i=0; i<90; i++) {
      const t = targets();
      const ready = icebreaker ? keys.every(key => t[key]) :
        firstDay ? t.send && t.first && t.plus && find('textarea.composer-input')?.value === practice.draft :
        t.plus && t.history;
      if (ready) {
        if (firstDay) frame.style.removeProperty('opacity');
        if (!icebreaker) watch.observe(root,{attributes:true,attributeFilter:['aria-expanded'],subtree:true});
        return {targets,do:command,destroy};
      }
      await new Promise(resolve=>requestAnimationFrame(resolve));
    }
    throw new Error(practice.notReady);
  } catch (error) {
    destroy();
    throw error;
  }
};

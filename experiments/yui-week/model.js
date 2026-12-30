// Keep this as a real DOM window: every guide anchor is a visible app control.
window.WeekParts ||= {};
window.WeekParts.model = async function model(host, send, opts = {}) {
    const [{lang,name,html,messages,files}] = [/* BUNDLE */];
    const doc = host.ownerDocument;
    const shell = doc.createElement('div');
    const ctrl = new AbortController();
    const {signal} = ctrl;
    const one = selector => shell.querySelector(selector);
    const id = name => one('#' + name);
    const t = (key, fallback, data = {}) => (messages[key] || fallback || key)
        .replace(/\{\{(\w+)\}\}/g,(match,k)=>data[k] ?? match);
    shell.className = 'week-model nk nk-standalone-page model-manager-page';
    shell.lang = lang;
    shell.setAttribute('role','dialog');
    shell.setAttribute('aria-label', t('live2d.manager'));
    shell.innerHTML = html;
    host.appendChild(shell);
    for (const el of shell.querySelectorAll('[data-i18n]')) {
        if (el.childElementCount) continue;
        el.textContent = t(el.dataset.i18n);
        if (el.hasAttribute('data-text')) el.dataset.text = el.textContent;
    }
    for (const [key,attr] of [['data-i18n-aria','aria-label'],['data-i18n-title','title']]) {
        for (const el of shell.querySelectorAll('['+key+']')) el.setAttribute(attr,t(el.getAttribute(key)));
    }
    window.NekoIcons.hydrate(shell);

    // Keep all the model-manager geometry inside the right side of the scene.
    // The shared Live2D on the left is the preview. Do not start another rig.
    const style = doc.createElement('style');
    style.textContent = `
      .week-model.nk.model-manager-page {
        position:absolute; left:804px; top:68px; width:650px; height:692px;
        pointer-events:auto; border:1px solid var(--nk-card-edge); border-radius:var(--nk-r-card);
        box-shadow:var(--nk-shadow-3,var(--nk-shadow-2)); transform:translateZ(0); overflow:hidden;
      }
      .week-model.nk.model-manager-page .mm-page-header {position:absolute; --mm-header-h:74px; -webkit-app-region:no-drag}
      .week-model.model-manager-page .mm-header-lead {flex-wrap:wrap; row-gap:2px}
      .week-model.model-manager-page .mm-status-pill {max-width:100%}
      .week-model #sidebar.mm-sidebar {
        position:absolute; top:90px; left:50%; margin-left:-184px;
        width:368px; max-height:none; max-width:none; overflow:visible; transform:scale(1.18); transform-origin:top center; animation:none;
      }
      .week-model #sidebar-controls.sidebar-controls {overflow:visible}
      .week-model.nk [inert] {cursor:default}
      .week-model .mm-dropdown {animation:none;max-height:172px}
    `;
    shell.prepend(style);
    const backToMainBtn = id('backToMainBtn');
    const isModelManagerPopupWindow = () => true;
    const expr = id('expression-select-btn');
    const select = id('expression-select');
    const list = id('expression-dropdown');
    const play = id('play-expression-btn');
    const status = id('status-text');
    const loaded = t('live2d.modelLoaded',null,{name,model:'yui-lolita'});
    const xxyFile = 'expressions/xxy.exp3.json';
    const starItem = () => list.querySelector('[data-value="'+xxyFile+'"]');
    const opened = () => expr.getAttribute('aria-expanded') === 'true';
    id('sidebar').classList.add('mode-live2d');
    const modelText = id('live2d-model-select-text');
    modelText.dataset.text = modelText.textContent = 'yui-lolita';
    const vrmText = id('vrm-model-select-text');
    vrmText.dataset.text = vrmText.textContent = t('live2d.selectVRMModel');
    id('emotion-config-group').style.display = '';
    one('.neko-window-controls').hidden = true;
    const updateStatus = value => { status.textContent = value; status.title = value; };
    updateStatus(loaded);
    for (const branch of shell.querySelectorAll('.mm-workbench-head,.mm-section--model,.mm-section--links,.mm-sidebar-footer,#persistent-disclosure')) branch.inert = true;
    id('motion-select-btn').closest('.control-group').inert = true;

    // Scope the production DropdownManager's element lookups and listeners to
    // this one lesson. A replay never inherits the previous dropdown instance.
    const document = {
        getElementById:id,
        createElement:doc.createElement.bind(doc),
        addEventListener:(type,handler)=>doc.addEventListener(type,handler,{signal}),
        get activeElement(){return doc.activeElement;}
    };
    // The stock fallback list stays on the scaled stage. A native top-layer
    // popover would cover the film cursor, lesson highlight and subtitles.
    const DropdownManager = ((window) => {
        /* DROPDOWN */
        return DropdownManager;
    })({NekoIcons:window.NekoIcons,t});
    const motionManager = new DropdownManager(/* MOTION_OPTIONS */);
    const expressionManager = new DropdownManager(/* EXPRESSION_OPTIONS */);
    function updateMotionSelectButtonText() { motionManager.updateButtonText(); }
    function updateExpressionSelectButtonText() { expressionManager.updateButtonText(); }
    /* POPULATE */
    /* BACK */
    updateBackToMainButtonText();
    backToMainBtn.title = t('common.close');
    motionManager.enable();
    expressionManager.enable();
    updateSelectWithOptions(id('motion-select'),files.motion,t('live2d.selectMotion'),'motion');
    updateSelectWithOptions(select,files.expression,t('live2d.selectExpression'),'expression');
    id('play-motion-btn').disabled = false;
    play.disabled = false;
    play.inert = true;

    let disposed = false, statusTimer;
    const targets = () => disposed || shell.hidden ? {} : {
        expr, xxy:opened() ? starItem() : null, play, close:backToMainBtn
    };
    function afterOpen() {
        if (!opened() || disposed) return;
        // The stock list is scrollable. Reveal xxy without selecting it, so
        // the tutorial points at the visible option on small screens too.
        const item = starItem();
        if (item) {
            const items = expressionManager.getOptionItems();
            expressionManager.focusOptionAt(items,items.indexOf(item));
            list.scrollTop = list.scrollHeight;
        }
        send('expr',true);
    }
    expr.addEventListener('click',afterOpen);
    expr.addEventListener('keydown',event=>{
        if (event.key==='ArrowDown' || event.key==='ArrowUp') afterOpen();
    });
    select.addEventListener('change',()=>{
        if (disposed || shell.hidden) return;
        play.inert = select.value !== xxyFile;
        if (!play.inert) send('xxy','xxy');
    });
    play.addEventListener('click',()=>{
        if (disposed || shell.hidden) return;
        if (select.value!==xxyFile) return;
        clearTimeout(statusTimer);
        updateStatus(t('live2d.playingExpression',null,{expression:'xxy'}));
        statusTimer = setTimeout(()=>{updateStatus(loaded);},1000);
        send('play','xxy');
    });
    backToMainBtn.addEventListener('click',()=>{
        if (disposed || shell.hidden) return;
        expressionManager.hideDropdown();
        send('close',true);
    });
    function command(cmd,arg) {
        if (disposed) return;
        if (cmd==='visible') {
            if (!arg) expressionManager.hideDropdown();
            shell.hidden = !arg;
        } else if (cmd==='reset') {
            expressionManager.hideDropdown();
            clearTimeout(statusTimer);
            select.selectedIndex=0;
            play.inert = true;
            expressionManager.updateButtonText();
            updateStatus(loaded);
        } else if (cmd==='status') {
            clearTimeout(statusTimer);
            updateStatus(arg ? t('live2d.playingExpression',null,{expression:'xxy'}) : loaded);
        }
    }
    function destroy() {
        if (disposed) return;
        disposed = true;
        clearTimeout(statusTimer);
        ctrl.abort();
        DropdownManager.hideAll();
        shell.remove();
    }
    if (opts.visible === false) command('visible',false);
    return {targets,do:command,destroy};
};

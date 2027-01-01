'use strict';
// Offline slice of the original you-draw-I-guess page. Keep the template,
// native tool strip, brush, history, phase controls and chat rendering. Skip
// the SDK, filesystem, network, microphone, screen colour sampler and saves.
const fs = require('node:fs'), path = require('node:path');
const {lang,name,locale}=require('../../../chat-controls-i18n/index.cjs');
const root = path.resolve(__dirname, '../../../../..');
const read = f => fs.readFileSync(path.join(root, f), 'utf8').replace(/\r\n/g, '\n');
const inline = src => '<script>\n'+src.replace(/<\/script/gi, '<\\/script')+'\n</script>';
function asset(url) {
  const ext = path.extname(url).slice(1);
  const type = ({svg:'svg+xml',ico:'x-icon'})[ext] || ext;
  return 'data:image/'+type+';base64,'+fs.readFileSync(path.join(root,url)).toString('base64');
}
function between(text, from, to) {
  const a = text.indexOf(from), b = text.indexOf(to, a+from.length);
  if (a < 0 || b < 0) throw Error('Check drawing-guess source near '+from+' / '+to);
  return text.slice(a,b);
}
function build() {
  const html = read('templates/drawing_guess.html');
  const css = between(html,'<style>', '</style>')+
    '\n:lang(ko) .dg-log .dg-message{word-break:keep-all;text-wrap:balance}</style>';
  const body = between(html,'<main class="dg-page">','<script src="/static/libs/live2dcubismcore.min.js')
    .replace(/src="(\/static\/[^"?]+)(?:\?[^"]*)?"/g, (_,url) => 'src="'+asset(url)+'"');
  const copy={...require('./locales/'+lang+'.json'),name};
  // The native single-line field shares its width with two buttons in this
  // compact practice frame. Keep the full game instructions in the log.
  const drawingGuess={...locale.drawingGuess,input:{...locale.drawingGuess.input,
    drawingPlaceholder:copy.drawingPlaceholder,hintPlaceholder:copy.hintPlaceholder}};
  const source = read('static/game/games/drawing_guess/drawing-guess.js');
  const take = (a,b) => between(source,a,b);
  const fn = n => take('  function '+n+'(','\n  }')+'\n  }\n';
  const group = (a,b) => take('  function '+a+'(','  function '+b+'(');
  const bind = fn('bindEvents');
  const post = fn('postVisionGuess');
  const game = [
    '(function(){"use strict";',
    '('+localize.toString()+')('+JSON.stringify({drawingGuess,common:locale.common})+');',
    take('  var ROUND_FALLBACK_SECONDS =',';\n')+';',
    take('  var COLOR_HISTORY_VISIBLE_COUNT =','  var MODEL_VIEW_SETTINGS_MAX_COUNT'),
    take('  var state = {','  function makeSessionId('),
    take('  function setStatus(','  var MODEL_VIEW_DEFAULTS'),
    take('  var SIDE_SPLIT_DEFAULT_RATIO','  function normalizeModelView('),
    group('normalizeSideSplitRatio','handleModelWheel').replace("    if (shouldSave) queueSdkPreferenceWrite('sideSplit');",''),
    fn('resizeActiveModelRenderer'),
    group('modelMoodForPhase','applyEmbeddedModelSlotStyles'),
    group('setPhase','abortRoundRequests').replace('    syncLivePoll();','')
      .replace(/'((?:\/static\/icons\/mic_icon_)\w+\.png)'/g,(_,url)=>JSON.stringify(asset(url))),
    fn('addMessage'),group('addNekoMessage','startCanvasPlaceholderDots')
      .replace('    enqueueNekoVoice(normalized, isUserReply);',''),
    group('stopDrawPickAnimation','executeRoundCommand'),
    fn('showConfiguredFallback'),fn('hideAllStageViews'),fn('showCanvas'),fn('addAiGuessOutcomeMessage'),
    fn('beginUserDrawing'),fn('stopCountdown'),
    // Enter the same "guessing" state without serializing any drawing.
    fn('submitDrawing').replace('      triggerSupplementGuess(true);','')
      .replace(take('    state.userPng = captureUserCanvasPng();\n    var commandImage','    stopCountdown();'),'')
      .replace('startCountdown(ROUND_FALLBACK_SECONDS, handleAiGuessTimeout);','startCountdown(ROUND_FALLBACK_SECONDS);')
      .replace(/    postVisionGuess\('', \{ first_guess: true,.*;/,'    window.sendDone();'),
    'function localGuess(res){const options={isUserReply:true};stopThinkingEventMessage();',
    between(post,'      var guessLabel =','      if (res.state && res.state.phase'),
    between(post,"        setPhase('ai_guess_feedback');","        scheduleNextRandomAiGuess();"),'}',
    group('resetCanvas','requestEyeDropperColor').replace("    queueSdkPreferenceWrite('colorHistory');",''),
    group('configureStrokeContext','dispatchPlayerText'),
    'function bindBoard(){',
    between(bind,"    els.doneButton.addEventListener(","    els.chatForm.addEventListener(")
      .replace('        pushCanvasContextForRoute(true);',''),
    between(bind,"    els.brushTool.addEventListener(","    if (els.modelStage)")
      .replace("    if (els.eyedropperButton) els.eyedropperButton.addEventListener('click', requestEyeDropperColor);",''),
    between(bind,"    els.canvas.addEventListener('pointerdown'","    document.querySelectorAll("),'}',
    startCountdown.toString(), 'window.initBoard=()=>('+setup.toString()+')('+JSON.stringify(copy)+');', '})();'
  ].join('\n');
  if (/\b(?:fetch|postVisionGuess|captureVisionCommandImage|queueSdkPreferenceWrite|pushCanvasContextForRoute|triggerSupplementGuess)\(/.test(game))
    throw Error('Offline drawing gate failed');
  return '<!doctype html><html lang="'+lang+'"><head><meta charset="utf-8">'+
    '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; script-src \'unsafe-inline\'; style-src \'unsafe-inline\'; img-src data:; font-src data:; connect-src \'none\'; form-action \'none\'; base-uri \'none\'">'+
    css+'</head><body>'+body+inline(game)+'</body></html>';
}
function localize(locale) {
  window.t = (key,params={}) => {
    const v = key.split('.').reduce((r,k)=>r?.[k],locale);
    return typeof v==='string' ? v.replace(/\{\{(\w+)\}\}/g,(_,k)=>params[k]??'') : key;
  };
  for (const [suffix,attr] of [['',''],['-aria','aria-label'],['-placeholder','placeholder'],['-title','title']]) {
    const k = 'data-i18n'+suffix;
    for (const el of document.querySelectorAll('['+k+']')) {
      const key=el.getAttribute(k), text=window.t(key);
      if (key===text) continue;
      if (attr) el.setAttribute(attr,text);
      else if (!el.childElementCount) el.textContent=text;
    }
  }
}
// The headless film advances in scene time. Do not let capture latency run
// down a five-minute game timer.
function startCountdown(seconds) {
  state.limit=seconds; state.startedAt=state.now;
  setBadge(t('drawingGuess.timer.seconds','{{seconds}}s',{seconds}));
}
async function setup(copy) {
  state.locale=document.documentElement.lang;
  initEls();
  loadColorHistory();setBrushColor(currentBrushColor());renderColorHistory();syncBrushToolButton();
  state.lanlanName=copy.name;state.routeActive=true;state.roundSessionReady=true;
  state.now=0;
  els.tutorialOverlay.hidden=true;
  for (const el of [els.eyedropperButton,els.chatForm,els.modelResetControl,els.endButton]) el.inert=true;
  showConfiguredFallback();
  applySideSplitRatio(.35,false);
  window.addEventListener('resize',loadSideSplitRatio);
  for(const [type,handler] of Object.entries({pointerdown:beginSideResize,pointermove:moveSideResize,pointerup:endSideResize,pointercancel:endSideResize,keydown:handleSideResizeKey}))
    els.sideResizer.addEventListener(type,handler);
  bindBoard();
  beginUserDrawing({label:copy.fish},ROUND_FALLBACK_SECONDS);
  await Promise.all(Array.from(document.images,el=>el.decode()));
  // Only a pair of ears. The path is a pointer track, not an SVG overlay.
  // The game's actual pointer handlers deposit every sample on its canvas.
  const strokes = [
    'M153 380 C140 344 132 248 143 182 Q148 150 171 161 C233 185 296 239 321 274',
    'M191 311 Q180 244 187 221 Q222 236 252 272',
    'M326 275 Q391 257 458 272',
    'M455 273 C504 221 565 180 617 163 Q644 154 650 184 C662 251 648 335 632 375',
    'M529 269 Q570 228 606 219 Q611 249 597 310'
  ];
  const samples=[];
  for(const d of strokes) {
    const path=document.createElementNS('http://www.w3.org/2000/svg','path');
    path.setAttribute('d',d);
    const len=path.getTotalLength(), steps=Math.ceil(len/5);
    for(let i=0;i<=steps;i++){
      const {x,y}=path.getPointAtLength(i/steps*len);
      samples.push({x:x/800,y:y/600,first:i===0,last:i===steps});
    }
  }
  let cursor=0;
  function tick(t0) {
    if (!Number.isFinite(t0)) return;
    state.now=t0;
    const seconds=Math.max(0,state.limit-Math.floor(Math.max(0,t0-state.startedAt)));
    setBadge(t('drawingGuess.timer.seconds','{{seconds}}s',{seconds}));
  }
  function draw(p) {
    if (state.phase!=='user_drawing' || !Number.isFinite(p)) return;
    const n=Math.ceil(clamp01(p)*samples.length);
    if (n<cursor) {state.isDrawing=false;resetCanvas();hideSizePreview();cursor=0;}
    const box=els.canvas.getBoundingClientRect();
    if(!box.width || !box.height) return;
    while(cursor<n) {
      const sample=samples[cursor++];
      const ev={button:0,pointerId:-14,preventDefault(){},
        clientX:box.left+sample.x*box.width,clientY:box.top+sample.y*box.height};
      if (sample.first) beginStroke(ev); else moveStroke(ev);
      if (sample.last) endStroke(ev);
    }
    if (n===samples.length) hideSizePreview();
    return cursor ? {x:samples[cursor-1].x,y:samples[cursor-1].y} : null;
  }
  return {
    draw,tick,
    guess(line=copy.line) {
      if(state.phase!=='ai_guessing') return;
      localGuess({kind:'ai_guess',message:line,guess:{label:copy.cat},correct:false,attempt:1});
    },
    state:()=>({phase:state.phase,hasDrawn:state.hasDrawn,strokes:state.history.length-1}),
    cleanup(){stopThinkingEventMessage();stopCountdown();clearTimeout(state.modelMoodTimer);hideSizePreview();}
  };
}
function install(doc,title) {
  window.WeekParts ||= {};
  window.WeekParts.next14=async function(host,send=()=>{},opts={}) {
    const frame=document.createElement('iframe');
    frame.title=title;
    const {left=574,top=63,width=980,height=713}=opts;
    Object.assign(frame.style,{position:'absolute',left:left+'px',top:top+'px',width:width+'px',height:height+'px',
      boxSizing:'border-box',border:'0',borderRadius:'24px',boxShadow:'0 9px 32px rgba(44,87,130,.16)',
      background:'transparent',pointerEvents:'auto',visibility:'hidden'});
    const loaded=new Promise((resolve,reject)=>{
      frame.addEventListener('load',resolve,{once:true});
      frame.addEventListener('error',reject,{once:true});
    });
    frame.srcdoc=doc;
    host.appendChild(frame);
    await loaded;
    const view=frame.contentWindow, page=frame.contentDocument;
    view.sendDone=()=>send('done',true);
    const api=await view.initBoard();
    frame.style.visibility='visible';
    const targets=()=>({board:page.getElementById('user-canvas'),done:page.getElementById('done-button')});
    return {frame,targets,state:api.state,
      do(action,arg) {
        if(action==='visible') frame.style.visibility=arg?'visible':'hidden';
        if(action==='draw') return api.draw(arg);
        if(action==='tick') return api.tick(arg);
        if(action==='guess') return api.guess(arg);
        if(action==='done') targets().done.click();
      },
      destroy(){view.sendDone=()=>{};api.cleanup();frame.remove();}
    };
  };
}
module.exports=()=>inline('('+install.toString()+')('+JSON.stringify(build())+','+JSON.stringify(locale.drawingGuess.title)+');');

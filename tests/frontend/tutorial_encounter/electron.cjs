'use strict';
// A real pair of renderer processes. No CDP connection or external services.
const fs=require('node:fs');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {randomUUID}=require('node:crypto');
const assert=require('node:assert/strict');
const {run,sandbox}=require('./check.cjs');

assert.ok(process.argv.length===2||process.argv.length===3&&process.argv[2]==='b','Use route b');
const project=path.resolve(__dirname,'../../..');
const secret=randomUUID();
const css=['css/neko-ui.css','css/neko-avatar-menu.css','tutorial/encounter-host.css','react/neko-chat/neko-chat-window.css'];
const host='tutorial/encounter-host.js';
const allowed=new Set([...css,host,'avatar/avatar-ui-icons.js','neko-ui.js','avatar/avatar-ui-menu.js',
    'dist/app-shell/neko-chat-shell.iife.js','dist/app-shell/neko-pet-shell.iife.js','react/neko-chat/neko-chat-window.iife.js',
    'libs/live2dcubismcore.min.js','libs/live2d.min.js','libs/pixi.min.js','libs/index.min.js','locales/zh-CN.json',
    'assets/ui/refract-day.webp','assets/neko-idle/chat-minimized-yarn-ball-body.png','icons/chat_icon.png']);
const types={'.html':'text/html; charset=utf-8','.css':'text/css; charset=utf-8','.js':'text/javascript; charset=utf-8',
    '.json':'application/json','.moc3':'application/octet-stream','.png':'image/png','.webp':'image/webp'};
// The offline stage embeds Yui. The app stage may load only the shipped model and its references.
const manifest='yui-lolita/yui-lolita.model3.json';
const model=path.join(project,'static',manifest);
if(fs.existsSync(model)){
    const refs=JSON.parse(fs.readFileSync(model,'utf8')).FileReferences;
    allowed.add(manifest);
    for(const name of [refs.Moc,...refs.Textures,refs.Physics,refs.DisplayInfo,
        ...refs.Expressions.map(e=>e.File),...Object.values(refs.Motions).flat().map(e=>e.File)]){
        assert.match(name,/^(?:[\w.-]+\/)*[\w.-]+\.(?:json|moc3|png)$/);
        assert.ok(!name.split('/').includes('..'));
        allowed.add('yui-lolita/'+name);
    }
}
function markup(chat){
    return '<!doctype html><meta charset="utf-8">'+css.map(n=>'<link rel="stylesheet" href="/static/'+n+'">').join('')+
        '<body '+(chat?'class="electron-chat-window neko-electron-runtime" data-chat-host-kind="compact"':'')+'>'+
        '<div id="react-chat-window-overlay" hidden><div id="react-chat-window-shell"><div id="react-chat-window-root"></div></div></div>'+
        '<div id="quick" style="width:330px"></div></body>';
}
let resolveFrame,answer,passed=false;
async function serve(req,res,bridge){
    const {origin}=bridge.identity;
    const site=req.headers['sec-fetch-site'];
    if(req.headers.host!==new URL(origin).host || (req.headers.origin && req.headers.origin!==origin) ||
        (site && site!=='same-origin' && site!=='none')){
        res.writeHead(403);res.end();return true;
    }
    const url=req.url.split('?')[0];
    if(url==='/_test'&&req.method==='POST'){
        assert.ok(req.headers.authorization===secret);
        const chunks=[];for await(const part of req)chunks.push(part);
        const data=JSON.parse(Buffer.concat(chunks).toString());
        const respond=result=>{res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(result))};
        if(data.event==='ready')respond(bridge.identity);
        else if(data.event==='played'){await bridge.beforeReturn(null,data.frame);respond({})}
        else if(data.event==='open'){
            answer=respond;
            // Start verification before issuing even the first keystroke.
            void bridge.verify(null,'b',(_page,text,number)=>new Promise(resolve=>{
                resolveFrame=resolve;
                answer({text,number});
            })).then(()=>{passed=true;answer({done:true})},error=>{
                console.error(error.stack);answer({failed:true});
            });
        }else{
            assert.equal(data.event,'sent');assert.ok(resolveFrame);
            const send=resolveFrame;resolveFrame=null;answer=respond;send(data.frame);
        }
        return true;
    }
    if(req.method!=='GET')return false;
    if(url==='/' || url==='/chat'){
        res.writeHead(200,{'Content-Type':'text/html; charset=utf-8'});
        res.end(markup(url==='/chat'));return true;
    }
    if(url.startsWith('/api/')){
        res.writeHead(200,{'Content-Type':'application/json'});
        res.end('{"available":false,"tools":[]}');return true;
    }
    const asset=url.startsWith('/static/')?url.slice('/static/'.length):'';
    const stage=/^tutorial\/encounter\/(stage\.html|(?:forms|voices)\/zh-CN\.js)$/.exec(asset);
    if(!stage&&!allowed.has(asset)){res.writeHead(404);res.end();return true;}
    const file=stage?path.join(process.env.YUI_STAGE_DIR,stage[1]):path.join(project,'static',asset);
    const stream=fs.createReadStream(file);
    stream.on('error',error=>{
        if(res.headersSent){res.destroy(error);return;}
        res.writeHead(error.code==='ENOENT'?404:500);res.end();
    });
    stream.on('open',()=>{
        res.writeHead(200,{'Content-Type':types[path.extname(asset)],'Cache-Control':'no-store'});
        stream.pipe(res);
    });
    return true;
}
async function runDesktop(bridge){
    const exe=process.env.QA_ELECTRON;
    assert.ok(exe && fs.existsSync(exe),'Set QA_ELECTRON to an installed Electron 41.10.7 binary');
    const profile=path.join(sandbox,'profile');
    fs.mkdirSync(profile);
    const env={};
    for (const key of ['SystemRoot','WINDIR','ComSpec','OS','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS']) {
        if(process.env[key])env[key]=process.env[key];
    }
    Object.assign(env,{PATH:path.join(env.SystemRoot,'System32'),TEMP:sandbox,TMP:sandbox,
        USERPROFILE:sandbox,APPDATA:sandbox,LOCALAPPDATA:sandbox,HOME:sandbox,
        QA_ORIGIN:bridge.identity.origin,QA_KEY:secret,QA_PROFILE:profile});
    const app=spawn(exe,['--user-data-dir='+profile,'--disable-background-networking','--disable-component-update',
        '--disable-sync','--no-first-run','--no-default-browser-check','--mute-audio',
        '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--no-proxy-server',
        path.join(__dirname,'hidden.cjs')],{cwd:sandbox,env,windowsHide:true,timeout:252000});
    app.stdout.on('data',chunk=>process.stdout.write(chunk));
    app.stderr.on('data',chunk=>{if(process.env.BRIDGE_DEBUG)process.stderr.write(chunk)});
    await new Promise((resolve,reject)=>{app.once('error',reject);app.once('close',code=>{
        if(code===0&&passed)resolve();else reject(Error('Electron run failed ('+code+')'));
    })});
}
run({serve,runDesktop,newContext:()=>({close(){}})},'b').catch(error=>{console.error(error.stack);process.exitCode=1;});

'use strict';
// Launch a fresh pair of native windows against the same single-use loopback
// backend as yui15_browser. Keep all desktop state outside the checkout.
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { createInterface } = require('node:readline');
const { parseArgs } = require('node:util');
const root = path.resolve(__dirname, '../../..');
const options = Object.fromEntries(['out','host','scenario','after','record','day','locale','timeout','surface','choice','story']
    .map(key => [key, { type:'string' }]));
const { values: args } = parseArgs({ options:{
    ...options, manual:{ type:'boolean' }, monitor:{ type:'boolean' }, desktop:{ type:'boolean' }, 'same-window':{ type:'boolean' },
} });
if (args['same-window']) args.desktop=true;
assert(!(args.monitor && args.desktop), 'Choose --monitor or --desktop');
const day = Number(args.day || 1);
const preset = args.surface || 'compact';
assert(['full','compact','minimized'].includes(preset),'--surface full|compact|minimized');
assert(Number.isInteger(day) && day > 0 && day <= 15);
const pc = path.resolve(process.env.NEKO_DESKTOP_SOURCE || '');
const exe = process.env.QA_ELECTRON;
assert(exe && fs.existsSync(exe), 'Set QA_ELECTRON to an installed Electron executable');
assert(fs.existsSync(path.join(pc,'src/preload/entries/compact-chat.js')), 'Set NEKO_DESKTOP_SOURCE to a PC checkout');
const out = args.out ? path.resolve(args.out) : fs.mkdtempSync(path.join(process.env.YUI15_QA_DIR || os.tmpdir(), 'day'+day+'-'));
fs.mkdirSync(out,{recursive:true});
const profile = fs.mkdtempSync(path.join(out,'profile-'));
console.log('QA', out);
const env = {};
for (const k of ['SystemRoot','WINDIR','ComSpec','OS','PROCESSOR_ARCHITECTURE','NUMBER_OF_PROCESSORS','PATH','PATHEXT','LANG','SystemDrive']) {
    if (process.env[k]) env[k] = process.env[k];
}
Object.assign(env, { TEMP:profile, TMP:profile, TMPDIR:profile, APPDATA:profile, LOCALAPPDATA:profile,
    HOME:profile, USERPROFILE:profile, XDG_CONFIG_HOME:profile, XDG_CACHE_HOME:profile, UV_OFFLINE:'1',
    UV_CACHE_DIR:path.join(profile,'uv-cache'), PYTHONUTF8:'1', HF_HUB_OFFLINE:'1', NEKO_DO_NOT_TRACK:'1',
    NO_PROXY:'127.0.0.1,localhost', HTTP_PROXY:'http://127.0.0.1:9', HTTPS_PROXY:'http://127.0.0.1:9' });
const resolved = name => args[name] && path.resolve(args[name]);
async function run() {
    const python = process.env.QA_PYTHON ? ['--no-project','--python',process.env.QA_PYTHON] : ['--no-sync'];
    const host = resolved('host') || path.join(__dirname,'host.py');
    const server = spawn('uv', ['run','--offline',...python,'python','-I','-B',host,
        '--locale',args.locale || 'zh-CN',...(args.manual ? ['--manual'] : [])], {
        cwd:root, windowsHide:true, stdio:['pipe','pipe','inherit'],
        env:{...env, YUI15_NATURAL_DAY:String(day), YUI15_PHOTO_QA:process.env.YUI15_PHOTO_QA || ''},
    });
    const lines = createInterface({input:server.stdout});
    const closed = once(server,'close');
    let timer;
    try {
        const line = await Promise.race([
            once(lines,'line').then(([s])=>s), closed.then(()=>{throw Error('fixture ended before ready');}),
            new Promise((_,reject)=>{timer=setTimeout(()=>reject(Error('fixture timeout')),30000);})
        ]);
        clearTimeout(timer);
        assert.match(line,/^READY http:\/\/127\.0\.0\.1:\d+$/);
        const config = {root,pc,out,profile,day,preset,monitor:!!args.monitor,desktop:!!args.desktop,sameWindow:!!args['same-window'],choice:args.choice,storyPath:args.story || process.env.YUI_STORY_PATH,measure:!args.host,origin:line.slice(6),manual:!!args.manual,locale:args.locale || 'zh-CN',
            scenario:resolved('scenario') || path.join(__dirname,'day1.cjs'),record:resolved('record'),after:resolved('after')};
        const child = spawn(exe, ['--user-data-dir='+profile,'--disable-background-networking','--disable-component-update',
            '--disable-renderer-backgrounding','--disable-background-timer-throttling',
            '--disable-sync','--no-first-run','--no-default-browser-check','--mute-audio',
            '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1','--no-proxy-server',path.join(__dirname,'main.cjs')], {
            cwd:out, env:{...env,YUI15_RUN:JSON.stringify(config)}, windowsHide:true, stdio:['ignore','inherit','inherit'],
            timeout: Number(args.timeout || 300)*1000,
        });
        const [code] = await once(child,'close');
        assert.equal(code,0,'native checks failed');
    } finally {
        clearTimeout(timer);
        server.stdin.end();
        await Promise.race([closed,new Promise(resolve=>{timer=setTimeout(resolve,7000);})]);
        clearTimeout(timer);
        if (server.exitCode === null) server.kill();
    }
}
run().catch(error=>{console.error(error.stack);process.exitCode=1;});

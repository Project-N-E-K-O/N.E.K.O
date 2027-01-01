'use strict';

const {BrowserWindow} = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const preset = '/static/assets/user-avatars/cartoon-girl.webp';
const practice = '#react-chat-window-root[data-yui15-practice] [data-yui15-step]';

module.exports = async function profile(session) {
    const {pet, origin, out, day, manual, evaluate, wait, click, delay} = session;
    let chat = session.chat;
    const copy = require('../../../static/tutorial/yui15/lessons/' + String(day).padStart(2,'0') + '/' + session.locale + '.json');
    const guide = '#yui15-guide';
    const result = {day,steps:[],windows:[],fallback:false};
    const step = async key => {
        await wait(pet,key,k=>document.querySelector('#yui15-guide')?.dataset.step===k,key);
        result.steps.push(key);
    };
    const paint = async (win,name) => {
        if(!win.webContents.isOffscreen()){
            // A hidden Electron child may still have the previous compositor
            // frame cached. Request the current frame without revealing it.
            win.webContents.invalidate();
            await delay(280);
            await win.webContents.capturePage();
            await delay(260);
        }
        const png = await win.webContents.capturePage();
        assert(!png.isEmpty(), name+' is empty');
        fs.writeFileSync(path.join(out,name+'.png'),png.toPNG());
    };
    const getBox = (win, selector, frame = '') => evaluate(win,(s,frameSelector)=>{
        const f=frameSelector && document.querySelector(frameSelector);
        const owner=f ? f.contentDocument : document;
        const el=owner?.querySelector(s);
        if(!el) return null;
        const rect=el.getBoundingClientRect();
        if(!rect.width || !rect.height) return null;
        const outer=f && f.getBoundingClientRect();
        return {x:Math.round(rect.x+rect.width/2+(outer?outer.x+f.clientLeft:0)),
            y:Math.round(rect.y+rect.height/2+(outer?outer.y+f.clientTop:0))};
    },selector,frame);
    const send = (win,type,pos,props={})=>win.webContents.sendInputEvent({type,...pos,...props});
    const hover = async (win,s,frame='')=>{
        const point=await getBox(win,s,frame);
        assert.ok(point,'Missing '+s);
        send(win,'mouseMove',point);
        await delay(180);
        return point;
    };
    const press = async (win,s) => {
        await delay(250);
        const hit = await getBox(win,s);
        if(hit && (win===pet || win===chat)) session.pointer?.at(win,hit.x,hit.y);
        await click(win,s);
    };
    async function frameClick(s) {
        // The stock save dock slides in after the inline editor closes.
        await delay(s==='#save-memory-btn'?700:180);
        const frame='.yui15-d07-editor';
        await wait(pet,'editor '+s,(f,s)=>Boolean(document.querySelector(f)?.contentDocument?.querySelector(s)?.getClientRects().length),frame,s);
        const pos=await hover(pet,s,frame);
        const args={button:'left',clickCount:1};
        send(pet,'mouseDown',pos,args);
        await delay(75);
        send(pet,'mouseUp',pos,args);
        await delay(200);
    }
    async function popup(route) {
        for(let i=0;i<120;i++){
            const found=BrowserWindow.getAllWindows().find(win=>{
                if(win.isDestroyed())return false;
                const url=win.webContents.getURL();
                if(!url.startsWith(origin+'/')) return false;
                return new URL(url).pathname===route;
            });
            if(found){result.windows.push(route);return found;}
            await delay(125);
        }
        throw Error('Missing '+route+' popup');
    }
    async function answer() {
        await step('choice');
        await wait(chat,'compact choices',s=>!!document.querySelector(s),'.compact-chat-choice-anchor .composer-galgame-option:not(:disabled)');
        assert.equal(await evaluate(pet,s=>!!document.querySelector(s),practice),false);
        assert.equal(await evaluate(chat,()=>document.body.dataset.chatHostKind),'compact');
        assert.notEqual(pet.webContents.getOSProcessId(),chat.webContents.getOSProcessId());
        await delay(1500);
        await evaluate(chat,()=>{
            const events=window.__yuiProfileEvents=[];
            for(const type of ['pointerdown','pointerup','mousedown','mouseup','click']) {
                window.addEventListener(type,e=>{
                    if(e.target.closest?.('.composer-galgame-option'))events.push([type,e.isTrusted,e.defaultPrevented]);
                },{capture:true});
            }
        });
        await paint(chat,'compact');
        await press(chat,'.compact-chat-choice-anchor .composer-galgame-option:not(:disabled)');
        await delay(650);
        result.click=await evaluate(chat,()=>({
            events:window.__yuiProfileEvents,
            pending:!!document.querySelector('.compact-chat-choice-anchor .composer-galgame-option'),
            practicing:!!document.querySelector('[data-yui15-practice]')
        }));
        console.log('compact events', JSON.stringify(result.click));
        await wait(chat,'compact restored',s=>!document.querySelector(s),practice);
        result.compact=true;
    }
    async function quick(key,tile) {
        await step(key);
        const pos=await evaluate(pet,()=>{
            const bounds=window.live2dManager.currentModel.getBounds();
            return {x:Math.round(bounds.x+bounds.width/2), y:Math.round(bounds.y+bounds.height/3)};
        });
        send(pet,'mouseMove',pos);
        await press(pet,'#live2d-btn-settings');
        await step(tile);
        await press(pet,tile==='memory'?'#live2d-menu-memory':'#live2d-menu-all-settings');
    }
    async function cards(key) {
        await quick(key,'settings');
        await step('character');
        const settings=await evaluate(pet,()=>!!document.querySelector('#neko-settings-window')) ? pet : await popup('/settings_window');
        result.settingsInPet=settings===pet;
        await press(settings,'#neko-settings-window [data-nk-nav="character"]');
        await step('card');
        await press(settings,'#neko-settings-window .nk-set__card:has([data-i18n="avatarMenu.settings.character.card"])');
        return popup('/character_card_manager');
    }
    async function photo() {
        await wait(chat,'message in compact',(s,txt)=>document.querySelector(s)?.textContent.includes(txt),practice,copy.labels.before);
        await paint(chat,'message');
        await quick('quick','memory');
        await step('recent');
        await frameClick('#memory-tab-recent');
        await step('edit');
        await frameClick('.edit-btn');
        await wait(pet,'practice text',(before)=>document.querySelector('.yui15-d07-editor')?.contentDocument?.querySelector('textarea')?.value===before,copy.labels.before);
        await frameClick('textarea');
        const one = copy.labels.before.slice(1)===copy.labels.after.slice(1);
        const selection = one ? [['Home',[]],['Right',['shift']]] : [['A',['control']]];
        for(const [keyCode,modifiers] of selection){
            send(pet,'keyDown',{keyCode,modifiers});
            send(pet,'keyUp',{keyCode,modifiers});
        }
        await pet.webContents.insertText(one ? copy.labels.after[0] : copy.labels.after);
        await wait(pet,'user edit',after=>document.querySelector('.yui15-d07-editor')?.contentDocument?.querySelector('textarea')?.value===after,copy.labels.after);
        await delay(240);
        await paint(pet,'edit');
        await frameClick('[data-recent-focus$=":done"]');
        await frameClick('#save-memory-btn');
        await answer();
        await step('count');
        await press(pet,'[data-yui15-choice="shoot"]');
        await step('photo');
        result.petAvatar=await evaluate(pet,src=>window.appUserAvatar?.getUrl()===src,preset);
        assert(result.petAvatar,'pet did not resolve fixture profile image');
        const preview=await evaluate(pet,async src=>{
            const canvas=document.querySelector('.yui15-d07-photo');
            const raw=canvas.getContext('2d');
            const original=new Image();
            original.src=src;
            await original.decode();
            const temp=document.createElement('canvas');
            temp.width=temp.height=464;
            const ctx=temp.getContext('2d');
            ctx.drawImage(original,0,0,464,464);
            const a=ctx.getImageData(152,152,160,160).data;
            const b=raw.getImageData(280,280,160,160).data;
            let solid=0,equal=0;
            for(let i=0;i<a.length;i+=4) if(a[i+3]===255){
                ++solid;
                if(a[i]===b[i] && a[i+1]===b[i+1] && a[i+2]===b[i+2]) ++equal;
            }
            return {ratio:equal/solid,solid,png:canvas.toDataURL('image/png')};
        },preset);
        assert(preview.solid>1000 && preview.ratio>.97,'wrong avatar in print');
        result.sameAvatar=preview.ratio;
        fs.writeFileSync(path.join(out,'print.png'),Buffer.from(preview.png.split(',')[1],'base64'));
        await delay(460);
        await paint(pet,'pair');
        await press(pet,'[data-yui15-choice="done"]');
    }
    async function sign() {
        await answer();
        await wait(pet,'sample only',sample=>document.querySelector('.yui15-d08-sign')?.textContent===sample,copy.labels.sample);
        await delay(750);
        await paint(pet,'signed');
        await step('visit');
        await press(pet,'[data-yui15-choice="open"]');
        const win=await cards('quick');
        await step('profile');
        await wait(win,'profile header',()=>!!document.querySelector('#master-profile-header'));
        if(!await evaluate(win,()=>document.querySelector('#master-profile-header').getAttribute('aria-expanded')==='true')) {
            await shown(win,'profile');
            await press(win,'#master-profile-header');
        }
        await step('nickname');
        await wait(win,'profile form visible',()=>!!document.querySelector('#master-form textarea')?.getClientRects().length);
        await wait(win,'nickname target',title=>Array.from(document.querySelectorAll('h2')).some(el=>el.textContent===title),copy.steps.nickname[0]);
        await delay(1560);
        await paint(win,'nickname');
        await step('back');
        await press(win,'.neko-window-control-btn.close-btn');
        if(result.settingsInPet){
            await step('closeSettings');
            await press(pet,'#neko-settings-window .nk-titlebar .nk-winbtn--close');
        }
    }
    async function shown(win,key) {
        await wait(win,'shown '+key,title=>[...document.querySelectorAll('h2')].some(el=>
            el.textContent===title && el.getClientRects().length),copy.steps[key][0]);
        await delay(650);
    }
    async function candy() {
        const win=await cards('star');
        await step('select');
        await shown(win,'select');
        await press(win,'.chara-card-item.active .card-avatar, .chara-list-item.active .list-name');
        await step('edit');
        await shown(win,'edit');
        await hover(win,'.catgirl-panel-card-image');
        await wait(win,'edit visible',()=>document.querySelector('button[data-i18n="character.editCardFace"]')?.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}));
        await delay(1800);
        await press(win,'button[data-i18n="character.editCardFace"]');
        const maker=await popup('/card_maker');
        assert.equal(new URL(maker.webContents.getURL()).searchParams.get('mode'),'maker');
        await step('sugar');
        const opening = Date.now();
        await wait(maker,'sticker rendering',()=>!!document.querySelector('#sticker-grid [data-sticker-src*="/avatar-tools/lollipop/"]') && !document.body.classList.contains('card-maker-loading'));
        result.stickerReadyMs=Date.now()-opening;
        console.log('sticker ready',result.stickerReadyMs);
        await shown(maker,'sugar');
        await press(maker,'#sticker-grid [data-sticker-src*="/avatar-tools/lollipop/"]');
        await step('drag');
        await shown(maker,'drag');
        const selected='.sticker-placed.selected';
        const pos=await hover(maker,selected);
        // The fixture's stock model starts centered. Bring the corner of
        // the sweet to her mouth without mutating the portrait settings.
        const dy=130;
        const mouse={button:'left',clickCount:1};
        send(maker,'mouseDown',pos,mouse);
        for(let i=1;i<=12;++i){
            send(maker,'mouseMove',{x:pos.x+i*2,y:pos.y-Math.round(i*dy/12)},{modifiers:['leftButtonDown']});
            await delay(22);
        }
        send(maker,'mouseUp',{x:pos.x+24,y:pos.y-dy},mouse);
        await step('bite');
        await shown(maker,'bite');
        const moved=await getBox(maker,selected);
        assert(moved && moved.y<pos.y-30,'sticker was not moved');
        const variant='#sticker-switch-variant-btn';
        await press(maker,variant);
        await wait(maker,'changed',s=>document.querySelector(s)?.src.includes('tertiary-icon'),selected);
        await paint(maker,'bitten');
        await step('returnHome');
        const settings=result.settingsInPet ? pet : await popup('/settings_window');
        await press(settings,'#neko-settings-window .nk-titlebar .nk-winbtn--close');
        await step('choice');
        await press(pet,'[data-yui15-choice="restore"]');
        await step('repair');
        await shown(maker,'repair');
        await press(maker,variant);
        await wait(maker,'restored',s=>document.querySelector(s)?.src.includes('primary-icon'),selected);
        await paint(maker,'restored');
        await step('leave');
        await shown(maker,'leave');
        await press(maker,'#back-btn');
        await delay(500);
        assert(maker.isDestroyed() || new URL(maker.webContents.getURL()).pathname!=='/card_maker','real maker still open');
        result.restored=true;
        // Releasing the relay while a manager survives restarts its own
        // deferred profile guide. Require the actual native guest to exit.
        for (let i=0;i<25 && !win.isDestroyed();i++) await delay(80);
        assert.ok(win.isDestroyed(),'character manager survived the maker exit');
        if (settings!==pet) assert.ok(settings.isDestroyed(),'standalone settings window still present');
    }

    assert.ok(['7','8','10'].includes(String(day)));
    // The shared runner owns request interception. Only measure the resources
    // served to these disposable windows and the model rendered in the print.
    try {
        if(manual){
            await wait(pet,'replay ready',()=>!!window.NekoYui15Schedule && !!window.live2dManager?.currentModel && !window.NekoYui15Schedule.active);
            await evaluate(pet,d=>{ void window.NekoYui15Schedule.replay(d); },day);
        }
        result.petFlag=await evaluate(pet,()=>window.__NEKO_IS_ELECTRON_PET__===true);
        await step('intro');
        assert.equal(result.petFlag,true);
        assert.equal(await evaluate(pet,()=>Number(document.querySelector('#yui15-guide').dataset.day)),day);
        if(day===7 || day===8){
            await wait(pet,'pet profile',url=>window.appUserAvatar?.getUrl()===url,preset);
        }
        await press(pet,guide+' [data-yui15-action="start"]');
        if(day===7 || day===8){
            // A full-chat startup may create compact only on the first request.
            for(let i=0;i<150 && !session.chat;++i) await delay(100);
            chat=session.chat;
            assert(chat, 'No compact host for the exercise');
            await wait(chat,'chat profile',url=>window.appUserAvatar?.getUrl()===url,preset);
        }
        await ({7:photo,8:sign,10:candy})[day]();
        await step('outro');
        await delay(650);
        await paint(pet,'done');
        await press(pet,guide+' [data-yui15-action="finish"]');
        await wait(pet,'lesson finished',()=>!document.getElementById('yui15-guide') && !window.NekoYui15Schedule.active);
        await evaluate(pet,()=>window.NekoSevenDayTutorialState.flush());
        const saved=await evaluate(pet,async d=>{
            const {state}=await (await fetch('/api/seven-day-tutorial/state')).json();
            return {completed:state.completedRounds.includes(d),skipped:state.skippedRounds.includes(d)};
        },day);
        assert.deepEqual(saved,{completed:!manual,skipped:false});
        result.progress=saved;
        if (day===10) {
            // A ready profile starts its Driver tour 500ms after release.
            await delay(1250);
            result.remaining = BrowserWindow.getAllWindows().filter(w=>!w.isDestroyed() &&
                w.webContents.getURL().startsWith(origin+'/')).map(w=>new URL(w.webContents.getURL()).pathname)
                .filter(route=>['/character_card_manager','/chara_manager','/settings_window','/card_maker'].includes(route));
            assert.deepEqual(result.remaining,[]);
            const covered = await evaluate(pet,()=>!!document.querySelector(
                '#neko-settings-window,.driver-popover,[data-yui15-relay],[data-neko-click-guide-inspection]'));
            assert.equal(covered,false,'delayed overlay on return to chat');
            await paint(pet,'returned');
        }
        result.fallback=await evaluate(pet,()=>performance.getEntriesByType('resource').some(e=>
            new URL(e.name).pathname==='/static/assets/ui/yui-lean.png'));
        if(day===7)assert.equal(result.fallback,false,'Unexpected stock art in photograph');
        result.ok=true;
        return result;
    } catch(error) {
        for(const win of BrowserWindow.getAllWindows()){
            if(!win.isDestroyed() && win.webContents.getURL().startsWith(origin+'/')){
                await paint(win,'problem-'+win.id).catch(()=>{});
            }
        }
        throw error;
    } finally {
        fs.writeFileSync(path.join(out,'lesson.json'),JSON.stringify(result,null,2)+'\n');
    }
};

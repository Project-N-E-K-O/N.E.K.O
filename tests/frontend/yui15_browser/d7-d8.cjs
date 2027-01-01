'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {parseArgs} = require('node:util');
const {withHome, progress} = require('./session.cjs');
const {button, enter} = require('./check.cjs');
const {record} = require('./record.cjs');

const paced = new WeakSet();

const step = name => '#yui15-guide[data-step="' + name + '"]';
const choice = id => '[data-yui15-choice="' + id + '"]';
const chat = '#react-chat-window-root[data-yui15-practice] [data-yui15-step]';
const avatar = '/static/assets/user-avatars/cartoon-girl.webp';
const wait = (page, name) => page.locator(step(name)).waitFor({state:'visible', timeout:32000});
async function click(el, hold=1850) {
    await el.waitFor({state:'visible',timeout:25000});
    const page = el.page();
    if (paced.has(page.context())) {
        await page.waitForTimeout(hold - 370);
        await el.hover({timeout:4500});
        await page.waitForTimeout(370);
    } else await page.waitForTimeout(340);
    await el.click({timeout:4500});
}

async function photo({page,out,screenshot,report},copy,alt) {
    await page.locator(chat).getByText(copy.labels.before,{exact:true}).first().waitFor();
    await screenshot('text');
    await wait(page,'quick');
    await click(page.locator('#live2d-btn-settings'));
    await wait(page,'memory');
    await click(page.locator('#live2d-menu-memory'));
    const frame = page.frameLocator('.yui15-d07-editor');
    await wait(page,'recent');
    await click(frame.locator('#memory-tab-recent'));
    await wait(page,'edit');
    const bubble = frame.locator('.chat-bubble');
    assert.equal(await bubble.innerText(),copy.labels.before);
    await click(frame.locator('.edit-btn'),2400);
    const input=frame.locator('textarea');
    if (paced.has(page.context())) {
        await page.waitForTimeout(780);
        if (copy.labels.before.slice(1) === copy.labels.after.slice(1)) {
            await input.press('Home');
            await input.press('Shift+ArrowRight');
            await page.waitForTimeout(880);
            await page.keyboard.insertText(copy.labels.after[0]);
        } else {
            await input.press('Control+a');
            await page.waitForTimeout(780);
            await page.keyboard.insertText(copy.labels.after);
        }
        assert.equal(await input.inputValue(),copy.labels.after);
    } else await input.fill(copy.labels.after);
    await screenshot('edited');
    await click(frame.locator('[data-recent-focus$=":done"]'));
    assert.equal(await bubble.innerText(),copy.labels.after);
    await click(frame.locator('#save-memory-btn'));
    await wait(page,'choice');
    await click(page.locator(chat + ' .composer-galgame-option').nth(alt ? 1 : 0));
    await wait(page,'count');
    await click(page.locator(choice('shoot')));
    await wait(page,'photo');
    await screenshot('pair');
    const png = await page.locator('.yui15-d07-photo').evaluate(canvas => {
        // Compare against the plain background at the same height.
        const g=canvas.getContext('2d');
        function measure(x) {
            const data=g.getImageData(x,212,308,304).data;
            let n=0;
            for(let i=0;i<data.length;i+=4) if(data[i]<180 && data[i+1]<175 && data[i+2]<185) n++;
            return n;
        }
        return { left:measure(210), right:measure(684), src:canvas.toDataURL('image/png') };
    });
    fs.writeFileSync(path.join(out,'export.png'),Buffer.from(png.src.split(',')[1],'base64'));
    report.pairPixels=[png.left,png.right];
    assert(png.left>900 && png.right>900,'One side of the print was empty');
    assert(!report.fallback,'Live2D extraction unexpectedly used a stock image');
    await click(page.locator(choice('done')),3350);
}

async function signature(session,copy,alt) {
    const {page,context,screenshot,out,report}=session;
    await wait(page,'choice');
    await click(page.locator(chat + ' .composer-galgame-option').nth(alt ? 1 : 0));
    const signature = page.locator('.yui15-d08-sign');
    await page.waitForTimeout(600);
    assert.equal(await signature.innerText(), alt ? '' : copy.labels.sample);
    await screenshot('signature');
    await wait(page,'visit');
    await click(page.locator(choice('open')));
    await wait(page,'quick');
    await click(page.locator('#live2d-btn-settings'));
    await wait(page,'settings');
    await click(page.locator('#live2d-menu-all-settings'));
    await wait(page,'character');
    await click(page.locator('#neko-settings-window [data-nk-nav="character"]'));
    await wait(page,'card');
    const [profile]=await Promise.all([context.waitForEvent('page'),click(page.locator('#neko-settings-window .nk-set__card:has([data-i18n="avatarMenu.settings.character.card"])'))]);
    await profile.waitForURL('**/character_card_manager*');
    await session.focusWindow?.(profile);
    await wait(page,'profile');
    const header = profile.locator('#master-profile-header');
    await header.waitFor();
    await profile.waitForTimeout(500);
    if(await header.getAttribute('aria-expanded')!=='true') await click(header);
    if(!alt) await wait(page,'nickname');
    await profile.waitForTimeout(450);
    assert.equal(await profile.locator('#master-form textarea').count()>0,true);
    assert.equal(await profile.locator('.driver-popover:visible,#neko-page-tutorial-skip-btn:visible').count(),0);
    if (!alt) await profile.getByText(copy.steps.nickname[0],{exact:true}).waitFor({timeout:3000});
    report.actor=copy.labels.actor;
    report.sample=alt ? '' : copy.labels.sample;
    await profile.screenshot({path:path.join(out,'profile.png')});
    await wait(page,'back');
    await profile.waitForTimeout(250);
    await click(profile.locator('.neko-window-control-btn.close-btn').first());
    await session.focusWindow?.(page);
    if (!session.focusWindow) await page.bringToFront();
    await wait(page,'closeSettings');
    await click(page.locator('#neko-settings-window .nk-titlebar .nk-winbtn--close'));
    await page.locator('#neko-settings-window').waitFor({state:'hidden'});
    report.profile=true;
}

async function main() {
    const {values}=parseArgs({options:{day:{type:'string'},out:{type:'string'},locale:{type:'string',default:'zh-CN'},alt:{type:'boolean'},record:{type:'boolean'}}});
    const day=Number(values.day);
    assert([7,8].includes(day) && values.out);
    process.env.YUI15_PHOTO_QA='1';
    const result=await withHome(values,async session=>{
        const {page,context,report,screenshot}=session;
        const before=await progress(page);
        const copy=require('../../../static/tutorial/yui15/lessons/0'+day+'/'+values.locale+'.json');
        await page.waitForFunction(url=>window.appUserAvatar?.getUrl()===url,avatar);
        report.writes=[];report.memory=[];report.fallback=false;
        context.on('request',req=>{
            const path=new URL(req.url()).pathname;
            if(path.startsWith('/api/memory/'))report.memory.push(path);
            if(path.startsWith('/api/characters') && req.method()!=='GET')report.writes.push(path);
            if(path==='/static/assets/ui/yui-lean.png')report.fallback=true;
        });
        await enter(session,day,'replay');
        async function exercise() {
            await click(page.locator(button('start')),2200);
            await (day===7 ? photo : signature)(session,copy,values.alt);
            await wait(page,'outro');
            await page.waitForTimeout(650);
            await screenshot('outro');
            await click(page.locator(button('finish')),2300);
            await page.waitForFunction(day=>window.__yui15BrowserEvents.some(e=>e.day===day && e.event==='tutorial-completed'),day);
        }
        if (values.record) {
            paced.add(context);
            await record(session,exercise,30);
        } else await exercise();
        await page.evaluate(()=>window.NekoSevenDayTutorialState.flush());
        assert.deepEqual(await progress(page),before);
        assert.deepEqual(report.writes,[]);
        assert.deepEqual(report.memory,[]);
    });
    console.log(JSON.stringify({day,ok:result.ok,errors:result.errors,photo:result.pairPixels,profile:result.profile}));
}

if (require.main===module) main().catch(e=>{console.error(e);process.exitCode=1});
module.exports={photo,signature,pace:session=>paced.add(session.context)};

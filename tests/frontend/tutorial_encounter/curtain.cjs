'use strict';
const assert=require('node:assert/strict');

// Runs in the outer page of either renderer. Sample the stage clock on its
// own frames so IPC polling and background task delays do not set the rhythm.
function observeCurtain(){
    const stage=document.querySelector('#neko-encounter iframe').contentWindow;
    const duration=stage.YuiTakes[stage.stageLanguage].bank[1510].duration;
    return new Promise((resolve,reject)=>{
        let raf;
        const timer=setTimeout(()=>{
            stage.cancelAnimationFrame(raf);
            reject(Error('No curtain'));
        },48000);
        const lines=[];
        let tail=0;
        function sample(){
            const s=stage.candy.state();
            if(s.name==='invitation'){
                clearTimeout(timer);
                resolve({lines,tail,duration,invite:s});
                return;
            }
            if(s.id===1510 || s.id===1511){
                const early=['carry','next','returnToChat'].some(id=>{
                    const button=stage.document.getElementById(id);
                    return !button.disabled && button.getClientRects().length>0;
                });
                if(s.finishedStory || s.returning || s.continued || early){
                    clearTimeout(timer);
                    reject(Error('Handoff offered before the closing line ended'));
                    return;
                }
                if(s.voice===s.id && lines.at(-1)?.id!==s.id){
                    lines.push({id:s.id,seq:s.seq,age:s.age});
                }
                if(s.id===1510)tail=s.age;
            }
            raf=stage.requestAnimationFrame(sample);
        }
        sample();
    });
}

function checkCurtain({lines,tail,duration,invite},answer){
    assert.deepEqual(lines.map(l=>l.id),[1510,1511]);
    const [first,last]=lines;
    assert.equal(last.seq,first.seq+1);
    assert.equal(invite.seq,last.seq+1);
    assert.equal(invite.voice,0);
    assert.equal(invite.answer,answer);
    assert.ok(invite.finishedStory&&!invite.returning&&!invite.continued);
    // The first scene's last observable frame precedes the transition by
    // one frame. The tolerance allows for that and audio scheduling jitter.
    const gapMs=Math.round(1000*(tail-first.age+last.age-duration));
    assert.ok(Math.abs(gapMs-2160)<=130,'Unexpected media interval '+gapMs+' ms');
    return gapMs;
}

module.exports={observeCurtain,checkCurtain};

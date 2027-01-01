// Rehearsal coordinates stay in the offline stage. The upholstery, animation
// and embroidery are the same transparent prop used by the application.
(() => {
  'use strict';
  const ease=v=>{const x=Math.max(0,Math.min(1,Number(v)||0));return x*x*(3-2*x);};
  let sofa;
  function draw(ctx,{invite=0,cushion=0,tag=0,word='',lang='zh-CN',focus=0,alpha=1}={}) {
    if (alpha<=0) return;
    sofa??=window.Yui15Sofa.create();
    sofa.draw({width:700,height:420,side:'right',sit:invite,cushion,tag,word,lang,dpr:2});
    const f=ease(focus);
    ctx.save();
    ctx.translate(390+50*ease(invite)-4*f,560-28*f);
    ctx.scale(1+.16*f,1+.16*f);
    ctx.globalAlpha*=Math.min(1,alpha);
    ctx.drawImage(sofa.canvas,-350,-210,700,420);
    ctx.restore();
  }
  window.Seat=Object.freeze({draw});
})();

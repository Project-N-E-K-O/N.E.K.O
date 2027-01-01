// D9 • 像正式贴边一样先平移，触边后以头部为轴转向桌面内侧。
// The live rig still animates its meshes and speech every frame. Only Yui's
// local drawing context rotates. Neither the desktop nor the UI gets a transform.
(() => {
  'use strict';
  const frames = new WeakMap();
  const stageRight = new Path2D();
  stageRight.rect(710,0,890,900);
  const unit = x => Math.min(1,Math.max(0,Number(x)||0));
  const smooth = x => { const u=unit(x); return u*u*(3-2*u); };
  const mix = (a,b,t) => a+(b-a)*t;

  // getLive2DPeekSideRotationMagnitude at a 0.5 head-anchor ratio.
  // The right edge uses a negative roll and keeps the original facing.
  const rightRoll = -41.5*Math.PI/180;
  function project(m,point) {
    const dx=(point.x-m.sx)/m.fit, dy=(point.y-m.sy)/m.fit;
    return {x:m.x+m.c*dx-m.s*dy,y:m.y+m.s*dx+m.c*dy};
  }
  function unproject(m,point) {
    const dx=(point.x-m.x)*m.fit,dy=(point.y-m.y)*m.fit;
    return {x:m.sx+m.c*dx+m.s*dy,y:m.sy-m.s*dx+m.c*dy};
  }
  function anchors(rig) {
    const raw=rig.anchors(),m=frames.get(rig);
    if(!m || !raw)return raw;
    const out={};
    for(const [key,value] of Object.entries(raw)){
      out[key]=Number.isFinite(value?.x)&&Number.isFinite(value?.y)?project(m,value):value;
    }
    out.earTop=Math.min(out.leftEar.y,out.rightEar.y);
    return out;
  }
  function hit(rig,x,y) {
    if(!Number.isFinite(x)||!Number.isFinite(y)||x<0||x>=1600||y<0||y>=900)return false;
    const m=frames.get(rig);
    if(m?.clip&&x<710)return false;
    const v=m?unproject(m,{x,y}):{x,y};
    return rig.hit(v.x,v.y);
  }
  function draw(ctx,rig,t,p={},clip=null,at=0,progress=0,amount=0) {
    const travel=unit(progress);
    const q={x:1055,y:376,h:1990,...p};
    const near=smooth((travel-.60)/.4);
    const extra=near*unit(amount);
    const step=Math.sin(Math.PI*travel);
    const settle=Math.sin(Math.PI*near);
    const curious=Math.sin(Math.PI*extra);
    const x=q.x+468*travel-90*extra;
    const y=q.y-184*near+127*extra-10*step+7*settle;
    const angle=rightRoll*near;
    const c=Math.cos(angle),s=Math.sin(angle);
    // A rotated stage can expose the bottom of the rig's 1600 × 900 buffer.
    // Fit both the crown and the viewport's farthest lower corner in the
    // source. Undo that uniform fit in the compositor, so Yui never grows.
    const above=.163*q.h, below=c*(900-y)-s*(1600-x);
    const fit=Math.min(1,889/(above+below));
    const inset=smooth(travel/.2);
    const m={sx:mix(x,930,inset),sy:mix(y,above*fit+5,inset),x,y,c,s,fit,clip:q.x>=1040};
    frames.set(rig,m);
    q.x=m.sx; q.y=m.sy; q.h*=fit;
    q.headX=(q.headX||0)-near*8+4*extra;
    q.headY=(q.headY||0)+near*3-4*curious;
    q.tilt=(q.tilt||0)+step*5-6*near+3*extra;
    q.bodyX=(q.bodyX||0)-3.5*near;
    q.bodyTilt=(q.bodyTilt||0)+2*step-3.6*near;
    if(q.lookAt && Number.isFinite(q.lookAt.x)&&Number.isFinite(q.lookAt.y)){
      q.lookAt=unproject(m,q.lookAt);
    }else{
      q.gx=mix(q.gx||0,-.4+.24*extra+.39*curious,near);
      q.gy=mix(q.gy||0,.26-.2*extra+.23*curious,near);
      q.focus=Math.max(q.focus||0,.78*near);
    }
    q.blush=Math.max(q.blush||0,.21*near+.25*extra);
    q.smile=Math.max(q.smile||0,.22*near+.57*extra);
    ctx.save();
    try {
      // Reserve the left-hand chat area, including the last pixels of a sleeve.
      if(m.clip)ctx.clip(stageRight);
      ctx.translate(x,y);
      ctx.rotate(angle);
      ctx.scale(1/fit,1/fit);
      ctx.translate(-m.sx,-m.sy);
      rig.draw(ctx,t,q,clip,at);
    } finally {ctx.restore()}
  }
  window.YuiEdge=Object.freeze({draw,anchors,hit});
})();

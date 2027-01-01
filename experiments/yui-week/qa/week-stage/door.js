// A two-note doorbell interrupting the packing list. The same PCM is reused in the film.
;(function(W){
 const original=W.effect
 W.effect=function(name,rate=48000){
  if(name!=='doorbell'){
    const raw=original(name,rate)
    const gain=name==='print'?.42:name==='paper'?.58:1
    if(typeof window!=='undefined'&&window.episodeNo===10||gain===1)return raw
    return raw.map(v=>v*gain)
  }
  const out=new Float32Array(Math.floor(1.58*rate))
  for(const [j,note] of [783.99,622.25].entries()){
   for(let i=0;i<out.length;i++){
    const t=i/rate-j*.367
    if(t<0)continue
    const a=t*2*Math.PI*note
    out[i]+=(Math.sin(a)+.39*Math.sin(2.015*a)*Math.exp(-8*t)+.27*Math.sin(2.97*a)*Math.exp(-14*t))*(1-Math.exp(-260*t))*Math.exp(-4*t)*.107
   }
  }
  return out
 }
})(typeof window==='undefined'?require('../../theme.js').WeekAudio:window.WeekAudio)

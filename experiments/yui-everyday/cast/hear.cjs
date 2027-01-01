'use strict'
// node cast/hear.cjs ja 1505   or  node cast/hear.cjs en 1501-2 1502-4
const fs=require('node:fs'),path=require('node:path'),{execFileSync}=require('node:child_process')
const home=require('../paths.cjs').home;
const episode=process.argv.includes('--weeks');
const root=episode?path.join(home,'dub'):home;
const [lang,...tokens]=process.argv.slice(2).filter(a=>a!=='--weeks')
if(!/^(?:en|ja|ko|es|pt|ru|zh-CN|zh-TW)$/.test(lang))throw Error('locale')
const ids=tokens.flatMap(n=>/^\d+$/.test(n)?Array.from({length:episode?6:8},(_,i)=>n+'-'+i):[n])
const samples=ids.map(n=>{
 if(!/^\d+-\d+$/.test(n))throw Error('id')
 const file=path.join(root,'takes',lang,n+'.wav')
 if(!fs.existsSync(file))throw Error('Not ready: '+n)
 const bytes=fs.readFileSync(file)
 const offset=bytes.indexOf('data',36)
 if(bytes.readUInt32LE(24)!==48000||bytes.readUInt16LE(34)!==16||offset<0)throw Error('format')
 const buf=bytes.subarray(offset+8,offset+8+bytes.readUInt32LE(offset+4))
 return Buffer.concat([buf,Buffer.alloc(31680)])
})
const data=execFileSync('ffmpeg',['-v','error','-nostdin','-f','s16le','-ac','1','-ar','48000','-i','pipe:0','-b:a','80k','-ar','24000','-c:a','libmp3lame','-f','mp3','pipe:1'],{input:Buffer.concat(samples),windowsHide:true,maxBuffer:16*1024*1024})
process.stdout.write(data.toString('base64'))

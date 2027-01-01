// Re-use the production SFC compiler, Neko icon registry, fonts, and CSS extraction.
import { writeFileSync, mkdirSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { build, loadConfigFromFile } from 'vite';
const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../frontend/plugin-manager');
import settings from './d6/config.cjs';
const {out,locale,copy} = settings;
const element = locale==='en-US' ? 'en' : locale.toLowerCase();
mkdirSync(out, {recursive:true});
const {config} = await loadConfigFromFile(
  { command:'build', mode:'production' }, resolve(root, 'vite.config.ts'), root, 'warn', undefined, 'runner'
);
const built = await build({
  configFile:false, root, logLevel:'error', envFile:false, base:'./', publicDir:false,
  cacheDir:resolve(out, 'vite'), resolve:config.resolve, define:{...config.define,__WEEK_COPY__:JSON.stringify(copy),'process.env.NODE_ENV':JSON.stringify('production')},
  plugins:[
    // Statically include the production Vue and Element dictionaries for
    // this language. No dynamic chunks, requests, or English-to-Chinese alias.
    { name:'practice-dictionaries', enforce:'pre', load(id) {
      if (id.endsWith('/i18n/localeBundles.ts')) return [
        "import messages from './locales/"+locale+"'",
        "import element from 'element-plus/dist/locale/"+element+".mjs'",
        'export async function loadLocaleBundle(){ return { messages, element }; }'
      ].join('\n');
      if (id.endsWith('/i18n/pluginConsentBundles.ts')) return [
        "import primary from './plugin-consent/"+locale+"'",
        "import fallback from './plugin-consent/zh-CN'",
        "export async function loadPluginConsentMessages(lang){ return lang==='zh-CN'?fallback:primary; }"
      ].join('\n');
    }},
    ...config.plugins,
  ],
  build:{
    write:false, outDir:resolve(out,'offline'), emptyOutDir:false, cssCodeSplit:false, modulePreload:false, reportCompressedSize:false,
    lib:{entry:resolve(here,'plugin-entry.js'), name:'WeekPlugin', formats:['iife'], fileName:'weekPlugin'},
    rolldownOptions:{output:{codeSplitting:false}},
  },
});
const outputs = [built].flat().flatMap(result=>result.output);
const js = outputs.find(part=>part.type==='chunk').code;
const css = outputs.filter(part=>part.fileName.endsWith('.css')).map(part=>part.source).join('\n');
const frame = `<!doctype html><html lang="${locale}" data-nk-palette="qingchuang" data-nk-scrollbar="float"><head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<style>${css}</style></head><body><div id="app"></div>
<script>
for(const key of ['localStorage','sessionStorage']) Object.defineProperty(window,key,{value:{
  getItem:k=>k==='locale'?'${locale}':null,setItem(){},removeItem(){},clear(){},key(){return null},length:0
}});
window.open=()=>null;
</script>
<script>${js.replace(/<\/script/gi,'<\\/script')}</script></body></html>`;
writeFileSync(resolve(out,'frame.html'),frame,'utf8');
console.log('NekoPower offline frame',locale,Buffer.byteLength(frame));

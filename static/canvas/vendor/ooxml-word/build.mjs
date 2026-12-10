import {createRequire} from 'node:module';
import {fileURLToPath} from 'node:url';
import path from 'node:path';
const modules=process.env.NEKO_WORD_NODE_MODULES;
const require=createRequire(modules ? path.join(modules,'package.json') : import.meta.url);
const {build}=require('esbuild');
const root=path.dirname(fileURLToPath(import.meta.url));
await build({entryPoints:[path.join(root,'adapter.mjs')],outfile:path.join(root,'editor.js'),
  bundle:true,minify:true,platform:'browser',format:'iife',target:'chrome120',
  nodePaths:modules?[modules]:[],define:{'process.env.NODE_ENV':'"production"'},legalComments:'eof'});

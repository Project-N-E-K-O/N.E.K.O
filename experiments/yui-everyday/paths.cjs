'use strict';
const path=require('node:path');
const resolve=p=>path.resolve(__dirname,p);
const home=path.resolve(process.env.YUI_AUDITIONS || resolve('.work'));
const release=path.join(home,'release');
const model=path.resolve(process.env.NEKO_YUI_DIR || resolve('../../static/yui-lolita'));
module.exports={home,release,model};

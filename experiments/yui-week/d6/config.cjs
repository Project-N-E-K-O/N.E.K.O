'use strict';
const path = require('node:path');
const {home} = require('../../yui-everyday/paths.cjs');
const lang = process.env.YUI_LANG || 'zh-CN';
if (!['zh-CN','zh-TW','ja','ko','en','es','pt','ru'].includes(lang))
  throw new RangeError('Unsupported NekoPower practice locale');
const locale = lang === 'en' ? 'en-US' : lang;
const source = path.resolve(__dirname,lang+'.json');
const out = path.join(home,'plugin',lang);
module.exports = {lang, locale, source, out, copy:require(source)};

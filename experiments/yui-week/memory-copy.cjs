'use strict';
const lang = process.env.YUI_LANG || 'zh-CN';
if (!['zh-CN','zh-TW','ja','ko','en','es','pt','ru'].includes(lang))
  throw new RangeError('Unsupported memory practice language');
const {name} = require('../yui-everyday/locales/' + lang + '.json');
const copy = require('./memory-copy/' + lang + '.json');
const {memory,common,clickGuide,theater} = require('../../static/locales/' + lang + '.json');
const {before,after,captionA,captionB,download} = copy;
const photo = {lang,name,before,after,captionA,captionB,download,
  title:memory.title+' · '+copy.title, error:memory.loadFailed};
const candy = {...copy.d11, name, title:memory.title+' · '+copy.d11.title, error:memory.loadFailed};
module.exports = {lang,name,copy,photo,candy,strings:{memory,common,clickGuide,theater}};

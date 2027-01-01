'use strict';
// Use the same locale as the enclosing rehearsal. The app provides every
// control string. Only the prop and the offline frame need original copy.
const lang = process.env.YUI_LANG || 'zh-CN';
if (!['zh-CN','zh-TW','ja','ko','en','es','pt','ru'].includes(lang)) {
  throw new Error('Unsupported lesson language: '+lang);
}
const {name} = require('../../yui-everyday/locales/'+lang+'.json');
const labels = require('./'+lang+'.json');
const locale = require('../../../static/locales/'+lang+'.json');
module.exports = {lang, name, locale, ...labels};

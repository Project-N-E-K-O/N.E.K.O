'use strict';

// Each offline page is built for a single BCP 47 language tag. Keep sample
// dialogue separate from the original desktop controls and their labels.
const lang = process.env.YUI_LANG || 'zh-CN';
if (!['zh-CN','zh-TW','ja','ko','en','es','pt','ru'].includes(lang)) {
    throw new RangeError('Unsupported lesson locale');
}
const locale = require('../../../static/locales/' + lang + '.json');
const {name} = require('../../yui-everyday/locales/' + lang + '.json');
const practice = require('./' + lang + '.json');
module.exports = {lang, locale, name, practice};

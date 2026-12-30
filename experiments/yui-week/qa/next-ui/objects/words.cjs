'use strict';
const {lang}=require('../../../build-core.cjs');
const {name}=require('../../../../yui-everyday/locales/'+lang+'.json');
module.exports={lang,name,...require('./locales/'+lang+'.json')};

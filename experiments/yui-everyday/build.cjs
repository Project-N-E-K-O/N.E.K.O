'use strict';
const fs = require('node:fs');
const path = require('node:path');
const out = require('./paths.cjs').release;
require('./gallery/build.cjs').build();
const { assemble, langs } = require('./assemble.cjs');
fs.mkdirSync(path.join(out,'forms'),{recursive:true});
for (const lang of langs) {
    const payload = require('./chat/part.cjs')(lang).trim();
    if (!payload.startsWith('<script>') || !payload.endsWith('</script>')) throw Error(lang);
    fs.writeFileSync(path.join(out,'forms',lang+'.js'),payload.slice(8,-9));
    if (!fs.existsSync(path.join(out,'voices',lang+'.js'))) throw Error('Missing voice bank '+lang);
}
const bytes = assemble();
const stage=path.join(out,'stage.html'),candidate=stage+'.'+process.pid+'.tmp';
fs.writeFileSync(candidate,bytes);
fs.renameSync(candidate,stage);
fs.copyFileSync(path.join(__dirname,'gallery','index.html'),path.join(out,'index.html'));
fs.copyFileSync(path.join(__dirname,'gallery','first-minute.html'),path.join(out,'first-minute.html'));
fs.copyFileSync(path.join(__dirname,'art','props-matrix.png'),path.join(out,'props.png'));
console.log('Stage', (Buffer.byteLength(bytes)/1024**2).toFixed(1),'MiB',out);

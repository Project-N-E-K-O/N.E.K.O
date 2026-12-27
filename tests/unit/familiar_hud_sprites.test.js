'use strict';

// 任务悬浮窗的小猫图（static/assets/familiars/hud/）是事先合成好的：
// 配准用喵能力页自己的算法（familiarRig.ts、familiarArt.ts、formal/manifest.json），
// 生成脚本 frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs 把读过的每个源文件的 sha256 记在 manifest.json 里。
// 这里不开浏览器，只重算这些哈希：美术、配准或者生成脚本一变，图就过时了，要重新跑脚本。

const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const ROOT = path.resolve(__dirname, '..', '..');
const HUD_DIR = path.join(ROOT, 'static', 'assets', 'familiars', 'hud');
const MANIFEST = path.join(HUD_DIR, 'manifest.json');
const GENERATOR = 'frontend/plugin-manager/scripts/build-hud-familiar-sprites.cjs';
const RERUN = '美术源文件变了，重新跑 ' + GENERATOR + '（没装依赖时用 NODE_PATH 指到一份装好的 plugin-manager/node_modules）';
const ART_TS = path.join(ROOT, 'frontend', 'plugin-manager', 'src', 'components', 'power', 'colony', 'figure', 'familiarArt.ts');
const IDENTITY_TS = path.join(path.dirname(ART_TS), 'familiarIdentity.ts');

// 和生成脚本同一种算法：文本文件先把 CRLF 换成 LF，图按原样的字节
const TEXT_EXT = new Set(['.ts', '.json', '.cjs', '.js', '.css', '.vue']);
function hashFile(abs) {
    let buf = fs.readFileSync(abs);
    if (TEXT_EXT.has(path.extname(abs).toLowerCase())) buf = Buffer.from(buf.toString('utf8').replace(/\r\n/g, '\n'), 'utf8');
    return crypto.createHash('sha256').update(buf).digest('hex');
}

const manifest = JSON.parse(fs.readFileSync(MANIFEST, 'utf8'));

test('生成脚本和它读过的每个源文件都没变', () => {
    assert.equal(manifest.generator.path, GENERATOR);
    const files = Object.assign({ [manifest.generator.path]: manifest.generator.sha256 }, manifest.sources, manifest.mirrors || {});
    assert.ok(Object.keys(manifest.sources).length > 10, 'manifest.json 里记的源文件太少，' + RERUN);
    const changed = [];
    Object.entries(files).forEach(([file, want]) => {
        const abs = path.join(ROOT, file);
        if (!fs.existsSync(abs)) changed.push(file + '：找不到了');
        else if (hashFile(abs) !== want) changed.push(file + '：内容变了');
    });
    assert.deepEqual(changed, [], RERUN + '\n' + changed.join('\n'));
});

test('源文件里包括配准算法、职业表和美术的登记表', () => {
    const want = [
        'frontend/plugin-manager/src/components/power/colony/figure/familiarRig.ts',
        'frontend/plugin-manager/src/components/power/colony/figure/familiarArt.ts',
        'frontend/plugin-manager/src/components/power/colony/figure/familiarIdentity.ts',
        'frontend/plugin-manager/src/assets/familiars/formal/manifest.json'
    ];
    want.forEach((f) => assert.ok(f in manifest.sources, f + ' 不在 manifest.json 的 sources 里，' + RERUN));
});

test('42 张图都在，名字和 manifest 一致，目录里没有多余的东西', () => {
    const want = [];
    manifest.roles.forEach((role) => manifest.poses.forEach((pose) => want.push(role + '-' + pose)));
    assert.equal(want.length, 42);
    assert.deepEqual([...manifest.sprites].sort(), want.slice().sort(), 'manifest.json 的 sprites 和职业×姿态对不上，' + RERUN);
    const onDisk = fs.readdirSync(HUD_DIR).sort();
    assert.deepEqual(onDisk, want.map((n) => n + '.webp').concat('manifest.json').sort(), '目录里的文件和 manifest.json 对不上，' + RERUN);
    want.forEach((n) => {
        const buf = fs.readFileSync(path.join(HUD_DIR, n + '.webp'));
        // RIFF....WEBP 文件头，不是空文件
        assert.ok(buf.length > 500, n + '.webp 太小了');
        assert.equal(buf.toString('ascii', 0, 4), 'RIFF', n + '.webp 不是 WebP');
        assert.equal(buf.toString('ascii', 8, 12), 'WEBP', n + '.webp 不是 WebP');
    });
});

test('事务所用的 5 张大图也在，名字和 manifest 一致，目录里没有多余的东西', () => {
    const dir = path.join(ROOT, 'static', 'assets', 'familiars', 'stage');
    const want = manifest.stage.poses.map((pose) => manifest.stage.role + '-' + pose);
    assert.equal(want.length, 5);
    assert.deepEqual(manifest.stage.sprites, want, RERUN);
    assert.deepEqual(fs.readdirSync(dir).sort(), want.map((n) => n + '.webp').sort(), '目录里的文件和 manifest.json 对不上，' + RERUN);
    want.forEach((n) => assert.equal(fs.readFileSync(path.join(dir, n + '.webp')).toString('ascii', 8, 12), 'WEBP', n + '.webp 不是 WebP'));
});

test('职业和姿态和喵能力页的职业表一致', () => {
    // 职业表在 familiarIdentity.ts 的 PROFESSIONS（familiarArt.ts 转手导出），ROLE_PARTS 按职业列配件
    const identity = fs.readFileSync(IDENTITY_TS, 'utf8');
    const listed = /export const PROFESSIONS = \[([\s\S]*?)\]/.exec(identity);
    assert.ok(listed, '从 familiarIdentity.ts 里读不到 PROFESSIONS 职业表（写法变了），要改这条测试和生成脚本');
    const professions = [...listed[1].matchAll(/'([a-z_]+)'/g)].map((m) => m[1]);
    assert.ok(professions.length >= 7, '职业表读出来不对：' + professions.join(','));
    assert.deepEqual([...manifest.roles].sort(), professions.slice().sort(), '职业表变了，' + RERUN);

    const art = fs.readFileSync(ART_TS, 'utf8');
    const parts = /export const ROLE_PARTS[^=]*=\s*\{([\s\S]*?)\n\}/.exec(art);
    assert.ok(parts, '从 familiarArt.ts 里读不到 ROLE_PARTS（写法变了），要改这条测试');
    const roles = [...parts[1].matchAll(/^\s*([a-z_]+):/gm)].map((m) => m[1]);
    assert.deepEqual(roles.slice().sort(), professions.slice().sort(), 'familiarArt.ts 的 ROLE_PARTS 和职业表对不上');

    const poses = /export type ArtPose =([\s\S]*?)\nexport/.exec(art);
    assert.ok(poses, '从 familiarArt.ts 里读不到 ArtPose（写法变了），要改这条测试');
    const known = [...poses[1].matchAll(/'([a-z_]+)'/g)].map((m) => m[1]);
    manifest.poses.forEach((p) => assert.ok(known.includes(p), '姿态 ' + p + ' 不在 familiarArt.ts 的 ArtPose 里了，' + RERUN));
});

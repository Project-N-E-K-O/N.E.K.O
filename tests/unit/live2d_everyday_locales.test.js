'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');
const { read } = require('./fixtures/live2d_runtime_fixture.cjs');

const host = { module: { exports: {} } };
vm.runInNewContext(read('static/live2d/face/neko-face.js'), host);
vm.runInNewContext(read('static/live2d/face/neko-everyday.js'), host);
const { explicit, create } = host.module.exports;

// Only mock the motion sink. Use the face engine's real laugh offsets and lengths.
function bounces(text) {
    let bob = 0;
    host.NekoLive2DPresenceMotion = {
        create: () => ({ apply(shot) { bob = Math.max(bob, Math.abs(shot.bob || 0)); return true; }, reset() {}, destroy() {} }),
    };
    const s = { text, est: 1 };
    const face = { enabled: true, state: 'speaking', clock: 0, plan: { s, ...host.NekoFace.analyze(s) } };
    const c = create({ currentModel: { internalModel: new EventEmitter() } }, { face, now: () => face.clock, canPlay: () => true });
    c.observe('A', 'chat', text);
    c.planned('A', text);
    for (const time of [0, .5]) {
        face.clock = time;
        c.update('A', s, { voiced: true, f0: 220 }, true);
    }
    c.destroy();
    return bob > 0;
}

// Each row contrasts acting and naming the same cue. Include the actual spoken
// follow-ups, including replies with no space after the closing parenthesis.
const cases = [
    ['zh-CN', '（悄悄凑近）', '草莓……', '是动作提示。', '才怪。', '哈哈，猜对了。', '哈哈表示笑声。'],
    ['zh-TW', '（湊近你）', '我在看你呀。', '的意思是靠近。', '才不呢。', '嘿嘿，我知道。', '嘿嘿是一個擬聲詞。'],
    ['en', '(I lean in)', " I'm looking at you.", ' means to move closer.', ' Just kidding.', 'Haha, got it!', 'Haha is a laugh.'],
    ['ja', '（そっと近づく）', 'あなたのこと、見てた。', 'はト書きの一例です。', 'なんてしないよ。', 'ふふ、いいよ。', 'ふふってどういう意味か説明するね。'],
    ['ko', '(귓가에 다가간다)', ' 너 보고 있지.', '는 무대 지시예요.', '는 농담이야.', 'ㅎㅎ 좋아.', 'ㅎㅎ는 웃음 표시예요.'],
    ['ru', '(Наклоняюсь к тебе)', ' На тебя же!', ' — это ремарка.', ' Шучу.', 'Хаха, точно!', 'Хаха означает смех.'],
    ['es', '(Me acerco a ti)', ' Te estoy mirando a ti.', ' significa acercarse.', ' Es broma.', 'Jaja, ya sé.', 'Jaja es una risa.'],
    ['pt', '(Me aproximo de você)', ' Tô olhando pra você, ué.', ' quer dizer chegar perto.', ' É brincadeira.', 'Kkk, eu sei.', 'Kkk é uma risada.'],
];

for (const [locale, cue, line, description, denial, laugh, noun] of cases) {
    test(locale + ' distinguishes an action or laugh from a description or retraction', () => {
        for (const stage of [cue, '\uE000' + cue + '\uE001']) {
            assert.equal(explicit(stage + line)?.kind, 'c');
            assert.equal(explicit(stage + description), null);
            assert.equal(explicit(stage + denial), null);
        }
        assert.ok(bounces(laugh));
        assert.ok(!bounces(noun));
    });
}

// Deliberately separate spoken acknowledgements from stage directions:
// an ordinary statement mentioning a jump or an ear is not a movement.
const performances = [
    ['zh-CN', '悄悄探出头来', '侧耳听', '开心地蹦了一下', '往旁边挪了一点', '嗯，我一直在听呢。', '我在听你的歌。'],
    ['zh-TW', '探過頭來', '側耳傾聽', '輕輕跳了一下', '向一旁讓了一步', '我正聽著呢。', '我在聽電台。'],
    ['en', 'peeks out', 'perks up her ears', 'bounces in place', 'scoots to one side', 'Okay, I’m all ears.', 'I’m listening to the radio.'],
    ['ja', 'ひょこっと顔を出す', '耳を澄ます', 'ぴょんと跳ねる', '脇に寄る', 'うん、ちゃんと聞いてるよ。', '音楽を聞いてるよ。'],
    ['ko', '살짝 고개를 내민다', '가만히 귀를 기울인다', '깡충 뛴다', '옆으로 물러선다', '응, 잘 듣고 있어.', '음악을 듣고 있어.'],
    ['ru', 'Выглядываю', 'Прислушиваюсь', 'Подпрыгиваю', 'Отхожу в сторону', 'Да, я тебя слушаю.', 'Я слушаю музыку.'],
    ['pt', 'Espio', 'Ergo as orelhas', 'Dou um pulinho', 'Dou um passo para o lado', 'Estou te escutando.', 'Estou ouvindo música.'],
    ['es', 'Asomo la cabeza', 'Aguzo las orejas', 'Doy un saltito', 'Me hago a un lado', 'Sí, te estoy escuchando.', 'Estoy escuchando música.'],
];

for (const [locale, peek, tilt, jump, step, response, ordinary] of performances) {
    test(locale + ' reads a complete performance in the actor’s voice', () => {
        for (const [action, expected] of [[peek, 'a'], [tilt, 'b'], [jump, 'giggle'], [step, 'aside']]) {
            assert.equal(explicit('(' + action + ')')?.kind, expected, action);
            assert.equal(explicit('*' + action + '*')?.kind, expected, action);
            assert.equal(explicit('「' + action + '」'), null);
            assert.equal(explicit('(… ' + action + ')'), null);
            assert.equal(explicit('(' + action + '?)'), null);
        }
        assert.equal(explicit(response)?.kind, 'b');
        assert.equal(explicit(ordinary), null);
        assert.equal(explicit('“' + response + '”'), null);
    });
}

test('whole actor directions allow one accompanying pose, but never accept arbitrary subjects or objects', () => {
    for (const text of ['（侧头，悄悄靠近）嗯。', '（抬眼凑近）没看清。', '（輕輕靠近，歪頭）',
        '（猫耳竖起来，脑袋凑到你耳边，尾巴轻晃）', '（耳朵立起，挨近一点）',
        '那我挨近一点了哦。', '我凑过来啦，你看。', '凑这么近了 现在呢',
        '(I tilt my head and lean a little closer to you)', '（首をかしげて、そっと近づく）',
        '(고개를 기울이고 조금 다가간다)', '(Чуть наклоняюсь к тебе)',
        '(Me acerco un poquito a ti)', '(Me aproximo um pouco de você)']) {
        assert.equal(explicit(text)?.kind, 'c', text);
    }
    for (const text of ['（别靠近）','（我没有凑近）','（它凑过来了）','（悄悄凑近纸箱）',
        '（朝门口挪了挪）','（你把头凑过来）','（歪头，凑过去，去拿钥匙）','（躲开，靠近）',
        '（伸手）凑近你', '（抬眼）', '他凑过来了哦', '我凑过去了？', '我凑过去了，才怪。',
        '我凑过去了哦 我才没靠近你。', '（靠近）指的是什么？','(She leans closer)','(I lean closer to a lamp)']) {
        assert.equal(explicit(text), null, text);
    }
    assert.equal(explicit('（竖起猫耳）')?.kind, 'b');
});

test('only the actor giving way counts, even when the previous sentence named the object', () => {
    for (const text of ['我移一下。', '我可以讓開。', 'I’ll move it aside.', '横に移動する。', '옆으로 옮길게요.', '옮길게요.',
        'Я подвину его.', 'Lo muevo a un lado.', 'Vou mover para o lado.']) assert.equal(explicit(text), null, text);
    for (const text of ['少しよけるね。', '옆으로 비켜 줄게요.', '살짝 비켜 줄게요.']) assert.equal(explicit(text)?.kind, 'aside', text);
    assert.equal(explicit('응, 듣고 있어.')?.kind, 'b');
    assert.ok(bounces('哈哈哈哈哈哈哈哈！'));
});

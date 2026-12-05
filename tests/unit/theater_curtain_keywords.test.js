const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const curtainSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'curtain.js'), 'utf8');
const director = require(path.join(projectRoot, 'static', 'theater', 'curtain', 'vn', 'vn-director.js'));

// Loads curtain.js in a bare context. With no #live2d-container the page is not the
// curtain host, so nothing is drawn and no request is made; only the debug helpers are used.
function loadCurtain() {
    const noop = () => {};
    const classList = { contains: () => false, add: noop, remove: noop, toggle: noop };
    const document = {
        getElementById: () => null,
        body: { classList },
        head: { appendChild: noop },
        addEventListener: noop,
        createElement: () => ({ classList, style: {}, addEventListener: noop, setAttribute: noop, appendChild: noop }),
    };
    class FakeChannel { postMessage() {} close() {} }
    const window = {
        document,
        localStorage: { getItem: () => null, setItem: noop },
        BroadcastChannel: FakeChannel,
        location: { pathname: '/' },
        addEventListener: noop,
        dispatchEvent: noop,
        CustomEvent: function CustomEvent() {},
        setInterval: () => 0,
        clearInterval: noop,
        setTimeout: () => 0,
        clearTimeout: noop,
        nekoTheaterTransport: { requestJson: () => new Promise(noop) },
    };
    window.window = window;
    const context = vm.createContext(window);
    vm.runInContext(curtainSource, context);
    return window.nekoGalCurtain._debug;
}

const curtain = loadCurtain();
const scene = (text) => ({ ...curtain.readScene(text) });
const placeClass = (text) => curtain.classOf(curtain.describe(curtain.readScene(text)));

test('English scene text yields place, time and weather (whole words, any case)', () => {
    assert.deepEqual(scene('After school, rain falls outside the classroom window at dusk'),
        { setting: 'classroom', time: 'dusk', weather: 'rain', mood: '日常' });
    assert.equal(placeClass('After school, rain falls outside the classroom window at dusk'), 'classroom');
    assert.deepEqual(scene('THE BEACH AT NIGHT'), { setting: 'beach', time: 'night', weather: '', mood: '日常' });
    assert.equal(placeClass('She waited at the train station in the morning, nervous.'), 'station');
    assert.equal(scene('She waited at the train station in the morning, nervous.').mood, 'nervous');
    // Whole words only: "brainstorm" is not a storm, "classroom" is not a "room".
    assert.equal(scene('a brainstorm in the park').weather, '');
    assert.equal(placeClass('a quiet classroom'), 'classroom');
});

test('Japanese scene text works, including words only consulted as a fallback', () => {
    assert.deepEqual(scene('放課後、教室の窓の外では夕暮れの雨が降っている'),
        { setting: '教室', time: '夕暮れ', weather: '雨', mood: '日常' });
    assert.deepEqual(scene('夜の屋上で、彼女は思い出を語った'),
        { setting: '屋上', time: '夜', weather: '', mood: '思い出' });
    assert.equal(placeClass('夜の屋上で、彼女は思い出を語った'), 'roof');
    assert.equal(placeClass('家に帰る途中、駅のホームで'), 'station');
});

test('Traditional Chinese scene text works', () => {
    assert.deepEqual(scene('黃昏時分，雨落在車站的月台上，她覺得有些寂寞'),
        { setting: '車站', time: '黃昏', weather: '雨', mood: '寂寞' });
    assert.equal(placeClass('黃昏時分，雨落在車站的月台上，她覺得有些寂寞'), 'station');
    assert.equal(placeClass('在醫院等她'), 'clinic');
    assert.equal(placeClass('圖書館裡很安靜'), 'library');
});

test('Simplified Chinese results are unchanged', () => {
    // Expected values recorded from the version before the other languages were added.
    assert.deepEqual(scene('放学后的教室里，窗外下着雨，已经是黄昏了。'),
        { setting: '教室', time: '黄昏', weather: '雨', mood: '日常' });
    assert.deepEqual(scene('深夜，她一个人坐在天台上，有些寂寞。'),
        { setting: '天台', time: '深夜', weather: '', mood: '寂寞' });
    assert.deepEqual(scene('清晨的车站，人来人往，她紧张地攥着车票。'),
        { setting: '车站', time: '清晨', weather: '', mood: '紧张' });
    assert.deepEqual(scene('回家的路上，夕阳把河堤染成橙色。'),
        { setting: '家', time: '夕阳', weather: '', mood: '日常' });
    assert.equal(curtain.describe(scene('放学后的教室里，窗外下着雨，已经是黄昏了。')),
        '地点：教室；时间：黄昏；天气：雨；氛围：日常');
    assert.equal(placeClass('放学后的教室里，窗外下着雨，已经是黄昏了。'), 'classroom');
    assert.equal(placeClass('镖局的大门外，风雪交加。'), null);
});

test('illustration triggers understand other languages too', () => {
    const { act, item, peak } = curtain.keywords;
    assert.ok(act.test('She holds his hand under the umbrella'));
    assert.ok(act.test('二人は手をつないで歩いた'));
    assert.ok(act.test('她牽著他的手'));
    assert.ok(act.test('她牵起你的手'));
    assert.ok(item.test('He hands her a letter'));
    assert.ok(peak.test('I love you.'));
    assert.ok(peak.test('ずっと好きでした。約束だよ'));
    assert.ok(!act.test('A school trip'));
    assert.ok(!peak.test('今天天气不错，我们去公园吧。'));
});

test('director: emotion and scene environment read other languages, Chinese unchanged', () => {
    assert.equal(director.inferEmotion('Haha, that is so funny'), 'laugh');
    assert.equal(director.inferEmotion('I am so scared, stay away!'), 'afraid');
    assert.equal(director.inferEmotion('ありがとう、好きだよ'), 'shy');
    assert.equal(director.inferEmotion('對不起……'), 'sad');
    assert.equal(director.inferEmotion('哈哈哈好好笑'), 'laugh');
    assert.equal(director.inferEmotion('你好呀'), 'happy');
    assert.equal(director.inferEmotion('Hello there'), null);
    const en = director.sceneEnv({ setting: 'classroom', time: 'dusk', weather: 'rain', mood: '日常' });
    assert.equal(en.bg, 'bg_classroom_rain');
    assert.equal(en.shelter, 'indoor');
    assert.equal(en.rain, true);
    const ja = director.sceneEnv({ setting: '屋上', time: '夜', weather: '雪', mood: '思い出' });
    assert.equal(ja.shelter, 'open');
    assert.equal(ja.particles, 'snow');
    assert.equal(ja.filter, 'memory');
    const zh = director.sceneEnv({ setting: '天台', time: '深夜', weather: '雪', mood: '寂寞' });
    assert.equal(zh.filter, 'night');
    assert.equal(zh.particles, 'snow');
    assert.equal(zh.mood, 'sad');
});

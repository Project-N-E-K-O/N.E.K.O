'use strict';

// 圆钮栏的站位：avatar-popup-common.js 里四种形象共用的几个函数。
// 在 vm 里跑真实源码，验证「站在她外侧」「拖过中线不来回跳」「锁挂在栏下面」和按钮配置的折叠标记。

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const { readAvatarPartSource } = require(path.join(PROJECT_ROOT, 'tests/frontend/_avatar_base_vm_helper.cjs'));
const COMMON_SOURCE = fs.readFileSync(path.join(PROJECT_ROOT, 'static/avatar/avatar-popup-common.js'), 'utf8');
const BUTTONS_SOURCE = readAvatarPartSource('methods-buttons.js', { repoRoot: PROJECT_ROOT });

function loadPopupUi(elements = {}) {
    const window = { innerWidth: 1600, innerHeight: 900, addEventListener() {}, getComputedStyle: () => ({ transform: 'none' }) };
    const document = {
        getElementById(id) { return elements[id] || null; },
        querySelector() { return null; },
        querySelectorAll() { return []; },
        addEventListener() {},
        body: { classList: { contains: () => false } }
    };
    const context = vm.createContext({ window, document, console, setTimeout, clearTimeout, requestAnimationFrame: () => 0, cancelAnimationFrame() {} });
    vm.runInContext(COMMON_SOURCE, context, { filename: 'avatar-popup-common.js' });
    return window.AvatarPopupUI;
}

function makeHost({ width = 70, height = 228, left = '', top = '', transform = '' } = {}) {
    return { dataset: {}, offsetWidth: width, offsetHeight: height, style: { left, top, transform } };
}

test('圆钮固定大小，不再跟着模型缩放', () => {
    const ui = loadPopupUi();
    assert.equal(ui.getToolbarScale(120, 288), 1);
    assert.equal(ui.getToolbarScale(2000, 288), 1);
});

test('她在屏幕右半边时栏站她左边，在左半边时站她右边', () => {
    const ui = loadPopupUi();
    assert.equal(ui.resolveToolbarSide(makeHost(), 1200, 1600), 'left');
    assert.equal(ui.resolveToolbarSide(makeHost(), 400, 1600), 'right');
});

test('拖过中线附近不来回跳：过了中线再走出 6% 屏宽才换边', () => {
    const ui = loadPopupUi();
    const host = makeHost();
    assert.equal(ui.resolveToolbarSide(host, 400, 1600), 'right');
    assert.equal(host.dataset.nkSide, 'right');
    // 刚过中线（50% → 54%）：保持原来的一侧
    assert.equal(ui.resolveToolbarSide(host, 864, 1600), 'right');
    // 走出 6%：换到左边
    assert.equal(ui.resolveToolbarSide(host, 912, 1600), 'left');
    // 往回走到 46%：还在左边；过了 44% 才换回右边
    assert.equal(ui.resolveToolbarSide(host, 736, 1600), 'left');
    assert.equal(ui.resolveToolbarSide(host, 688, 1600), 'right');
});

test('栏贴着她的包围盒外缘往里收一点：左边时用栏的右缘去贴，右边时用左缘去贴', () => {
    const ui = loadPopupUi();
    const rightHalf = makeHost({ width: 70 });
    // 包围盒 900–1700（宽 800），往里收 18% = 144：栏右缘在 1044，左上角 = 1044 - 70
    assert.equal(ui.resolveToolbarLeft(rightHalf, { left: 900, right: 1700 }, 1600, 1), 974);
    assert.equal(rightHalf.dataset.nkSide, 'left');
    const leftHalf = makeHost({ width: 70 });
    // 包围盒 100–700（宽 600），往里收 108：栏左缘在 592
    assert.equal(ui.resolveToolbarLeft(leftHalf, { left: 100, right: 700 }, 1600, 1), 592);
    assert.equal(leftHalf.dataset.nkSide, 'right');
});

test('临时构图保持进入时的侧别，跨越中线和缩小视口时仍跟随形象，锁跟随圆钮', () => {
    const host = makeHost({ top: '90px' });
    const ui = loadPopupUi({ 'live2d-floating-buttons': host });
    // 第一次定位还未发生时，按进入镜头前的形象中心定侧。
    const release = ui.pinToolbarSide(host, 1637, 1919);
    assert.equal(host.dataset.nkSide, 'left');
    for (const [width, cx] of [[1919, 900], [1919, 960], [1919, 1110], [1360, 460], [800, 310]]) {
        const left = ui.resolveToolbarLeft(host, { left: cx - 200, right: cx + 200 }, width, 1);
        assert.equal(host.dataset.nkSide, 'left');
        assert.equal(left, cx - 128 - 70);
        host.style.left = left + 'px';
        const lock = ui.resolveLockIconPosition('live2d', 32);
        assert.equal(lock.left + 16, cx - 128 - 24);
        assert.equal(lock.top, 90 + 228 + 14);
    }
    release();
    assert.equal(ui.resolveToolbarSide(host, 310, 800), 'right');
});

test('保留已有的右侧栏，重叠持有者可分别释放且不影响另一实例', () => {
    const host = makeHost({ top: '16px' });
    const ui = loadPopupUi({ 'live2d-floating-buttons': host });
    assert.equal(ui.resolveToolbarSide(host, 200, 1360), 'right');
    const outer = ui.pinToolbarSide(host, 720, 1360);
    const inner = ui.pinToolbarSide(host, 1100, 1360);
    outer();
    outer();
    assert.equal(ui.resolveToolbarSide(makeHost(), 1100, 1360), 'left');
    const left = ui.resolveToolbarLeft(host, { left: 900, right: 1300 }, 1360, 1);
    assert.equal(host.dataset.nkSide, 'right');
    assert.equal(left, 1228);
    host.style.left = left + 'px';
    assert.equal(ui.resolveLockIconPosition('live2d', 32).left + 16, left + 24);
    inner();
    assert.equal(ui.resolveToolbarSide(host, 1100, 1360), 'left');
});

test('缺少工具栏或入场中心时不制造侧别，旧释放回调不会干扰后续构图', () => {
    const ui = loadPopupUi(), host = makeHost();
    ui.pinToolbarSide(null, 100, 1360)();
    ui.pinToolbarSide(host, undefined, 1360)();
    assert.equal(host.dataset.nkSide, undefined);
    const previous = ui.pinToolbarSide(host, 400, 1360);
    previous();
    assert.equal(ui.resolveToolbarSide(host, 1100, 1360), 'left');
    const release = ui.pinToolbarSide(host, 1100, 1360);
    previous();
    delete host.dataset.nkSide;
    assert.equal(ui.resolveToolbarSide(host, 100, 1360), 'left');
    assert.equal(host.dataset.nkSide, 'left');
    release();
    assert.equal(ui.resolveToolbarSide(host, 100, 1360), 'right');
});

test('栏隐藏时量不到宽度，沿用上一次量到的值', () => {
    const ui = loadPopupUi();
    const host = makeHost({ width: 70 });
    ui.resolveToolbarLeft(host, { left: 900, right: 1700 }, 1600, 1);
    host.offsetWidth = 0;
    host.offsetHeight = 0;
    assert.equal(ui.resolveToolbarLeft(host, { left: 900, right: 1700 }, 1600, 1), 974);
});

test('锁挂在圆钮栏正下方，和圆钮同一列', () => {
    const host = makeHost({ width: 70, height: 228, left: '974px', top: '300px' });
    host.dataset.nkSide = 'left';
    const ui = loadPopupUi({ 'live2d-floating-buttons': host });
    // 栏在她左边时圆钮靠右对齐：圆钮中心 = 974 + 70 - 24 = 1020，锁宽 32 → 左缘 1004；顶 = 300 + 228 + 14
    assert.deepEqual({ ...ui.resolveLockIconPosition('live2d', 32) }, { left: 1004, top: 542 });
    host.dataset.nkSide = 'right';
    // 栏在她右边时圆钮靠左对齐：圆钮中心 = 974 + 24
    assert.deepEqual({ ...ui.resolveLockIconPosition('live2d', 32) }, { left: 982, top: 542 });
});

test('栏贴到屏幕下边缘时给锁留出位置：留的高度正好是「栏底到锁底」的距离', () => {
    const host = makeHost({ width: 70, height: 228, left: '974px', top: '300px' });
    host.dataset.nkSide = 'left';
    const ui = loadPopupUi({ 'live2d-floating-buttons': host });
    const reserve = ui.getToolbarLockReserve(1);
    const lock = ui.resolveLockIconPosition('live2d', 32);
    // 栏底 = 300 + 228；锁底 = 锁顶 + 32。两者之差就是要留的高度，少留一点锁就会压住最后一颗圆钮
    assert.equal(lock.top + 32 - (300 + 228), reserve);
    assert.equal(reserve, 46);
});

test('栏的位置还没定时不给锁的位置，调用方用原来的位置兜底', () => {
    const ui = loadPopupUi({ 'vrm-floating-buttons': makeHost({ left: '', top: '' }) });
    assert.equal(ui.resolveLockIconPosition('vrm', 32), null);
    assert.equal(ui.resolveLockIconPosition('mmd', 32), null);
});

test('按钮配置：语音排第一，喵能力标成折叠但保留 id 和小面板，其余四颗常驻', () => {
    const window = { addEventListener() {}, localStorage: { getItem: () => null, setItem() {} } };
    const context = vm.createContext({
        AvatarButtonMixin: { methods: {} },
        window,
        document: { querySelectorAll: () => [] },
        console,
        setTimeout,
        clearTimeout
    });
    vm.runInContext(BUTTONS_SOURCE, context, { filename: 'methods-buttons.js' });
    if (typeof context.initMethodsButtons === 'function') {
        context.initMethodsButtons();
    }
    const proto = {};
    context.AvatarButtonMixin.methods.buttons(proto, 'live2d', {});
    const configs = proto.getDefaultButtonConfigs();
    assert.deepEqual(Array.from(configs, (config) => config.id), ['mic', 'screen', 'agent', 'settings', 'social', 'goodbye']);
    const agent = configs.find((config) => config.id === 'agent');
    assert.equal(agent.folded, true);
    assert.equal(agent.hasPopup, true);
    assert.deepEqual(
        Array.from(configs.filter((config) => !config.folded && !config.mobileOnly), (config) => config.id),
        ['mic', 'settings', 'social', 'goodbye']
    );
    configs.forEach((config) => assert.ok(config.icon, `${config.id} 要有线性图标名`));
});

test('栏高优先用量到的（喵能力收起后是四颗），量不到时用调用方给的估计值', () => {
    const ui = loadPopupUi();
    const host = makeHost({ height: 228 });
    assert.equal(ui.resolveToolbarHeight(host, 288), 228);
    // 栏隐藏了：沿用上一次量到的
    host.offsetWidth = 0;
    host.offsetHeight = 0;
    assert.equal(ui.resolveToolbarHeight(host, 288), 228);
    // 从没量到过
    assert.equal(ui.resolveToolbarHeight(makeHost({ width: 0, height: 0 }), 228), 228);
});

test('Live2D、VRM、MMD 的栏高都走同一个公共函数，估计值不算收起的喵能力', () => {
    for (const file of ['static/live2d/live2d-ui-buttons.js', 'static/avatar/avatar-3d-ui-anchor.js']) {
        const source = fs.readFileSync(path.join(PROJECT_ROOT, file), 'utf8');
        assert.match(source, /\.resolveToolbarHeight\(buttonsContainer, /, `${file} 要用 resolveToolbarHeight`);
        assert.doesNotMatch(source, /\{ id: 'agent' \}, \{ id: 'social' \}/, `${file} 的估计值不该算喵能力`);
    }
    for (const file of ['static/vrm/vrm-ui-buttons.js', 'static/mmd/mmd-ui-buttons.js']) {
        const source = fs.readFileSync(path.join(PROJECT_ROOT, file), 'utf8');
        assert.match(source, /window\.NekoAvatar3DUIAnchor\.createController\(/, `${file} 必须委托共享锚定控制器`);
        assert.doesNotMatch(source, /\{ id: 'agent' \}, \{ id: 'social' \}/, `${file} 的估计值不该算喵能力`);
    }
});

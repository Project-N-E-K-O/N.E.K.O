'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'js/voice_clone.js'), 'utf8');
const playPreviewSource = source.slice(
    source.indexOf('const activeVoicePreviewSessions'),
    source.indexOf('// 加载音色列表'),
);

function createButton() {
    let innerHTML = '<svg class="nk-icon nk-icon--xs" data-nk-icon="volume"></svg><span>Preview</span>';
    let textContent = 'Preview';
    return Object.defineProperties({
        disabled: false,
        dataset: {},
        // 加载中、播放中两态把按钮内容换成一个 <span> 字（图标在 ::before 上）
        replaceChildren(...nodes) {
            textContent = nodes.map(node => node.textContent).join('');
            innerHTML = nodes.map(node => `<${node.tagName}>${node.textContent}</${node.tagName}>`).join('');
        },
    }, {
        innerHTML: {
            get() { return innerHTML; },
            set(value) {
                innerHTML = String(value);
                textContent = String(value);
            },
        },
        textContent: {
            get() { return textContent; },
            set(value) {
                textContent = String(value);
                innerHTML = String(value);
            },
        },
    });
}

function createHarness({ playError = null, deferPlay = false } = {}) {
    let audio = null;
    let resolvePlay = null;
    const notices = [];
    const cachedAudio = JSON.stringify({
        version: 2,
        language: 'en',
        audioSrc: 'data:audio/mpeg;base64,dGVzdA==',
    });

    class MockAudio {
        constructor(src) {
            this.src = src;
            this.listeners = new Map();
            audio = this;
        }

        addEventListener(type, listener) {
            this.listeners.set(type, listener);
        }

        play() {
            if (deferPlay) {
                return new Promise(resolve => {
                    resolvePlay = resolve;
                });
            }
            return playError ? Promise.reject(playError) : Promise.resolve();
        }

        emit(type) {
            this.listeners.get(type)?.();
        }

        pause() { this.paused = true; }
        removeAttribute(name) { if (name === 'src') this.src = ''; }
        load() { this.released = true; }
    }

    const context = {
        Audio: MockAudio,
        console: { error() {}, warn() {} },
        document: {
            createElement: tagName => ({ tagName: String(tagName).toLowerCase(), textContent: '' }),
        },
        getVoicePreviewLanguage: () => 'en',
        localStorage: {
            getItem: () => cachedAudio,
            setItem() {},
        },
        showVoicePreviewErrorNotice: message => notices.push(message),
        window: {
            t(key, options) {
                if (key === 'voice.loading') return 'Loading...';
                if (key === 'voice.previewing') return 'Previewing';
                if (key === 'voice.playFailed') return `Play failed: ${options.error}`;
                return key;
            },
        },
    };
    vm.runInNewContext(playPreviewSource, context, { filename: 'voice_clone.js' });
    return {
        playPreview: context.playPreview,
        attachVoicePreviewButton: context.attachVoicePreviewButton,
        notices,
        resolvePlay() { resolvePlay?.(); },
        get audio() { return audio; },
    };
}

test('preview button shows the playing state until audio ends', async () => {
    const harness = createHarness();
    const button = createButton();
    const originalContent = button.innerHTML;

    await harness.playPreview('test-voice', button);

    assert.equal(button.textContent, 'Previewing');
    assert.equal(button.disabled, true);
    assert.equal(button.dataset.previewState, 'playing');

    harness.audio.emit('ended');

    assert.equal(button.innerHTML, originalContent);
    assert.equal(button.disabled, false);
    assert.equal(button.dataset.previewState, undefined);
});

test('preview button restores when audio playback cannot start', async () => {
    const harness = createHarness({ playError: 'blocked' });
    const button = createButton();
    const originalContent = button.innerHTML;

    await harness.playPreview('test-voice', button);

    assert.equal(button.innerHTML, originalContent);
    assert.equal(button.disabled, false);
    assert.deepEqual(harness.notices, ['Play failed: blocked']);
});

test('replacement buttons inherit loading and playing state across list refreshes', async () => {
    const harness = createHarness({ deferPlay: true });
    const originalButton = createButton();
    const previewPromise = harness.playPreview('test-voice', originalButton);
    const replacementButton = createButton();
    const replacementContent = replacementButton.innerHTML;

    harness.attachVoicePreviewButton('test-voice', replacementButton);
    assert.equal(replacementButton.textContent, 'Loading...');
    assert.equal(replacementButton.disabled, true);
    assert.equal(replacementButton.dataset.previewState, 'loading');

    harness.resolvePlay();
    await previewPromise;
    assert.equal(replacementButton.textContent, 'Previewing');
    assert.equal(replacementButton.dataset.previewState, 'playing');

    harness.audio.emit('ended');
    assert.equal(replacementButton.innerHTML, replacementContent);
    assert.equal(replacementButton.disabled, false);
    assert.equal(replacementButton.dataset.previewState, undefined);
});

test('every voice-list preview button reconnects to an active session', () => {
    const renderBlocks = source
        .split("previewBtn.className = 'voice-preview-btn';")
        .slice(1)
        .map(block => block.slice(0, block.indexOf('previewBtn.onclick')));

    assert.equal(renderBlocks.length, 4);
    renderBlocks.forEach((block, index) => {
        assert.match(
            block,
            /attachVoicePreviewButton\(voiceId, previewBtn\);/,
            `preview-button render branch ${index + 1} does not reconnect to active playback`,
        );
    });
});

test('all supported locales define the previewing label', () => {
    const locales = ['en', 'ja', 'ko', 'zh-CN', 'zh-TW', 'ru', 'pt', 'es'];
    for (const locale of locales) {
        const messages = JSON.parse(fs.readFileSync(path.join(__dirname, `locales/${locale}.json`), 'utf8'));
        assert.equal(typeof messages.voice.previewing, 'string', `${locale} is missing voice.previewing`);
        assert.notEqual(messages.voice.previewing.trim(), '', `${locale} has an empty voice.previewing`);
    }
});

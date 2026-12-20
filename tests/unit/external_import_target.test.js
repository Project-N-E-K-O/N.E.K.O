'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.resolve(__dirname, '../../static/js', file), 'utf8');
const oldUid = '1'.repeat(32);
const newUid = '2'.repeat(32);
const reply = data => ({ ok: true, json: async () => data });
const noop = () => {};

for (const confirmed of [true, false]) {
    test('memory browser keeps the selected identity until confirmation = ' + confirmed, async () => {
        const source = read('memory_browser.js');
        const start = source.indexOf('async function importExternalMemory()');
        const end = source.indexOf('\n    }\n', start);
        assert.ok(start >= 0 && end > start);
        const requests = [];
        const statuses = [];
        const ctx = vm.createContext({
            window: { showConfirm: async () => confirmed },
            document: { getElementById: () => null },
            currentCatName: 'Synthetic',
            setExternalImportStatus: (msg, level) => statuses.push([msg, level]),
            updateExternalImportButton: noop, syncRepetitionInsightsControls: noop,
            freezeExternalImportChoices: noop, openStorageLocationFromHash: noop,
            buildExternalImportPayload: async name => ({ character_name: name }),
            getExternalImportRenderLanguage: () => null,
            translate: key => key,
            fetchExternalMemoryWithTimeout: async (url, options) => {
                requests.push(JSON.parse(options.body));
                if (url.endsWith('/preview')) {
                    return reply({ success: true, character_name: 'Synthetic', target_identity: oldUid,
                        counts: { facts: 1, daily: 0, persona: 0 } });
                }
                return reply({ success: false, error_code: 'external_import_target_changed' });
            },
        });
        vm.runInContext(source.slice(start, end + 6), ctx);
        await ctx.importExternalMemory();
        assert.equal(ctx.window._memoryImportInProgress, false);
        assert.equal(requests[0].bind_target, true);
        assert.equal(requests.length, confirmed ? 2 : 1);
        if (confirmed) {
            assert.equal(requests[1].target_identity, oldUid);
            assert.equal(statuses.at(-1)[0], 'memory.externalImportSelectCharacter');
        }
    });
}

for (const mode of ['create', 'existing', 'cancel']) {
    test('Molili binds the actual selected role, ' + mode, async () => {
        const commits = [];
        const merges = [];
        const element = () => ({ style: {}, appendChild: noop, remove: noop });
        const ctx = vm.createContext({
            window: { addEventListener: noop, removeEventListener: noop },
            document: { createElement: element, body: element(), getElementById: () => null },
            setTimeout, clearTimeout, setInterval, clearInterval, AbortController, DOMException,
            fetch: async (url, init) => {
                if (url.endsWith('/preview')) {
                    return reply({ success: true, target_identity: 'placeholder', candidate_count: 1,
                        character_card: { sections: [{ tag: 'trait', text: 'calm' }] } });
                }
                if (url === '/api/characters/catgirl') {
                    return reply({ success: true, character_name: 'Synthetic(1)', character_uid: newUid });
                }
                if (url.startsWith('/api/characters?')) {
                    return reply({ '猫娘': { Synthetic: { _reserved: { character_uid: oldUid } } } });
                }
                if (url.endsWith('/Synthetic') && init.method === 'PUT') {
                    merges.push(init.headers['X-Neko-Import-Target']);
                    return reply({ success: true });
                }
                if (url.endsWith('/card-meta')) return reply({ meta: { origin: 'molili' } });
                if (url.endsWith('/commit')) {
                    commits.push(JSON.parse(init.body));
                    return reply({ status: 'success' });
                }
                throw new Error('Unexpected request ' + url);
            },
        });
        vm.runInContext(read('character_card_manager/character-data-and-transfer.js'), ctx);
        Object.assign(ctx, {
            _moliliFileToBase64: async () => 'ZmFrZQ==',
            _showMoliliImportDialog: async () => mode === 'cancel' ? null :
                { mode, name: 'Synthetic', identity: oldUid },
            _moliliBroadcastMemoryEdited: noop, _moliliRefreshCardList: noop,
            showMessage: () => ({ dismiss: noop }),
        });
        await ctx.handleMoliliArchiveImport({ size: 12 });
        assert.equal(commits.length, mode === 'cancel' ? 0 : 1);
        assert.deepEqual(merges, mode === 'existing' ? [oldUid] : []);
        if (mode !== 'cancel') {
            assert.equal(commits[0].target_identity, mode === 'create' ? newUid : oldUid);
            assert.equal(commits[0].character_name, mode === 'create' ? 'Synthetic(1)' : 'Synthetic');
        }
    });
}

'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(
    path.join(__dirname, '../../static/js/character_card_manager/subscriptions-and-scan.js'), 'utf8',
);

for (const partial of [false, true]) {
    test('workshop warns about retained memory with ' + (partial ? 'partial success' : 'no new cards'), async () => {
        const alerts = [];
        const messages = [];
        let refreshed = 0;
        const result = {
            success: partial,
            memory_conflict_names: ['Lan'],
            added_character_names: partial ? ['Yui'] : [],
        };
        const page = vm.createContext({
            window: {
                addEventListener() {},
                t: (key, options) => options?.names ? key + ' ' + options.names : key,
            },
            showAlertDialog: async (message, options) => alerts.push([message, options.type]),
            showMessage: (message, type) => messages.push([message, type]),
            loadCharacterCards: async () => { refreshed++; },
            fetch: async () => ({ ok: partial, json: async () => result }),
        });
        vm.runInContext(source, page);
        const button = { dataset: { itemId: '123' }, textContent: 'Add' };
        await page.addWorkshopCharacterCardFromSubscription(button);
        assert.deepEqual(alerts, [['steam.workshopMemoryConflict Lan', 'warning']]);
        assert.deepEqual(messages, partial ? [['steam.workshopCharacterAdded Yui', 'success']] : []);
        assert.equal(refreshed, Number(partial));
        assert.equal(button.disabled, false);
        assert.equal(button.textContent, 'Add');
    });
}

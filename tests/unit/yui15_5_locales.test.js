'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');

for (const lang of ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'pt', 'ru', 'es']) {
    test('day 5 uses the settings, wardrobe and motion preview labels in ' + lang, () => {
        const { settings, wardrobe, live2d } = require('../../static/locales/' + lang + '.json');
        const { steps, outro } = require('../../static/tutorial/yui15/lessons/05/' + lang + '.json');
        // The settings link and the cat icon in the model window use different dictionaries.
        assert.ok(steps.model[0].includes(settings.menu.modelSettings));
        assert.equal(steps.modelSettings.length, 2);
        assert.ok(steps.modelSettings[0].trim());
        assert.ok(steps.modelSettings[1].includes(wardrobe.models));
        assert.ok(steps.modelSettings[1].includes(live2d.motionPreview));
        assert.ok(steps.chooseExpr.join(' ').includes(live2d.motionPreview));
        for (const label of [settings.menu.modelSettings, wardrobe.models, live2d.motionPreview]) {
            assert.ok(label && outro.includes(label), 'Missing control label ' + label);
        }
    });
}

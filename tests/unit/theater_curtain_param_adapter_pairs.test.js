// NekoParamAdapter: paired ear groups with either "(2)" spelling, and a model with only ParamA
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const A = require(path.resolve(__dirname, '..', '..', 'static', 'theater', 'curtain', 'vn', 'param-adapter.js'));

function physics(groups) {
    return {
        Meta: { PhysicsDictionary: groups.map((g, i) => ({ Id: 'PS' + i, Name: g.name })) },
        PhysicsSettings: groups.map((g, i) => ({
            Id: 'PS' + i,
            Input: [],
            Output: g.outs.map((id, k) => ({ Destination: { Id: id }, VertexIndex: k + 1 })),
        })),
    };
}

for (const twin of ['Cat Ears (2)', 'Cat Ears(2)']) {
    test(`paired ear groups "Cat Ears" + "${twin}" get opposite sides`, () => {
        const rig = A.parseRig(physics([
            { name: 'Cat Ears', outs: ['Param10'] },
            { name: twin, outs: ['Param11'] },
        ]), {});
        const side = Object.fromEntries(rig.ear.map((x) => [x.id, x.side]));
        assert.equal(side.Param10, 'R');
        assert.equal(side.Param11, 'L');
    });
}

test('a lone "(2)" ear group without its twin stays shared', () => {
    const rig = A.parseRig(physics([{ name: 'Cat Ears (2)', outs: ['Param11'] }]), {});
    assert.equal(rig.ear[0].side, '');
});

function core(params) {
    const ids = params.map((p) => p.id);
    return {
        _parameterIds: ids,
        getParameterCount: () => ids.length,
        getParameterIndex: (id) => { const i = ids.indexOf(id); return i >= 0 ? i : ids.length + 7; },
        getParameterMinimumValue: (i) => (params[i] ? params[i].lo : 0),
        getParameterMaximumValue: (i) => (params[i] ? params[i].hi : 1),
        getParameterDefaultValue: () => 0,
        getParameterValueById: () => 0,
        setParameterValueById() {},
    };
}

test('only ParamA: vowel A keeps it and mouth open shares it', () => {
    const p = A.profile(core([{ id: 'ParamA', lo: 0, hi: 1 }]));
    assert.equal(p.map.vowelA.id, 'ParamA');
    assert.equal(p.map.mouthOpen.id, 'ParamA');
    assert.deepEqual(A.rawOf(p.core, 'mouthOpen', 1), ['ParamA', 1]);
});

test('ParamMouthOpenY + ParamA: two independent channels', () => {
    const p = A.profile(core([{ id: 'ParamMouthOpenY', lo: 0, hi: 1 }, { id: 'ParamA', lo: 0, hi: 1 }]));
    assert.equal(p.map.mouthOpen.id, 'ParamMouthOpenY');
    assert.equal(p.map.vowelA.id, 'ParamA');
});

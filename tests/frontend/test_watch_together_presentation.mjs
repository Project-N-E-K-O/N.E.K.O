import assert from 'node:assert/strict';
import {
  mapStageToStep,
  parseWatchTogetherInput,
} from '../../static/game/games/watch-together/presentation.mjs';

// Unified input classification: matches compact chat popover and backend parse_video_url.
assert.deepEqual(parseWatchTogetherInput(''), {kind: 'empty'});
assert.deepEqual(parseWatchTogetherInput('   '), {kind: 'empty'});
assert.deepEqual(parseWatchTogetherInput('BV1GJ411x7h7'), {kind: 'url', url: 'BV1GJ411x7h7'});
assert.deepEqual(
  parseWatchTogetherInput('https://www.bilibili.com/video/BV1GJ411x7h7?p=2'),
  {kind: 'url', url: 'https://www.bilibili.com/video/BV1GJ411x7h7?p=2'},
);
assert.deepEqual(
  parseWatchTogetherInput('https://www.bilibili.com:443/video/BV1GJ411x7h7'),
  {kind: 'url', url: 'https://www.bilibili.com:443/video/BV1GJ411x7h7'},
);
assert.deepEqual(
  parseWatchTogetherInput('m.bilibili.com/video/BV1GJ411x7h7'),
  {kind: 'url', url: 'https://m.bilibili.com/video/BV1GJ411x7h7'},
);
assert.deepEqual(
  parseWatchTogetherInput('b23.tv/abc123'),
  {kind: 'url', url: 'https://b23.tv/abc123'},
);
assert.deepEqual(
  parseWatchTogetherInput('https://www.bilibili.com/video/BV1GJ411x7h7 cats'),
  {kind: 'topic', topic: 'https://www.bilibili.com/video/BV1GJ411x7h7 cats'},
);
assert.deepEqual(
  parseWatchTogetherInput('cat videos'),
  {kind: 'topic', topic: 'cat videos'},
);
assert.deepEqual(
  parseWatchTogetherInput('BV123'),
  {kind: 'topic', topic: 'BV123'},
);

// Backend stage_key -> 4-step cat-paw milestone mapping.
assert.equal(mapStageToStep('searching'), 0);
assert.equal(mapStageToStep('checking'), 0);
assert.equal(mapStageToStep('readingVideo'), 0);
assert.equal(mapStageToStep('downloading'), 1);
assert.equal(mapStageToStep('extractingFrames'), 2);
assert.equal(mapStageToStep('extractingHotspots'), 2);
assert.equal(mapStageToStep('analyzing'), 2);
assert.equal(mapStageToStep('synthesizing'), 3);
assert.equal(mapStageToStep('ready'), 4);
assert.equal(mapStageToStep('unknown_future_stage'), 0);

console.log('watch-together presentation: input parser and milestone mapping passed');

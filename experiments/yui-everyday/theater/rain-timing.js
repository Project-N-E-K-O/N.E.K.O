// The eight reviewed dubs have different word boundaries. Seconds in the
// decoded clips. The hold includes the breath at the end and the next pickup.
(function () {
  'use strict';
  const hold = 2.3;
  const dubs = {
    //               blush starts, peaks, tail of 1510, head of 1511
    'zh-CN': [2.90, 3.29, .102, .030],
    'zh-TW': [2.70, 3.40, .110, .040],
    ja:      [2.40, 3.90, .100, .042],
    ko:      [4.00, 4.60, .082, .034],
    en:      [3.10, 3.80, .094, .028],
    es:      [2.80, 3.40, .100, .052],
    pt:      [2.49, 3.19, .078, .044],
    ru:      [3.40, 4.20, .094, .042]
  };
  const timing = Object.fromEntries(Object.entries(dubs).map(([lang, points]) => {
    const [start, peak, tail, pickup] = points;
    return [lang, Object.freeze({start, peak, tail, pickup, hold, gap: hold - tail - pickup})];
  }));
  function rainTiming(lang) {
    return Object.hasOwn(timing, lang) ? timing[lang] : timing['zh-CN'];
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = rainTiming;
  if (typeof window !== 'undefined') window.rainTiming = rainTiming;
})();

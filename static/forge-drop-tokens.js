/**
 * forge-drop-tokens.js — 锻造券稀有度色板 / 原因文案（与 BetaMintScreen 对齐）
 *
 * 供 forge-drop-overlay.js / forge-avatar-reaction.js 共用。
 */
(function (global) {
  'use strict';

  var RARITY = {
    UR:  { c: '#ff536f', glow: 'rgba(255,83,111,.64)' },
    SSR: { c: '#ff6478', glow: 'rgba(255,100,120,.6)' },
    SR:  { c: '#ff5daa', glow: 'rgba(255,93,170,.58)' },
    R:   { c: '#9d5cff', glow: 'rgba(157,92,255,.58)' },
    N:   { c: '#47c8f5', glow: 'rgba(71,200,245,.52)' },
  };

  var TICKET_PATHS = {
    UR: '/static/assets/forge-tickets/forge-ticket-ur.png?v=20260718-hd',
    SSR: '/static/assets/forge-tickets/forge-ticket-ssr.png?v=20260717-hd',
    SR: '/static/assets/forge-tickets/forge-ticket-sr.png?v=20260717-hd',
    R: '/static/assets/forge-tickets/forge-ticket-r.png?v=20260717-hd',
    N: '/static/assets/forge-tickets/forge-ticket-n.png?v=20260717-hd',
  };

  var REASON_TEXT = {
    emotion_combo: '喵现在超开心～',
    '5rounds': '陪喵聊了好一会儿',
    idle: '喵一直在等你回来',
    minigame: '陪喵玩了小游戏',
    like_daily: '每日点赞奖励',
  };

  var SOUND_PATHS = {
    N: '/static/sounds/forge/rarity-n.mp3?v=20260718-user',
    R: '/static/sounds/forge/rarity-r.mp3?v=20260718-user',
    SR: '/static/sounds/forge/rarity-sr.wav?v=20260718-user',
    SSR: '/static/sounds/forge/rarity-ssr.mp3?v=20260718-user',
    UR: '/static/sounds/forge/rarity-ur.mp3?v=20260718-user',
  };

  function normalizeRarity(rarity) {
    var key = String(rarity || 'N').toUpperCase();
    return Object.prototype.hasOwnProperty.call(RARITY, key) ? key : 'N';
  }

  function rarityColor(rarity) {
    return RARITY[normalizeRarity(rarity)].c;
  }

  function rarityGlow(rarity) {
    return RARITY[normalizeRarity(rarity)].glow;
  }

  function ticketPath(rarity) {
    return TICKET_PATHS[normalizeRarity(rarity)];
  }

  function translate(key, fallback, params) {
    var full = 'forgeDrop.' + key;
    var text = typeof global.t === 'function' ? global.t(full, params || {}) : '';
    return text && text !== full ? text : fallback;
  }

  function reasonText(reason) {
    if (!Object.prototype.hasOwnProperty.call(REASON_TEXT, reason)) {
      return translate('reason.other', '一个小小的奇遇');
    }
    return translate('reason.' + reason, REASON_TEXT[reason]);
  }

  // 券卡只有图，这句是读屏软件念的
  function ticketLabel(rarity, payload, count) {
    var why = payload && payload.is_career_first
      ? translate('reason.careerFirst', '生涯第一张锻造券')
      : reasonText(payload && payload.reason);
    return translate('ticketLabel', rarity + ' 锻造券，' + why + '，持有 ' + count + ' 张', {
      rarity: rarity, reason: why, count: count,
    });
  }

  global.NekoForgeDropTokens = {
    RARITY: RARITY,
    TICKET_PATHS: TICKET_PATHS,
    REASON_TEXT: REASON_TEXT,
    SOUND_PATHS: SOUND_PATHS,
    normalizeRarity: normalizeRarity,
    rarityColor: rarityColor,
    rarityGlow: rarityGlow,
    ticketPath: ticketPath,
    reasonText: reasonText,
    ticketLabel: ticketLabel,
  };
})(typeof window !== 'undefined' ? window : this);

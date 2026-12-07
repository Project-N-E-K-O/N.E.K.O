(function () {
  'use strict';

  const STORAGE_KEY = 'neko-dark-mode';
  const TRANSITION_MS = 300;
  const THEME_EVENT_ORIGIN = 'theme-manager';
  let themeTransitionTimeout = null;
  let initialized = false;

  // 聊天框与悬浮菜单共用同一套 0–100 透明度语义：50 保持原视觉，
  // 100 将主表面推至不透明。放在主题管理器中同步恢复，避免首帧闪烁。
  const DEFAULT_UI_OPACITY = 50;
  const UI_OPACITY_BASELINE = 50;
  const UI_OPACITY_SETTINGS = Object.freeze({
    chat: Object.freeze({
      storageKey: 'nekoChatOpacity',
      cssVariable: '--neko-chat-opacity-factor'
    }),
    floatingMenu: Object.freeze({
      storageKey: 'nekoFloatingMenuOpacity',
      cssVariable: '--neko-floating-menu-opacity-factor'
    })
  });

  function normalizeUiOpacity(value) {
    if (value === null || (typeof value === 'string' && value.trim() === '')) {
      return DEFAULT_UI_OPACITY;
    }
    const numericValue = Number(value);
    if (!Number.isFinite(numericValue)) return DEFAULT_UI_OPACITY;
    return Math.min(100, Math.max(0, Math.round(numericValue)));
  }

  function readStoredUiOpacity(setting) {
    try {
      const storedValue = localStorage.getItem(setting.storageKey);
      return storedValue === null ? DEFAULT_UI_OPACITY : normalizeUiOpacity(storedValue);
    } catch (_) {
      return DEFAULT_UI_OPACITY;
    }
  }

  function applyUiOpacity(name, value) {
    const setting = UI_OPACITY_SETTINGS[name];
    if (!setting || !document || !document.documentElement) return;
    const normalizedValue = normalizeUiOpacity(value);
    document.documentElement.style.setProperty(
      setting.cssVariable,
      String(normalizedValue / UI_OPACITY_BASELINE)
    );
  }

  function getUiOpacity(name) {
    const setting = UI_OPACITY_SETTINGS[name];
    return setting ? readStoredUiOpacity(setting) : DEFAULT_UI_OPACITY;
  }

  function applyRuntimeUiOpacity(name, value) {
    if (!UI_OPACITY_SETTINGS[name]) return DEFAULT_UI_OPACITY;
    const normalizedValue = normalizeUiOpacity(value);
    applyUiOpacity(name, normalizedValue);
    return normalizedValue;
  }

  function syncUiOpacity(name, value) {
    const setting = UI_OPACITY_SETTINGS[name];
    if (!setting) return DEFAULT_UI_OPACITY;
    const normalizedValue = normalizeUiOpacity(value);
    try {
      localStorage.setItem(setting.storageKey, String(normalizedValue));
    } catch (_) {}
    applyUiOpacity(name, normalizedValue);
    return normalizedValue;
  }

  function setUiOpacity(name, value) {
    const normalizedValue = syncUiOpacity(name, value);
    if (!UI_OPACITY_SETTINGS[name]) return normalizedValue;
    window.dispatchEvent(new CustomEvent('neko-ui-opacity-changed', {
      detail: { name, value: normalizedValue }
    }));
    return normalizedValue;
  }

  function refreshUiOpacity() {
    Object.keys(UI_OPACITY_SETTINGS).forEach((name) => applyUiOpacity(name, getUiOpacity(name)));
  }

  window.addEventListener('storage', (event) => {
    if (!event || event.storageArea !== localStorage) return;
    const matchedName = Object.keys(UI_OPACITY_SETTINGS).find(
      (name) => UI_OPACITY_SETTINGS[name].storageKey === event.key
    );
    if (matchedName) {
      applyUiOpacity(matchedName, event.newValue === null ? DEFAULT_UI_OPACITY : event.newValue);
    } else if (event.key === null) {
      refreshUiOpacity();
    }
  });

  window.NekoUiOpacityPreferences = Object.freeze({
    get: getUiOpacity,
    set: setUiOpacity,
    apply: applyRuntimeUiOpacity,
    sync: syncUiOpacity,
    refresh: refreshUiOpacity,
    normalize: normalizeUiOpacity
  });
  refreshUiOpacity();

  try {
    const savedTheme = localStorage.getItem(STORAGE_KEY);
    if (savedTheme === 'true') {
      document.documentElement.setAttribute('data-theme', 'dark');
      document.documentElement.classList.add('dark');
    }
  } catch (_) {}

  // ── 配色 ────────────────────────────────────────────────
  // 日夜（data-theme）说的是「建在哪一种底上」；配色说的是「这种底上的哪一套颜色」。
  // <html> 上除了原来的 data-theme（夜间是 "dark"，日间是没有这个属性），再写一个 data-nk-palette="<id>"。
  // 每种底的默认配色就是样式库里 :root / [data-theme="dark"] 那一组变量（晴窗、星辉）；
  // 别的配色只是在它上面再盖一组变量，只写和默认不一样的：
  //   [data-theme="dark"][data-nk-palette="blackgold"] { … }            建在夜间上的
  //   :root:not([data-theme="dark"])[data-nk-palette="<id>"] { … }       建在日间上的
  // 所以这个属性缺了、写了不认识的名字、和 data-theme 对不上，看到的都是那种底的默认配色。
  // released: false 的是做好了但还没放出来的：设置里不列，palettes.set() 照样能切（体验页、调试用）。
  // 怎么加一套：docs/design/ui-overhaul/00-design-language.md 的「怎么加一套配色」。
  const PALETTE_ATTRIBUTE = 'data-nk-palette';
  const PALETTE_EVENT = 'neko-palette-changed';
  const PALETTE_STORAGE_KEYS = Object.freeze({ light: 'neko-palette-light', dark: 'neko-palette-dark' });
  const PALETTE_ID_PATTERN = /^[a-z][a-z0-9-]*$/;
  const paletteRegistry = [];
  // 存不进 localStorage 的环境里（隐私模式、不让用存储的页面），这一页自己记着
  const sessionPalette = { light: null, dark: null };
  let shownPaletteId = null;

  function copyPalette(entry) {
    return { id: entry.id, base: entry.base, labelKey: entry.labelKey, label: entry.label, released: entry.released };
  }

  function findPalette(id) {
    return paletteRegistry.find((entry) => entry.id === id) || null;
  }

  function paletteBase() {
    return isDarkMode() ? 'dark' : 'light';
  }

  // 这种底上一次用的是哪一套（每种底各记各的）
  function rememberedPalette(base) {
    let stored = null;
    try { stored = localStorage.getItem(PALETTE_STORAGE_KEYS[base]); } catch (_) {}
    if (stored === null) stored = sessionPalette[base];
    const entry = stored ? findPalette(stored) : null;
    return entry && entry.base === base ? entry : null;
  }

  // 这种底的默认配色：第一套放出的；一套放出的都没有，就是登记的第一套
  function defaultPalette(base) {
    return paletteRegistry.find((entry) => entry.base === base && entry.released)
      || paletteRegistry.find((entry) => entry.base === base)
      || null;
  }

  function resolvePalette(base) {
    return rememberedPalette(base) || defaultPalette(base);
  }

  function announcePalette(detail) {
    try {
      window.dispatchEvent(new CustomEvent(PALETTE_EVENT, { detail }));
    } catch (_) {}
  }

  // 按现在的底把 data-nk-palette 写对。日夜一换（不管是谁换的）都要过一遍这里
  function syncPalette(options) {
    const root = document && document.documentElement;
    if (!root || typeof root.getAttribute !== 'function' || typeof root.setAttribute !== 'function') return null;
    const base = paletteBase();
    const entry = resolvePalette(base);
    const id = entry ? entry.id : null;
    if (id) {
      if (root.getAttribute(PALETTE_ATTRIBUTE) !== id) root.setAttribute(PALETTE_ATTRIBUTE, id);
    } else if (typeof root.removeAttribute === 'function') {
      root.removeAttribute(PALETTE_ATTRIBUTE);
    }
    const changed = id !== shownPaletteId;
    shownPaletteId = id;
    if (changed && !(options && options.silent)) announcePalette({ palette: id, base });
    return id;
  }

  function listPalettes(options) {
    const all = !!(options && options.includeUnreleased);
    return paletteRegistry.filter((entry) => all || entry.released).map(copyPalette);
  }

  function currentPalette() {
    const entry = resolvePalette(paletteBase());
    return entry ? entry.id : null;
  }

  // 换配色。要换底的话走原来切日夜的那条路（过渡、桌面端的同步、neko-theme-changed 都照常），
  // 那条路最后会按「这种底上一次用的」把配色对一遍，所以先记住再换
  function setPalette(id) {
    const entry = findPalette(id);
    if (!entry) return false;
    sessionPalette[entry.base] = entry.id;
    try { localStorage.setItem(PALETTE_STORAGE_KEYS[entry.base], entry.id); } catch (_) {}
    if (entry.base !== paletteBase()) toggleTheme();
    else syncPalette();
    return true;
  }

  // 登记一套配色。同一个 id 再登记一次是改它（位置不变）。released 要明写 true 才算放出
  function registerPalette(definition) {
    if (!definition || typeof definition.id !== 'string' || !PALETTE_ID_PATTERN.test(definition.id)) return null;
    if (definition.base !== 'light' && definition.base !== 'dark') return null;
    const entry = {
      id: definition.id,
      base: definition.base,
      labelKey: typeof definition.labelKey === 'string' ? definition.labelKey : '',
      label: typeof definition.label === 'string' && definition.label ? definition.label : definition.id,
      released: definition.released === true
    };
    const at = paletteRegistry.findIndex((candidate) => candidate.id === entry.id);
    if (at >= 0) paletteRegistry[at] = entry;
    else paletteRegistry.push(entry);
    return entry;
  }

  function registerPaletteAndAnnounce(definition) {
    const entry = registerPalette(definition);
    if (!entry) return null;
    let id = null;
    try { id = syncPalette({ silent: true }); } catch (_) {}
    // 名单变了（哪怕当前这一套没变）：设置里的那一行要重画
    announcePalette({ palette: id, base: entry.base, registered: entry.id });
    return copyPalette(entry);
  }

  registerPalette({ id: 'qingchuang', base: 'light', labelKey: 'avatarMenu.settings.appearance.palette.qingchuang', label: '晴窗', released: true });
  registerPalette({ id: 'xinghui', base: 'dark', labelKey: 'avatarMenu.settings.appearance.palette.xinghui', label: '星辉', released: true });
  // 黑金做好了，还没放出：变量在样式库里，把 released 改成 true 设置里就多出一项
  registerPalette({ id: 'blackgold', base: 'dark', labelKey: 'avatarMenu.settings.appearance.palette.blackgold', label: '黑金', released: false });

  // 页面一加载就把配色写上，免得等脚本跑完闪一下
  try { syncPalette({ silent: true }); } catch (_) {}

  function getSystemPrefersDark() {
    return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
  }

  function applyTheme(isDark, options = {}) {
    if (isDark) {
      document.documentElement.setAttribute('data-theme', 'dark');
      document.documentElement.classList.add('dark');
    } else {
      document.documentElement.removeAttribute('data-theme');
      document.documentElement.classList.remove('dark');
    }

    if (options.persist !== false) {
      try {
        localStorage.setItem(STORAGE_KEY, isDark ? 'true' : 'false');
      } catch (error) {
        console.warn('[ThemeManager] localStorage write failed:', error);
      }
    }
    try { syncPalette(); } catch (_) {}
    console.debug('[ThemeManager] theme applied:', isDark ? 'dark' : 'light');
  }

  function applyThemeAnimated(isDark, options = {}) {
    document.documentElement.classList.add('theme-transitioning');
    applyTheme(isDark, options);

    if (themeTransitionTimeout !== null) {
      clearTimeout(themeTransitionTimeout);
    }

    themeTransitionTimeout = setTimeout(() => {
      document.documentElement.classList.remove('theme-transitioning');
      themeTransitionTimeout = null;
    }, TRANSITION_MS);
  }

  function isDarkMode() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function toggleTheme() {
    const newState = !isDarkMode();
    applyThemeAnimated(newState);

    if (window.nekoDarkMode && typeof window.nekoDarkMode.set === 'function') {
      window.nekoDarkMode.set(newState).catch((error) => {
        console.warn('[ThemeManager] Electron theme sync failed:', error);
      });
    }

    window.dispatchEvent(new CustomEvent('neko-theme-changed', {
      detail: { darkMode: newState, origin: THEME_EVENT_ORIGIN }
    }));

    return newState;
  }

  async function initTheme() {
    let isDark = false;
    let shouldPersist = true;

    if (window.nekoDarkMode && typeof window.nekoDarkMode.get === 'function') {
      try {
        isDark = await window.nekoDarkMode.get();
        console.debug('[ThemeManager] loaded theme from Electron:', isDark);
      } catch (_) {
        try {
          const stored = localStorage.getItem(STORAGE_KEY);
          isDark = stored !== null ? stored === 'true' : getSystemPrefersDark();
          shouldPersist = stored !== null;
        } catch (_) {
          isDark = getSystemPrefersDark();
          shouldPersist = false;
        }
      }
    } else {
      try {
        const stored = localStorage.getItem(STORAGE_KEY);
        isDark = stored !== null ? stored === 'true' : getSystemPrefersDark();
        shouldPersist = stored !== null;
      } catch (_) {
        isDark = getSystemPrefersDark();
        shouldPersist = false;
      }
    }

    applyTheme(isDark, { persist: shouldPersist });
  }

  function listenForThemeChanges() {
    window.addEventListener('neko-theme-changed', (event) => {
      if (event.detail && event.detail.origin === THEME_EVENT_ORIGIN) {
        return;
      }
      if (event.detail && typeof event.detail.darkMode === 'boolean') {
        if (event.detail.darkMode === isDarkMode()) {
          return;
        }
        applyThemeAnimated(event.detail.darkMode);
      }
    });

    window.addEventListener('storage', (event) => {
      if (event.key !== STORAGE_KEY) {
        return;
      }
      if (event.newValue === null || event.newValue === '') {
        applyThemeAnimated(getSystemPrefersDark(), { persist: false });
        return;
      }
      applyThemeAnimated(event.newValue === 'true', { persist: false });
    });

    // 别的窗口在同一种底上换了一套配色
    window.addEventListener('storage', (event) => {
      if (!event) return;
      if (event.key !== null && event.key !== PALETTE_STORAGE_KEYS.light && event.key !== PALETTE_STORAGE_KEYS.dark) return;
      // 以别的窗口写进去的为准，这一页自己记的作废
      if (event.key === null || event.key === PALETTE_STORAGE_KEYS.light) sessionPalette.light = null;
      if (event.key === null || event.key === PALETTE_STORAGE_KEYS.dark) sessionPalette.dark = null;
      try { syncPalette(); } catch (_) {}
    });

    // 有的页面不经这里、自己改 <html> 的 data-theme：配色跟着底走
    if (typeof MutationObserver === 'function') {
      try {
        new MutationObserver(() => {
          try { syncPalette(); } catch (_) {}
        }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
      } catch (_) {}
    }

    if (window.matchMedia) {
      const media = window.matchMedia('(prefers-color-scheme: dark)');
      media.addEventListener('change', (event) => {
        try {
          if (localStorage.getItem(STORAGE_KEY) === null) {
            applyThemeAnimated(event.matches, { persist: false });
          }
        } catch (_) {
          applyThemeAnimated(event.matches, { persist: false });
        }
      });
    }
  }

  async function fullInit() {
    if (initialized) {
      return;
    }
    initialized = true;
    await initTheme();
    listenForThemeChanges();
  }

  window.nekoTheme = {
    apply: applyTheme,
    applyAnimated: applyThemeAnimated,
    isDark: isDarkMode,
    toggle: toggleTheme,
    init: fullInit,
    // 配色：list({ includeUnreleased })、current()、set(id)、register(def)、get(id)。换了以后发 neko-palette-changed
    palettes: Object.freeze({
      ATTRIBUTE: PALETTE_ATTRIBUTE,
      EVENT: PALETTE_EVENT,
      list: listPalettes,
      current: currentPalette,
      get: (id) => { const entry = findPalette(id); return entry ? copyPalette(entry) : null; },
      set: setPalette,
      register: registerPaletteAndAnnounce,
    }),
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      fullInit().catch((error) => {
        console.error('[ThemeManager] init failed:', error);
      });
    });
  } else {
    fullInit().catch((error) => {
      console.error('[ThemeManager] init failed:', error);
    });
  }
})();

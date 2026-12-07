// 体验页的环境。
// 主题和配色用的是产品里真的那一套：static/theme-manager.js 给的 window.nekoTheme 和 window.nekoTheme.palettes
//（index.html 在 <head> 里就加载了它）。这里只补两样：
//   window.pgTheme   体验页自己顺手的写法，全都转给真的接口，不自己碰 <html> 上的属性
//   lanlan_config    真页面里快捷面板标题上她的名字
// 排在 avatar-ui-menu.js 前面加载。
(function () {
    'use strict';

    const real = window.nekoTheme;
    const palettes = real.palettes;
    const listeners = new Set();
    let shown = palettes.current();
    const baseOf = (id) => {
        const entry = palettes.get(id);
        return entry ? entry.base : (real.isDark() ? 'dark' : 'light');
    };

    // 真接口换完以后发一个事件（日夜一换配色也跟着换，也是这个事件）。体验页要知道上一套是哪一套
    //（调过的变量按配色各记各的，换的时候要把上一套的摘掉），在这里记着
    window.addEventListener(palettes.EVENT, () => {
        const next = palettes.current();
        if (next === shown) return;
        const previous = shown;
        shown = next;
        // listener(下一种底, 上一种底, 下一套配色的 id, 上一套配色的 id)
        listeners.forEach((listener) => { try { listener(baseOf(next), baseOf(previous), next, previous); } catch (_) {} });
    });

    window.pgTheme = {
        // 底：'light'（日间）或 'dark'（夜间）
        name: () => (real.isDark() ? 'dark' : 'light'),
        // 换底：落到那种底上一次用的配色（和快捷面板的昼夜图标钮是同一条路）
        set: (base) => { if ((base === 'dark') !== real.isDark()) real.toggle(); },
        // 配色
        skin: () => palettes.current(),
        setSkin: (id) => palettes.set(id),
        skins: () => palettes.list({ includeUnreleased: true }),
        onChange: (listener) => { listeners.add(listener); return () => listeners.delete(listener); }
    };

    // 真名不进这张页面
    window.lanlan_config = { lanlan_name: 'test' };
})();

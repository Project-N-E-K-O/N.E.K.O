// 卡牌的动作：排法变了怎么滑过去、换主角时的那一段、鼠标移上去时卡面跟着手倾斜。
// 这里只量位置、摆落座那一下的光、记下指针在卡面上的哪儿；怎么动、多亮、什么颜色在 static/css/character_card_motion.css。

// ---------- 鼠标移上去：卡面跟着手倾斜，反光跟着指针走 ----------
(function bindCharaCardTilt() {
    const container = document.getElementById('chara-cards-container');
    if (!container) return;
    container.addEventListener('pointermove', event => {
        const item = event.pointerType !== 'touch' && event.target.closest('.chara-cards-grid .chara-card-item');
        if (!item) return;
        // 按卡面算，不按整张卡算；卡面自己正斜着，所以用排版的位置，不量画面。指到名字和按钮上时停在卡面的边上
        const rect = item.getBoundingClientRect();
        const face = item.querySelector('.card-avatar');
        const along = (at, start, size) => Math.max(0, Math.min(1, (at - start) / size)).toFixed(3);
        item.style.setProperty('--ccm-px', along(event.clientX, rect.left + item.clientLeft + face.offsetLeft, face.offsetWidth));
        item.style.setProperty('--ccm-py', along(event.clientY, rect.top + item.clientTop + face.offsetTop, face.offsetHeight));
    });
})();

// ---------- 排法变了 ----------
// 换当前角色、删掉或隐藏一张：每张卡从原来的位置滑到新位置，周围的卡跟着让位。
// 新旧两位主角连大小都变了：这两张先离开网格，一路长大或缩小着过去，到了再放回来，空位由 .card-place 占着。
function moveCharaCards(grid, before) {
    const area = grid.getBoundingClientRect();
    if (!area.width || (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches)) return;

    const items = [...grid.querySelectorAll('.chara-card-item')];
    const wasOf = item => before.get(item.dataset.cardKey);
    // 窗口矮、列表又滚下去时，大卡是吸在顶上的。换了主角会滚回最上面（revealLeadCharaCard），终点要按没吸住的位置算
    const newLead = items.find(item => item.classList.contains('active') && !wasOf(item)?.item.classList.contains('active'));
    if (newLead) newLead.style.position = 'static';
    const cards = items.map(item => ({
        item,
        was: wasOf(item),
        to: item.getBoundingClientRect(),
        cell: getComputedStyle(item).gridArea,
    }));
    if (newLead) newLead.style.position = '';
    const moved = cards.filter(({ was, to }) => was && was.rect.width
        && ['left', 'top', 'width'].some(side => Math.abs(was.rect[side] - to[side]) > 1));
    if (!moved.length) return;

    const shift = (a, b) => `${a.left - b.left}px ${a.top - b.top}px`;
    grid.classList.add('is-rearranging');
    cards.filter(({ was }) => !was).forEach(({ item }) => item.classList.add('nk-swap-enter'));
    moved.forEach(({ item, was, to, cell }, index) => {
        const from = was.rect;
        // 往哪边走，就往哪边歪一点
        item.style.setProperty('--ccm-lean', Math.max(-1, Math.min(1, (to.left - from.left) / 400)).toFixed(2));
        if (Math.abs(from.width - to.width) <= 1) {
            item.style.setProperty('--ccm-from', shift(from, to));
            item.style.setProperty('--ccm-turn', String(Math.min(index, 5)));
            item.classList.add('is-moving');
            return;
        }

        const place = createCardDeco('card-place');
        place.style.cssText = `grid-area: ${cell}; height: ${to.height}px`;
        item.before(place);
        Object.entries({
            '--ccm-from': shift(from, area), '--ccm-from-w': `${from.width}px`, '--ccm-from-h': `${from.height}px`,
            '--ccm-to': shift(to, area), '--ccm-to-w': `${to.width}px`, '--ccm-to-h': `${to.height}px`,
        }).forEach(([name, value]) => item.style.setProperty(name, value));
        // 当上主角的那张，底下的按钮行收起来；重画后的卡上已经没有它了，把原来那一行接过来收
        const oldRow = item.querySelector('.card-actions-row') ? null : was.item.querySelector('.card-actions-row:not(.is-leaving)');
        if (oldRow) {
            oldRow.inert = true;
            oldRow.setAttribute('aria-hidden', 'true');
            oldRow.classList.add('is-leaving');
            item.appendChild(oldRow);
        }
        item.classList.add('is-resizing');
        const settle = event => {
            if (event.target !== item || event.animationName !== 'chara-card-resize') return;
            item.removeEventListener('animationend', settle);   // 用完就摘：它攥着旧卡的那一行，旧卡就一直放不掉
            item.classList.remove('is-resizing');
            if (oldRow) oldRow.remove();
            place.remove();
        };
        item.addEventListener('animationend', settle);
    });

    const crowned = moved.find(({ item }) => item === newLead);
    // 等卡先动起来，下一帧再搭舞台：一起做的话，点下去到开始动之间要多等几十毫秒。
    // 连第一帧都要等很久的，说明机器慢或者正忙，光效就不放了，只让卡顺顺当当飞过去
    if (!crowned) return;
    const began = performance.now();
    requestAnimationFrame(() => requestAnimationFrame(() => {
        if (grid.isConnected && performance.now() - began < CARD_SHOW_PATIENCE_MS) crownCharaCard(grid, area, crowned);
    }));
}

// ---------- 新的主角落座 ----------
const CARD_SHOW_PATIENCE_MS = 140;   // 头两帧超过这么久就不放光效。正常的机器是三十毫秒出头
const CARD_BURST_SPARKS = 26;   // 落座时从卡的四个角迸出去多少颗小星
const CARD_STAGE_REACH = 120;   // 舞台比网格往外多出多少，和样式表 .card-stage 的 inset 一致
const CARD_AFTERGLOW_MS = 1500;   // 落座以后多久收摊

// 落座那一下：卡后面一团贴边的柔光；两圈光环、星冠亮出的一道细光、边上迸出的小星。
// 画在两层舞台上：一层垫在卡后面，一层盖在最上面。什么时候亮、怎么亮都在样式表里，这里只摆位置
function crownCharaCard(grid, area, { item, to }) {
    // 要量的先量完再动手：改了样式再量，浏览器得当场重排一遍，慢的机器会卡一下
    const landAt = parseFloat(getComputedStyle(grid).getPropertyValue('--ccm-land')) * 1000 || 700;   // 落座的时刻，样式表里定的
    const scroller = grid.closest('.main-content');
    // 往下最多铺到窗口底；再往下会把滚动条撑出来
    const below = scroller ? Math.max(0, Math.floor(scroller.getBoundingClientRect().bottom - area.bottom)) : 0;

    const back = createCardDeco('card-stage is-back');
    const front = createCardDeco('card-stage is-front');
    const stage = { left: area.left - CARD_STAGE_REACH, top: area.top - CARD_STAGE_REACH };
    const box = `left: ${to.left - stage.left}px; top: ${to.top - stage.top}px; width: ${to.width}px; height: ${to.height}px`;
    const put = (layer, name, css) => {
        const light = createCardDeco(name);
        light.style.cssText = css;
        layer.appendChild(light);
    };
    [back, front].forEach(layer => { layer.style.bottom = `${-Math.min(below, CARD_STAGE_REACH)}px`; });
    put(back, 'card-bloom', box);
    put(front, 'card-ring', box);
    put(front, 'card-ring', box);
    put(front, 'card-flare', `left: ${to.left - stage.left}px; top: ${to.top - stage.top}px; width: ${to.width}px`);   // 以星冠为中心
    scatterCardSparks(front, to, stage, landAt);

    const show = front.animate([{ opacity: 1 }, { opacity: 1 }], { duration: landAt + CARD_AFTERGLOW_MS });
    show.finished.catch(() => {}).then(() => {
        back.remove();
        front.remove();
        grid.classList.remove('is-crowning');
        item.classList.remove('is-crowned');
    });
    grid.append(back, front);
    grid.classList.add('is-crowning');
    item.classList.add('is-crowned');
}

// 小星：落座时从四个角附近迸出去，个头小、走得近、很快就灭。夜里迸得远一点，白天往上飘一点
function scatterCardSparks(layer, to, stage, landAt) {
    const night = document.documentElement.getAttribute('data-theme') === 'dark';
    const between = (low, high) => low + Math.random() * (high - low);
    const corners = [[to.left, to.top, -1, -1], [to.right, to.top, 1, -1], [to.right, to.bottom, 1, 1], [to.left, to.bottom, -1, 1]];
    for (let i = 0; i < CARD_BURST_SPARKS; i += 1) {
        const [cx, cy, sx, sy] = corners[i % 4];
        // 起点沿着卡边离角不远；方向大体朝外，带一点散
        const alongX = Math.random() < .5;
        const x = cx - sx * (alongX ? between(0, to.width * .3) : 0);
        const y = cy - sy * (alongX ? 0 : between(0, to.height * .22));
        const reach = night ? between(34, 96) : between(22, 64);
        const angle = Math.atan2(alongX ? sy : sy * between(-.3, .6), alongX ? sx * between(-.3, .6) : sx) + between(-.35, .35);
        const dx = Math.cos(angle) * reach;
        const dy = Math.sin(angle) * reach - (night ? 0 : between(8, 26));
        const size = between(7, i % 4 === 0 ? 22 : 13);
        const star = document.createElement('i');
        star.style.cssText = `left: ${x - stage.left - size / 2}px; top: ${y - stage.top - size / 2}px; width: ${size}px; height: ${size}px`;
        layer.appendChild(star);
        const turn = between(-60, 60);
        star.animate([
            { opacity: 0, transform: 'scale(0)' },
            { opacity: 1, transform: `translate(${dx * .5}px, ${dy * .5}px) rotate(${turn * .4}deg) scale(1)`, offset: .25 },
            { opacity: 0, transform: `translate(${dx}px, ${dy}px) rotate(${turn}deg) scale(.2)` },
        ], { delay: landAt + between(0, night ? 90 : 200), duration: night ? between(480, 820) : between(700, 1100), easing: 'cubic-bezier(.15, .7, .3, 1)', fill: 'both' });
    }
}

// 当前角色总在第一张。列表滚下去的时候切换了角色，就滚回顶上，让用户看到换成了谁
function revealLeadCharaCard() {
    const grid = document.querySelector('.chara-cards-grid:has(.chara-card-item.active)');
    const scroller = grid && grid.closest('.main-content');
    if (!scroller || grid.getBoundingClientRect().top >= scroller.getBoundingClientRect().top) return;
    const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    scroller.scrollTo({ top: 0, behavior: reduceMotion ? 'auto' : 'smooth' });
}

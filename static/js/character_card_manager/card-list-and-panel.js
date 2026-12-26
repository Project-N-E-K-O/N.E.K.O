// Part responsibility: card/list rendering, dissolve effects, and character detail-panel lifecycle.

let charaCardsViewMode = localStorage.getItem('charaCardsViewMode') || 'card';

// 切换视图
function switchCharaCardsView(mode) {
    if (charaCardsViewMode === mode) return;
    charaCardsViewMode = mode;
    localStorage.setItem('charaCardsViewMode', mode);
    // 更新按钮状态
    document.getElementById('chara-view-card-btn')?.classList.toggle('active', mode === 'card');
    document.getElementById('chara-view-list-btn')?.classList.toggle('active', mode === 'list');

    const container = document.getElementById('chara-cards-container');
    if (container) {
        container.style.opacity = '1';
        container.style.transform = 'none';
        renderCharaCardsView();
    } else {
        renderCharaCardsView();
    }
}
window.switchCharaCardsView = switchCharaCardsView;

// 搜索过滤
let _charaSearchQuery = '';

function filterCharaCards(query) {
    _charaSearchQuery = (query || '').trim().toLowerCase();
    renderCharaCardsView({ animate: false });   // 一边打字一边筛，结果当场出来，卡片不滑来滑去
}
window.filterCharaCards = filterCharaCards;

// 当前角色那张大卡最高能有多高：从卡片区顶上到窗口底边。窗口多矮、工具栏折几行都会变，量出来交给样式表；
// 剩下的地方太矮就不放大（笔记本上窗口会被屏幕压到六百来高，大卡得整张看得见）
const LEAD_CARD_MIN_ROOM = 400;

function syncLeadCardRoom() {
    const container = document.getElementById('chara-cards-container');
    const scroller = container && container.closest('.main-content');
    if (!scroller || !container.offsetWidth) return;
    // 按排版算，不按画面上的位置算：页面刚打开时这一块正从下面浮上来，量画面会多出那十几像素
    let top = 0;
    let node = container;
    for (; node && node !== scroller && scroller.contains(node); node = node.offsetParent) top += node.offsetTop;
    if (node !== scroller) top -= scroller.offsetTop;
    const room = Math.floor(scroller.clientHeight - top - 16);
    container.style.setProperty('--ccm-lead-room', room + 'px');
    container.classList.toggle('has-lead-room', room >= LEAD_CARD_MIN_ROOM);
}

if (typeof ResizeObserver === 'function') {
    const leadRoomObserver = new ResizeObserver(syncLeadCardRoom);
    document.querySelectorAll('.main-content, .chara-cards-header-bg').forEach(el => leadRoomObserver.observe(el));
}

// 渲染角色卡视图
function renderCharaCardsView(options) {
    const container = document.getElementById('chara-cards-container');
    if (!container) return;

    let cards = window.characterCards || [];

    // 应用搜索过滤
    const hiddenKeys = getHiddenCatgirlKeys();

    if (_charaSearchQuery) {
        cards = cards.filter(card => {
            const name = (card.originalName || card.name || '').toLowerCase();
            return name.includes(_charaSearchQuery);
        });
    }

    // 默认过滤掉隐藏的猫娘（除非开启显示已隐藏）
    if (!window._showHiddenCatgirls) {
        cards = cards.filter(card => !hiddenKeys.includes(card.originalName || card.name));
    }

    if (cards.length === 0) {
        const hiddenArea = container.querySelector('#hidden-catgirl-area');
        container.querySelectorAll('.chara-cards-grid, .chara-cards-list, .empty-state').forEach(el => el.remove());
        const emptyDiv = document.createElement('div');
        emptyDiv.className = 'empty-state';
        emptyDiv.innerHTML = '<p>' + (window.t ? window.t('steam.noCharacterCards') : '暂无角色卡') + '</p>';
        if (hiddenArea) {
            container.insertBefore(emptyDiv, hiddenArea);
        } else {
            container.appendChild(emptyDiv);
        }
        return;
    }

    const currentCatgirl = window._workshopCurrentCatgirl || '';

    if (charaCardsViewMode === 'card') {
        renderCharaCardsGrid(container, cards, currentCatgirl, hiddenKeys, options);
    } else {
        renderCharaCardsList(container, cards, currentCatgirl, hiddenKeys);
    }

    const frame = window.frameElement;
    if (frame?.id === 'wardrobe-card-frame' && frame.dataset.linkedCard) {
        const linked = Array.from(container.querySelectorAll('.card-name, .list-name'))
            .find(node => node.textContent === frame.dataset.linkedCard);
        const entry = linked?.closest('.chara-card-item, .chara-list-item');
        if (entry) {
            entry.classList.add('wardrobe-linked');
            if (!frame.dataset.positioned) {
                entry.scrollIntoView({block:'nearest'});
                frame.dataset.positioned = 'true';
            }
        }
    }

    // 恢复按钮激活状态
    document.getElementById('chara-view-card-btn')?.classList.toggle('active', charaCardsViewMode === 'card');
    document.getElementById('chara-view-list-btn')?.classList.toggle('active', charaCardsViewMode === 'list');
}

let _charaCardParticleShadowColor = '';

function _formatParticleShadowColor(color) {
    const raw = String(color || '').trim();
    if (!raw) return 'rgba(64, 197, 241, 0.35)';
    const hexMatch = raw.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
    if (hexMatch) {
        const hex = hexMatch[1].length === 3
            ? hexMatch[1].split('').map(ch => ch + ch).join('')
            : hexMatch[1];
        const r = parseInt(hex.slice(0, 2), 16);
        const g = parseInt(hex.slice(2, 4), 16);
        const b = parseInt(hex.slice(4, 6), 16);
        return `rgba(${r}, ${g}, ${b}, 0.35)`;
    }
    const rgbMatch = raw.match(/^rgba?\(\s*([\d.]+)(?:\s*,\s*|\s+)([\d.]+)(?:\s*,\s*|\s+)([\d.]+)/i);
    if (rgbMatch) {
        return `rgba(${rgbMatch[1]}, ${rgbMatch[2]}, ${rgbMatch[3]}, 0.35)`;
    }
    return `color-mix(in srgb, ${raw} 35%, transparent)`;
}

function _ensureCharaCardParticleCanvas() {
    if (charaCardParticleCanvas) return;
    charaCardParticleCanvas = document.createElement('canvas');
    charaCardParticleCanvas.id = 'chara-card-particle-canvas';
    charaCardParticleCanvas.className = 'chara-card-particle-canvas';
    charaCardParticleCanvas.setAttribute('aria-hidden', 'true');
    document.body.appendChild(charaCardParticleCanvas);
    charaCardParticleContext = charaCardParticleCanvas.getContext('2d');

    if (!charaCardParticleResizeBound) {
        charaCardParticleResizeHandler = function () {
            if (!charaCardParticleCanvas || !charaCardParticleContext) return;
            const dpr = window.devicePixelRatio || 1;
            charaCardParticleCanvas.width = Math.max(1, Math.floor(window.innerWidth * dpr));
            charaCardParticleCanvas.height = Math.max(1, Math.floor(window.innerHeight * dpr));
            charaCardParticleCanvas.style.width = `${window.innerWidth}px`;
            charaCardParticleCanvas.style.height = `${window.innerHeight}px`;
            charaCardParticleContext.setTransform(dpr, 0, 0, dpr, 0, 0);
        };
        window.addEventListener('resize', charaCardParticleResizeHandler);
        charaCardParticleResizeBound = true;
        charaCardParticleResizeHandler();
    }
}

function _teardownCharaCardParticleCanvas() {
    if (!charaCardParticleCanvas) return;
    if (charaCardParticleResizeBound && charaCardParticleResizeHandler) {
        window.removeEventListener('resize', charaCardParticleResizeHandler);
    }
    window.cancelAnimationFrame(charaCardParticleFrame);
    charaCardParticleFrame = 0;
    if (charaCardParticleContext) {
        charaCardParticleContext.clearRect(0, 0, window.innerWidth, window.innerHeight);
    }
    if (charaCardParticleCanvas.parentNode) {
        charaCardParticleCanvas.parentNode.removeChild(charaCardParticleCanvas);
    }
    charaCardParticleCanvas = null;
    charaCardParticleContext = null;
    charaCardParticles = [];
    _charaCardParticleShadowColor = '';
    charaCardParticleResizeBound = false;
    charaCardParticleResizeHandler = null;
}

function _randomBetween(min, max) {
    return min + Math.random() * (max - min);
}

function _createCharaCardParticle(x, y, color, delay) {
    const angle = _randomBetween(-Math.PI * 0.9, -Math.PI * 0.1);
    const speed = _randomBetween(1, 3.8);
    charaCardParticles.push({
        x,
        y,
        vx: Math.cos(angle) * speed + _randomBetween(-0.4, 0.4),
        vy: Math.sin(angle) * speed - _randomBetween(0.2, 1.2),
        rotation: _randomBetween(0, Math.PI),
        spin: _randomBetween(-0.18, 0.18),
        size: _randomBetween(2.8, 6.4),
        life: 0,
        maxLife: _randomBetween(42, 76),
        delay: delay || 0,
        color,
        alpha: 1,
    });
}

function _spawnCharaCardParticles(target) {
    const rect = target.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;

    const cs = getComputedStyle(document.documentElement);
    const primaryColor = cs.getPropertyValue('--nk-primary').trim() || '#40c5f1';
    _charaCardParticleShadowColor = _formatParticleShadowColor(primaryColor);
    const palette = [
        cs.getPropertyValue('--nk-lit-a').trim() || '#40c5f1',
        cs.getPropertyValue('--nk-lit-b').trim() || '#d9b6d8',
        primaryColor,
        cs.getPropertyValue('--nk-pink').trim() || '#f7a1b9',
        cs.getPropertyValue('--nk-surface-solid').trim() || '#ffffff',
    ];
    const particleCount = Math.min(CHARA_CARD_DISSOLVE_PARTICLE_LIMIT, Math.max(18, Math.floor(rect.width * rect.height / 180)));

    for (let i = 0; i < particleCount; i++) {
        _createCharaCardParticle(
            _randomBetween(rect.left + rect.width * 0.07, rect.right - rect.width * 0.07),
            _randomBetween(rect.top + rect.height * 0.05, rect.bottom - rect.height * 0.05),
            palette[Math.floor(Math.random() * palette.length)],
            _randomBetween(0, 22)
        );
    }
}

function _animateCharaCardParticles() {
    if (!charaCardParticleContext) return;
    charaCardParticleContext.clearRect(0, 0, window.innerWidth, window.innerHeight);
    const shadowColor = _charaCardParticleShadowColor || 'rgba(64, 197, 241, 0.35)';

    charaCardParticles = charaCardParticles.filter(particle => {
        if (particle.delay > 0) {
            particle.delay -= 1;
            return true;
        }

        particle.life += 1;
        const progress = particle.life / particle.maxLife;
        particle.vy += 0.018;
        particle.vx *= 0.992;
        particle.x += particle.vx;
        particle.y += particle.vy;
        particle.rotation += particle.spin;
        particle.alpha = Math.max(0, 1 - progress);

        charaCardParticleContext.save();
        charaCardParticleContext.globalAlpha = particle.alpha;
        charaCardParticleContext.translate(particle.x, particle.y);
        charaCardParticleContext.rotate(particle.rotation);
        charaCardParticleContext.fillStyle = particle.color;
        charaCardParticleContext.shadowColor = shadowColor;
        charaCardParticleContext.shadowBlur = 7 * particle.alpha;
        charaCardParticleContext.fillRect(-particle.size / 2, -particle.size / 2, particle.size, particle.size);
        charaCardParticleContext.restore();

        return particle.life < particle.maxLife;
    });

    if (charaCardParticles.length) {
        charaCardParticleFrame = requestAnimationFrame(_animateCharaCardParticles);
    } else {
        cancelAnimationFrame(charaCardParticleFrame);
        charaCardParticleFrame = 0;
        _teardownCharaCardParticleCanvas();
    }
}

function _startCharaCardParticles() {
    if (!charaCardParticleCanvas) _ensureCharaCardParticleCanvas();
    if (!charaCardParticleFrame) {
        charaCardParticleFrame = requestAnimationFrame(_animateCharaCardParticles);
    }
}

function _wait(duration) {
    return new Promise(resolve => window.setTimeout(resolve, duration));
}

async function _dissolveCharaCardElement(target) {
    if (!(target && target.classList)) {
        return;
    }
    const runId = ++charaCardDissolveRunId;
    const reduceMotion = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    target.style.pointerEvents = 'none';

    if (reduceMotion) {
        target.style.opacity = '0';
        target.style.visibility = 'hidden';
        return;
    }

    target.classList.add('is-dissolving');
    _ensureCharaCardParticleCanvas();
    _spawnCharaCardParticles(target);
    _startCharaCardParticles();

    await _wait(CHARA_CARD_DISSOLVE_DURATION);
    if (runId !== charaCardDissolveRunId) {
        target.classList.remove('is-dissolving');
        target.style.opacity = '0';
        target.style.visibility = 'hidden';
        target.style.pointerEvents = 'none';
        return;
    }
    target.classList.remove('is-dissolving');
    target.style.opacity = '0';
    target.style.visibility = 'hidden';
    target.style.pointerEvents = '';
}

async function _deleteCharaCardWithParticle(card, targetCardElement, triggerButton) {
    try {
        const deleted = await workshopDeleteCatgirl(card, { skipReload: true });
        if (!deleted) {
            if (triggerButton) triggerButton.disabled = false;
            return false;
        }

        if (targetCardElement) {
            await _dissolveCharaCardElement(targetCardElement);
        }

        try {
            await loadCharacterCards();
        } catch (error) {
            console.error('刷新角色卡列表失败:', error);
            if (targetCardElement && targetCardElement.parentNode) {
                targetCardElement.parentNode.removeChild(targetCardElement);
            } else if (triggerButton) {
                triggerButton.disabled = false;
            }
        }
        return true;
    } catch (error) {
        console.error('删除角色卡粒子消散流程失败:', error);
        if (triggerButton) triggerButton.disabled = false;
        return false;
    }
}

function appendPinnedCharacterWindowButton(container, name, listView, card) {
    const uid = card.rawData?._reserved?.character_uid;
    if (typeof uid !== 'string' || !/^[0-9a-f]{32}$/.test(uid)) return;
    if (window.document?.documentElement?.dataset?.nekoRoleRuntime !== '1') return;
    // Only a regular browser can open another independent home page here.
    if (window.electronShell || /\bElectron\//i.test(window.navigator?.userAgent || '')
            || typeof window.open !== 'function' || typeof name !== 'string' || !name.trim()) return;

    const label = window.t ? window.t('character.openInNewWindow') : '在新窗口打开';
    const button = document.createElement('button');
    button.type = 'button';
    button.className = (listView ? 'list-action-btn' : 'card-action-btn') + ' open-window-btn nk-btn nk-btn--secondary';
    button.title = label + ' ' + name;
    button.setAttribute('aria-label', button.title);
    button.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="external" aria-hidden="true"></svg>';
    if (window.NekoIcons) window.NekoIcons.hydrate(button);
    if (!listView) {
        const caption = document.createElement('span');
        caption.textContent = label;
        button.appendChild(caption);
    }
    button.onclick = function (e) {
        e.stopPropagation();
        const query = new URLSearchParams({ lanlan_name: name, pin_role: '1', character_uid: uid });
        window.open('/?' + query, '_blank', 'popup,noopener,noreferrer');
    };
    container.appendChild(button);
}

// 没设卡面的卡，「暂未设置卡面」上面放一幅画顶替空着的卡面：列表里是一张贴纸，点开以后左边的大卡面是空相片（empty-photo.js）。
// 贴纸哪一款按角色名定，同一个角色每次都是同一款；只从「她的小物」里挑，手柄、相机、闹钟这类工具不拿来代表一个角色。
const CARD_FACE_STICKERS = ['daimao', 'cat-bell', 'yarn-ball', 'sleepy-cat', 'cat-teacup', 'ears-hoops', 'heart-wings', 'crystal-wand',
    'cloud-moon', 'crescent-lantern', 'sakura-blossom', 'ribbon', 'four-leaf-clover', 'strawberry-cake', 'hairpin', 'tail-star'];

function pickCardFaceSticker(name) {
    let hash = 2166136261;
    for (let i = 0; i < name.length; i++) {
        hash = Math.imul(hash ^ name.charCodeAt(i), 16777619) >>> 0;
    }
    return CARD_FACE_STICKERS[hash % CARD_FACE_STICKERS.length];
}

function createCardFaceSticker(name) {
    return window.NekoStickers ? window.NekoStickers.create(pickCardFaceSticker(name), { className: 'nk-sticker--stage' }) : null;
}

// 画和字都在同一个占位里，卡面图加载出来时藏掉占位，画跟着藏。
// 已经有卡面、图正在加载的不给画，不然每次打开都会先闪一下。
function createCardFacePlaceholder(art) {
    const placeholder = document.createElement('span');
    placeholder.className = 'card-avatar-placeholder';
    if (art) placeholder.appendChild(art);
    const text = document.createElement('span');
    text.dataset.i18n = 'steam.noCardImage';
    const translated = window.t && window.t('steam.noCardImage');
    text.textContent = translated && translated !== 'steam.noCardImage' ? translated : '暂未设置卡面';
    placeholder.appendChild(text);
    return placeholder;
}

const CARD_FACE_REFETCH_DELAY = 2200;   // 比换主角那一整段（晴窗约 1.8 秒）长一点

// 牌框、星冠、反光这类只管好看的空壳：画在样式表里，读屏软件跳过，点击穿过去
function createCardDeco(className) {
    const deco = document.createElement('span');
    deco.className = className;
    deco.setAttribute('aria-hidden', 'true');
    return deco;
}

// 卡片视图渲染
// 只有从存档构建的卡带 originalName。切换、删除和固定窗口都只能操作正式存档。
function getCharaCardViewState(cards, currentCatgirl, hiddenKeys) {
    const savedByName = new Map();
    for (const card of cards) {
        if (card.originalName) savedByName.set(card.originalName, card);
    }
    const lead = savedByName.get(currentCatgirl);
    return {
        lead,
        forCard(card) {
            const name = card.originalName || card.name;
            const isSaved = savedByName.get(name) === card;
            // 隐藏设置只按名字保存在本地。独立文件可照常隐藏，但不得连带隐藏同名存档。
            const canToggleHidden = isSaved || (!savedByName.has(name) && name !== currentCatgirl);
            return { name, isSaved, isCurrent: card === lead, isHidden: (hiddenKeys || []).includes(name), canToggleHidden };
        }
    };
}

function renderCharaCardsGrid(container, cards, currentCatgirl, hiddenKeys, options) {
    const grid = document.createElement('div');
    grid.className = 'chara-cards-grid';
    grid.dataset.current = currentCatgirl || '';
    // 页面刚打开：先画出了卡片，随后才知道当前是谁。不是谁换了谁，直接到位
    const shownCurrent = container.querySelector('.chara-cards-grid')?.dataset.current;
    const justOpened = !!currentCatgirl && !shownCurrent;

    const view = getCharaCardViewState(cards, currentCatgirl, hiddenKeys);
    const { lead } = view;
    const ordered = lead ? [lead, ...cards.filter(card => card !== lead)] : cards;

    // 重画前记下每张卡在哪、多大，卡面图是哪张
    const before = new Map();
    container.querySelectorAll('.chara-cards-grid .chara-card-item').forEach(item => {
        const face = item.querySelector('.card-face-img');
        before.set(item.dataset.cardKey, {
            item,
            rect: item.getBoundingClientRect(),
            face: face && face.complete && face.naturalWidth > 0 ? face : null,
        });
    });

    const sameName = new Map();
    ordered.forEach(card => {
        const { name, isSaved, isCurrent, isHidden, canToggleHidden } = view.forCard(card);

        const item = document.createElement('div');
        // 重画前后靠它认出是同一张。只看名字会认错：模型目录里旧格式的角色卡（没有 originalName）可以和存档的同名，几个模型里的也可以同名
        const source = `${card.originalName ? 'saved' : 'model'} ${name}`;
        const nth = sameName.get(source) || 0;
        sameName.set(source, nth + 1);
        item.dataset.cardKey = `${source} ${nth}`;
        item.className = 'chara-card-item nk-card' + (isCurrent ? ' active' : '') + (isHidden ? ' hidden-catgirl-card' : '');
        if (isHidden) item.style.opacity = '0.6';
        item.style.cursor = 'pointer';
        item.onclick = function (e) {
            if (e.target.closest('.card-action-btn') || e.target.closest('.card-hide-corner')) return;
            openCatgirlPanel(card, item);
        };

        // 左上角隐藏/显示按钮
        if (!isCurrent && canToggleHidden) {
            const cornerBtn = document.createElement('button');
            cornerBtn.className = 'card-hide-corner';
            cornerBtn.type = 'button';
            if (isHidden) {
                cornerBtn.title = window.t ? window.t('character.show') : '显示';
                cornerBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="eye" aria-hidden="true"></svg>';
                if (window.NekoIcons) window.NekoIcons.hydrate(cornerBtn);
                cornerBtn.onclick = function (e) {
                    e.stopPropagation();
                    workshopUnhideCatgirl(name);
                };
            } else {
                cornerBtn.title = window.t ? window.t('character.hideCatgirl') : '隐藏猫娘';
                cornerBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="eye-off" aria-hidden="true"></svg>';
                if (window.NekoIcons) window.NekoIcons.hydrate(cornerBtn);
                cornerBtn.onclick = function (e) {
                    e.stopPropagation();
                    workshopHideCatgirl(name);
                };
            }
            item.appendChild(cornerBtn);
        }

        // 角色卡图片
        const avatar = document.createElement('div');
        avatar.className = 'card-avatar';
        const hasCardFace = !!(window._cardFaceNames && window._cardFaceNames.has(name));
        const placeholderSpan = createCardFacePlaceholder(hasCardFace ? null : createCardFaceSticker(name));
        avatar.appendChild(placeholderSpan);

        // 加载已有的卡面图片（仅在服务器侧确实存在时才请求，避免 404 噪声）
        if (hasCardFace) {
            // 已经在页面上的图先接着用，新取的到了再换：不然每搜一个字、每换一次角色，卡面都要先闪回「暂未设置卡面」
            const shownFace = before.get(item.dataset.cardKey)?.face || null;
            const shownSrc = shownFace?.src;
            if (shownFace) {
                placeholderSpan.style.display = 'none';
                avatar.insertBefore(shownFace, placeholderSpan);
            }
            const avatarImg = document.createElement('img');
            avatarImg.className = 'card-face-img';
            avatarImg.alt = name;
            avatarImg.onload = () => {
                avatarImg.onload = null;   // 用完就摘：它拽着被换下来的旧图，旧图又拽着更旧的，一张都放不掉
                // 取图期间这一格已经换过图了（又重画过一次，旧图挪到新的那张卡里去了；或者用户刚存了新卡面）：手上这张更旧，不放
                if (avatar.querySelector('.card-face-img') !== shownFace || shownFace?.src !== shownSrc) return;
                if (avatarImg.naturalHeight * 3 >= 4 * avatarImg.naturalWidth) {
                    avatarImg.dataset.portrait = 'full';
                }
                placeholderSpan.style.display = 'none';
                if (shownFace) shownFace.remove();
                avatar.insertBefore(avatarImg, placeholderSpan);
            };
            const fetchFace = () => { avatarImg.src = `/api/characters/catgirl/${encodeURIComponent(name)}/card-face?t=${Date.now()}`; };
            // 手上有图的，等卡片挪完位置再去取新的：十来张图挤在动画那一下里解码，慢一点的机器会掉帧
            if (shownFace) setTimeout(() => { if (avatar.isConnected) fetchFace(); }, CARD_FACE_REFETCH_DELAY);
            else fetchFace();
        }

        ['card-foil', 'card-pearl', 'card-glare', 'card-glitter', 'card-frame', 'card-shine'].forEach(layer => avatar.appendChild(createCardDeco(layer)));
        item.appendChild(avatar);
        if (isCurrent) item.appendChild(createCardDeco('card-crown'));

        // 名称与当前标记同排展示（保持所有卡片等高、更紧凑）
        const headerRow = document.createElement('div');
        headerRow.className = 'card-header-row';
        const nameDiv = document.createElement('div');
        nameDiv.className = 'card-name';
        nameDiv.textContent = name;
        nameDiv.title = name;
        headerRow.appendChild(nameDiv);

        if (isCurrent) {
            const badge = document.createElement('span');
            badge.className = 'card-badge';
            badge.innerHTML = '<span class="card-badge-star" aria-hidden="true"></span>'
                + '<span>' + (window.t ? window.t('character.currentCard') : '当前') + '</span>';
            headerRow.appendChild(badge);
        }
        item.appendChild(headerRow);

        // 操作按钮（紧凑行：主切换钮 + 退边图标删除钮）。
        // 当前角色用不着切换、也删不掉，这一行就不摆；只有上次切换没成功时，留一颗「切换角色」给用户重试
        const canRetrySwitch = isCurrent && typeof isCatgirlSwitchRetryable === 'function' && isCatgirlSwitchRetryable(name);
        if (!isCurrent || canRetrySwitch) {
            const actionsRow = document.createElement('div');
            actionsRow.className = 'card-actions-row';

            const switchBtn = document.createElement('button');
            switchBtn.type = 'button';
            switchBtn.className = 'card-action-btn switch-btn nk-btn nk-btn--tonal';
            switchBtn.title = window.t ? window.t('character.switchCard') : '切换角色';
            switchBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="swap" aria-hidden="true"></svg>'
                + '<span>' + (window.t ? window.t('character.switchCard') : '切换角色') + '</span>';
            if (window.NekoIcons) window.NekoIcons.hydrate(switchBtn);
            switchBtn.disabled = !isSaved;
            switchBtn.onclick = function (e) {
                e.stopPropagation();
                if (!switchBtn.disabled) workshopSwitchCatgirl(name);
            };
            actionsRow.appendChild(switchBtn);

            if (!isCurrent) {
                const deleteBtn = document.createElement('button');
                deleteBtn.type = 'button';
                deleteBtn.className = 'card-action-btn delete-btn card-action-btn--icon nk-btn nk-btn--danger';
                deleteBtn.disabled = !isSaved;
                const deleteCardLabel = window.t ? window.t('character.deleteCard') : '删除角色卡';
                deleteBtn.title = deleteCardLabel;
                deleteBtn.setAttribute('aria-label', deleteCardLabel);
                deleteBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="trash" aria-hidden="true"></svg>';
                if (window.NekoIcons) window.NekoIcons.hydrate(deleteBtn);
                deleteBtn.onclick = async function (e) {
                    e.stopPropagation();
                    if (deleteBtn.disabled) return;
                    deleteBtn.disabled = true;
                    const deleted = await _deleteCharaCardWithParticle(card, item, deleteBtn);
                    if (!deleted) deleteBtn.disabled = false;
                };
                actionsRow.appendChild(deleteBtn);
            }

            item.appendChild(actionsRow);
        }
        if (isSaved) appendPinnedCharacterWindowButton(item, name, false, card);
        if (isCurrent) {
            // 主角位是一个占两列两行的格子，卡放在里面：窗口矮、卡被压矮时，它只在这个格子里跟着滚，不会压到下面的卡
            const slot = document.createElement('div');
            slot.className = 'card-lead-slot';
            slot.appendChild(item);
            grid.appendChild(slot);
        } else {
            grid.appendChild(item);
        }
    });

    const hiddenArea = container.querySelector('#hidden-catgirl-area');
    container.querySelectorAll('.chara-cards-grid, .chara-cards-list, .empty-state').forEach(el => el.remove());
    if (hiddenArea) {
        container.insertBefore(grid, hiddenArea);
    } else {
        container.appendChild(grid);
    }
    if (before.size && !justOpened && (!options || options.animate !== false)) {   // 下面两个在 card-motion.js
        moveCharaCards(grid, before);
        if (shownCurrent && currentCatgirl && shownCurrent !== currentCatgirl) revealLeadCharaCard();
    }
    before.clear();   // 新卡上的点击处理和这张表在同一个函数里，会一直拽着它；不清空，每重画一次就多留一整页旧卡
}

// 列表视图渲染
function renderCharaCardsList(container, cards, currentCatgirl, hiddenKeys) {
    const list = document.createElement('div');
    list.className = 'chara-cards-list';
    const view = getCharaCardViewState(cards, currentCatgirl, hiddenKeys);

    cards.forEach(card => {
        const { name, isSaved, isCurrent, isHidden, canToggleHidden } = view.forCard(card);

        const item = document.createElement('div');
        item.className = 'chara-list-item nk-card' + (isCurrent ? ' active' : '') + (isHidden ? ' hidden-catgirl-item' : '');
        if (isHidden) item.style.opacity = '0.6';
        item.style.cursor = 'pointer';
        item.onclick = function (e) {
            if (e.target.closest('.list-action-btn')) return;
            openCatgirlPanel(card, item);
        };

        // 头像缩略图在列表视图中已移除（列表仅展示名称/状态/操作）

        // 名称
        const nameDiv = document.createElement('div');
        nameDiv.className = 'list-name';
        nameDiv.textContent = name;
        item.appendChild(nameDiv);

        // 当前角色卡标记
        if (isCurrent) {
            const badge = document.createElement('span');
            badge.className = 'list-badge';
            badge.innerHTML = '<span class="card-badge-star" aria-hidden="true"></span>'
                + '<span>' + (window.t ? window.t('character.currentCard') : '当前角色卡') + '</span>';
            item.appendChild(badge);
        }

        // 操作按钮
        const actions = document.createElement('div');
        actions.className = 'list-actions';

        const switchBtn = document.createElement('button');
        switchBtn.type = 'button';
        switchBtn.className = 'list-action-btn switch-btn nk-btn nk-btn--tonal';
        switchBtn.title = window.t ? window.t('character.switchCard') : '切换该角色';
        switchBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="swap" aria-hidden="true"></svg>'
            + '<span class="list-action-label">' + (window.t ? window.t('character.switchCard') : '切换该角色') + '</span>';
        if (window.NekoIcons) window.NekoIcons.hydrate(switchBtn);
        switchBtn.disabled = !isSaved || (isCurrent && !(typeof isCatgirlSwitchRetryable === 'function' && isCatgirlSwitchRetryable(name)));
        switchBtn.onclick = function (e) {
            e.stopPropagation();
            if (!switchBtn.disabled) workshopSwitchCatgirl(name);
        };
        actions.appendChild(switchBtn);
        if (isSaved) appendPinnedCharacterWindowButton(actions, name, true, card);

        if (canToggleHidden && isHidden) {
            const unhideBtn = document.createElement('button');
            unhideBtn.type = 'button';
            unhideBtn.className = 'list-action-btn nk-btn nk-btn--secondary';
            unhideBtn.title = window.t ? window.t('character.show') : '显示';
            unhideBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="eye" aria-hidden="true"></svg>'
                + '<span class="list-action-label">' + (window.t ? window.t('character.show') : '显示') + '</span>';
            if (window.NekoIcons) window.NekoIcons.hydrate(unhideBtn);
            unhideBtn.onclick = function (e) {
                e.stopPropagation();
                workshopUnhideCatgirl(name);
            };
            actions.appendChild(unhideBtn);
        } else if (canToggleHidden && !isCurrent) {
            const hideBtn = document.createElement('button');
            hideBtn.type = 'button';
            hideBtn.className = 'list-action-btn nk-btn nk-btn--secondary';
            hideBtn.title = window.t ? window.t('character.hideCatgirl') : '隐藏猫娘';
            hideBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="eye-off" aria-hidden="true"></svg>'
                + '<span class="list-action-label">' + (window.t ? window.t('character.hideCatgirl') : '隐藏') + '</span>';
            if (window.NekoIcons) window.NekoIcons.hydrate(hideBtn);
            hideBtn.onclick = function (e) {
                e.stopPropagation();
                workshopHideCatgirl(name);
            };
            actions.appendChild(hideBtn);
        }

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'list-action-btn delete-btn nk-btn nk-btn--danger';
        deleteBtn.disabled = !isSaved;
        deleteBtn.title = window.t ? window.t('character.deleteCard') : '删除角色卡';
        deleteBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="trash" aria-hidden="true"></svg>'
            + '<span class="list-action-label">' + (window.t ? window.t('character.deleteCard') : '删除角色卡') + '</span>';
        if (window.NekoIcons) window.NekoIcons.hydrate(deleteBtn);
        deleteBtn.onclick = async function (e) {
            e.stopPropagation();
            if (deleteBtn.disabled) return;
            deleteBtn.disabled = true;
            const deleted = await _deleteCharaCardWithParticle(card, item, deleteBtn);
            if (!deleted) deleteBtn.disabled = false;
        };
        actions.appendChild(deleteBtn);

        item.appendChild(actions);
        list.appendChild(item);
    });

    const hiddenArea = container.querySelector('#hidden-catgirl-area');
    container.querySelectorAll('.chara-cards-grid, .chara-cards-list, .empty-state').forEach(el => el.remove());
    if (hiddenArea) {
        container.insertBefore(list, hiddenArea);
    } else {
        container.appendChild(list);
    }
}

// ===== 角色卡详情面板 =====

let _catgirlPanelOpen = false;
const CATGIRL_PANEL_STEAM_COMPACT_WIDTH = 1280;

function isCatgirlPanelSteamCompactWindow() {
    const width = window.innerWidth || document.documentElement.clientWidth || 0;
    return width > 0 && width < CATGIRL_PANEL_STEAM_COMPACT_WIDTH;
}

function refreshSteamPreviewAfterPanelLayoutChange(panel) {
    requestAnimationFrame(function () {
        if (!panel.isConnected || panel.closest('[data-closing="true"]') || !panel.querySelector('.panel-tab-steam.active')) return;
        if (typeof buildPreviewRing === 'function') buildPreviewRing();
        if (live2dPreviewManager && live2dPreviewManager.pixi_app) {
            const l2dContainer = document.getElementById('live2d-preview-content');
            if (l2dContainer && l2dContainer.clientWidth > 0 && l2dContainer.clientHeight > 0) {
                live2dPreviewManager.pixi_app.renderer.resize(l2dContainer.clientWidth, l2dContainer.clientHeight);
                if (live2dPreviewManager.currentModel) {
                    live2dPreviewManager.applyModelSettings(live2dPreviewManager.currentModel, {});
                    if (live2dPreviewManager.pixi_app?.renderer) {
                        live2dPreviewManager.pixi_app.renderer.render(live2dPreviewManager.pixi_app.stage);
                    }
                }
            }
        }
        syncWorkshop3DPreviewSize(workshopVrmManager, 'vrm-preview-canvas');
        syncWorkshop3DPreviewSize(workshopMmdManager, 'mmd-preview-canvas');
    });
}

function updateCatgirlPanelSteamCardLayout(panel) {
    const activeTab = panel.querySelector('.panel-tab.active');
    // 按钮在点击时就高亮，卡面布局要跟随实际显示的内容，避免淡出期间 resize 提前换布局。
    const shouldHideCardFace = !!panel.querySelector('.panel-tab-steam.active') && isCatgirlPanelSteamCompactWindow();
    const wasHidden = panel.classList.contains('steam-compact-card-hidden');
    panel.classList.toggle('steam-compact-card-hidden', shouldHideCardFace);
    panel.querySelector('.catgirl-panel-left').inert = shouldHideCardFace;
    const indicator = panel.querySelector('.panel-tabs-indicator');
    if (activeTab && indicator) {
        indicator.style.left = activeTab.offsetLeft + 'px';
        indicator.style.width = activeTab.offsetWidth + 'px';
    }
    return wasHidden !== shouldHideCardFace;
}

function openCatgirlPanel(card, originEl) {
    if (_catgirlPanelOpen) return;
    // 编辑、导出和模型设置都按存档名寻址，冲突时只展示旧文件自己的说明。
    if (card && !card.originalName && (card.name === window._workshopCurrentCatgirl
            || window.characterCards?.some(saved => saved.originalName === card.name))) {
        const warning = window.t ? window.t('cloudsave.error.localCharacterExists') : '本地已存在同名角色。';
        void showAlertDialog([card.description, warning].filter(Boolean).join('\n'), { title: card.name, type: 'warning' });
        return;
    }
    _catgirlPanelOpen = true;

    const name = card ? (card.originalName || card.name) : null;
    const rawData = card ? (card.rawData || {}) : {};
    const isNew = !name;

    // 创建遮罩层
    const overlay = document.createElement('div');
    overlay.className = 'catgirl-panel-overlay';
    overlay.onclick = function (e) {
        if (e.target === overlay) closeCatgirlPanel();
    };

    // 创建面板容器
    const wrapper = document.createElement('div');
    wrapper.className = 'catgirl-panel-wrapper card-only';
    wrapper.id = 'catgirl-panel-wrapper';
    if (name) wrapper.dataset.catgirlName = name;

    // 设置动画起点
    if (originEl) {
        const rect = originEl.getBoundingClientRect();
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + rect.height / 2;
        wrapper.style.transformOrigin = cx + 'px ' + cy + 'px';
    }

    // 左侧：卡片预览
    const leftSection = document.createElement('div');
    leftSection.className = 'catgirl-panel-left';

    const cardImage = document.createElement('div');
    cardImage.className = 'catgirl-panel-card-image';
    const hasCardFace = !!(name && window._cardFaceNames && window._cardFaceNames.has(name));
    const imgPlaceholder = createCardFacePlaceholder(hasCardFace ? null : (window.createEmptyPhoto && window.createEmptyPhoto()));
    cardImage.appendChild(imgPlaceholder);

    const cardActionOverlay = document.createElement('div');
    cardActionOverlay.className = 'catgirl-panel-card-actions';
    const modelSettingsAction = document.createElement('button');
    modelSettingsAction.type = 'button';
    modelSettingsAction.className = 'catgirl-panel-card-action nk-btn nk-btn--secondary';
    modelSettingsAction.dataset.i18n = 'character.cardFaceModelSettings';
    modelSettingsAction.textContent = window.t ? window.t('character.cardFaceModelSettings') : '模型设置';
    const editCardFaceAction = document.createElement('button');
    editCardFaceAction.type = 'button';
    editCardFaceAction.className = 'catgirl-panel-card-action nk-btn nk-btn--secondary';
    editCardFaceAction.dataset.i18n = 'character.editCardFace';
    editCardFaceAction.textContent = window.t ? window.t('character.editCardFace') : '编辑卡面';
    cardActionOverlay.appendChild(modelSettingsAction);
    cardActionOverlay.appendChild(editCardFaceAction);
    cardImage.appendChild(cardActionOverlay);

    // 加载已有的卡面图片（仅在服务器侧确实存在时才请求，避免 404 噪声）
    if (hasCardFace) {
        const cardFaceUrl = `/api/characters/catgirl/${encodeURIComponent(name)}/card-face`;
        const img = document.createElement('img');
        img.className = 'card-face-img';
        img.alt = window.t ? window.t('steam.characterCardCover', '角色卡面') : '角色卡面';
        img.setAttribute('data-i18n-alt', 'steam.characterCardCover');
        img.dataset.i18nAlt = 'steam.characterCardCover';
        img.onload = () => {
            imgPlaceholder.style.display = 'none';
            cardImage.insertBefore(img, imgPlaceholder);
        };
        img.src = cardFaceUrl + '?t=' + Date.now();
    }

    const openCardMaker = async () => {
        // 优先使用表单中当前填写的档案名（新建猫娘可能已临时保存）
        const form = cardImage.closest('.catgirl-panel-wrapper')?.querySelector('form');
        const currentName = getProfileNameFromCharacterForm(form, name);
        if (!currentName) {
            await showProfileNameRequiredDialog(
                'character.fillProfileNameFirstForCardFace',
                '请先填写猫娘档案名，然后再设置卡面'
            );
            return;
        }
        const nameInput = form?.querySelector?.('[name="档案名"]');
        if (form && form._isNew && !form._autoCreated) {
            if (!(await ensureValidCharacterProfileName(currentName, nameInput))) {
                return;
            }
        } else if (!(await ensureSafeExistingCharacterPathName(currentName, nameInput))) {
            return;
        }
        const makerUrl = `/card_maker?name=${encodeURIComponent(currentName)}&mode=maker`;
        openManagedPopup(makerUrl, CHARACTER_MANAGER_CARD_MAKER_WINDOW_NAME, 'width=1200,height=800');
    };

    const openCardModelManager = async () => {
        const form = cardImage.closest('.catgirl-panel-wrapper')?.querySelector('form');
        await openModelManagerForCharacterForm(form, name);
    };

    // 点击卡面主体打开模型管理；编辑卡面按钮仍进入角色卡制作页面。
    cardImage.addEventListener('click', async (event) => {
        if (event.target.closest('.catgirl-panel-card-action')) return;
        await openCardModelManager();
    });
    editCardFaceAction.addEventListener('click', (event) => {
        event.stopPropagation();
        openCardMaker();
    });
    modelSettingsAction.addEventListener('click', async (event) => {
        event.stopPropagation();
        await openCardModelManager();
    });

    // 监听角色卡制作页面的保存消息
    const onCardFaceMessage = (event) => {
        if (event.origin !== window.location.origin) return;
        // 获取当前实际的档案名（新建猫娘时 name 为 null，需要从表单读取）
        const form = cardImage.closest('.catgirl-panel-wrapper')?.querySelector('form');
        const currentName = form?.querySelector('[name="档案名"]')?.value || name;
        if (!currentName) return;

        if (event.data && event.data.type === 'card-face-updated' && event.data.name === currentName) {
            applyCardFaceUpdated(currentName, event.data.timestamp);
        }
    };
    window.addEventListener('message', onCardFaceMessage);
    // 面板关闭时清理监听器（利用MutationObserver）
    const panelCleanupObserver = new MutationObserver(() => {
        if (!document.contains(cardImage)) {
            window.removeEventListener('message', onCardFaceMessage);
            panelCleanupObserver.disconnect();
        }
    });
    panelCleanupObserver.observe(document.body, { childList: true, subtree: true });

    leftSection.appendChild(cardImage);

    // === 角色铭牌（封面下方大号衬线标题 + 轻巧改名铅笔图标） ===
    const nameplate = document.createElement('div');
    nameplate.className = 'card-nameplate';
    nameplate.id = 'card-nameplate';
    const nameplateTitle = document.createElement('h2');
    nameplateTitle.className = 'card-nameplate-title' + (isNew ? ' is-placeholder' : '');
    nameplateTitle.textContent = name || (window.t ? window.t('character.profileName') : '档案名');
    nameplate.appendChild(nameplateTitle);
    leftSection.appendChild(nameplate);

    // === 卡面信息 ===
    const metaBlock = document.createElement('div');
    metaBlock.className = 'card-meta-block';
    metaBlock.id = 'card-meta-block';
    leftSection.appendChild(metaBlock);
    renderCardMetaBlock(metaBlock, name, isNew, rawData);

    // === 角色卡操作按钮（仅已存在的猫娘） ===
    if (!isNew && name) {
        const actions = document.createElement('div');
        actions.className = 'card-panel-actions';

        const exportBtn = document.createElement('button');
        exportBtn.type = 'button';
        exportBtn.className = 'card-panel-action-btn export-btn nk-btn nk-btn--secondary';
        exportBtn.dataset.i18nTitle = 'character.exportCardOnly';
        exportBtn.title = window.t ? window.t('character.exportCardOnly') : '导出角色卡';
        exportBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="download" aria-hidden="true"></svg>'
            + '<span data-i18n="character.exportCardOnly">' + (window.t ? window.t('character.exportCardOnly') : '导出角色卡') + '</span>';
        if (window.NekoIcons) window.NekoIcons.hydrate(exportBtn);
        exportBtn.onclick = function (e) {
            e.stopPropagation();
            exportCharacterCard(name);
        };
        actions.appendChild(exportBtn);

        const isCurrentChara = (window._workshopCurrentCatgirl || '') === name;

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'card-panel-action-btn delete-btn card-panel-action-btn--icon nk-btn nk-btn--danger' + (isCurrentChara ? ' disabled' : '');
        const deleteKey = isCurrentChara
            ? 'character.cannotDeleteCurrentCard'
            : 'character.deleteCard';
        deleteBtn.dataset.i18nTitle = deleteKey;
        deleteBtn.dataset.i18nAria = deleteKey;
        const deleteTitle = isCurrentChara
            ? (window.t ? window.t('character.cannotDeleteCurrentCard') : '当前正在使用的角色卡无法删除，请先切换到其他角色卡')
            : (window.t ? window.t('character.deleteCard') : '删除角色卡');
        deleteBtn.title = deleteTitle;
        deleteBtn.setAttribute('aria-label', deleteTitle);
        deleteBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="trash" aria-hidden="true"></svg>';
        if (window.NekoIcons) window.NekoIcons.hydrate(deleteBtn);
        if (card.originalName) {
            bindCatgirlPanelDelete(deleteBtn, name, rawData);
            actions.appendChild(deleteBtn);
        }

        leftSection.appendChild(actions);
    }

    wrapper.appendChild(leftSection);

    // 右侧：编辑表单
    const rightSection = document.createElement('div');
    rightSection.className = 'catgirl-panel-right';

    // === 面板纯净下划线导航顶栏：设定 / 发布 ... [×]（星辉流光入场） ===
    const headerBar = document.createElement('div');
    headerBar.className = 'panel-header-bar nk-streak-enter';

    const tabsContainer = document.createElement('div');
    tabsContainer.className = 'panel-tabs';

    // 滑动指示器
    const indicator = document.createElement('div');
    indicator.className = 'panel-tabs-indicator';
    tabsContainer.appendChild(indicator);

    // 设定标签
    const settingsTab = document.createElement('button');
    settingsTab.type = 'button';
    settingsTab.className = 'panel-tab active';
    settingsTab.dataset.tab = 'settings';
    const settingsTabLabel = document.createElement('span');
    settingsTabLabel.dataset.i18n = 'character.settings';
    settingsTabLabel.textContent = window.t ? window.t('character.settings') : '设定';
    settingsTab.appendChild(settingsTabLabel);
    tabsContainer.appendChild(settingsTab);

    if (!isNew) {
        // 发布标签（保持 data-tab="steam" 与 .panel-tab-steam 契约，文案走 8 语种 publishTab）
        const steamTab = document.createElement('button');
        steamTab.type = 'button';
        steamTab.className = 'panel-tab';
        steamTab.dataset.tab = 'steam';
        const publishTabLabel = document.createElement('span');
        publishTabLabel.dataset.i18n = 'character.publishTab';
        publishTabLabel.textContent = window.t ? window.t('character.publishTab') : '发布';
        steamTab.appendChild(publishTabLabel);
        tabsContainer.appendChild(steamTab);
    }

    headerBar.appendChild(tabsContainer);

    // 关闭按钮（统一样式）
    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'panel-close-btn';
    closeBtn.dataset.i18nTitle = 'common.close';
    closeBtn.dataset.i18nAria = 'common.close';
    closeBtn.title = window.t ? window.t('common.close') : '关闭';
    closeBtn.setAttribute('aria-label', closeBtn.title);
    if (window.NekoIcons) closeBtn.appendChild(window.NekoIcons.create('x', { className: 'nk-icon--sm' }));
    closeBtn.onclick = closeCatgirlPanel;
    headerBar.appendChild(closeBtn);

    rightSection.appendChild(headerBar);

    // === 设定标签内容 ===
    const settingsContent = document.createElement('div');
    settingsContent.className = 'panel-tab-content panel-tab-settings settings-form-layout active';
    rightSection.appendChild(settingsContent);
    wrapper.appendChild(rightSection);
    buildCatgirlDetailForm(name, rawData, isNew, settingsContent);

    const resizeSettingsTextareas = () => {
        // 提前切到发布时，隐藏表单的 scrollHeight 为 0，不能拿它覆盖多行字段的高度。
        if (!settingsContent.classList.contains('active')) return;
        settingsContent.querySelectorAll('form textarea').forEach(_panelResizeTextarea);
    };

    // 标签指示器同步（含切语种与容器尺寸变化实时贴合文字宽度，面板关闭时清理）
    const updateIndicator = function () {
        const activeTab = tabsContainer.querySelector('.panel-tab.active');
        if (activeTab && indicator) {
            indicator.style.left = activeTab.offsetLeft + 'px';
            indicator.style.width = activeTab.offsetWidth + 'px';
        }
    };
    const scheduleIndicatorSync = function () {
        requestAnimationFrame(updateIndicator);
    };
    let tabResizeObserver = null;
    if (typeof ResizeObserver === 'function') {
        tabResizeObserver = new ResizeObserver(scheduleIndicatorSync);
        tabResizeObserver.observe(tabsContainer);
        tabsContainer.querySelectorAll('.panel-tab').forEach(tabEl => tabResizeObserver.observe(tabEl));
    }
    let activeSlide = null;
    const cancelSlide = () => {
        activeSlide?.animations.forEach(animation => animation.cancel());
        activeSlide = null;
    };
    let resizeFrame = null;
    const onPanelResize = () => {
        if (resizeFrame !== null) return;
        resizeFrame = requestAnimationFrame(() => {
            resizeFrame = null;
            // 面板宽度封顶后，拖动窗口不一定改变布局。避开正在补间的实际高度。
            const slideLayoutChanged = activeSlide && (!isCatgirlPanelSteamCompactWindow()
                || wrapper.clientWidth !== activeSlide.width
                || getComputedStyle(wrapper).maxHeight !== activeSlide.maxHeight
                || getComputedStyle(leftSection).flexDirection !== activeSlide.direction);
            if (slideLayoutChanged) cancelSlide();
            // resize 监听器可能量到滑动锁定的宽度，释放后按最终布局重测预览。
            const cardVisibilityChanged = updateCatgirlPanelSteamCardLayout(wrapper);
            if (cardVisibilityChanged || slideLayoutChanged) {
                refreshSteamPreviewAfterPanelLayoutChange(wrapper);
            }
        });
    };
    window.addEventListener('resize', onPanelResize);
    window.addEventListener('localechange', scheduleIndicatorSync);
    overlay._tabIndicatorCleanup = function () {
        cancelSlide();
        if (resizeFrame !== null) cancelAnimationFrame(resizeFrame);
        window.removeEventListener('resize', onPanelResize);
        if (tabResizeObserver) {
            tabResizeObserver.disconnect();
            tabResizeObserver = null;
        }
        window.removeEventListener('localechange', scheduleIndicatorSync);
    };

    // 提前点发布时也走同一次初始化，切页前就能量到完整内容的高度。
    const ensureSteamTabContent = () => {
        clearTimeout(overlay._steamTabInitTimer);
        overlay._steamTabInitTimer = null;
        if (overlay.dataset.closing === 'true' || !overlay.isConnected) return;
        const steamContent = rightSection.querySelector('.panel-tab-steam');
        if (!steamContent || steamContent.dataset.initialized) return;
        steamContent.dataset.initialized = 'true';
        buildSteamTabContent(name, rawData, card, steamContent);
    };

    // === 发布（Steam 工坊）标签内容 ===
    if (!isNew) {
        const steamContent = document.createElement('div');
        steamContent.className = 'panel-tab-content panel-tab-steam';
        rightSection.appendChild(steamContent);

        // 横排收左侧卡面，竖排收顶部卡面。先记录当前帧，反向点击时从当前位置接着滑。
        const slideCard = (current, target, switchContent) => {
            const before = rightSection.getBoundingClientRect();
            const panelBefore = wrapper.getBoundingClientRect();
            const oldWidth = current.offsetWidth;
            const oldX = current.getBoundingClientRect().right - before.right;
            cancelSlide();

            const hiding = target === steamContent;
            const cardBefore = leftSection.getBoundingClientRect();
            window.NekoUI.smoothSwap(wrapper, switchContent, { content: null });
            const card = hiding ? cardBefore : leftSection.getBoundingClientRect();
            const after = rightSection.getBoundingClientRect();
            const panelAfter = wrapper.getBoundingClientRect();
            const dx = before.left - panelBefore.left - (after.left - panelAfter.left);
            const dy = before.top - panelBefore.top - (after.top - panelAfter.top);
            const direction = getComputedStyle(leftSection).flexDirection;
            const stacked = direction === 'row';
            const endX = hiding && !stacked ? -card.width : 0;
            const endY = hiding && stacked ? -card.height : 0;
            const style = getComputedStyle(wrapper);
            const timing = {
                duration: parseFloat(style.getPropertyValue('--nk-t-base')),
                easing: style.getPropertyValue('--nk-ease').trim(),
            };
            const newWidth = target.offsetWidth;
            // 两页按右边缘对齐，始终相隔一个发布页的宽度，过渡中不会叠字或露底。
            const distance = hiding ? newWidth : -oldWidth;
            const cardSize = { display: 'flex', width: card.width + 'px', height: stacked ? card.height + 'px' : '100%' };
            const outgoing = { display: 'block', width: oldWidth + 'px' };
            const incoming = { alignSelf: 'flex-end', width: newWidth + 'px' };
            const layout = { width: wrapper.clientWidth, maxHeight: style.maxHeight, direction };
            const animations = [
                leftSection.animate([
                    { ...cardSize, translate: `${endX + dx}px ${endY + dy}px` },
                    { ...cardSize, translate: `${endX}px ${endY}px` },
                ], timing),
                rightSection.animate({
                    marginLeft: [dx + 'px', '0px'],
                    marginTop: [dy + 'px', '0px'],
                }, timing),
                current.animate([
                    { ...outgoing, translate: oldX + 'px' },
                    { ...outgoing, translate: -distance + 'px' },
                ], timing),
                target.animate([
                    { ...incoming, translate: (oldX + distance) + 'px' },
                    { ...incoming, translate: '0px' },
                ], timing),
            ];
            activeSlide = { animations, ...layout };
            animations[0].onfinish = () => {
                if (activeSlide?.animations === animations) activeSlide = null;
            };
        };

        let pendingLeave = null;
        tabsContainer.querySelectorAll('.panel-tab').forEach(tab => {
            tab.addEventListener('click', async () => {
                if (tab.classList.contains('active') || overlay.dataset.closing === 'true') return;
                const publishing = tab.dataset.tab === 'steam';
                const target = publishing ? steamContent : settingsContent;
                const current = rightSection.querySelector('.panel-tab-content.active');

                tabsContainer.querySelector('.panel-tab.active').classList.remove('active');
                tab.classList.add('active');
                updateIndicator();

                // 淡出时点回原页，取消本次切换，保留表单和滚动位置。
                if (pendingLeave) {
                    pendingLeave.cancel();
                    pendingLeave = null;
                }
                if (target === current) return;
                if (publishing) ensureSteamTabContent();

                // 仅卡面需要收放时联动平移。宽窗口保留卡面和顶栏，只淡换正文。
                const slide = isCatgirlPanelSteamCompactWindow() && window.NekoUI?.smoothSwap
                    && wrapper.animate && !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                if (!slide) cancelSlide();
                const leave = !slide && window.NekoUI?.beginSwapLeave?.(current);
                if (leave) {
                    pendingLeave = leave;
                    await leave.done;
                    if (pendingLeave !== leave || !overlay.isConnected || overlay.dataset.closing === 'true') return;
                    pendingLeave = null;
                }

                const switchContent = () => {
                    current.inert = true;
                    target.inert = false;
                    current.classList.remove('active');
                    target.classList.add('active');
                    updateCatgirlPanelSteamCardLayout(wrapper);
                    if (!publishing) resizeSettingsTextareas();
                };
                if (slide) {
                    slideCard(current, target, switchContent);
                } else if (window.NekoUI?.smoothSwap) {
                    window.NekoUI.smoothSwap(wrapper, switchContent, { content: target });
                } else {
                    leave?.cancel();
                    switchContent();
                }
                if (publishing) refreshSteamPreviewAfterPanelLayoutChange(wrapper);
            });
        });
    }

    requestAnimationFrame(updateIndicator);
    overlay.appendChild(wrapper);
    document.body.appendChild(overlay);
    updateCatgirlPanelSteamCardLayout(wrapper);
    // 存过东西的卡，列表里的 rawData 不一定是最后存下的那份，换成后端存着的；还有保存没回来就先等它
    if (_catgirlSaves.has(name)) reloadCatgirlForm(settingsContent.querySelector('form'), name, rawData);

    // 动画 Phase 1: 卡面移动到中间
    requestAnimationFrame(() => {
        overlay.classList.add('active');
        wrapper.classList.add('phase-center');
        // Phase 2: 展开右侧表单
        setTimeout(() => {
            wrapper.classList.remove('phase-center');
            wrapper.classList.add('phase-expand');

            // 展开时等一次布局完成就测量多行字段，动画结束后再兜底处理字体延迟加载。
            requestAnimationFrame(() => requestAnimationFrame(resizeSettingsTextareas));
            setTimeout(resizeSettingsTextareas, 500);

            // 延迟初始化 Steam 标签页内容（等待面板展开动画完成后）
            // 用 overlay 持有 timer id，关闭时统一 clearTimeout，避免在 closing 期间重建预览
            if (!isNew) {
                overlay._steamTabInitTimer = setTimeout(ensureSteamTabContent, 500);
            }
        }, 500);
    });
}
window.openCatgirlPanel = openCatgirlPanel;

function openNewCatgirlPanel() {
    openCatgirlPanel(null, null);
}
window.openNewCatgirlPanel = openNewCatgirlPanel;

function bindCatgirlPanelDelete(button, name, rawData) {
    const selection = { name, expected: catgirlDeleteIdentity(rawData?._reserved) };
    button._deleteSelection = selection;
    button.onclick = async function (e) {
        e.stopPropagation();
        // 已打开的确认框仍持有点击时的身份对象，保存回执只影响下一次点击。
        const deleted = await confirmCatgirlDeletion(name, selection.expected);
        if (deleted && button.isConnected) closeCatgirlPanel();
    };
}

function buildCreatedCatgirlPanelActions(name, rawData) {
    const actions = document.createElement('div');
    actions.className = 'card-panel-actions';

    const exportBtn = document.createElement('button');
    exportBtn.type = 'button';
    exportBtn.className = 'card-panel-action-btn export-btn nk-btn nk-btn--secondary';
    exportBtn.dataset.i18nTitle = 'character.exportCardOnly';
    exportBtn.title = window.t ? window.t('character.exportCardOnly') : '导出角色卡';
    exportBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="download" aria-hidden="true"></svg>'
        + '<span data-i18n="character.exportCardOnly">' + (window.t ? window.t('character.exportCardOnly') : '导出角色卡') + '</span>';
    if (window.NekoIcons) window.NekoIcons.hydrate(exportBtn);
    exportBtn.onclick = function (e) {
        e.stopPropagation();
        exportCharacterCard(name);
    };
    actions.appendChild(exportBtn);

    const isCurrentChara = (window._workshopCurrentCatgirl || '') === name;

    const deleteBtn = document.createElement('button');
    deleteBtn.type = 'button';
    deleteBtn.className = 'card-panel-action-btn delete-btn nk-btn nk-btn--danger' + (isCurrentChara ? ' disabled' : '');
    deleteBtn.dataset.i18nTitle = isCurrentChara
        ? 'character.cannotDeleteCurrentCard'
        : 'character.deleteCard';
    deleteBtn.title = isCurrentChara
        ? (window.t ? window.t('character.cannotDeleteCurrentCard') : '当前正在使用的角色卡无法删除，请先切换到其他角色卡')
        : (window.t ? window.t('character.deleteCard') : '删除角色卡');
    deleteBtn.innerHTML = '<svg class="nk-icon nk-icon--sm" data-nk-icon="trash" aria-hidden="true"></svg>'
        + '<span data-i18n="character.deleteCard">' + (window.t ? window.t('character.deleteCard') : '删除') + '</span>';
    if (window.NekoIcons) window.NekoIcons.hydrate(deleteBtn);
    bindCatgirlPanelDelete(deleteBtn, name, rawData);
    actions.appendChild(deleteBtn);

    return actions;
}

function isTemporaryCatgirlTargetUnavailable(status, result) {
    // 404 can mean the checked route is missing. Never fall back to a
    // name-only mutation. A temporary conflict such as VISIT_DATA_BUSY can retry.
    return status === 404 || (status === 409 && result?.error_code === 'character_delete_target_changed');
}

async function rollbackAutoCreatedCatgirl(form, { only, except } = {}) {
    const pending = form?._temporaryCatgirls;
    if (!pending?.size) return;
    let changed = false;
    // 每一笔创建都有自己的 UID 和模型窗口。改名只会切断当前绑定，不丢弃旧回执。
    for (const receipt of [...pending].reverse()) {
        if (receipt === except || (only && receipt !== only) || receipt.deleting
                || receipt.saveUnconfirmed || receipt.targetUnavailable) continue;
        if (receipt.popup) observeTemporaryModelManager(form, receipt, receipt.popup);
        if (!pending.has(receipt)) continue;
        if (receipt.popup || receipt.embedded) {
            receipt.rollbackWhenClosed = true;
            continue;
        }
        const expected = catgirlDeleteIdentity({ character_uid: receipt.uid });
        if (!expected) continue;
        const { name } = receipt;
        receipt.deleting = true;
        try {
            const resp = await requestCatgirlDeletion(name, expected, 'rollback');
            const result = await resp.json().catch(() => null);
            if (isTemporaryCatgirlTargetUnavailable(resp.status, result)) receipt.targetUnavailable = true;
            if (!resp.ok || result?.success !== true) {
                console.warn('[角色面板] 回滚临时角色失败:', name, result?.error || resp.statusText);
                continue;
            }
            pending.delete(receipt);
            if (form._autoCreated === receipt) form._autoCreated = null;
            changed = true;
            if (typeof window.clearConversationLanguagePreference === 'function') {
                window.clearConversationLanguagePreference(name);
            }
            if (window._cardFaceNames) window._cardFaceNames.delete(name);
            if (window._cardMetas) delete window._cardMetas[name];
        } catch (e) {
            console.warn('[角色面板] 回滚临时角色请求失败:', name, e);
        } finally {
            receipt.deleting = false;
        }
    }
    if (changed && typeof loadCharacterCards === 'function') {
        loadCharacterCards().catch(e => console.warn('刷新角色列表失败:', e));
    }
}

function observeTemporaryModelManager(form, receipt, popup) {
    if (!receipt || receipt.popup !== popup) return;
    try {
        // 关闭可能早于下一次轮询。只查这一笔创建时打开的窗口，保存或归属不明都保留。
        const owner = popup._modelManagerCharacterName;
        if (popup._modelManagerHasSaved || (owner && owner !== receipt.name)) {
            form._temporaryCatgirls.delete(receipt);
        }
        if (popup.closed) receipt.popup = null;
    } catch (_) {
        form._temporaryCatgirls.delete(receipt);
        receipt.popup = null;
    }
}

async function closeCatgirlPanel() {
    const overlay = document.querySelector('.catgirl-panel-overlay');
    if (!overlay) return;
    if (overlay.dataset.closing === 'true') return;
    overlay.dataset.closing = 'true';

    // 详情面板被显式关闭：companion 是绑在「这一次卡片编辑会话」上的助手，会话结束就
    // 跟着收掉。关键安全点（Codex #3328901017）：打开/切换到「别的卡」必须先走到这里把
    // 当前面板关掉（openCatgirlPanel 顶部有 _catgirlPanelOpen 互斥 guard，开新面板前
    // 一定先 closeCatgirlPanel）。所以在这里直接 teardown+destroy companion，就从根上
    // 杜绝了「A 的聊天被 _companionEnsureLiveForm 的选择器回退误绑到下一张打开的卡 B、
    // 后续 action/autosave 改错卡」。合法的 in-place rebuild（改档案名字段后
    // saveCatgirlFromPanel 重建、新卡首存 popup 被拦走 rebuildSavedCatgirlPanel）都不经过
    // closeCatgirlPanel，companion 不受影响、照常跟随。
    if (window._cardCompanion) {
        _companionTeardown(window._cardCompanion);
        _companionDestroy(window._cardCompanion);
        window._cardCompanion = null;
    }

    if (overlay._tabIndicatorCleanup) {
        overlay._tabIndicatorCleanup();
        delete overlay._tabIndicatorCleanup;
    }

    const currentForm = overlay.querySelector('form');
    if (currentForm && currentForm._voiceSelectCleanup) {
        currentForm._voiceSelectCleanup();
        delete currentForm._voiceSelectCleanup;
    }
    if (currentForm && currentForm._languageSelectCleanup) {
        currentForm._languageSelectCleanup();
        delete currentForm._languageSelectCleanup;
    }
    if (currentForm && currentForm._localeChangeHandler) {
        window.removeEventListener('localechange', currentForm._localeChangeHandler);
        delete currentForm._localeChangeHandler;
    }
    if (currentForm && currentForm._conversationLanguageUpdateHandler) {
        window.removeEventListener('neko:conversation-language-changed', currentForm._conversationLanguageUpdateHandler);
        delete currentForm._conversationLanguageUpdateHandler;
    }
    if (currentForm && currentForm._characterPersonalityUpdateHandler) {
        window.removeEventListener('neko:character-personality-updated', currentForm._characterPersonalityUpdateHandler);
        delete currentForm._characterPersonalityUpdateHandler;
    }
    if (currentForm) {
        currentForm._cardPanelClosed = true;
        // 正在显式保存的表单由提交方在结束时收尾，避免提前删掉正在写入的角色。
        if (currentForm.dataset?.submitting !== 'true') await rollbackAutoCreatedCatgirl(currentForm);
    }

    // 取消所有预览加载：包括尚未完成的 Live2D/VRM/MMD 异步加载，避免清理后又把预览建回来
    if (typeof cancelWorkshopPreviewLoads === 'function') {
        cancelWorkshopPreviewLoads();
    } else if (typeof cancelPendingLive2DPreviewLoads === 'function') {
        cancelPendingLive2DPreviewLoads();
    }

    // 取消尚未触发的 Steam 标签页延迟初始化，避免在清理后又把预览建回来
    if (overlay._steamTabInitTimer) {
        clearTimeout(overlay._steamTabInitTimer);
        overlay._steamTabInitTimer = null;
    }

    // 清理模型预览资源（如果 Steam 标签页曾加载过）；清理完成后再执行收起动画
    try {
        const cleanupTasks = [];
        if (typeof disposeWorkshopVrm === 'function') cleanupTasks.push(disposeWorkshopVrm());
        if (typeof disposeWorkshopMmd === 'function') cleanupTasks.push(disposeWorkshopMmd());
        if (typeof destroyLive2DPreviewContext === 'function') cleanupTasks.push(destroyLive2DPreviewContext());
        await Promise.allSettled(cleanupTasks);
    } catch (e) {
        console.warn('[Panel] 清理预览资源时出错:', e);
    }

    const wrapper = overlay.querySelector('.catgirl-panel-wrapper');
    if (wrapper) {
        wrapper.classList.remove('phase-expand');
        wrapper.classList.add('phase-center');
    }

    await new Promise(resolve => setTimeout(resolve, 300));
    overlay.classList.remove('active');
    if (wrapper) wrapper.classList.remove('phase-center');
    await new Promise(resolve => setTimeout(resolve, 400));
    overlay.remove();
    _catgirlPanelOpen = false;
    if (typeof flushPendingCloudsaveCardRefresh === 'function') flushPendingCloudsaveCardRefresh();
}
window.closeCatgirlPanel = closeCatgirlPanel;

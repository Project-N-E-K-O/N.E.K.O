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
    renderCharaCardsView();
}
window.filterCharaCards = filterCharaCards;

// 渲染角色卡视图
function renderCharaCardsView() {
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
        renderCharaCardsGrid(container, cards, currentCatgirl, hiddenKeys);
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

async function _deleteCharaCardWithParticle(name, targetCardElement, triggerButton) {
    try {
        const deleted = await workshopDeleteCatgirl(name, { skipReload: true });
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

function appendPinnedCharacterWindowButton(container, name, listView) {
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
    button.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M13 5H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M15 3h6v6M21 3 10 14"/></svg>';
    if (!listView) {
        const caption = document.createElement('span');
        caption.textContent = label;
        button.appendChild(caption);
    }
    button.onclick = function (e) {
        e.stopPropagation();
        const query = new URLSearchParams({ lanlan_name: name, pin_role: '1' });
        window.open('/?' + query, '_blank', 'popup,noopener,noreferrer');
    };
    container.appendChild(button);
}

// 卡片视图渲染
function renderCharaCardsGrid(container, cards, currentCatgirl, hiddenKeys) {
    const grid = document.createElement('div');
    grid.className = 'chara-cards-grid';

    cards.forEach(card => {
        const name = card.originalName || card.name;
        const isCurrent = name === currentCatgirl;
        const isHidden = (hiddenKeys || []).includes(name);

        const item = document.createElement('div');
        item.className = 'chara-card-item nk-card' + (isCurrent ? ' active' : '') + (isHidden ? ' hidden-catgirl-card' : '');
        if (isHidden) item.style.opacity = '0.6';
        item.style.cursor = 'pointer';
        item.onclick = function (e) {
            if (e.target.closest('.card-action-btn') || e.target.closest('.card-hide-corner')) return;
            openCatgirlPanel(card, item);
        };

        // 左上角隐藏/显示按钮
        if (!isCurrent) {
            const cornerBtn = document.createElement('button');
            cornerBtn.className = 'card-hide-corner';
            cornerBtn.type = 'button';
            if (isHidden) {
                cornerBtn.title = window.t ? window.t('character.show') : '显示';
                cornerBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
                cornerBtn.onclick = function (e) {
                    e.stopPropagation();
                    workshopUnhideCatgirl(name);
                };
            } else {
                cornerBtn.title = window.t ? window.t('character.hideCatgirl') : '隐藏猫娘';
                cornerBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';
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
        const placeholderSpan = document.createElement('span');
        placeholderSpan.className = 'card-avatar-placeholder';
        const translatedNoCardImage = window.t && window.t('steam.noCardImage');
        placeholderSpan.textContent = translatedNoCardImage && translatedNoCardImage !== 'steam.noCardImage'
            ? translatedNoCardImage
            : '暂未设置卡面';
        avatar.appendChild(placeholderSpan);

        // 加载已有的卡面图片（仅在服务器侧确实存在时才请求，避免 404 噪声）
        if (window._cardFaceNames && window._cardFaceNames.has(name)) {
            const avatarImg = document.createElement('img');
            avatarImg.className = 'card-face-img';
            avatarImg.alt = name;
            avatarImg.onload = () => {
                if (avatarImg.naturalHeight * 3 >= 4 * avatarImg.naturalWidth) {
                    avatarImg.dataset.portrait = 'full';
                }
                placeholderSpan.style.display = 'none';
                avatar.insertBefore(avatarImg, placeholderSpan);
            };
            avatarImg.src = `/api/characters/catgirl/${encodeURIComponent(name)}/card-face?t=${Date.now()}`;
        }

        item.appendChild(avatar);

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

        // 操作按钮（紧凑行：主切换钮 + 退边图标删除钮）
        const actionsRow = document.createElement('div');
        actionsRow.className = 'card-actions-row';

        const switchBtn = document.createElement('button');
        switchBtn.type = 'button';
        switchBtn.className = 'card-action-btn switch-btn nk-btn nk-btn--tonal';
        switchBtn.title = window.t ? window.t('character.switchCard') : '切换角色';
        switchBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>'
            + '<span>' + (window.t ? window.t('character.switchCard') : '切换角色') + '</span>';
        switchBtn.disabled = isCurrent && !(typeof isCatgirlSwitchRetryable === 'function' && isCatgirlSwitchRetryable(name));
        switchBtn.onclick = function (e) {
            e.stopPropagation();
            workshopSwitchCatgirl(name);
        };
        actionsRow.appendChild(switchBtn);

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'card-action-btn delete-btn card-action-btn--icon nk-btn nk-btn--danger';
        const deleteCardLabel = window.t ? window.t('character.deleteCard') : '删除角色卡';
        deleteBtn.title = deleteCardLabel;
        deleteBtn.setAttribute('aria-label', deleteCardLabel);
        deleteBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
        deleteBtn.onclick = async function (e) {
            e.stopPropagation();
            if (deleteBtn.disabled) return;
            deleteBtn.disabled = true;
            const deleted = await _deleteCharaCardWithParticle(name, item, deleteBtn);
            if (!deleted) deleteBtn.disabled = false;
        };
        actionsRow.appendChild(deleteBtn);

        item.appendChild(actionsRow);
        appendPinnedCharacterWindowButton(item, name, false);
        grid.appendChild(item);
    });

    const hiddenArea = container.querySelector('#hidden-catgirl-area');
    container.querySelectorAll('.chara-cards-grid, .chara-cards-list, .empty-state').forEach(el => el.remove());
    if (hiddenArea) {
        container.insertBefore(grid, hiddenArea);
    } else {
        container.appendChild(grid);
    }
}

// 列表视图渲染
function renderCharaCardsList(container, cards, currentCatgirl, hiddenKeys) {
    const list = document.createElement('div');
    list.className = 'chara-cards-list';

    cards.forEach(card => {
        const name = card.originalName || card.name;
        const isCurrent = name === currentCatgirl;
        const isHidden = (hiddenKeys || []).includes(name);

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
        switchBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="17 1 21 5 17 9"/><path d="M3 11V9a4 4 0 0 1 4-4h14"/><polyline points="7 23 3 19 7 15"/><path d="M21 13v2a4 4 0 0 1-4 4H3"/></svg>'
            + '<span class="list-action-label">' + (window.t ? window.t('character.switchCard') : '切换该角色') + '</span>';
        switchBtn.disabled = isCurrent && !(typeof isCatgirlSwitchRetryable === 'function' && isCatgirlSwitchRetryable(name));
        switchBtn.onclick = function (e) {
            e.stopPropagation();
            workshopSwitchCatgirl(name);
        };
        actions.appendChild(switchBtn);
        appendPinnedCharacterWindowButton(actions, name, true);

        if (isHidden) {
            const unhideBtn = document.createElement('button');
            unhideBtn.type = 'button';
            unhideBtn.className = 'list-action-btn nk-btn nk-btn--secondary';
            unhideBtn.title = window.t ? window.t('character.show') : '显示';
            unhideBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>'
                + '<span class="list-action-label">' + (window.t ? window.t('character.show') : '显示') + '</span>';
            unhideBtn.onclick = function (e) {
                e.stopPropagation();
                workshopUnhideCatgirl(name);
            };
            actions.appendChild(unhideBtn);
        } else if (!isCurrent) {
            const hideBtn = document.createElement('button');
            hideBtn.type = 'button';
            hideBtn.className = 'list-action-btn nk-btn nk-btn--secondary';
            hideBtn.title = window.t ? window.t('character.hideCatgirl') : '隐藏猫娘';
            hideBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>'
                + '<span class="list-action-label">' + (window.t ? window.t('character.hideCatgirl') : '隐藏') + '</span>';
            hideBtn.onclick = function (e) {
                e.stopPropagation();
                workshopHideCatgirl(name);
            };
            actions.appendChild(hideBtn);
        }

        const deleteBtn = document.createElement('button');
        deleteBtn.type = 'button';
        deleteBtn.className = 'list-action-btn delete-btn nk-btn nk-btn--danger';
        deleteBtn.title = window.t ? window.t('character.deleteCard') : '删除角色卡';
        deleteBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>'
            + '<span class="list-action-label">' + (window.t ? window.t('character.deleteCard') : '删除角色卡') + '</span>';
        deleteBtn.onclick = async function (e) {
            e.stopPropagation();
            if (deleteBtn.disabled) return;
            deleteBtn.disabled = true;
            const deleted = await _deleteCharaCardWithParticle(name, item, deleteBtn);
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
    const imgPlaceholder = document.createElement('span');
    imgPlaceholder.className = 'card-avatar-placeholder';
    imgPlaceholder.dataset.i18n = 'steam.noCardImage';
    const translatedNoCardImage = window.t && window.t('steam.noCardImage');
    imgPlaceholder.textContent = translatedNoCardImage && translatedNoCardImage !== 'steam.noCardImage'
        ? translatedNoCardImage
        : '暂未设置卡面';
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
    if (name && window._cardFaceNames && window._cardFaceNames.has(name)) {
        const cardFaceUrl = `/api/characters/catgirl/${encodeURIComponent(name)}/card-face`;
        const img = document.createElement('img');
        img.className = 'card-face-img';
        img.alt = window.t ? window.t('steam.characterCardCover') : '角色卡面';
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
        exportBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>'
            + '<span data-i18n="character.exportCardOnly">' + (window.t ? window.t('character.exportCardOnly') : '导出角色卡') + '</span>';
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
        deleteBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
        deleteBtn.onclick = async function (e) {
            e.stopPropagation();
            // 不再用打开面板时快照的 isCurrentChara 拦截——workshopDeleteCatgirl 内部会用权威当前角色名做判断，
            // 这样跨窗口切换、用户取消、后端拒绝等情况都会被正确处理，且只有真正删除成功后才关面板，避免提前关掉丢未保存改动
            const deleted = await workshopDeleteCatgirl(name);
            if (deleted) {
                closeCatgirlPanel();
            }
        };
        actions.appendChild(deleteBtn);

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
    const settingsIcon = document.createElement('img');
    settingsIcon.src = '/static/icons/set_on.png';
    settingsIcon.className = 'panel-tab-icon';
    settingsIcon.alt = '';
    settingsTab.appendChild(settingsIcon);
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
        const steamIcon = document.createElement('img');
        steamIcon.src = '/static/icons/Steam_icon_logo.png';
        steamIcon.className = 'panel-tab-icon';
        steamIcon.alt = '';
        steamTab.appendChild(steamIcon);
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
    const closeBtnImg = document.createElement('img');
    closeBtnImg.src = '/static/icons/close_button.png';
    closeBtnImg.dataset.i18nAlt = 'common.close';
    closeBtnImg.alt = window.t ? window.t('common.close') : '关闭';
    closeBtnImg.draggable = false;
    closeBtn.appendChild(closeBtnImg);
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
                settingsIcon.src = publishing ? '/static/icons/set_off.png' : '/static/icons/set_on.png';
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

function buildCreatedCatgirlPanelActions(name) {
    const actions = document.createElement('div');
    actions.className = 'card-panel-actions';

    const exportBtn = document.createElement('button');
    exportBtn.type = 'button';
    exportBtn.className = 'card-panel-action-btn export-btn nk-btn nk-btn--secondary';
    exportBtn.dataset.i18nTitle = 'character.exportCardOnly';
    exportBtn.title = window.t ? window.t('character.exportCardOnly') : '导出角色卡';
    exportBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>'
        + '<span data-i18n="character.exportCardOnly">' + (window.t ? window.t('character.exportCardOnly') : '导出角色卡') + '</span>';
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
    deleteBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>'
        + '<span data-i18n="character.deleteCard">' + (window.t ? window.t('character.deleteCard') : '删除') + '</span>';
    deleteBtn.onclick = async function (e) {
        e.stopPropagation();
        const deleted = await workshopDeleteCatgirl(name);
        if (deleted) {
            closeCatgirlPanel();
        }
    };
    actions.appendChild(deleteBtn);

    return actions;
}

async function rollbackAutoCreatedCatgirl(form, targetName = '') {
    if (!form) return;
    const tempNames = Array.from(new Set(
        (targetName
            ? [targetName]
            : [form._autoCreatedName, form._autoCreatedDetachedName]
        ).filter(Boolean)
    ));
    if (!tempNames.length) return;
    const deletedNames = [];
    try {
        for (const tempName of tempNames) {
            const resp = await fetch('/api/characters/catgirl/' + encodeURIComponent(tempName), {
                method: 'DELETE'
            });
            if (!resp.ok) {
                const errData = await resp.json().catch(() => ({}));
                console.warn('[角色面板] 回滚临时角色失败:', tempName, errData.error || resp.statusText);
                continue;
            }
            deletedNames.push(tempName);
            if (typeof window.clearConversationLanguagePreference === 'function') {
                window.clearConversationLanguagePreference(tempName);
            }
            if (window._cardFaceNames) window._cardFaceNames.delete(tempName);
            if (window._cardMetas) delete window._cardMetas[tempName];
        }
        if (!deletedNames.length) return;
        if (deletedNames.includes(form._autoCreatedName)) {
            form._autoCreated = false;
            form._autoCreatedName = '';
        }
        if (deletedNames.includes(form._autoCreatedDetachedName)) {
            form._autoCreatedDetachedName = '';
        }
        if (!form._autoCreatedName && !form._autoCreatedDetachedName) {
            form._autoCreatedRollbackWhenDependentCloses = false;
            form._autoCreatedDependentPopupSaved = false;
        }
        if (typeof loadCharacterCards === 'function') {
            loadCharacterCards().catch(e => console.warn('刷新角色列表失败:', e));
        }
    } catch (e) {
        console.warn('[角色面板] 回滚临时角色请求失败:', tempNames.join(', '), e);
    }
}

function hasOpenAutoCreatedDependentPopup(form) {
    const popup = form && form._autoCreatedDependentPopup;
    return !!(popup && !popup.closed);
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
    // _autoCreatedDependentPopupSaved 由 500ms 轮询置位，存在 popup 已关到 timer 下次触发之间的窗口；
    // 同时直接读 popup._modelManagerHasSaved 兜底，避免误把刚保存好的临时角色回滚掉
    const dependentPopupForCheck = currentForm && currentForm._autoCreatedDependentPopup;
    const dependentSaved = !!(currentForm && (
        currentForm._autoCreatedDependentPopupSaved
        || (dependentPopupForCheck && dependentPopupForCheck._modelManagerHasSaved)
    ));
    if (!dependentSaved && hasOpenAutoCreatedDependentPopup(currentForm)) {
        currentForm._autoCreatedRollbackWhenDependentCloses = true;
    } else if (!dependentSaved) {
        await rollbackAutoCreatedCatgirl(currentForm);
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
}
window.closeCatgirlPanel = closeCatgirlPanel;

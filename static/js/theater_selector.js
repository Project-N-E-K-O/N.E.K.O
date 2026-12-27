/** Numeric v2 剧本选择页：只管理剧本、Session 入口和结束后的记忆询问。 */
(function () {
    'use strict';

    // 选择页不参与演绎推进；所有状态变化都提交给 Numeric v2 Runtime。
    var api = {
        stories: '/api/theater-numeric/stories',
        importStory: '/api/theater-numeric/packages/import',
        packages: '/api/theater-numeric/packages',
        start: '/api/theater-numeric/session/start',
        resume: '/api/theater-numeric/session/resume',
        end: '/api/theater-numeric/session/end',
        active: '/api/theater-numeric/session/active',
        archive: '/api/theater-numeric/session/archive',
        skipArchive: '/api/theater-numeric/session/archive/skip',
        memoryStories: '/api/theater-numeric/memory/stories',
        memoryArchives: '/api/theater-numeric/memory/archives',
        memoryArchive: '/api/theater-numeric/memory/archive',
        pinMemoryArchive: '/api/theater-numeric/memory/archive/pin',
        forgetMemory: '/api/theater-numeric/memory/forget',
        castState: '/api/theater-numeric/cast/state',
        castOptions: '/api/theater-numeric/cast/options',
    };
    // 选择页只消费共享传输协议；跨窗口目标和业务状态仍由本页独立管理。
    var transport = window.nekoTheaterTransport;
    if (!transport) throw new Error('numeric_theater_transport_unavailable');
    var MESSAGE_SCHEMA = transport.MESSAGE_SCHEMA;
    var createId = transport.createId;
    var requestJson = transport.requestJson;
    // pendingEnd 跨窗口保存结束回执，确保返回选剧页后才询问是否写入记忆。
    var state = { stories: [], storyId: '', characterId: '', session: null, sessionLoading: false, sessionStatusUnknown: false, archives: [], busy: false, channel: null, pendingEnd: null, memoryPromptActive: false, castEnabled: false, castCharacters: [], castCharacterId: '' };
    // 询问所有权令牌：释放后旧流程的档案恢复仍可继续，但不能清掉新剧本已取得的询问所有权。
    var memoryPromptOwnerToken = null;
    // 同一剧本在切换猫娘后仍保持相同 story_id，单独世代号用于拦截旧角色的迟到响应。
    var characterEpoch = 0;
    var modalResolve = null;
    var modalPersistent = false;
    var modalEscapeDisabled = false;
    var modalReturnFocus = null;
    var modalClosing = false;
    var modalCloseToken = 0;
    var modalQueue = [];
    var feedbackClearTimer = 0;
    // 只在新反馈文本真正发布时推进；清空提示不算发布了新反馈。
    var feedbackEpoch = 0;
    // 记录最近一次写入状态栏的状态键，用于确认档案读取错误是否仍拥有状态栏。
    var currentStatusKey = '';

    function prefersReducedMotion() {
        return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    }
    function waitControlFlash(node, maxMs) {
        if (!node || prefersReducedMotion()) return Promise.resolve();
        if (window.NekoUI && typeof window.NekoUI.waitFlash === 'function') {
            return window.NekoUI.waitFlash(node, maxMs ? { maxMs: maxMs } : undefined);
        }
        return Promise.resolve();
    }
    function waitDetailLeave(node) {
        if (!node || prefersReducedMotion()) return Promise.resolve();
        if (window.NekoUI && typeof window.NekoUI.waitTransition === 'function') {
            return window.NekoUI.waitTransition(node, { property: 'opacity' });
        }
        return Promise.resolve();
    }
    function waitModalCloseBeat() {
        if (prefersReducedMotion()) return Promise.resolve();
        var backdrop = $('theater-modal');
        if (backdrop && window.NekoUI && typeof window.NekoUI.waitTransition === 'function') {
            return window.NekoUI.waitTransition(backdrop, { property: 'opacity' });
        }
        return Promise.resolve();
    }

    function $(id) { return document.getElementById(id); }
    function t(key, fallback, options) {
        if (typeof window.t === 'function') {
            var value = window.t(key, options);
            if (typeof value === 'string' && value && value !== key) return value;
        }
        return fallback;
    }
    // 选角开关打开并选定角色后（#4548），列表、进度和档案请求都带上所选角色，响应里的 character_id 随之成为页面绑定的角色；未选定或关闭时不带该参数，沿用当前角色。
    function castQuery(separator) {
        return state.castCharacterId ? separator + 'character_id=' + encodeURIComponent(state.castCharacterId) : '';
    }
    function setStatus(key, fallback) {
        currentStatusKey = key;
        var node = $('theater-selector-status');
        node.textContent = t(key, fallback);
        node.setAttribute('aria-label', node.textContent);
        node.setAttribute('data-i18n', key);
        node.setAttribute('data-i18n-aria', key);
        syncStatusOverflow();
    }
    // The status chip is not a control: it only becomes focusable (and gets a hover tooltip)
    // while its text is cut off by the ellipsis, so keyboard and mouse users can read the full text.
    function syncStatusOverflow() {
        var node = $('theater-selector-status');
        if (!node || !node.classList.contains('theater-status')) return;
        var focused = document.activeElement === node;
        // While focused the chip may be expanded in place, so measurements no longer reflect truncation;
        // keep it focusable until blur re-runs this check (removing tabindex would drop focus).
        var truncated = focused ? node.hasAttribute('tabindex') : node.scrollWidth > node.clientWidth + 1;
        if (truncated) {
            node.setAttribute('tabindex', '0');
            node.setAttribute('title', node.textContent);
        } else {
            node.removeAttribute('tabindex');
            node.removeAttribute('title');
        }
    }
    function watchStatusOverflow() {
        var node = $('theater-selector-status');
        if (!node || !node.classList.contains('theater-status')) return;
        node.addEventListener('blur', syncStatusOverflow);
        // i18n rewrites the text through data-i18n without calling setStatus.
        if (typeof MutationObserver !== 'undefined') {
            new MutationObserver(syncStatusOverflow).observe(node, { childList: true, characterData: true, subtree: true });
        }
        if (typeof ResizeObserver !== 'undefined') {
            new ResizeObserver(syncStatusOverflow).observe(node);
        }
        window.addEventListener('resize', syncStatusOverflow);
        syncStatusOverflow();
    }
    // 和 setStatus 一样留下 data-i18n：剧本列表加载失败常早于语言包到位，之后由 updatePageTexts 重译。
    // 清空传 ''。
    function setFeedback(key, fallback, isError) {
        var node = $('theater-inline-feedback');
        if (!node) return;
        if (feedbackClearTimer) { window.clearTimeout(feedbackClearTimer); feedbackClearTimer = 0; }
        if (key) {
            feedbackEpoch += 1;
            node.dataset.tone = isError ? 'error' : 'info';
            node.textContent = t(key, fallback);
            node.setAttribute('data-i18n', key);
            node.hidden = false;
            return;
        }
        node.removeAttribute('data-i18n');
        if (node.hidden) {
            node.textContent = '';
            node.dataset.tone = 'info';
            return;
        }
        node.hidden = true;
        if (prefersReducedMotion()) {
            node.textContent = '';
            node.dataset.tone = 'info';
            return;
        }
        // 等双向收起过渡结束后再清空文本，避免文字先一步归零导致高度瞬塌。
        feedbackClearTimer = window.setTimeout(function () {
            feedbackClearTimer = 0;
            if (node.hidden) {
                node.textContent = '';
                node.dataset.tone = 'info';
            }
        }, 420);
    }
    function postMessage(message, preferOpener) {
        var payload = transport.createMessage('theater-selector', message);
        var sent = false;
        var opener = window.opener && !window.opener.closed ? window.opener : null;
        // 启动请求只投递给打开选剧页的本体；没有 opener 的独立页面才退回共享频道发现本体。
        if (preferOpener === true && opener) {
            try { opener.postMessage(payload, window.location.origin); return true; } catch (_) {}
        }
        if (state.channel) {
            try { state.channel.postMessage(payload); sent = true; } catch (_) {}
        }
        if (opener) {
            try { opener.postMessage(payload, window.location.origin); sent = true; } catch (_) {}
        }
        return sent;
    }
    var pendingEndSelection = null;
    var pendingUnknownSessionSelection = null;
    // 名册重试成功后的列表重载会推进角色世代：结束时请求若已在途，其响应与 theater:external-end
    // 都会被当成过期丢掉，本体也就收不到结束通知。忙碌期间先记下，解除后再按确认绑定重载。
    var pendingCastRetryStoriesReload = null;
    function selectPendingEnd(receipt) {
        if (state.pendingEnd !== receipt) return;
        selectStory(String(receipt.story_id)).catch(function () {
            setStatus('theater.failed', '出错了');
            setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
        });
    }
    // 忙碌期间被拦下的两条进度读取（结束通知、未知会话状态）在解除忙碌后接续。
    // 名册重试的延后重载会先作废角色视图，接续必须等它落地，否则结束通知会被那次作废静默清掉。
    function drainDeferredSelections() {
        if (pendingEndSelection) {
            var deferredEndReceipt = pendingEndSelection;
            pendingEndSelection = null;
            // 延后重载已清掉 state.pendingEnd：这份通知仍属于当前确认绑定，接续前按新世代放回，
            // 否则 selectPendingEnd 会因对象不匹配早退、保存/跳过询问被静默吞掉。期间来了更新的通知时不覆盖。
            if (!state.pendingEnd) state.pendingEnd = deferredEndReceipt;
            selectPendingEnd(deferredEndReceipt);
        }
        if (pendingUnknownSessionSelection) {
            var pendingSelection = pendingUnknownSessionSelection;
            pendingUnknownSessionSelection = null;
            if (
                pendingSelection.characterEpoch === characterEpoch
                && pendingSelection.storyId === state.storyId
                && pendingSelection.castCharacterId === String(state.castCharacterId || '')
                && state.sessionStatusUnknown
                && !((selectedStory() || {}).memory_only)
            ) {
                selectStory(pendingSelection.storyId).catch(function () {
                    setStatus('theater.failed', '出错了');
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                });
            }
        }
    }
    function setBusy(busy, options) {
        state.busy = busy;
        ['theater-market-btn', 'theater-import-btn', 'theater-empty-import-btn', 'theater-start-btn', 'theater-continue-btn', 'theater-end-btn', 'theater-delete-btn', 'theater-forget-memory-btn', 'theater-cast-toggle', 'theater-cast-select'].forEach(function (id) {
            var node = $(id);
            if (node) node.disabled = busy;
        });
        syncArchiveActionAvailability();
        renderActions();
        if (!busy && pendingCastRetryStoriesReload) {
            var pendingCastRetryReload = pendingCastRetryStoriesReload;
            pendingCastRetryStoriesReload = null;
            // 先于下面两条待处理的进度读取重载：重载会推进角色世代，后发的读取才能落在新世代上。
            // 两条读取改到重载落地后接续：重载会作废角色视图并清掉 state.pendingEnd，
            // 结束通知若先处理就会在这次作废里被静默吞掉。
            reloadStoriesForCharacter(
                pendingCastRetryReload.manualSelectionEpoch,
                true,
                pendingCastRetryReload.keepSession === true
            ).catch(function () {
                setStatus('theater.failed', '出错了');
                setFeedback('theater.storyListFailed', '剧本列表加载失败，请重新加载。', true);
            }).then(function () {
                if (state.busy) return;
                drainDeferredSelections();
                if (!(options && options.deferPendingPrompt)) promptPendingMemoryIfReady();
            });
            return;
        }
        if (!busy) drainDeferredSelections();
        // 解除忙碌后补处理此前因忙碌而未能发起的归档询问（如删除确认框取消，或选角读取在确认框期间落地）。
        // 开演/续演失败路径必须跳过这里，交由先以 /session/active 回读事实的 reverifyAndPromptPendingMemory() 处理。
        if (!busy && !(options && options.deferPendingPrompt)) promptPendingMemoryIfReady();
    }
    function selectedStory() {
        return state.stories.find(function (story) { return String(story.story_id || '') === state.storyId; }) || null;
    }
    function sessionKind() {
        if (!state.session) return 'new';
        if (state.session.status !== 'ended') return 'active';
        return state.session.ended_reason === 'user_exit' ? 'paused' : 'ended';
    }
    function selectedSessionMatches(storyId, sessionId) {
        return state.storyId === storyId
            && state.session
            && String(state.session.session_id || '') === sessionId;
    }
    // 调用方先核对角色/剧本作用域，再采用服务端确认的 Session 结果；成功后解除“会话状态未知”锁定。
    function adoptConfirmedSession(session) {
        state.session = session;
        state.sessionStatusUnknown = false;
    }
    // 玩家主动退出的记录允许继续或重新开始；剧情自然结局只能重新开始。
    // 选角开关与登台角色下拉：开关状态只来自服务端，下拉只列可登台的已安装角色。
    function renderCast() {
        var toggle = $('theater-cast-toggle');
        var select = $('theater-cast-select');
        var error = $('theater-cast-error');
        var retry = $('theater-cast-retry-btn');
        if (!toggle || !select) return;
        // 舞台上正在演一场、进度仍在读取，或当前剧本还有服务端确认过的结束回执待处理时，改选登台角色会让回执按新绑定去查而丢失，
        // 因此控件只在空闲且进度已确认时可用。其他剧本留下的回执只属于那个剧本，不能锁住当前剧本的选角控件；
        // 跨窗口通知带来的候选回执尚未经 /session/active 确认，同样不锁控件；选择剧本时只读取并核对，不会用候选内容改写服务端回执。
        // 选角名册只决定下拉候选：名册读取失败时只停用下拉（无法确认候选），
        // 不阻断开关和原有的开演/继续/遗忘入口。
        var currentPendingEnd = Boolean(state.pendingEnd)
            && state.pendingEnd.candidate !== true
            && !pendingReceiptOwnedByOtherCast(state.pendingEnd)
            && String(state.pendingEnd.story_id || '') === String(state.storyId || '');
        var locked = Boolean(state.busy)
            || !castOptionsLoaded
            || !bindingReady()
            || Boolean(state.sessionLoading)
            || Boolean(state.sessionStatusUnknown)
            || currentPendingEnd
            || Boolean(state.session && state.session.status !== 'ended');
        var interactionLocked = Boolean(state.busy)
            || Boolean(state.sessionLoading)
            || Boolean(state.sessionStatusUnknown)
            || currentPendingEnd
            || Boolean(state.session && state.session.status !== 'ended');
        // 正常加载/重载期间开关仍跟随绑定锁定；但剧本列表读取失败时，关闭选角开关不能依赖
        // 绑定恢复，否则玩家会被锁在无法重试也无法退回当前角色的状态。打开或改选仍须绑定就绪。
        var toggleLocked = interactionLocked
            || !castOptionsLoaded
            || (!bindingReady() && (!state.castEnabled || !storiesReadFailed));
        var rosterUnavailable = Boolean(state.castEnabled) && (!castRosterLoaded || castRosterReadFailed);
        toggle.disabled = toggleLocked;
        select.disabled = locked || rosterUnavailable;
        // 重试只重读列表，不依赖绑定是否就绪：导入后列表刷新失败时，已发布的绑定可能仍然有效。
        var storyRetryAvailable = storiesReadFailed;
        var showCastRetry = castOptionsReadFailed || storyRetryAvailable;
        if (error) error.hidden = !showCastRetry;
        var errorText = $('theater-cast-error-text');
        if (errorText && showCastRetry) {
            var errorKey = castOptionsReadFailed ? 'theater.castOptionsLoadFailed' : 'theater.storyListFailedRetry';
            var errorFallback = castOptionsReadFailed
                ? '登台角色设置读取失败，请重试。'
                : '剧本列表加载失败，请重试。';
            errorText.setAttribute('data-i18n', errorKey);
            errorText.textContent = t(errorKey, errorFallback);
        }
        if (retry) {
            retry.hidden = !showCastRetry;
            retry.disabled = Boolean(state.busy) || castOptionsRetryInFlight || storiesRetryBlocksDetailCommit();
        }
        toggle.checked = Boolean(state.castEnabled);
        select.hidden = !state.castEnabled;
        if (!state.castEnabled) {
            select.value = '';
            return;
        }
        select.textContent = '';
        var follow = document.createElement('option');
        follow.value = '';
        follow.textContent = t('theater.castFollowCurrent', '跟随当前角色');
        select.appendChild(follow);
        state.castCharacters.forEach(function (character) {
            var option = document.createElement('option');
            option.value = String(character.character_id || '');
            option.textContent = String(character.name || character.character_id || '');
            select.appendChild(option);
        });
        // 名册读取失败时仍如实显示已确认的特定登台角色，不能把“跟随当前角色”错显成当前绑定。
        var boundCastId = String(state.castCharacterId || '');
        var hasBoundOption = state.castCharacters.some(function (character) {
            return String(character.character_id || '') === boundCastId;
        });
        if (rosterUnavailable && boundCastId && !hasBoundOption) {
            var boundOption = document.createElement('option');
            boundOption.value = boundCastId;
            boundOption.textContent = t('theater.castLabel', '登台角色');
            select.appendChild(boundOption);
        }
        select.value = state.castCharacterId;
    }
    // 读取世代：保存开始和结束时递增，此前或期间发出的读取结果一律作废，
    // 避免晚于用户提交返回的旧读取把开关改回旧值。
    var castOptionsEpoch = 0;
    // 读取序号：并发的两次读取（例如首次加载与 catgirl_switched 各一次）只有最后发出的一次生效，
    // 先发出、后返回的那次不得把新角色的结果改回旧值。
    var castOptionsReadSeq = 0;
    // 已提交的读取序号：后发的读取失败时不算数，先发那次的有效结果仍然可以采用。
    var castOptionsAppliedSeq = 0;
    // 保存进行中发起的读取同样作废：它们可能在写入落盘前完成，带回来的仍是旧值。
    var castSaveInFlight = false;
    // 保存结果待核实时独立于弹窗保留：弹窗被角色切换收起也不能中止核对，切换后要在新世代先核对确认绑定再重载。
    var castSaveVerification = null;
    var castCharacterReloadDeferred = false;
    // 保存期间有读取被作废（例如同时在另一处切了角色）：哪怕选项早已落到页面，保存收尾也要再读一次，
    // 否则下拉框仍列着切换前的角色，新的当前角色要刷新页面才能选。
    var castOptionsRereadPending = false;
    // 开关状态已由服务端确认（只读配置）；依赖页面绑定的操作只等这个确认与列表绑定，不等候选名册。
    var castOptionsLoaded = false;
    // 开关状态读取已明确失败（且当前没有新的读取在途）：只有这种确认不可读的状态才允许使用当前角色兜底，
    // 读取尚未完成时仍须锁定绑定操作。
    var castStateReadFailed = false;
    // 候选名册是否已按当前开关/角色读取成功；开关关闭时不需要名册。
    var castRosterLoaded = false;
    var castRosterReadFailed = false;
    // 开关状态读取失败（尚未确认绑定）、候选名册读取失败或剧本列表读取失败时显示页内重试。
    var castOptionsReadFailed = false;
    // 只有服务端明确返回 500 numeric_cast_state_unavailable 才证明开关配置不可读；
    // 断线、其他状态码或无效响应不能用来假定当前角色路径仍然安全。
    var castStateUnreadableConfirmed = false;
    var castOptionsRetryInFlight = false;
    var storiesReadFailed = false;
    var storiesRetryInFlight = false;
    var storiesRetryOwner = null;
    var storiesRetryCharacterEpoch = 0;
    // 重试当前对应的列表世代；null 表示还在准备请求。只有角色世代未变且仍是当前列表请求时，
    // 重试才仍可能提交当前详情并清掉会话，才需要阻止开始/继续/结束入口。
    var storiesRetryListEpoch = null;
    function storiesRetryBlocksDetailCommit() {
        if (!storiesRetryInFlight) return false;
        if (storiesRetryCharacterEpoch !== characterEpoch) return false;
        return storiesRetryListEpoch === null || storiesRetryListEpoch === memoryListEpoch;
    }
    // 还没返回的读取数：保存开始时它们都带的是保存前的值，无论早晚返回，保存收尾都要再读一次。
    var castOptionsReadsInFlight = 0;
    // 列表按哪一版登台角色提交过（null 表示尚未提交）；空列表也算提交过。
    var storiesPublishedCastId = null;
    // 最近一次成功列表是否获服务端独立确认走当前角色路径；选角配置不可读时用它恢复当前角色操作。
    var currentCharacterPathConfirmed = false;
    // 仍在途的列表请求各自按哪一版绑定发出，用于保存完成后作废乐观绑定请求。
    // 每个在途请求保存独立条目，角色切换时整批失效，旧请求晚归也不能清除新请求的记录。
    var storiesInFlightRequests = [];
    function isCurrentStoriesRequest(entry) {
        return entry.characterEpoch === characterEpoch && entry.listEpoch === memoryListEpoch;
    }
    function hasStoriesRequestInFlightForCurrentEpoch() {
        return storiesInFlightRequests.some(isCurrentStoriesRequest);
    }
    function storiesNeedReloadForConfirmedCharacter() {
        var confirmedId = String(state.castCharacterId || '');
        if (storiesPublishedCastId !== null && String(storiesPublishedCastId) !== confirmedId) return true;
        // 只让仍有资格提交结果的请求阻止绑定就绪；已被更新列表取代的旧请求返回后会被世代检查丢弃，
        // 不能继续把开始/选角控件锁住。
        return storiesInFlightRequests.some(function (entry) {
            return isCurrentStoriesRequest(entry) && String(entry.castId || '') !== confirmedId;
        });
    }
    // 依赖页面绑定的操作（开演、继续、改选角、收藏/遗忘记忆）必须等开关状态确认落地，
    // 且列表/进度已经按同一个确认绑定提交后才可用。候选名册只决定下拉选项，不参与这里的判定。
    function bindingReady() {
        return (
            castOptionsLoaded
            || (castStateReadFailed && castStateUnreadableConfirmed && !castOptionsRetryInFlight && currentCharacterPathConfirmed === true)
        )
            && Boolean(state.characterId)
            && storiesPublishedCastId !== null
            && String(storiesPublishedCastId) === String(state.castCharacterId || '')
            && !storiesNeedReloadForConfirmedCharacter();
    }
    // 绑定恢复可用后，补处理此前因绑定未确认而被拦下的结束回执。
    function promptPendingMemoryIfReady() {
        if (
            bindingReady()
            && !state.busy
            && state.pendingEnd
            && String(state.pendingEnd.story_id || '') === String(state.storyId || '')
        ) {
            maybePromptMemory().catch(function () {
                setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
            });
        }
    }
    // 返回结构区分状态确认（含绑定是否变化）与失败/作废；读取失败时保留重试入口，不清除未确认的页面绑定。
    async function loadCastOptions() {
        castOptionsReadSeq += 1;
        var readSeq = castOptionsReadSeq;
        var requestEpoch = castOptionsEpoch;
        // 角色世代：切换角色后，切换之前发出的读取不得再改写页面绑定。
        var requestCharacterEpoch = characterEpoch;
        // 新的读取在途时先撤销旧的“明确不可读”确认，读取完成前不得用当前角色兜底放行绑定操作。
        var hadCastStateReadFailure = castStateReadFailed;
        castStateReadFailed = false;
        castStateUnreadableConfirmed = false;
        if (hadCastStateReadFailure) renderActions();
        // 保存期间发出的读取一定会被作废（保存开始和结束各递增一次保存世代），无论它早于还是晚于
        // 保存收尾返回，保存收尾都得按服务端再读一次；在发起时就记下，晚返回的那次才不会被漏掉。
        if (castSaveInFlight) castOptionsRereadPending = true;
        castOptionsReadsInFlight += 1;
        function staleOutcome() {
            if (castSaveInFlight) castOptionsRereadPending = true;
            return { ok: false, stale: true, bindingChanged: false };
        }
        function staleDuringRead() {
            return castSaveInFlight || requestEpoch !== castOptionsEpoch || requestCharacterEpoch !== characterEpoch;
        }
        function applyCastResult(enabled, characterId, characters, rosterReady, rosterFailed) {
            castOptionsAppliedSeq = readSeq;
            castStateReadFailed = false;
            castStateUnreadableConfirmed = false;
            // 落地的结果是在当前角色世代、当前保存世代发出的，列表已经是最新，不必再补读。
            castOptionsRereadPending = false;
            castOptionsReadFailed = rosterFailed;
            // 服务端已把不再可登台的记忆角色归为未选定，这里直接采用。
            var rememberedId = String(characterId || '');
            var bindingChanged = state.castEnabled !== enabled || rememberedId !== state.castCharacterId;
            state.castEnabled = enabled;
            state.castCharacters = characters;
            state.castCharacterId = rememberedId;
            castOptionsLoaded = true;
            castRosterLoaded = rosterReady;
            castRosterReadFailed = rosterFailed;
            renderActions();
            // 绑定刚确认时补发此前因绑定未就绪而保留的归档询问。
            promptPendingMemoryIfReady();
            return { ok: true, bindingChanged: bindingChanged, rosterReady: rosterReady, rosterFailed: rosterFailed };
        }
        try {
            // 第一步只读取开关配置，不碰角色名册：关闭时直接走当前角色基线，不发起候选名册读取。
            var switchResult;
            try { switchResult = await requestJson(api.castState); } catch (_) { switchResult = { ok: false }; }
            if (staleDuringRead()) return staleOutcome();
            if (!switchResult || !switchResult.ok || typeof switchResult.enabled !== 'boolean') {
                if (readSeq < castOptionsAppliedSeq) return { ok: false, stale: true, bindingChanged: false };
                // 保存打开选角后的补读即使开关状态此前已确认过（castOptionsLoaded 为 true），
                // 只要候选名册尚未加载，也必须保留已确认绑定并显示错误与重试入口。
                if (!castOptionsLoaded || (state.castEnabled && !castRosterLoaded)) {
                    castOptionsReadFailed = true;
                    if (!castOptionsLoaded) {
                        castStateReadFailed = true;
                        castStateUnreadableConfirmed = Boolean(
                            switchResult
                            && switchResult.ok === false
                            && switchResult._status === 500
                            && switchResult.reason === 'numeric_cast_state_unavailable'
                        );
                    }
                    renderActions();
                }
                // 明确失败且服务端已确认当前角色路径时，bindingReady() 会恢复；此时补处理此前被拦下的回执。
                promptPendingMemoryIfReady();
                return { ok: false, stale: false, bindingChanged: false };
            }
            if (!switchResult.enabled) {
                if (readSeq < castOptionsAppliedSeq) return { ok: false, stale: true, bindingChanged: false };
                return applyCastResult(false, '', [], false, false);
            }
            if (readSeq < castOptionsAppliedSeq) return { ok: false, stale: true, bindingChanged: false };
            // 第二步仅在开关打开时读取候选名册；名册失败只灰掉选角下拉，开关状态仍可确认绑定。
            var rosterResult;
            try { rosterResult = await requestJson(api.castOptions); } catch (_) { rosterResult = { ok: false }; }
            if (staleDuringRead()) return staleOutcome();
            if (readSeq < castOptionsAppliedSeq) return { ok: false, stale: true, bindingChanged: false };
            if (!rosterResult || !rosterResult.ok || typeof rosterResult.enabled !== 'boolean' || !Array.isArray(rosterResult.characters)) {
                var stateCharacterId = typeof switchResult.character_id === 'string' ? switchResult.character_id : '';
                return applyCastResult(true, stateCharacterId, [], false, true);
            }
            return applyCastResult(
                rosterResult.enabled,
                rosterResult.character_id,
                rosterResult.enabled ? rosterResult.characters : [],
                rosterResult.enabled,
                false
            );
        } finally {
            castOptionsReadsInFlight -= 1;
        }
    }
    async function retryLoadCastOptions() {
        if (castOptionsRetryInFlight) return;
        castOptionsRetryInFlight = true;
        var retryManualSelectionEpoch = manualSelectionEpoch;
        renderCast();
        var outcome;
        try {
            outcome = await loadCastOptions();
        } finally {
            castOptionsRetryInFlight = false;
        }
        if (!outcome || !outcome.ok) {
            renderActions();
            // 手动重试在途时 bindingReady() 不会走失败兜底；退出重试后若兜底已恢复，需补处理此前被拦下的回执。
            promptPendingMemoryIfReady();
            return;
        }
        // 角色切换会作废视图（state.characterId 清空）并自己发一次读取；若那次读取在本页重试之后才发出却被判过期，
        // 视图就没人接手：绑定未变、列表未按确认绑定提交，开演/选角入口会一直停用。没有在途列表接手时由这次重试重载。
        var reloadForInvalidatedView = !state.characterId && !hasStoriesRequestInFlightForCurrentEpoch();
        // 只有绑定变了、视图已作废、或列表仍停在别的登台角色上时才作废旧视图；绑定未变、只是上次列表读取失败时
        // 按同一角色重读列表即可，保留已确认的会话与详情，名册再次失败也不会丢原会话。
        var reloadNeedsNewView = outcome.bindingChanged || reloadForInvalidatedView || storiesNeedReloadForConfirmedCharacter();
        if (reloadNeedsNewView || storiesReadFailed) {
            if (state.busy) {
                // 结束请求可能已在途：此刻重载会把结束响应与 theater:external-end 一起丢掉。记为待办，
                // 等忙碌解除后再按确认绑定重载；名册重试失败时仍保留原会话。
                pendingCastRetryStoriesReload = {
                    manualSelectionEpoch: retryManualSelectionEpoch,
                    keepSession: !reloadNeedsNewView
                };
                return;
            }
            await reloadStoriesForCharacter(retryManualSelectionEpoch, true, !reloadNeedsNewView);
            return;
        }
        // 设置重读成功但绑定未变时，冲突后仍未知的会话状态需要重新读取当前剧本进度才能解锁。
        if (state.sessionStatusUnknown && state.storyId && !((selectedStory() || {}).memory_only)) {
            if (state.busy) {
                // 另一个操作仍占用忙碌状态时 selectStory 会被拦下；先记下仍匹配的角色和剧本，解除忙碌后再补读。
                pendingUnknownSessionSelection = {
                    storyId: state.storyId,
                    characterEpoch: characterEpoch,
                    castCharacterId: String(state.castCharacterId || '')
                };
            } else {
                await selectStory(state.storyId);
            }
            return;
        }
        renderActions();
    }
    function castSaveOutcomeMatches(enabled, characterId) {
        return state.castEnabled === enabled
            && String(state.castCharacterId || '') === String(characterId || '');
    }
    // 保存结果不明且补读无法确认时，保持忙碌并反复提供重试核对；核对成功前不恢复依赖绑定的操作。
    // 只有与本次提交值一致的读取才能结束核对：角色锁后的旧设置读取不能把仍在落盘的保存判成失败。
    async function verifyCastSaveOutcomeAfterReadFailure(submittedEnabled, submittedCharacterId, initialCharacterEpoch) {
        var verification = { enabled: submittedEnabled, characterId: submittedCharacterId };
        castSaveVerification = verification;
        try {
            // 传入首次核对发出时的角色世代：若读取因期间切角色而作废，先在新世代自动补读一次再决定是否弹重试框。
            var epochAtLastWait = typeof initialCharacterEpoch === 'number' ? initialCharacterEpoch : characterEpoch;
            while (true) {
                if (epochAtLastWait !== characterEpoch) {
                    // 角色切换或弹窗被外部收起时，待核实状态不依赖弹窗；在新世代先补读一次。
                    // 弹窗已收起时不要锁隐藏弹窗的按钮，否则下次打开会残留停用状态。
                    if (!$('theater-modal').hidden) setModalBusy(true);
                    var switchedAppliedBefore = castOptionsAppliedSeq;
                    var switchedReadEpoch = characterEpoch;
                    await loadCastOptions();
                    if (
                        castOptionsAppliedSeq !== switchedAppliedBefore
                        && castSaveOutcomeMatches(submittedEnabled, submittedCharacterId)
                    ) {
                        if (modalPersistent && !$('theater-modal').hidden) hideModal();
                        return true;
                    }
                    epochAtLastWait = switchedReadEpoch;
                    continue;
                }
                setModalBusy(false);
                var waitEpoch = characterEpoch;
                var retry = await showModal({
                    title: t('theater.castSaveOutcomeUnknownTitle', '无法确认登台角色设置'),
                    body: t('theater.castSaveOutcomeUnknown', '暂时无法确认登台角色设置是否已保存，请重试核对。'),
                    cancelLabel: t('theater.castSaveExitAndReload', '退出核对并重新读取'),
                    confirmLabel: t('theater.memoryCheckRetry', '重试核对'),
                    persistent: true,
                    escapeDisabled: true
                });
                if (characterEpoch !== waitEpoch) {
                    epochAtLastWait = waitEpoch;
                    continue;
                }
                if (retry === false) {
                    // The submitted value may never be reachable (lost POST, or the chosen
                    // character became the current one so GET announces an empty choice).
                    // Exit verification only after one successful server read, then reload the
                    // page binding from that confirmed value instead of keeping busy forever.
                    setModalBusy(true);
                    $('theater-modal-body').textContent = t('theater.castSaveChecking', '正在核对登台角色设置...');
                    var exitAppliedBefore = castOptionsAppliedSeq;
                    var exitReadEpoch = characterEpoch;
                    await loadCastOptions();
                    if (characterEpoch !== exitReadEpoch) {
                        epochAtLastWait = exitReadEpoch;
                        continue;
                    }
                    if (castOptionsAppliedSeq !== exitAppliedBefore) {
                        if (modalPersistent && !$('theater-modal').hidden) hideModal();
                        return 'reloaded';
                    }
                    epochAtLastWait = exitReadEpoch;
                    continue;
                }
                if (!retry) continue;
                setModalBusy(true);
                $('theater-modal-body').textContent = t('theater.castSaveChecking', '正在核对登台角色设置...');
                var appliedBefore = castOptionsAppliedSeq;
                var readEpoch = characterEpoch;
                await loadCastOptions();
                if (
                    castOptionsAppliedSeq !== appliedBefore
                    && castSaveOutcomeMatches(submittedEnabled, submittedCharacterId)
                ) {
                    if (modalPersistent && !$('theater-modal').hidden) hideModal();
                    return true;
                }
                epochAtLastWait = readEpoch;
            }
        } finally {
            if (castSaveVerification === verification) castSaveVerification = null;
        }
    }
    // 先按用户操作更新界面，保存失败或结果不明时再核对服务端；按服务端确认的绑定与已加载列表重载。
    async function saveCastOptions(enabled, characterId) {
        if (state.busy || state.sessionLoading || state.sessionStatusUnknown || !castOptionsLoaded) return;
        var closingCast = enabled !== true;
        if (!closingCast && !bindingReady()) return;
        var previousEnabled = state.castEnabled;
        var previousCharacterId = state.castCharacterId;
        // 本次提交的固定值：等待响应期间界面状态可能被其他读取改写，核对不能用可变状态。
        var submittedEnabled = enabled === true;
        var submittedCharacterId = submittedEnabled ? String(characterId || '') : '';
        state.castEnabled = submittedEnabled;
        state.castCharacterId = submittedCharacterId;
        renderCast();
        castOptionsEpoch += 1;
        castSaveInFlight = true;
        castCharacterReloadDeferred = false;
        // 保存开始时还挂着的读取带回来的都是保存前的值，它们可能晚于保存收尾才返回，
        // 那时作废分支里的「保存中」条件已不成立，只能在这里先记下补读需求。
        if (castOptionsReadsInFlight > 0) castOptionsRereadPending = true;
        setBusy(true); setFeedback('');
        // 只有服务端明确确认提交值、明确拒绝，或响应无法判断三种结果；无法判断时不能先回退，
        // 否则玩家会看到旧值，可能据此再次操作，而服务端其实已经保存了新值。
        var outcome = 'uncertain';
        try {
            var result = await requestJson(api.castOptions, { method: 'POST', body: {
                enabled: submittedEnabled,
                character_id: submittedCharacterId
            } });
            if (result && result.ok === false) outcome = 'rejected';
            else if (result && result.ok === true && result.enabled === submittedEnabled
                && String(result.character_id || '') === submittedCharacterId) outcome = 'confirmed';
        } catch (_) {
            outcome = 'uncertain';
        }
        // 保存期间发出的读取也可能早于这次写入，同样作废。
        castOptionsEpoch += 1;
        castSaveInFlight = false;
        var failed = false;
        // 失败提示按核对结果选键：翻译已加载时 t() 会忽略 fallback，
        // 只用失败键会把「已重新读取服务端设置」说成「保存失败」。
        var failureKey = 'theater.castOptionsSaveFailed';
        var failureFallback = '登台角色设置保存失败，请重试。';
        var bindingRestored = (submittedEnabled ? submittedCharacterId : '') !== (previousEnabled ? previousCharacterId : '');
        try {
            if (outcome === 'uncertain') {
                // 保存请求结果不明：保持忙碌并补读一次设置。只有服务端读到的值与本次提交一致
                // 才算确认；不一致可能是写入仍在等待角色锁，继续核对而不是提示保存失败。
                // 首次补读前就标记待核实，避免期间切角色时按尚未确认的乐观绑定先请求列表。
                var pendingVerification = { enabled: submittedEnabled, characterId: submittedCharacterId };
                castSaveVerification = pendingVerification;
                try {
                    var appliedBefore = castOptionsAppliedSeq;
                    var verificationCharacterEpoch = characterEpoch;
                    await loadCastOptions();
                    var verified = castOptionsAppliedSeq !== appliedBefore
                        && castSaveOutcomeMatches(submittedEnabled, submittedCharacterId);
                    if (!verified) {
                        // 补读失败或读到的仍是旧值：不恢复旧控件、不按乐观绑定读取，保留“结果未确认”直到核对成功，
                        // 或由玩家明确退出核对并按服务端刚读回的有效设置重载。
                        verified = await verifyCastSaveOutcomeAfterReadFailure(
                            submittedEnabled,
                            submittedCharacterId,
                            verificationCharacterEpoch
                        );
                        if (!verified) return;
                        if (verified === 'reloaded') bindingRestored = true;
                    }
                    failed = state.castEnabled !== submittedEnabled
                        || String(state.castCharacterId || '') !== submittedCharacterId;
                    if (failed && verified === 'reloaded') {
                        failureKey = 'theater.castSaveOutcomeReset';
                        failureFallback = '登台角色设置未确认，已重新读取服务端设置。';
                    }
                } finally {
                    if (castSaveVerification === pendingVerification) castSaveVerification = null;
                }
            } else {
                if (outcome === 'rejected') {
                    failed = true;
                    state.castEnabled = previousEnabled;
                    state.castCharacterId = previousCharacterId;
                    renderCast();
                } else {
                    // 服务端已确认：把提交值写回页面，保存期间被作废的读取不会留下旧值。
                    state.castEnabled = submittedEnabled;
                    state.castCharacterId = submittedCharacterId;
                    if (!submittedEnabled) {
                        // 关闭后候选列表不再有意义；下次打开必须重新读取当前角色对应的名册。
                        state.castCharacters = [];
                        castRosterLoaded = false;
                        castRosterReadFailed = false;
                        castOptionsReadFailed = false;
                        castStateReadFailed = false;
                        castStateUnreadableConfirmed = false;
                    }
                    renderCast();
                }
            }
            // 保存/核对后的重载依据是服务端确认的绑定与页面已加载或仍在途的列表绑定；
            // 即使下拉回退到原角色，只要列表或进度曾按乐观绑定发出，就必须作废并按确认角色重读。
            // 核对期间角色切换被暂缓的重载也要在确认后补上，确保先核对再按确认绑定重载。
            var reloadForDeferredCharacter = castCharacterReloadDeferred;
            castCharacterReloadDeferred = false;
            // 保存期间当前角色被切换、视图已作废时 state.characterId 为空；没有在途列表接手就必须在这里重读，
            // 否则选角设置补读只恢复绑定配置、列表仍属于旧视图，开始与选角入口会一直因绑定未就绪而锁住。
            var reloadForInvalidatedView = !state.characterId && !hasStoriesRequestInFlightForCurrentEpoch();
            // 重载期间控件保持停用，避免用尚未更新的页面绑定开始演绎。
            if (reloadForDeferredCharacter || reloadForInvalidatedView || bindingRestored || storiesNeedReloadForConfirmedCharacter() || storiesReadFailed) {
                await reloadStoriesForCharacter();
            }
            // 首次状态读取若在保存期间作废，或保存期间有读取被丢弃（例如同时在别处切了角色），
            // 这里再读一次，否则下拉框没有已安装角色可选，或仍列着切换前的角色；刚打开开关时
            // 也必须读取当前角色对应的候选名册。
            // 补读带回的可能是服务端记住的另一个角色：绑定变了或仍有旧绑定请求就按确认角色再重载一次。
            var reread = !castOptionsLoaded
                || castOptionsRereadPending
                || (submittedEnabled && !castRosterLoaded && !castRosterReadFailed);
            castOptionsRereadPending = false;
            if (reread) {
                var rereadOutcome = await loadCastOptions();
                if ((rereadOutcome.ok && rereadOutcome.bindingChanged) || storiesNeedReloadForConfirmedCharacter()) await reloadStoriesForCharacter();
            }
        } finally {
            castCharacterReloadDeferred = false;
            // 重载会清空反馈，失败提示必须在重载之后才显示，否则用户只看得到选择回退。
            if (failed) setFeedback(failureKey, failureFallback, true);
            setBusy(false);
        }
    }
    function syncArchiveActionAvailability() {
        document.querySelectorAll('[data-theater-pin-session], [data-theater-view-session]').forEach(function (node) {
            node.disabled = state.busy || !bindingReady();
        });
    }
    function renderActions() {
        var kind = sessionKind();
        var memoryOnly = !!(selectedStory() || {}).memory_only;
        var loadingSession = Boolean(state.sessionLoading && !memoryOnly);
        var startButton = $('theater-start-btn');
        var startKey = (!loadingSession && state.session) ? 'theater.restartSession' : 'theater.start';
        startButton.textContent = (!loadingSession && state.session)
            ? t(startKey, '重新开始')
            : t(startKey, '开始');
        startButton.setAttribute('data-i18n', startKey);
        startButton.disabled = loadingSession || memoryOnly || state.busy || storiesRetryBlocksDetailCommit() || !bindingReady() || !state.storyId || kind === 'active';
        var continueButton = $('theater-continue-btn');
        continueButton.disabled = loadingSession || state.busy || storiesRetryBlocksDetailCommit() || !bindingReady() || (state.session && state.session.continuation_allowed === false) || (kind !== 'active' && kind !== 'paused');
        var endButton = $('theater-end-btn');
        endButton.hidden = loadingSession || kind !== 'active';
        endButton.disabled = loadingSession || state.busy || storiesRetryBlocksDetailCommit() || kind !== 'active';
        var deleteButton = $('theater-delete-btn');
        deleteButton.disabled = memoryOnly || state.busy || !state.storyId;
        var forgetButton = $('theater-forget-memory-btn');
        if (forgetButton) forgetButton.disabled = state.busy || !bindingReady() || !state.storyId;
        var continueBlocked = !loadingSession && Boolean(state.session && state.session.continuation_allowed === false);
        var startIsPrimary = !loadingSession && (kind === 'new' || kind === 'ended');
        var continueIsPrimary = !loadingSession && (kind === 'active' || kind === 'paused') && !continueBlocked;
        var endIsPrimaryRecovery = !loadingSession && kind === 'active' && continueBlocked;
        startButton.classList.toggle('is-current-primary', startIsPrimary);
        startButton.classList.toggle('nk-btn--primary', startIsPrimary);
        startButton.classList.toggle('nk-btn--secondary', !startIsPrimary);
        continueButton.classList.toggle('is-current-primary', continueIsPrimary);
        continueButton.classList.toggle('nk-btn--primary', continueIsPrimary);
        continueButton.classList.toggle('nk-btn--secondary', !continueIsPrimary);
        endButton.classList.toggle('is-current-primary', endIsPrimaryRecovery);
        endButton.classList.add('nk-btn--secondary');
        endButton.classList.remove('nk-btn--danger');
        // Keep the active primary CTA leftmost in both DOM/Tab order and visual layout.
        var actionsBar = startButton.parentElement;
        if (actionsBar && actionsBar.classList) {
            actionsBar.classList.toggle('is-session-loading', loadingSession);
        }
        if (actionsBar && typeof actionsBar.setAttribute === 'function') {
            actionsBar.setAttribute('aria-busy', loadingSession ? 'true' : 'false');
        }
        if (actionsBar && typeof actionsBar.insertBefore === 'function' && deleteButton && deleteButton.parentElement === actionsBar) {
            var desired = endIsPrimaryRecovery
                ? [endButton, continueButton, startButton]
                : continueIsPrimary
                    ? (kind === 'active' ? [continueButton, endButton, startButton] : [continueButton, startButton, endButton])
                    : [startButton, continueButton, endButton];
            var currentLead = Array.prototype.filter.call(actionsBar.children, function (el) {
                return el === startButton || el === continueButton || el === endButton;
            });
            var orderChanged = desired.some(function (el, idx) { return currentLead[idx] !== el; });
            if (orderChanged) {
                var activeEl = document.activeElement;
                var restoreFocus = (activeEl === startButton || activeEl === continueButton || activeEl === endButton)
                    ? activeEl
                    : null;
                desired.forEach(function (el) { actionsBar.insertBefore(el, deleteButton); });
                if (restoreFocus && !restoreFocus.disabled && !restoreFocus.hidden && typeof restoreFocus.focus === 'function') {
                    restoreFocus.focus();
                }
            }
        }
        $('theater-session-hint').textContent = memoryOnly
            ? t('theater.deletedStoryMemoryHint', '剧本已删除，可查看保留的记忆摘要或选择忘记。重新导入剧本后才能演绎。')
            : loadingSession
            ? t('theater.loadingSession', '正在读取演绎进度...')
            : state.session && state.session.continuation_allowed === false
            ? t('theater.sessionHintPackageChanged', '剧本已更新，旧进度无法继续；结束旧演绎后可以重新开始。')
            : kind === 'active'
            ? t('theater.sessionHintActive', '演绎正在进行，点击“继续”返回演绎。')
            : kind === 'paused'
                ? t('theater.sessionHintPausedRestart', '上次演绎已退出，可以继续原进度或重新开始。')
            : kind === 'ended'
                ? t('theater.sessionHintEndedRestart', '本次演绎已结束，点击“重新开始”创建新的演绎。')
                : t('theater.sessionHintNew', '点击“开始”创建本次演绎。');
        var badge = $('theater-session-badge');
        badge.hidden = loadingSession;
        badge.textContent = loadingSession ? '' : memoryOnly ? t('theater.deletedStoryMemory', '已删除 · 记忆管理') : kind === 'active'
            ? t('theater.running', '演出中')
            : kind === 'paused'
                ? t('theater.paused', '已退出')
            : kind === 'ended'
                ? t('theater.ended', '已结束')
                : t('theater.notStarted', '尚未开始');
        // 选角控件的可用性取决于忙碌、进行中的会话与待处理的结束回执，跟着动作条一起刷新，
        // 免得回执清掉之后控件还停在停用状态。
        renderCast();
        syncArchiveActionAvailability();
    }
    var lastAnimatedStoryId = '';
    function renderStories(flashStoryId) {
        var list = $('theater-story-list');
        $('theater-empty-state').hidden = state.stories.length > 0;
        list.hidden = state.stories.length === 0;
        var existing = Array.prototype.slice.call(list.children);
        var canReuse = existing.length === state.stories.length && existing.every(function (node, idx) {
            return node.dataset && node.dataset.storyId === String(state.stories[idx].story_id || '');
        });
        if (canReuse) {
            existing.forEach(function (button, idx) {
                var story = state.stories[idx];
                var sid = String(story.story_id || '');
                var isSelected = sid === state.storyId;
                var wasSelected = button.getAttribute('aria-selected') === 'true';
                button.setAttribute('aria-selected', String(isSelected));
                var title = typeof button.querySelector === 'function' ? button.querySelector('strong') : (button.children && button.children[0]);
                var meta = typeof button.querySelector === 'function' ? button.querySelector('span') : (button.children && button.children[1]);
                if (title) title.textContent = String(story.title || story.story_id || '');
                if (meta) meta.textContent = story.memory_only ? t('theater.deletedStoryMemory', '已删除 · 记忆管理') : [story.author, story.language].filter(Boolean).join(' · ');
                if (isSelected && !wasSelected && flashStoryId && sid === flashStoryId && window.NekoUI && typeof window.NekoUI.flash === 'function') {
                    window.NekoUI.flash(button);
                }
            });
            return;
        }
        list.textContent = '';
        state.stories.forEach(function (story, storyIndex) {
            var button = document.createElement('button');
            button.type = 'button';
            button.className = 'theater-story-card';
            button.setAttribute('role', 'option');
            button.setAttribute('aria-selected', String(String(story.story_id) === state.storyId));
            button.dataset.storyId = String(story.story_id || '');
            var title = document.createElement('strong');
            title.textContent = String(story.title || story.story_id || '');
            var meta = document.createElement('span');
            meta.textContent = story.memory_only ? t('theater.deletedStoryMemory', '已删除 · 记忆管理') : [story.author, story.language].filter(Boolean).join(' · ');
            button.append(title, meta);
            button.addEventListener('click', function () {
                selectStory(button.dataset.storyId).catch(function () {
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                });
            });
            button.addEventListener('keydown', function (event) {
                if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
                event.preventDefault();
                var offset = event.key === 'ArrowDown' ? 1 : -1;
                var next = list.children[(storyIndex + offset + state.stories.length) % state.stories.length];
                if (next) {
                    next.focus();
                    selectStory(next.dataset.storyId).catch(function () {
                        setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                    });
                }
            });
            list.appendChild(button);
        });
    }
    function setDetailLeaving(detailEl, leaving) {
        if (!detailEl) return;
        if (detailEl.classList) {
            if (leaving) detailEl.classList.remove('is-switching');
            detailEl.classList.toggle('is-leaving', Boolean(leaving));
        }
        detailEl.inert = Boolean(leaving);
    }
    function renderDetail(animateSwitch) {
        var story = selectedStory();
        $('theater-detail-placeholder').hidden = !!story;
        var detailEl = $('theater-detail-content');
        detailEl.hidden = !story;
        if (!story) {
            setDetailLeaving(detailEl, false);
            detailTransitionEpoch = 0;
            pendingLocaleDetailRender = false;
            lastAnimatedStoryId = '';
            // Even without a selected script the action buttons and cast controls must
            // follow the latest binding readiness and character list.
            renderActions();
            return;
        }
        var currentId = String(story.story_id || '');
        if (animateSwitch && currentId && currentId !== lastAnimatedStoryId && detailEl && detailEl.classList) {
            detailEl.classList.remove('is-switching');
            void detailEl.offsetWidth;
            detailEl.classList.add('is-switching');
        }
        lastAnimatedStoryId = currentId;
        var intro = story.display_intro || {};
        $('theater-detail-title').textContent = String(story.title || story.story_id || '');
        $('theater-detail-meta').textContent = story.memory_only ? t('theater.deletedStoryMemory', '已删除 · 记忆管理') : [story.author, story.language, 'rev.' + story.revision].filter(Boolean).join(' · ');
        document.querySelectorAll('.theater-intro-background, .theater-role-grid').forEach(function (node) { node.hidden = !!story.memory_only; });
        var memoryHeading = document.querySelector('.theater-memory-heading h2');
        var memoryHeadingKey = story.memory_only ? 'memory.summary' : 'theater.savedPerformances';
        memoryHeading.setAttribute('data-i18n', memoryHeadingKey);
        memoryHeading.textContent = t(memoryHeadingKey, story.memory_only ? '摘要' : '已保存的演绎');
        document.querySelector('.theater-memory-heading p').hidden = !!story.memory_only;
        $('theater-detail-background').textContent = String(intro.background || '');
        $('theater-detail-player').textContent = String(intro.player_identity || '');
        $('theater-detail-catgirl').textContent = String(intro.catgirl_identity || '');
        renderMemoryArchives();
        renderActions();
    }
    function renderMemoryArchives() {
        var list = $('theater-memory-list');
        var empty = $('theater-memory-empty');
        if (!list || !empty) return;
        list.textContent = '';
        var summaries = (selectedStory() || {}).memory_summaries || [];
        empty.hidden = state.archives.length > 0 || summaries.length > 0;
        summaries.forEach(function (summary) {
            var row = document.createElement('p');
            row.textContent = String(summary);
            list.appendChild(row);
        });
        state.archives.forEach(function (archive, index) {
            var row = document.createElement('div');
            row.className = 'theater-memory-row';
            var copy = document.createElement('div');
            var title = document.createElement('strong');
            title.textContent = String(archive.ending_title || (archive.episode_status === 'completed'
                ? t('theater.completedPerformance', '已完成的演绎')
                : t('theater.pausedPerformance', '暂停的演绎')));
            var meta = document.createElement('span');
            meta.textContent = t('theater.performanceRecordMeta', '记录 {{index}} · revision {{revision}}', {
                index: state.archives.length - index,
                revision: Number(archive.revision || 0)
            });
            copy.append(title, meta);
            var pin = document.createElement('button');
            pin.type = 'button';
            pin.className = 'theater-memory-pin nk-btn nk-btn--tonal nk-btn--sm';
            pin.dataset.theaterPinSession = String(archive.session_id || '');
            pin.textContent = archive.pinned
                ? t('theater.unpinPerformance', '取消收藏')
                : t('theater.pinPerformance', '收藏');
            pin.disabled = state.busy || !bindingReady();
            pin.addEventListener('click', function () { toggleArchivePin(archive); });
            var view = document.createElement('button');
            view.type = 'button';
            view.className = 'theater-memory-view nk-btn nk-btn--secondary nk-btn--sm';
            view.dataset.theaterViewSession = String(archive.session_id || '');
            view.textContent = t('theater.viewPerformance', '查看');
            view.disabled = state.busy || !bindingReady();
            view.addEventListener('click', function () { viewMemoryArchive(archive); });
            var actions = document.createElement('div');
            actions.className = 'theater-memory-actions';
            actions.append(view, pin);
            row.append(copy, actions);
            list.appendChild(row);
        });
    }
    function formatMemoryArchive(archive) {
        var lines = [];
        var opening = archive && archive.opening && typeof archive.opening === 'object' ? archive.opening : {};
        var playerName = String(archive.player_name || '你');
        var catgirlName = String(archive.catgirl_name || 'Neko');
        function formatStoredPerformance(entry, attributeLegacy) {
            var storedParts = Array.isArray(entry && entry.parts) ? entry.parts : [];
            var renderedParts = storedParts.map(function (part) {
                if (!part || typeof part !== 'object') return '';
                var text = String(part.text || '').trim();
                if (!text) return '';
                // 场景旁白保持无署名；猫娘动作和对白才归到角色名下。
                return part.kind === 'action' || part.kind === 'dialogue'
                    ? catgirlName + '：' + text
                    : text;
            }).filter(Boolean);
            if (renderedParts.length) return renderedParts;
            var legacyPerformance = String(entry && entry.performance || '').trim();
            if (!legacyPerformance) return [];
            return [attributeLegacy ? catgirlName + '：' + legacyPerformance : legacyPerformance];
        }
        var openingLines = formatStoredPerformance(opening, false);
        if (openingLines.length) {
            lines.push(t('theater.performanceArchiveOpening', '开场') + '\n' + openingLines.join('\n'));
        }
        var turns = Array.isArray(archive.turns) ? archive.turns : [];
        turns.forEach(function (turn, index) {
            var parts = [t('theater.performanceArchiveTurn', '第 {{index}} 回合', { index: index + 1 })];
            var playerInput = String(turn && turn.player_input || '').trim();
            if (playerInput) parts.push(playerName + '：' + playerInput);
            formatStoredPerformance(turn, true).forEach(function (line) { parts.push(line); });
            lines.push(parts.join('\n'));
        });
        var ending = archive && archive.ending && typeof archive.ending === 'object' ? archive.ending : {};
        // 旧归档仍保留作者摘要数据；查看时只显示结局标题，收束以完整演出记录为准。
        var endingText = String(ending.title || '').trim();
        if (endingText) lines.push(t('theater.completedPerformance', '已完成的演绎') + '\n' + endingText);
        return lines.join('\n\n');
    }
    async function viewMemoryArchive(summary) {
        if (state.busy || !bindingReady() || !summary || !summary.session_id) return;
        var viewStoryId = state.storyId;
        var viewSessionId = String(summary.session_id);
        var viewCharacterEpoch = characterEpoch;
        setBusy(true); setFeedback('');
        try {
            var result = await requestJson(
                api.memoryArchive
                + '?story_id=' + encodeURIComponent(viewStoryId)
                + '&session_id=' + encodeURIComponent(viewSessionId)
                + castQuery('&')
            );
            if (state.storyId !== viewStoryId || viewCharacterEpoch !== characterEpoch) return;
            if (!result.ok || !result.archive) throw new Error('archive_load_failed');
            var archive = result.archive;
            await showModal({
                title: String(archive.story_title || summary.story_title || t('theater.performanceArchiveTitle', '演绎记录')),
                body: formatMemoryArchive(archive),
                cancelLabel: '',
                confirmLabel: t('common.close', '关闭'),
                singleAction: true,
                transcript: true
            });
        } catch (_) {
            if (state.storyId === viewStoryId && viewCharacterEpoch === characterEpoch) {
                setFeedback('theater.performanceArchiveLoadFailed', '演绎记录读取失败，请重试。', true);
            }
        } finally { setBusy(false); }
    }
    var memoryArchivesRequestEpoch = 0;
    var storyArchiveScopeEpoch = 0;
    // 每次 /session/active 或开演/续演/结束成功采用服务端会话时推进，用于取消旧后台流程的过时核对提示。
    var sessionReconfirmationEpoch = 0;
    var lastMemoryArchivesRequest = null;
    // 选剧读取确认旧会话已替换/不存在时清除的旧回执会在对象上打标；若旧回执核对仍在途，
    // 用它区分“被选剧清理”与“被其他流程改写”，让核对流程仍能静默收尾并交接档案刷新。
    // 使用回执自身标记而非单个全局引用，避免后续其他剧本的回执清除覆盖记录。
    // selectStory 的首次详情档案读取失败会留下可清除的档案列表错误；之后的补读或收藏刷新成功时，
    // 只在错误仍对应当前详情、进度状态已确认且反馈未被其他消息替换时清除，不误清进度读取错误。
    var archiveListError = null;
    function loadMemoryArchives(storyId, expectedCharacterEpoch, requestSource) {
        var loadCharacterEpoch = expectedCharacterEpoch === undefined
            ? characterEpoch
            : expectedCharacterEpoch;
        var archiveScopeEpoch = storyArchiveScopeEpoch;
        var archiveRequestEpoch = ++memoryArchivesRequestEpoch;
        var requestRecord = {
            storyId: storyId,
            characterEpoch: loadCharacterEpoch,
            archiveScopeEpoch: archiveScopeEpoch,
            requestEpoch: archiveRequestEpoch,
            failed: false,
            source: requestSource || 'selection'
        };
        lastMemoryArchivesRequest = requestRecord;
        var loadPromise = (async function () {
            var result;
            try {
                result = await requestJson(api.memoryArchives + '?story_id=' + encodeURIComponent(storyId) + castQuery('&'));
            } catch (error) {
                if (
                    archiveRequestEpoch !== memoryArchivesRequestEpoch
                    || archiveScopeEpoch !== storyArchiveScopeEpoch
                    || state.storyId !== storyId
                    || loadCharacterEpoch !== characterEpoch
                ) return false;
                requestRecord.failed = true;
                throw error;
            }
            if (
                archiveRequestEpoch !== memoryArchivesRequestEpoch
                || archiveScopeEpoch !== storyArchiveScopeEpoch
                || state.storyId !== storyId
                || loadCharacterEpoch !== characterEpoch
            ) return false;
            // 后端读取失败不能伪装成空归档；交给调用方显示可重试反馈。
            if (!result.ok || !Array.isArray(result.archives)) {
                requestRecord.failed = true;
                throw new Error('archive_list_load_failed');
            }
            state.archives = result.archives;
            var detailEl = $('theater-detail-content');
            if (!detailEl || !detailEl.classList || !detailEl.classList.contains('is-leaving')) {
                renderMemoryArchives();
            }
            if (archiveListError && archiveListError.storyId === storyId
                && !state.sessionStatusUnknown
                && archiveListError.characterEpoch === loadCharacterEpoch
                && archiveListError.archiveScopeEpoch === archiveScopeEpoch
                && archiveListError.feedbackEpoch === feedbackEpoch
                && state.storyId === storyId
                && loadCharacterEpoch === characterEpoch) {
                var archiveErrorOwnsStatus = archiveListError.statusKey === currentStatusKey;
                archiveListError = null;
                setFeedback('');
                // 开演/续演准备等流程可能已接管状态栏；只有档案错误仍拥有状态栏时才恢复“就绪”。
                if (archiveErrorOwnsStatus) setStatus('theater.ready', '就绪');
            }
            return true;
        })();
        requestRecord.promise = loadPromise;
        return loadPromise;
    }
    function showArchiveListLoadError() {
        // 进度状态仍未知时，进度错误是阻塞主因；档案列表错误不得覆盖它或解除未知状态锁。
        if (state.sessionStatusUnknown) return;
        setStatus('theater.failed', '出错了');
        setFeedback('theater.memoryArchivesLoadFailed', '档案列表读取失败，请重试。', true);
        archiveListError = {
            storyId: state.storyId,
            characterEpoch: characterEpoch,
            archiveScopeEpoch: storyArchiveScopeEpoch,
            feedbackEpoch: feedbackEpoch,
            statusKey: currentStatusKey
        };
    }
    function syncStoryUrl(storyId) {
        var url = new URL(window.location.href);
        if (url.searchParams.get('story_id') !== storyId) {
            url.searchParams.set('story_id', storyId);
            window.history.replaceState(null, '', url.toString());
        }
    }
    var storySelectionEpoch = 0;
    var manualSelectionEpoch = 0;
    var pendingStorySelection = null;
    var detailTransitionEpoch = 0;
    var pendingLocaleDetailRender = false;
    function clearPendingStorySelection(selection) {
        if (pendingStorySelection === selection) {
            pendingStorySelection = null;
        }
    }
    function pendingReceiptFromActive(active, storyId, fallbackArchiveRequestId) {
        if (!active || active.ok !== true || !active.session || active.session.status !== 'ended' || !active.end_receipt_id) return null;
        var status = active.archive_status;
        if (status !== 'pending' && status !== 'writing' && !(status === 'written' && active.archive_public_pending === true)) return null;
        var activeRevision = active.end_receipt_revision != null ? active.end_receipt_revision : active.session.revision;
        return {
            story_id: storyId,
            session_id: active.session.session_id,
            character_id: String(active.session.character_id || ''),
            revision: activeRevision,
            end_receipt_id: active.end_receipt_id,
            archive_request_id: active.archive_request_id || fallbackArchiveRequestId || '',
            public_pending: status === 'written' && active.archive_public_pending === true,
            archive_status: status,
            verify_only: status === 'writing'
        };
    }
    // 结束回执属于「结束这场演绎的角色」，不是页面当前的选角：选角被别的窗口改到 C 后，按 C 读
    // /active 只会得到「没有会话」。回执里带着它自己的 character_id，按它回读一次再决定，否则页面会把
    // B 的待处理回执当成已结算丢掉，玩家再也看不到保存/跳过，已确认的演绎也没人发布。
    // 选角关闭或「跟随当前角色」时 state.castCharacterId 是空串，页面确认的实际角色是 state.characterId
    // （列表按它发布）；不能因此把当前角色自己的回执判成别人的，否则保存/跳过询问与补发都不会出现。
    function confirmedCastCharacterId() {
        return String(state.castCharacterId || state.characterId || '');
    }
    function pendingReceiptOwnedByOtherCast(receipt) {
        var own = String((receipt && receipt.character_id) || '');
        return Boolean(own && own !== confirmedCastCharacterId());
    }
    // 「当前角色自己的待处理回执」：别的角色留下的回执仍持久化在服务端，切回原角色时由 /session/active 照常
    // 恢复，不能让它挡住市场入口或关窗；否则页面停在另一个角色上时市场按钮永久失效。
    function hasOwnPendingEnd() {
        return Boolean(state.pendingEnd && !pendingReceiptOwnedByOtherCast(state.pendingEnd));
    }
    // 返回回执（仍待处理，已按它自己的角色刷新）/ null（确认已结算或会话不存在）/ 'keep'（读不到，保留现状）/
    // undefined（不适用，调用方沿用原判定）。
    async function reverifyPendingReceiptForItsCast(receipt, expectedCharacterEpoch, expectedStoryId) {
        var own = String((receipt && receipt.character_id) || '');
        if (!own || own === confirmedCastCharacterId()) return undefined;
        var active;
        try {
            active = await requestJson(
                api.active + '?story_id=' + encodeURIComponent(expectedStoryId)
                + '&character_id=' + encodeURIComponent(own)
            );
        } catch (_) {
            return 'keep';
        }
        if (expectedCharacterEpoch !== characterEpoch || state.storyId !== expectedStoryId) return 'keep';
        // 404 或明确「没有会话」才算结算；选角关闭/不可登台（409）或服务端 5xx 只是读不到这个角色，
        // 不能拿它清掉别的角色的本地回执。
        if (active._status === 404) return null;
        if (!active.session) return active.ok === true ? null : 'keep';
        var reverified = pendingReceiptFromActive(active, expectedStoryId, receipt.archive_request_id);
        if (!reverified) return null;
        reverified.character_id = own;
        return reverified;
    }
    function canPromptPendingMemory(expectedCharacterEpoch, expectedStoryId, expectedSessionId) {
        var receipt = state.pendingEnd;
        if (!receipt || receipt.candidate === true || state.busy || state.memoryPromptActive) return false;
        if (expectedCharacterEpoch !== characterEpoch || state.storyId !== expectedStoryId) return false;
        if (String(receipt.story_id || '') !== expectedStoryId) return false;
        if (!state.session || state.session.status !== 'ended') return false;
        if (expectedSessionId && String(state.session.session_id || '') !== expectedSessionId) return false;
        return String(state.session.session_id || '') === String(receipt.session_id || '');
    }
    // 启动/续演请求异常中断时，服务端可能已提交新会话并删除旧回执；弹出持久归档框前先以 /active 回读服务端事实。
    var pendingMemoryReverify = null;
    async function reverifyAndPromptPendingMemory(expectedCharacterEpoch, expectedStoryId, expectedSessionId, expectedSelectionEpoch) {
        if (
            expectedSelectionEpoch !== storySelectionEpoch
            || !canPromptPendingMemory(expectedCharacterEpoch, expectedStoryId, expectedSessionId)
        ) return;
        if (
            pendingMemoryReverify
            && pendingMemoryReverify.characterEpoch === expectedCharacterEpoch
            && pendingMemoryReverify.storyId === expectedStoryId
            && pendingMemoryReverify.sessionId === expectedSessionId
            && pendingMemoryReverify.selectionEpoch === expectedSelectionEpoch
        ) {
            return pendingMemoryReverify.promise;
        }
        var run = (async function () {
            var active;
            try {
                active = await requestJson(api.active + '?story_id=' + encodeURIComponent(expectedStoryId) + castQuery('&'));
            } catch (_) {
                return;
            }
            if (
                expectedCharacterEpoch !== characterEpoch
                || state.storyId !== expectedStoryId
                || expectedSelectionEpoch !== storySelectionEpoch
                || state.busy
                || state.memoryPromptActive
            ) return;
            if (!active.ok && active._status !== 404) return;
            if (active._status === 404 || !active.session) {
                // 回执可能结束在另一个角色下：按当前绑定读 /active 只会得到「没有会话」，
                // 不能据此丢弃它，否则页面不会提供保存/跳过，也没人再发布这场已确认的演绎。
                if (pendingReceiptOwnedByOtherCast(state.pendingEnd)) {
                    var foreignPendingEnd = state.pendingEnd;
                    var foreignReceipt = await reverifyPendingReceiptForItsCast(foreignPendingEnd, expectedCharacterEpoch, expectedStoryId);
                    if (
                        expectedCharacterEpoch !== characterEpoch
                        || expectedSelectionEpoch !== storySelectionEpoch
                        || state.storyId !== expectedStoryId
                        || state.pendingEnd !== foreignPendingEnd
                    ) {
                        renderActions();
                        return;
                    }
                    // 当前绑定确实没有这个剧本的会话：确认世代未变后再清掉页面上残留的旧会话视图，
                    // 否则 await 期间切过角色就会把新角色的会话视图一起抹掉。
                    adoptConfirmedSession(null);
                    if (foreignReceipt && foreignReceipt !== 'keep') {
                        state.pendingEnd = foreignReceipt;
                    } else if (foreignReceipt === null) {
                        state.pendingEnd = null;
                    }
                    renderActions();
                    return;
                }
                adoptConfirmedSession(null);
                if (state.pendingEnd && String(state.pendingEnd.story_id || '') === expectedStoryId) {
                    state.pendingEnd = null;
                }
                renderActions();
                return;
            }
            adoptConfirmedSession(active.session);
            var existingArchiveRequestId = (
                state.pendingEnd
                && state.pendingEnd.end_receipt_id === active.end_receipt_id
                && state.pendingEnd.archive_request_id
            ) ? state.pendingEnd.archive_request_id : '';
            var reverifiedReceipt = pendingReceiptFromActive(active, expectedStoryId, existingArchiveRequestId);
            if (reverifiedReceipt) {
                state.pendingEnd = reverifiedReceipt;
            } else if (
                state.pendingEnd
                && String(state.pendingEnd.story_id || '') === expectedStoryId
                // 属于别的角色的回执不是这次 /active 的结论：留着等它自己的角色复核，别在这里丢掉。
                && !pendingReceiptOwnedByOtherCast(state.pendingEnd)
            ) {
                state.pendingEnd = null;
            }
            renderActions();
            if (
                expectedSelectionEpoch === storySelectionEpoch
                && canPromptPendingMemory(expectedCharacterEpoch, expectedStoryId, expectedSessionId)
            ) {
                await maybePromptMemory();
            }
        })();
        var entry = {
            characterEpoch: expectedCharacterEpoch,
            storyId: expectedStoryId,
            sessionId: expectedSessionId,
            selectionEpoch: expectedSelectionEpoch,
            promise: run
        };
        pendingMemoryReverify = entry;
        try {
            return await run;
        } finally {
            if (pendingMemoryReverify === entry) pendingMemoryReverify = null;
        }
    }
    function finishDetailTransition(epoch, rendered) {
        if (detailTransitionEpoch !== epoch) return;
        detailTransitionEpoch = 0;
        if (rendered) {
            pendingLocaleDetailRender = false;
        } else if (pendingLocaleDetailRender) {
            pendingLocaleDetailRender = false;
            renderDetail(false);
        }
    }
    async function selectStory(storyId, forceWhileBusy) {
        if ((state.busy && forceWhileBusy !== true) || !storyId) return;
        // 将手动选择与请求去重分开记录：点击正在初始化加载的回退剧本时，即使复用在途请求也要阻止后续记忆列表改切目标。
        if (forceWhileBusy !== true) {
            manualSelectionEpoch += 1;
        }
        var currentEndReceiptId = state.pendingEnd ? state.pendingEnd.end_receipt_id : null;
        if (
            forceWhileBusy !== true
            && pendingStorySelection
            && pendingStorySelection.storyId === storyId
            && pendingStorySelection.characterEpoch === characterEpoch
            && pendingStorySelection.endReceiptId === currentEndReceiptId
        ) {
            return pendingStorySelection.promise;
        }
        var selectionEpoch = ++storySelectionEpoch;
        var selectionArchiveScopeEpoch = ++storyArchiveScopeEpoch;
        memoryArchivesRequestEpoch += 1;
        var selectionCharacterEpoch = characterEpoch;
        var run = (async function () {
            var detailEl = $('theater-detail-content');
            var storyChanged = Boolean(state.storyId && state.storyId !== storyId);
            var shouldTransition = storyChanged && detailEl && !detailEl.hidden;
            var detailRendered = false;
            state.storyId = storyId;
            setFeedback('');
            archiveListError = null;
            renderStories(storyChanged ? storyId : '');
            var leaveDone = Promise.resolve();
            var isMemoryOnly = Boolean((selectedStory() || {}).memory_only);
            // 选剧一开始就进入读取态并锁定选角；不要等详情淡出动画结束，
            // 否则淡出期间仍可关闭选角，服务端接受后会清空选择并使在途读取过期。
            state.sessionLoading = !isMemoryOnly;
            state.sessionStatusUnknown = false;
            renderCast();
            if (shouldTransition) {
                // 切剧时先让旧详情优雅淡出并 inert 锁住键盘交互，与新剧状态请求并行；淡出结束后立即展示新剧标题、前情与角色，不让慢接口把右侧整栏锁白。
                detailTransitionEpoch = selectionEpoch;
                setDetailLeaving(detailEl, true);
                leaveDone = waitDetailLeave(detailEl);
            } else {
                detailTransitionEpoch = 0;
                pendingLocaleDetailRender = false;
                setDetailLeaving(detailEl, false);
                state.session = null;
                memoryArchivesRequestEpoch += 1;
                state.archives = [];
                renderDetail(false);
                detailRendered = true;
            }
            setStatus('theater.loadingSession', '正在读取演绎进度...');
            try {
                if (isMemoryOnly) {
                    await leaveDone;
                    if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return false;
                    state.session = null;
                    state.sessionLoading = false;
                    memoryArchivesRequestEpoch += 1;
                    state.archives = [];
                    setDetailLeaving(detailEl, false);
                    finishDetailTransition(selectionEpoch, true);
                    if (!detailRendered) {
                        renderDetail(shouldTransition);
                        detailRendered = true;
                    } else {
                        renderActions();
                    }
                    setStatus('theater.ready', '就绪');
                    if (selectedStory().forget_pending) setFeedback('theater.storyMemoryForgetFailed', '剧本记忆删除失败，请重试。', true);
                    syncStoryUrl(storyId);
                    return true;
                }
                var activeSettled = false;
                if (shouldTransition) {
                    // 短退场完成后若 /active 仍在途中，先呈递新剧详情正文并在动作条显示轻量加载态，避免长耗时请求让右侧整栏保持透明不可见。
                    leaveDone.then(function () {
                        if (activeSettled || detailRendered) return;
                        if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return;
                        state.session = null;
                        state.sessionLoading = true;
                        memoryArchivesRequestEpoch += 1;
                        state.archives = [];
                        setDetailLeaving(detailEl, false);
                        finishDetailTransition(selectionEpoch, true);
                        renderDetail(true);
                        detailRendered = true;
                    });
                }
                var result;
                try {
                    result = await requestJson(api.active + '?story_id=' + encodeURIComponent(storyId) + castQuery('&'));
                } catch (_) {
                    activeSettled = true;
                    // 只允许当前选择发布断网状态；旧请求失败不能覆盖玩家后来切换的剧本。
                    if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return false;
                    await leaveDone;
                    if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return false;
                    state.session = null;
                    state.sessionLoading = false;
                    state.sessionStatusUnknown = true;
                    memoryArchivesRequestEpoch += 1;
                    state.archives = [];
                    setDetailLeaving(detailEl, false);
                    finishDetailTransition(selectionEpoch, true);
                    if (detailRendered) {
                        renderActions();
                        renderMemoryArchives();
                    } else {
                        renderDetail(shouldTransition);
                        detailRendered = true;
                    }
                    setStatus('theater.failed', '出错了');
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                    return false;
                }
                activeSettled = true;
                if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return;
                if (!result.ok && result._status === 409 && result.reason === 'catgirl_changed_requires_new_session') {
                    // 另一窗口关闭或改选登台角色后，本页旧 character_id 会被会话接口按冲突拒绝。
                    // 先重新读取选角设置，再按确认后的绑定重载列表与进度；不能把这次冲突当成
                    // 会话状态未知而把控件永久锁住，否则只能刷新整页才能切回当前角色。
                    await leaveDone;
                    if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return false;
                    var conflictManualSelectionEpoch = manualSelectionEpoch;
                    var castOutcome = await loadCastOptions();
                    var selectionCurrent = state.storyId === storyId && selectionCharacterEpoch === characterEpoch && selectionEpoch === storySelectionEpoch;
                    if (castOutcome && castOutcome.ok && (castOutcome.bindingChanged || storiesNeedReloadForConfirmedCharacter() || storiesReadFailed)) {
                        // 绑定变化后的列表重载与旧选剧请求是否过期无关：玩家在等待期间若切到仅保留记忆的剧本
                        // （不会请求 /session/active 再触发恢复），也须按当前选择重载列表，不能把页面留在旧绑定上锁死。
                        // 当前世代已有在途列表请求（如导入）时由它自行按新绑定重读并保留选择目标，避免覆盖其目标。
                        if (!hasStoriesRequestInFlightForCurrentEpoch()) {
                            await reloadStoriesForCharacter(selectionCurrent ? conflictManualSelectionEpoch : manualSelectionEpoch);
                        } else if (selectionCurrent) {
                            // 原选剧请求仍有效，但列表重读已交给在途请求：同时清掉旧进度读取的加载态
                            // 并结束详情淡出、渲染不含旧会话的新剧详情；否则新绑定列表读取失败时
                            // 进度加载态或透明 inert 详情会一直锁住页面。绑定就绪检查仍由 bindingReady() 保留。
                            state.session = null;
                            state.sessionLoading = false;
                            state.sessionStatusUnknown = false;
                            memoryArchivesRequestEpoch += 1;
                            state.archives = [];
                            setDetailLeaving(detailEl, false);
                            finishDetailTransition(selectionEpoch, true);
                            if (detailRendered) {
                                renderActions();
                                renderMemoryArchives();
                            } else {
                                renderDetail(shouldTransition);
                                detailRendered = true;
                            }
                        }
                        return false;
                    }
                    if (!selectionCurrent) return false;
                    if (!castOutcome || !castOutcome.ok) castOptionsReadFailed = true;
                    state.session = null;
                    state.sessionLoading = false;
                    state.sessionStatusUnknown = true;
                    memoryArchivesRequestEpoch += 1;
                    state.archives = [];
                    setDetailLeaving(detailEl, false);
                    finishDetailTransition(selectionEpoch, true);
                    if (detailRendered) {
                        renderActions();
                        renderMemoryArchives();
                    } else {
                        renderDetail(shouldTransition);
                        detailRendered = true;
                    }
                    setStatus('theater.failed', '出错了');
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                    return false;
                }
                var nextSession = null;
                var sessionStatusUnknown = !result.ok && result._status !== 404;
                var prevPendingEnd = state.pendingEnd;
                var prevPendingForStory = Boolean(
                    prevPendingEnd && String(prevPendingEnd.story_id || '') === String(storyId || '')
                );
                // 候选回执挂在 pendingEndSelection 上等忙碌结束：读别的剧本时清掉它，setBusy(false) 后的
                // selectPendingEnd 会因 state.pendingEnd 不再等于那份回执而早退，那场演绎的保存/跳过询问被静默吞掉。
                // 因此候选只在「当前正在读的剧本」上参与清理判定。
                var prevWasCandidate = Boolean(prevPendingForStory && prevPendingEnd.candidate === true);
                var canClearPendingForSelection = prevPendingForStory;
                var nextPendingEnd = prevPendingEnd;
                var loadWarning = false;
                if (result.ok && result.session) {
                    nextSession = result.session;
                    // /active 明确返回了另一个会话：旧回执属于已被替换的会话，不能继续锁住新会话的选角控件。
                    // 只清理当前所选剧本对应的回执，避免切换剧本时丢掉其他剧本的待处理回执。
                    if (
                        canClearPendingForSelection
                        && String(prevPendingEnd.session_id || '') !== String(result.session.session_id || '')
                    ) {
                        nextPendingEnd = null;
                    }
                    if (result.session.status === 'ended' && result.end_receipt_id) {
                        var fallbackArchiveRequestId = prevPendingEnd && prevPendingEnd.end_receipt_id === result.end_receipt_id
                            ? prevPendingEnd.archive_request_id : '';
                        var activePendingReceipt = pendingReceiptFromActive(result, storyId, fallbackArchiveRequestId);
                        if (prevWasCandidate) {
                            // 跨窗口候选只在 /session/active 返回同一回执且仍待处理时沿用候选请求 ID；
                            // 若当前绑定另有自己的待处理回执，仍须独立采用 /active 确认的那一份。
                            // 已完成、已跳过或不存在时清除候选，既不锁控件也不改服务端状态。
                            nextPendingEnd = activePendingReceipt || null;
                        } else if (activePendingReceipt) {
                            nextPendingEnd = activePendingReceipt;
                        } else if (nextPendingEnd && canClearPendingForSelection) {
                            // /active 确认当前结束回执已记录、已跳过或已被更新的回执取代，旧回执不再适用。
                            nextPendingEnd = null;
                        }
                    } else if (prevWasCandidate || canClearPendingForSelection) {
                        // /active 已确认不是可处理回执的已结束会话（例如另一窗口已重新开演或已忘记剧本），旧回执不再适用。
                        nextPendingEnd = null;
                    }
                }
                else if (result.ok) {
                    // /active 明确确认当前绑定与该剧本已没有活动会话，旧会话已不存在。
                    if (prevWasCandidate || canClearPendingForSelection) nextPendingEnd = null;
                }
                else if (result._status === 404) {
                    // 404 同样明确确认旧会话不存在；只清理当前剧本对应的回执。
                    if (prevWasCandidate || canClearPendingForSelection) nextPendingEnd = null;
                } else loadWarning = true;
                // 回执属于结束它那场演绎的角色：别的窗口把选角改到 C 后，按 C 读 /active 只会得到
                // 「没有会话」，不能因此丢掉 B 的待处理回执。按回执自己的角色回读一次再决定是否清理。
                if (nextPendingEnd === null && canClearPendingForSelection && pendingReceiptOwnedByOtherCast(prevPendingEnd)) {
                    var foreignReceipt = await reverifyPendingReceiptForItsCast(prevPendingEnd, selectionCharacterEpoch, storyId);
                    if (foreignReceipt && foreignReceipt !== 'keep') nextPendingEnd = foreignReceipt;
                    else if (foreignReceipt === 'keep') nextPendingEnd = prevPendingEnd;
                }
                // Session 就绪且旧详情淡出完成后立即补齐按钮条并同步地址栏；若详情已提前展示，仅平滑更新动作区而不整栏重刷。
                await leaveDone;
                if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return false;
                var selectionSessionConfirmed = Boolean(result && (result.ok === true || result._status === 404));
                state.session = nextSession;
                state.sessionStatusUnknown = sessionStatusUnknown;
                var loadedSessionId = state.session ? String(state.session.session_id || '') : '';
                state.sessionLoading = false;
                var clearedOldReceiptForSelection = Boolean(
                    prevPendingEnd && prevPendingForStory && !prevWasCandidate && nextPendingEnd === null
                );
                if (state.pendingEnd === prevPendingEnd) state.pendingEnd = nextPendingEnd;
                if (clearedOldReceiptForSelection) prevPendingEnd.clearedBySelection = true;
                if (selectionSessionConfirmed) sessionReconfirmationEpoch += 1;
                memoryArchivesRequestEpoch += 1;
                state.archives = [];
                setDetailLeaving(detailEl, false);
                finishDetailTransition(selectionEpoch, true);
                if (detailRendered) {
                    renderActions();
                } else {
                    renderDetail(shouldTransition);
                    detailRendered = true;
                }
                syncStoryUrl(storyId);
                try {
                    await loadMemoryArchives(storyId, selectionCharacterEpoch, 'selection');
                } catch (_) {
                    // 记忆列表同属详情快照；请求失败时结束 loading 状态并保留当前可重试选择。
                    if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return false;
                    state.archives = [];
                    renderMemoryArchives();
                    if (sessionStatusUnknown) {
                        // 进度读取失败时，未知状态是阻塞主因；档案列表错误不能覆盖进度错误，
                        // 后续旧回执的静默档案补读也不得把状态改回“就绪”。
                        setStatus('theater.failed', '出错了');
                        setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                    } else {
                        showArchiveListLoadError();
                    }
                    // 待处理回执（尤其是 written 后只缺冷档发布）与档案列表是独立链路；
                    // 列表读取失败不能阻止补发或把选角控件留在停用状态。
                    if (state.pendingEnd && state.pendingEnd.story_id === storyId) maybePromptMemory().catch(function () {
                        setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                    });
                    return false;
                }
                // 若仅因续演/开局尝试推进了选择代次且请求已失败，先向 /active 核对服务端事实再决定是否补发待归档询问。
                if (
                    selectionEpoch !== storySelectionEpoch
                    && selectionArchiveScopeEpoch === storyArchiveScopeEpoch
                    && canPromptPendingMemory(selectionCharacterEpoch, storyId, loadedSessionId)
                ) {
                    reverifyAndPromptPendingMemory(selectionCharacterEpoch, storyId, loadedSessionId, storySelectionEpoch).catch(function () {
                        setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                    });
                }
                // 归档请求返回期间可能已经切换剧本；旧选择不能覆盖详情或地址栏。
                if (state.storyId !== storyId || selectionCharacterEpoch !== characterEpoch || selectionEpoch !== storySelectionEpoch) return;
                setStatus('theater.ready', '就绪');
                if (loadWarning) setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                var url = new URL(window.location.href);
                if (url.searchParams.get('story_id') !== storyId) {
                    url.searchParams.set('story_id', storyId);
                    window.history.replaceState(null, '', url.toString());
                }
                if (state.pendingEnd && state.pendingEnd.story_id === storyId) maybePromptMemory().catch(function () {
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                });
                return true;
            } finally {
                if (!detailRendered) finishDetailTransition(selectionEpoch, false);
            }
        })();
        var currentSelection = {
            storyId: storyId,
            characterEpoch: selectionCharacterEpoch,
            endReceiptId: currentEndReceiptId,
            epoch: selectionEpoch,
            promise: run
        };
        pendingStorySelection = currentSelection;
        try {
            return await run;
        } finally {
            clearPendingStorySelection(currentSelection);
        }
    }
    // 页面只保留一个模态框实例；所有请求串行展示，避免异步回执覆盖尚未选择的确认框。
    function presentModal(options, resolve, onPresent) {
        var modal = $('theater-modal');
        if (modal.hidden) {
            modalReturnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        }
        $('theater-modal-title').textContent = options.title;
        $('theater-modal-body').textContent = options.body;
        // 完整演绎只扩展当前只读弹窗，其他确认框继续沿用紧凑尺寸。
        modal.querySelector('.theater-modal').classList.toggle('theater-transcript-modal', options.transcript === true);
        if (options.keepError !== true) $('theater-modal-error').hidden = true;
        var cancel = $('theater-modal-cancel');
        var confirm = $('theater-modal-confirm');
        cancel.hidden = options.singleAction === true;
        cancel.textContent = options.cancelLabel;
        confirm.textContent = options.confirmLabel;
        var isDangerConfirm = options.danger === true;
        confirm.classList.toggle('theater-danger', isDangerConfirm);
        // 弹窗确认按钮始终保持主按钮点亮态与星角，避免 danger 确认弹窗剥掉 nk-btn--primary 后失去点击光效。
        confirm.classList.add('nk-btn--primary');
        confirm.classList.remove('nk-btn--danger');
        modalPersistent = options.persistent === true;
        modalEscapeDisabled = options.escapeDisabled === true;
        modalCloseToken += 1;
        modalClosing = false;
        modalResolve = resolve;
        modal.hidden = false;
        // 初始焦点放在弹窗容器，避免第一个按钮在弹出瞬间出现误导性的选中描边；Tab 后仍保留按钮焦点环。
        modal.querySelector('.theater-modal').focus();
        if (typeof onPresent === 'function') onPresent(modalCloseToken);
    }
    function drainModalQueue() {
        if (modalResolve || modalPersistent || modalClosing || !modalQueue.length) return;
        var request = modalQueue.shift();
        presentModal(request.options, request.resolve, request.onPresent);
    }
    function showModal(options, hooks) {
        var callbacks = hooks || {};
        return new Promise(function (resolve) {
            var presentedToken = 0;
            function settle(value) {
                // 只有真的展示过的弹窗，其 resolve 才代表当前弹窗易主；排队时被取消的请求没有所有权。
                var token = presentedToken ? modalCloseToken : 0;
                var visible = presentedToken !== 0 && !$('theater-modal').hidden;
                if (typeof callbacks.onSettle === 'function') callbacks.onSettle(value, token, visible);
                resolve(value);
            }
            function onPresent(token) {
                presentedToken = token;
                if (typeof callbacks.onPresent === 'function') callbacks.onPresent(token);
            }
            // 归档失败后的重试继续占用当前弹窗，不让排队中的普通确认插入其中。
            if (modalPersistent && !modalResolve && options.persistent === true) {
                presentModal(options, settle, onPresent);
                return;
            }
            modalQueue.push({ options: options, resolve: settle, onPresent: onPresent });
            drainModalQueue();
        });
    }
    function restoreModalFocus() {
        var target = modalReturnFocus;
        modalReturnFocus = null;
        if (target && target.isConnected && typeof target.focus === 'function') target.focus();
    }
    async function closeModal(confirmed, triggerButton) {
        if ($('theater-modal').hidden || modalClosing) return;
        var resolve = modalResolve;
        if (!resolve) return;
        modalClosing = true;
        var closeToken = ++modalCloseToken;
        var currentResolve = resolve;
        // 多按钮确认框点确认主按钮时先等点亮漫光 / 星辉亮起（上限 --nk-t-base），再平滑收起弹窗；单按钮只读弹窗不等。
        var isSingleAction = $('theater-modal-cancel').hidden;
        if (confirmed && triggerButton && !isSingleAction) {
            await waitControlFlash(triggerButton);
        }
        if (modalResolve !== currentResolve || $('theater-modal').hidden) {
            if (closeToken === modalCloseToken) modalClosing = false;
            return;
        }
        modalResolve = null;
        if (!modalPersistent) {
            $('theater-modal').hidden = true;
            restoreModalFocus();
        }
        resolve(confirmed);
        if (!modalPersistent) {
            await waitModalCloseBeat();
            if (closeToken === modalCloseToken) modalClosing = false;
            drainModalQueue();
        } else {
            if (closeToken === modalCloseToken) modalClosing = false;
        }
    }
    function hideModal() {
        var resolve = modalResolve;
        modalResolve = null;
        modalCloseToken += 1;
        modalClosing = false;
        $('theater-modal').hidden = true;
        modalPersistent = false;
        modalEscapeDisabled = false;
        setModalBusy(false);
        restoreModalFocus();
        if (resolve) resolve(false);
        Promise.resolve().then(drainModalQueue);
    }
    function setModalBusy(busy) {
        $('theater-modal-cancel').disabled = busy;
        $('theater-modal-confirm').disabled = busy;
    }
    // 启动演绎前必须等本体回执 launch-ready，避免选剧页先关闭导致快照丢失。
    async function targetRuntime(payload) {
        if (window.opener && !window.opener.closed) return true;
        if (!state.channel) return false;
        var probeId = createId('theater_probe_');
        return new Promise(function (resolve) {
            var candidates = [];
            function candidate(event) {
                var message = event && event.data;
                if (message && message.schema === MESSAGE_SCHEMA && message.action === 'theater:host-candidate'
                    && message.probe_id === probeId && message.runtime_host_id) candidates.push(message);
            }
            state.channel.addEventListener('message', candidate);
            postMessage({action: 'theater:host-probe', probe_id: probeId});
            var probeTimer = window.setInterval(function () {
                postMessage({action: 'theater:host-probe', probe_id: probeId});
            }, 250);
            window.setTimeout(function () {
                window.clearInterval(probeTimer);
                state.channel.removeEventListener('message', candidate);
                candidates.sort(function (a, b) {
                    return Number(b.visible === true) - Number(a.visible === true)
                        || String(a.runtime_host_id).localeCompare(String(b.runtime_host_id));
                });
                if (candidates.length) payload.runtime_host_id = candidates[0].runtime_host_id;
                resolve(candidates.length > 0);
            }, 2000);
        });
    }
    async function handoff(snapshot, action, storyId) {
        var launchId = createId('theater_launch_');
        var payload = {
            action: 'theater:launch-request', launch_id: launchId, launch_action: action,
            story_id: storyId, session_id: snapshot.session.session_id, revision: snapshot.session.revision,
            // 开场用量随启动回执传给演绎页，仅用于显示，不成为会话或剧情字段。
            token_usage: snapshot.token_usage || null
        };
        if (!await targetRuntime(payload)) return false;
        setStatus('theater.connectingNeko', '演出已准备好，正在连接 N.E.K.O 本体');
        return new Promise(function (resolve) {
            var settled = false;
            function ready(event) {
                var message = event && event.data;
                if (!message || message.action !== 'theater:launch-ready' || message.launch_id !== launchId) return;
                settled = true;
                cleanup();
                resolve(true);
            }
            function cleanup() {
                window.removeEventListener('message', ready);
                if (state.channel) state.channel.removeEventListener('message', ready);
            }
            window.addEventListener('message', ready);
            if (state.channel) state.channel.addEventListener('message', ready);
            if (!postMessage(payload, true)) { cleanup(); resolve(false); return; }
            // 本体串行预检及领取各最多 30 秒，再等待停麦和 React 胶囊挂载；
            // 选剧页必须覆盖完整链路，不能在本体仍可能成功启动时提前允许第二次启动。
            window.setTimeout(function () { if (!settled) { cleanup(); resolve(false); } }, 75000);
        });
    }
    async function startThroughRuntime(payload) {
        if (!await targetRuntime(payload)) return false;
        return new Promise(function (resolve) {
            var settled = false;
            var timeoutId = 0;
            function ready(event) {
                var message = event && event.data;
                if (!message || ['theater:start-accepted', 'theater:start-ready', 'theater:start-failed'].indexOf(message.action) < 0
                    || message.launch_id !== payload.launch_id) return;
                if (message.action === 'theater:start-accepted') {
                    if (timeoutId) window.clearTimeout(timeoutId);
                    timeoutId = window.setTimeout(function () {
                        if (!settled) { cleanup(); resolve(false); }
                    }, 75000);
                    return;
                }
                settled = true;
                cleanup();
                resolve(message.action === 'theater:start-ready');
            }
            function cleanup() {
                window.removeEventListener('message', ready);
                if (state.channel) state.channel.removeEventListener('message', ready);
                if (timeoutId) window.clearTimeout(timeoutId);
            }
            window.addEventListener('message', ready);
            if (state.channel) state.channel.addEventListener('message', ready);
            if (!postMessage(payload, true)) {
                cleanup();
                resolve(false);
                return;
            }
            // 本体最多等待约 8 秒挂载 React 胶囊；留出跨窗口转发余量后再判定接管失败。
            if (!timeoutId) timeoutId = window.setTimeout(function () {
                if (!settled) { cleanup(); resolve(false); }
            }, 12000);
        });
    }
    async function launchSnapshot(snapshot, action, storyId, flashDone) {
        var ready = await handoff(snapshot, action, storyId);
        if (ready) {
            if (flashDone) await flashDone;
            window.close();
            return;
        }
        setFeedback('theater.connectNekoFailed', '无法连接 N.E.K.O 本体，请保持本体开启后重试。', true);
        setStatus('theater.failed', '出错了');
    }
    async function startSession(replaceExisting) {
        if (state.busy || storiesRetryBlocksDetailCommit() || !bindingReady() || !state.storyId || !state.characterId) return;
        var startCharacterEpoch = characterEpoch;
        var startCharacterId = state.characterId;
        var startStoryId = state.storyId;
        var previousSessionId = state.session ? String(state.session.session_id || '') : '';
        var startSessionId = createId('numeric_capsule_session_');
        var startFailed = false;
        var flashDone = waitControlFlash($('theater-start-btn'));
        // Starting the visible story is an explicit selection; a late memory
        // list must not restore the earlier URL preference over this action.
        var startSelectionEpoch = ++storySelectionEpoch;
        manualSelectionEpoch += 1;
        setBusy(true); setFeedback('');
        // 开场模型生成期间保持明确的进行中状态，避免页面继续显示“就绪”而像是无响应。
        setStatus('theater.loading', '正在准备舞台...');
        try {
            var active = await requestJson(api.active + '?story_id=' + encodeURIComponent(startStoryId) + castQuery('&'));
            if (startCharacterEpoch !== characterEpoch || startStoryId !== state.storyId || startSelectionEpoch !== storySelectionEpoch) return;
            if (!active.ok && active.reason !== 'numeric_session_not_found') throw new Error(active.reason || 'active_session_failed');
            if (active.session && active.session.status === 'active') {
                adoptConfirmedSession(active.session);
                sessionReconfirmationEpoch += 1;
                renderActions();
                await launchSnapshot(active, 'continue', startStoryId, flashDone);
                return;
            }
            // 由本体打开的选剧窗口把启动请求交还给本体持有，使窗口可在模型生成期间关闭，
            // 胶囊立即展示准备态；独立打开的 /theater 仍沿用当前页面直连接口的兼容路径。
            if (window.opener && !window.opener.closed) {
                var accepted = await startThroughRuntime({
                    action: 'theater:start-request',
                    launch_id: createId('theater_launch_'),
                    story_id: startStoryId,
                    story_title: String((selectedStory() || {}).title || startStoryId),
                    session_id: startSessionId,
                    character_id: startCharacterId,
                    replace_existing: replaceExisting === true
                });
                if (!accepted) throw new Error('runtime_start_unavailable');
                await flashDone;
                window.close();
                return;
            }
            var result = await requestJson(api.start + '?claim_activity=false', { method: 'POST', body: {
                story_id: startStoryId,
                session_id: startSessionId,
                character_id: startCharacterId,
                replace_existing: replaceExisting === true
            }});
            if (startCharacterEpoch !== characterEpoch || startStoryId !== state.storyId || startSelectionEpoch !== storySelectionEpoch) return;
            if (!result.ok) throw new Error(result.reason || 'start_failed');
            adoptConfirmedSession(result.session);
            sessionReconfirmationEpoch += 1;
            renderActions();
            await launchSnapshot(result, replaceExisting ? 'restart' : (result.resumed ? 'continue' : 'start'), startStoryId, flashDone);
        } catch (_) {
            if (startCharacterEpoch !== characterEpoch || startStoryId !== state.storyId || startSelectionEpoch !== storySelectionEpoch) return;
            startFailed = true;
            setFeedback('theater.startFailed', '启动演出失败，请重试。', true);
            setStatus('theater.failed', '出错了');
        } finally {
            setBusy(false, { deferPendingPrompt: startFailed });
            if (
                startFailed
                && startSelectionEpoch === storySelectionEpoch
                && canPromptPendingMemory(startCharacterEpoch, startStoryId, previousSessionId)
            ) {
                reverifyAndPromptPendingMemory(startCharacterEpoch, startStoryId, previousSessionId, startSelectionEpoch).catch(function () {
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                });
            }
        }
    }
    async function continueSession() {
        var kind = sessionKind();
        if (state.busy || storiesRetryBlocksDetailCommit() || !bindingReady() || !state.session || (kind !== 'active' && kind !== 'paused')) return;
        var continueCharacterEpoch = characterEpoch;
        var continueStoryId = state.storyId;
        var continueSessionId = String(state.session.session_id || '');
        var continueSelectionEpoch = ++storySelectionEpoch;
        manualSelectionEpoch += 1;
        var continueFailed = false;
        var flashDone = waitControlFlash($('theater-continue-btn'));
        setBusy(true); setFeedback('');
        setStatus('theater.loading', '正在准备舞台...');
        try {
            var result = kind === 'paused'
                ? await requestJson(api.resume + '?claim_activity=false', { method: 'POST', body: {
                    story_id: continueStoryId,
                    session_id: state.session.session_id,
                    base_revision: state.session.revision,
                    base_lifecycle_revision: state.session.lifecycle_revision
                }})
                : await requestJson('/api/theater-numeric/session/' + encodeURIComponent(state.session.session_id) + '?claim_activity=false&story_id=' + encodeURIComponent(continueStoryId));
            if (continueCharacterEpoch !== characterEpoch || continueStoryId !== state.storyId || continueSelectionEpoch !== storySelectionEpoch) return;
            if (!result.ok) throw new Error(result.reason || 'restore_failed');
            adoptConfirmedSession(result.session);
            sessionReconfirmationEpoch += 1;
            renderActions();
            await launchSnapshot(result, 'continue', continueStoryId, flashDone);
        } catch (_) {
            if (continueCharacterEpoch !== characterEpoch || continueStoryId !== state.storyId || continueSelectionEpoch !== storySelectionEpoch) return;
            continueFailed = true;
            setFeedback('theater.continueFailed', '继续演出失败，请重试。', true);
            setStatus('theater.failed', '出错了');
        } finally {
            setBusy(false, { deferPendingPrompt: continueFailed });
            if (
                continueFailed
                && continueSelectionEpoch === storySelectionEpoch
                && canPromptPendingMemory(continueCharacterEpoch, continueStoryId, continueSessionId)
            ) {
                reverifyAndPromptPendingMemory(continueCharacterEpoch, continueStoryId, continueSessionId, continueSelectionEpoch).catch(function () {
                    setFeedback('theater.sessionLoadFailed', '演绎进度读取失败，请重试。', true);
                });
            }
        }
    }
    // 选剧页是胶囊结束按钮之外的独立兜底入口；成功后同步本体运行时解除锁定。
    async function endSession() {
        if (state.busy || storiesRetryBlocksDetailCommit() || sessionKind() !== 'active' || !state.session) return;
        var targetStoryId = state.storyId;
        var targetSessionId = String(state.session.session_id || '');
        var targetRevision = Number(state.session.revision || 0);
        var targetLifecycleRevision = Number(state.session.lifecycle_revision || 0);
        var targetCharacterEpoch = characterEpoch;
        var confirmed = await showModal({
            title: t('theater.endPerformance', '结束演绎'),
            body: t('theater.endConfirm', '确定结束当前演绎吗？'),
            cancelLabel: t('common.cancel', '取消'),
            confirmLabel: t('theater.endPerformance', '结束演绎'),
            danger: true
        });
        if (!confirmed || storiesRetryBlocksDetailCommit() || targetCharacterEpoch !== characterEpoch || !selectedSessionMatches(targetStoryId, targetSessionId) || sessionKind() !== 'active') return;
        setBusy(true); setFeedback('');
        var endResponseReceived = false;
        try {
            var result = await requestJson(api.end, { method: 'POST', body: {
                story_id: targetStoryId,
                session_id: targetSessionId,
                base_revision: targetRevision,
                base_lifecycle_revision: targetLifecycleRevision
            }});
            endResponseReceived = true;
            if (targetCharacterEpoch !== characterEpoch || !selectedSessionMatches(targetStoryId, targetSessionId)) return;
            if (!result.ok || !result.session) throw new Error(result.reason || 'end_failed');
            adoptConfirmedSession(result.session);
            sessionReconfirmationEpoch += 1;
            state.pendingEnd = result.end_receipt_id && result.archive_status !== 'skipped' && (result.archive_status !== 'written' || result.archive_public_pending === true) ? {
                story_id: targetStoryId,
                session_id: result.session.session_id,
                // 回执属于结束这场演绎的角色：与 pendingReceiptFromActive 和 theater:post-end 保持一致，
                // 否则切到别的角色后这条回执会被当成当前角色自己的，锁住选角控件。
                character_id: String((result.session && result.session.character_id) || ''),
                revision: result.end_receipt_revision != null ? result.end_receipt_revision : result.session.revision,
                end_receipt_id: result.end_receipt_id || '',
                archive_request_id: result.archive_request_id || '',
                public_pending: result.archive_status === 'written' && result.archive_public_pending === true,
                archive_status: result.archive_status,
                verify_only: result.archive_status === 'writing'
            } : null;
            postMessage({ action: 'theater:external-end', story_id: targetStoryId, session_id: result.session.session_id });
            renderDetail();
            setStatus('theater.paused', '已退出');
            if (!result.end_receipt_id) {
                setFeedback('theater.storyMemoryForgetFailed', '剧本记忆删除失败，请重试。', true);
            }
            await maybePromptMemory();
        } catch (_) {
            // HTTP 已返回时显示业务失败；只有 fetch 没有拿到响应才归为本地服务连接问题。
            setFeedback(
                endResponseReceived ? 'theater.endStateFailed' : 'theater.endConnectionFailed',
                endResponseReceived
                    ? '当前演绎状态无法结束，请返回剧本页后重试。'
                    : '无法连接 N.E.K.O 本地服务，请确认程序仍在运行后重试。',
                true
            );
        } finally { setBusy(false); }
    }
    // “开始”同时承担首次创建和结束后再次开局；只有后者需要替换确认。
    var restartConfirmPending = false;
    async function beginSession() {
        if (storiesRetryBlocksDetailCommit() || !bindingReady() || sessionKind() === 'active') return;
        if (sessionKind() === 'new') {
            await startSession(false);
            return;
        }
        if (restartConfirmPending) return;
        restartConfirmPending = true;
        var targetStoryId = state.storyId;
        var targetSessionId = String(state.session && state.session.session_id || '');
        var targetSessionKind = sessionKind();
        var targetCharacterEpoch = characterEpoch;
        var confirmed = false;
        try {
            await waitControlFlash($('theater-start-btn'));
            if (
                state.busy
                || targetCharacterEpoch !== characterEpoch
                || !selectedSessionMatches(targetStoryId, targetSessionId)
                || sessionKind() !== targetSessionKind
            ) return;
            confirmed = await showModal({
                title: t('theater.startAgainConfirmTitle', '开始新的演绎？'),
                body: t('theater.startAgainConfirmBody', '这会用新的演绎替换当前角色的已结束记录。'),
                cancelLabel: t('common.cancel', '取消'), confirmLabel: t('theater.start', '开始'), danger: true
            });
        } finally {
            restartConfirmPending = false;
        }
        if (
            confirmed
            && selectedSessionMatches(targetStoryId, targetSessionId)
            && sessionKind() === targetSessionKind
        ) await startSession(true);
    }
    // 删除前由服务端汇总活跃角色，确认后再执行剧本包和 Session 的事务删除。
    async function deleteStory() {
        if (!state.storyId || state.busy) return;
        var deletedStoryId = state.storyId;
        setBusy(true);
        try {
            var preview = await requestJson(api.packages + '/' + encodeURIComponent(deletedStoryId) + '/delete-preview');
            if (!preview.ok) throw new Error('preview_failed');
            var names = Array.isArray(preview.active_catgirl_names) ? preview.active_catgirl_names.filter(Boolean) : [];
            var body = names.length
                ? t('theater.deleteStoryActiveConfirm', '跟' + names.join('、') + '的演绎还未结束，是否确认删除？', { names: names.join('、') })
                : t('theater.deleteStoryConfirm', '是否确认删除？');
            var confirmed = await showModal({ title: t('theater.deleteStory', '删除剧本'), body: body, cancelLabel: t('common.cancel', '取消'), confirmLabel: t('theater.deleteStory', '删除剧本'), danger: true });
            if (!confirmed) return;
            var result = await requestJson(api.packages + '/' + encodeURIComponent(deletedStoryId), { method: 'DELETE' });
            if (!result.ok) throw new Error('delete_failed');
            // 服务端已级联删除该剧本的 Session；通知所有本体释放仍在展示的胶囊运行态。
            postMessage({ action: 'theater:story-deleted', story_id: deletedStoryId });
            await loadStories(deletedStoryId);
            setStatus('theater.storyDeleted', '剧本已删除');
        } catch (_) { setFeedback('theater.storyDeleteFailed', '剧本删除失败，请重试。', true); }
        finally { setBusy(false); }
    }
    async function toggleArchivePin(archive) {
        if (state.busy || !bindingReady() || !archive || !archive.session_id) return;
        var pinCharacterEpoch = characterEpoch;
        setBusy(true); setFeedback('');
        try {
            var result = await requestJson(api.pinMemoryArchive, { method: 'POST', body: {
                story_id: state.storyId,
                session_id: archive.session_id,
                character_id: state.characterId,
                pinned: !archive.pinned
            }});
            if (pinCharacterEpoch !== characterEpoch) return;
            if (!result.ok) throw new Error('pin_failed');
            try {
                await loadMemoryArchives(state.storyId, undefined, 'pin');
            } catch (_) {
                if (pinCharacterEpoch === characterEpoch) showArchiveListLoadError();
            }
        } catch (_) {
            if (pinCharacterEpoch === characterEpoch) setFeedback('theater.memoryPinFailed', '收藏状态更新失败，请重试。', true);
        } finally { setBusy(false); }
    }
    // 选角打开后，本页操作的是所选角色而不是本体当前角色：破坏性操作的确认框要写清目标角色名。
    function boundCastName() {
        if (!state.castEnabled) return '';
        var boundId = String(state.characterId || '');
        var match = (state.castCharacters || []).find(function (character) {
            return String(character.character_id || '') === boundId;
        });
        return match
            ? String(match.name || '')
            : (boundId && state.castCharacterId ? t('theater.castLabel', '登台角色') : '');
    }
    async function forgetStoryMemory() {
        if (!state.storyId || !state.characterId || state.busy || !bindingReady()) return;
        var targetStoryId = state.storyId;
        var targetCharacterId = state.characterId;
        var targetCharacterEpoch = characterEpoch;
        var targetName = boundCastName();
        var confirmed = await showModal({
            title: t('theater.forgetStoryMemoryTitle', '忘记该剧本？'),
            body: targetName
                ? t('theater.forgetStoryMemoryBodyCast', '这会删除「' + targetName + '」对该剧本的摘要、共同经历、时间索引和完整演绎档案，但不会删除剧本或当前进度。', { name: targetName })
                : t('theater.forgetStoryMemoryBody', '这会删除当前猫娘对该剧本的摘要、共同经历、时间索引和完整演绎档案，但不会删除剧本或当前进度。'),
            cancelLabel: t('common.cancel', '取消'),
            confirmLabel: t('theater.forgetStoryMemory', '忘记该剧本'),
            danger: true
        });
        if (!confirmed || targetCharacterEpoch !== characterEpoch || state.storyId !== targetStoryId) return;
        setBusy(true); setFeedback('');
        try {
            var result = await requestJson(api.forgetMemory, {
                method: 'POST', body: {
                    story_id: targetStoryId,
                    character_id: targetCharacterId
                }
            });
            if (targetCharacterEpoch !== characterEpoch || state.storyId !== targetStoryId) return;
            if (!result.ok) throw new Error('forget_failed');
            memoryArchivesRequestEpoch += 1;
            state.archives = [];
            state.pendingEnd = null;
            await loadStories(targetStoryId);
            setFeedback('theater.storyMemoryForgotten', '已忘记该剧本的演绎记忆。');
        } catch (_) {
            setFeedback('theater.storyMemoryForgetFailed', '剧本记忆删除失败，请重试。', true);
        } finally { setBusy(false); }
    }
    async function importStory(file) {
        if (!file || state.busy) return;
        setBusy(true);
        try {
            var result;
            try {
                var payload = JSON.parse(await file.text());
                result = await requestJson(api.importStory, { method: 'POST', body: payload });
                if (!result.ok) throw new Error(result.reason || 'import_failed');
            } catch (_) {
                setFeedback('theater.importStoryInvalid', '剧本格式未通过 Numeric v2 校验。', true);
                return;
            }
            try {
                await loadStories(String(result.package.story_id || ''));
            } catch (_) {
                // POST 已成功时剧本已经导入，列表刷新失败不能误报格式无效；保留现有列表重试入口并明确告知玩家。
                setFeedback('theater.importStoryRefreshFailed', '剧本已导入，但列表刷新失败，请重新加载页面。', true);
                return;
            }
            setFeedback('theater.importStorySuccess', '剧本导入成功。');
        } finally { $('theater-import-input').value = ''; setBusy(false); }
    }
    // 记忆询问只消费服务端结束回执，不接收浏览器自行拼接的演绎正文。
    async function maybePromptMemory() {
        var receipt = state.pendingEnd;
        // 绑定尚未确认时只保留服务端回执，待选角设置落地后按确认角色重读并询问。
        if (!bindingReady() || state.memoryPromptActive || memoryPromptOwnerToken !== null || !receipt || receipt.candidate === true || pendingReceiptOwnedByOtherCast(receipt) || !state.session || state.session.status !== 'ended' || state.session.session_id !== receipt.session_id) return;
        // 同一次结束归档的重试必须复用稳定 ID；旧回执没有服务端 ID 时只在首次询问生成一次。
        if (!receipt.archive_request_id) receipt.archive_request_id = createId('theater_archive_');
        state.memoryPromptActive = true;
        var promptOwnerToken = {};
        memoryPromptOwnerToken = promptOwnerToken;
        var archiveFailed = false;
        var promptCharacterEpoch = characterEpoch;
        var promptStoryId = state.storyId;
        // 发起补发前已确认的会话版本：补发响应返回时 state.session 可能已被同剧本重选清空，不能把 null 当成版本 0。
        var promptSessionRevision = Number((state.session && state.session.revision) || 0);
        // 冷档发布确认时的档案请求世代：只有此后发出的有效收藏刷新才可能包含刚发布的档案。
        var publishedArchiveRequestEpoch = 0;
        // 重新打开仍处于 writing 的回执时直接进入核对，不重新提供会与写入冲突的“暂不记录”。
        var verifyOnly = receipt.verify_only === true || receipt.archive_status === 'writing';
        // 记录本次询问弹窗的归属令牌：异步回执返回时若弹窗已被新的确认框替换，旧流程不得关闭或恢复它。
        var promptModalOwner = 0;
        function promptModalHooks() {
            return {
                onPresent: function (token) { promptModalOwner = token; },
                onSettle: function (value, token, visible) { promptModalOwner = visible ? token : 0; }
            };
        }
        function promptModalOwned() {
            return promptModalOwner !== 0 && modalCloseToken === promptModalOwner && $('theater-modal').hidden !== true;
        }
        function stalePromptModal() {
            if (state.pendingEnd !== receipt || !promptModalOwned()) {
                if (promptModalOwned()) hideModal();
                return true;
            }
            return false;
        }
        function promptScopeMatches() {
            return promptCharacterEpoch === characterEpoch && state.storyId === promptStoryId;
        }
        function clearStalePublishedPrompt() {
            if (promptScopeMatches()) return false;
            if (state.pendingEnd === receipt) {
                if (promptModalOwned()) hideModal();
                state.pendingEnd = null;
                renderActions();
            }
            return true;
        }
        function receiptClearedForSelectionHandoff() {
            return receipt.clearedBySelection === true
                && promptScopeMatches()
                && String(receipt.story_id || '') === String(state.storyId || '');
        }
        function releasePromptOwnership() {
            if (memoryPromptOwnerToken !== promptOwnerToken) return false;
            memoryPromptOwnerToken = null;
            state.memoryPromptActive = false;
            // 旧回执已结算后立即放行等待中的新回执，不让档案恢复阻塞新剧本的归档询问。
            if (state.pendingEnd && state.pendingEnd !== receipt) {
                maybePromptMemory().catch(function () {
                    setFeedback('theater.memorySaveFailed', '演绎记录写入失败，请稍后重试。', true);
                });
            }
            return true;
        }
        function isPromptArchiveRequest(record) {
            return Boolean(
                record
                && record.promise
                && record.failed !== true
                && record.storyId === receipt.story_id
                && record.characterEpoch === promptCharacterEpoch
                && record.archiveScopeEpoch === storyArchiveScopeEpoch
                && record.requestEpoch === memoryArchivesRequestEpoch
                && state.storyId === receipt.story_id
            );
        }
        async function waitForPendingSelectionSameScope() {
            while (true) {
                var pending = pendingStorySelection;
                if (
                    !pending
                    || String(pending.storyId || '') !== String(receipt.story_id || '')
                    || pending.characterEpoch !== promptCharacterEpoch
                ) return;
                try { await pending.promise; } catch (_) {}
                if (!promptScopeMatches()) return;
                if (pendingStorySelection === pending) return;
            }
        }
        async function settlePublishedArchiveList(publishedEpoch, feedbackOwnerEpoch, options) {
            if (feedbackOwnerEpoch === undefined) feedbackOwnerEpoch = feedbackEpoch;
            // 收尾确认类入口自己发布“保存成功但刷新失败”的提示，不能让通用档案错误先推进反馈世代、把那条提示挡掉。
            var reportFailure = !options || options.reportFailure !== false;
            await waitForPendingSelectionSameScope();
            if (!promptScopeMatches()) return false;
            while (true) {
                if (!promptScopeMatches()) return false;
                var latest = lastMemoryArchivesRequest;
                if (!isPromptArchiveRequest(latest)) break;
                var outcome;
                try {
                    // 仍有效的在途请求（含发布前发出的收藏刷新）先等它完成并采用其结果，
                    // 避免补读把仍会更新收藏状态的成功响应作废；是否需要补读在结果之后再判断。
                    outcome = await latest.promise === true;
                } catch (_) {
                    outcome = false;
                }
                if (!promptScopeMatches()) return false;
                // 等待期间若出现更新的当前请求，继续跟踪最新请求；过期请求的 false 不当作成功。
                if (lastMemoryArchivesRequest !== latest || memoryArchivesRequestEpoch !== latest.requestEpoch) continue;
                if (!isPromptArchiveRequest(latest)) break;
                // 只有发布确认后发出的成功请求才能确定列表包含刚发布的档案；
                // 发布前发出的列表即使成功也只更新收藏等状态，之后仍须补读一次。
                if (outcome === true && latest.requestEpoch > publishedEpoch) return true;
                break;
            }
            if (!promptScopeMatches()) return false;
            try {
                return await loadMemoryArchives(receipt.story_id, promptCharacterEpoch, 'receipt') === true;
            } catch (_) {
                // 补读失败同样只归属发起时的反馈：清空提示不推进世代，若期间已有新的可见提示（例如开演失败），不得改写它。
                // 收尾确认入口（reportFailure=false）自行发布“已记下但刷新失败”，这里不能先写通用错误。
                if (reportFailure && promptScopeMatches() && !state.sessionStatusUnknown && feedbackEpoch === feedbackOwnerEpoch) {
                    showArchiveListLoadError();
                }
                // null 专指“补读真的失败了”；false 只表示请求已被更新世代取代，调用方不得把后者报成失败。
                return null;
            }
        }
        function recoverPublishedArchivesAfterDecision() {
            if (!promptScopeMatches()) return;
            var decisionFeedbackEpoch = feedbackEpoch;
            var decisionReconfirmationEpoch = sessionReconfirmationEpoch;
            settlePublishedArchiveList(publishedArchiveRequestEpoch, decisionFeedbackEpoch).then(function (loaded) {
                if (!loaded || !promptScopeMatches() || state.sessionLoading || state.sessionStatusUnknown) return;
                // 后台补读期间玩家可能已经看到新的反馈；清空提示不推进世代，只有真正的新反馈才阻止接续提示。
                if (feedbackEpoch !== decisionFeedbackEpoch) return;
                // 玩家重新选剧并由 /session/active 重新确认会话状态后，旧流程不得再补写“较新演绎尚未核对”提示。
                if (sessionReconfirmationEpoch !== decisionReconfirmationEpoch) return;
                setFeedback('theater.memoryOlderPublishedUnverified', '较早的演绎已记下，但暂时无法核对较新演绎是否已记录，请重新核对。', true);
            }).catch(function () {
                // settlePublishedArchiveList handles its request failures and reports them through archiveListError.
            });
        }
        async function readArchiveOutcome() {
            var active;
            try {
                active = await requestJson(api.active + '?story_id=' + encodeURIComponent(receipt.story_id) + castQuery('&'));
            } catch (_) {
                return 'unknown';
            }
            if (!active || active.ok !== true) {
                return active && active._status === 404 ? 'gone' : 'unknown';
            }
            if (!active.session) return 'gone';
            var activeReceiptRevision = active.end_receipt_revision != null ? active.end_receipt_revision : active.session.revision;
            if (
                active.session.status !== 'ended'
                || String(active.session.session_id || '') !== String(receipt.session_id || '')
                || String(activeReceiptRevision) !== String(receipt.revision)
                || String(active.end_receipt_id || '') !== String(receipt.end_receipt_id || '')
            ) return 'stale';
            if (active.archive_request_id && String(active.archive_request_id) !== String(receipt.archive_request_id || '')) {
                receipt.archive_request_id = String(active.archive_request_id);
            }
            if (active.archive_status === 'written' && active.archive_public_pending === true) {
                return 'written-pending';
            }
            if (active.archive_status === 'written') return 'written';
            if (active.archive_status === 'writing') return 'writing';
            if (active.archive_status === 'pending') return 'pending';
            if (active.archive_status === 'skipped') return 'skipped';
            return 'unknown';
        }
        async function announceDecidedSaved(feedbackOwnerEpoch) {
            if (!promptScopeMatches()) return;
            // 收尾补读与已发布补发走同一口径：结束/保存确认和收藏刷新可能同时在读列表，先等在途的有效请求并采用其结果，
            // 再按需补读。直接补读会推进请求世代，把仍会更新收藏状态的成功响应作废；随后补读失败时收藏按钮会停在旧状态。
            publishedArchiveRequestEpoch = memoryArchivesRequestEpoch;
            // 保存已经确认成功，这条结论由本入口负责发布；补读失败也只提示“已记下但刷新失败”，
            // 不让 helper 的通用档案错误先占掉反馈世代。
            var loaded = await settlePublishedArchiveList(publishedArchiveRequestEpoch, feedbackOwnerEpoch, { reportFailure: false });
            if (loaded === true) {
                if (promptScopeMatches() && feedbackEpoch === feedbackOwnerEpoch) {
                    setFeedback('theater.memorySaved', '本次演绎已记下。');
                }
                return;
            }
            // 被更新世代取代（false）时不报失败：列表已有新的负责方。只有真的补读失败（null）才提示。
            if (loaded === null && promptScopeMatches() && feedbackEpoch === feedbackOwnerEpoch) {
                setFeedback('theater.memorySavedArchivesRefreshFailed', '本次演绎已记下，但档案列表刷新失败，请重试读取。', true);
            }
        }
        async function finishDecidedReceipt(showSaved) {
            if (state.pendingEnd === receipt) state.pendingEnd = null;
            renderActions();
            if (promptModalOwned()) hideModal();
            if (showSaved) {
                var savedFeedbackEpoch = feedbackEpoch;
                // 回执已结算并隐藏弹窗后先释放询问所有权，让切换到其他剧本的新回执不必等待旧档案列表刷新；
                // 旧流程的列表与提示仍由 promptScopeMatches() 和 feedbackEpoch 约束。
                releasePromptOwnership();
                // 档案列表刷新放后台：回执已结算，结束流程不再等列表响应；列表与提示归属仍由
                // loadMemoryArchives 的剧本/角色请求世代及本流程的 promptScopeMatches/feedbackEpoch 约束。
                announceDecidedSaved(savedFeedbackEpoch).catch(function () {});
            }
        }
        try {
            while (state.pendingEnd === receipt) {
                if (receipt.public_pending === true) {
                    // 摘要已确认写入，只重试被中断的冷档发布；同一回执的归档接口只补发暂存副本，
                    // 不重发摘要，也不会把 written 降回 pending。自动补发不持有弹窗，完成后不得关闭其他确认框。
                    var publishResult;
                    try {
                        publishResult = await requestJson(api.archive, {
                            method: 'POST',
                            body: {
                                story_id: receipt.story_id,
                                session_id: receipt.session_id,
                                revision: receipt.revision,
                                end_receipt_id: receipt.end_receipt_id,
                                archive_request_id: receipt.archive_request_id || createId('theater_archive_')
                            }
                        });
                    } catch (_) {
                        publishResult = { ok: false };
                    }
                    if (state.pendingEnd !== receipt && !receiptClearedForSelectionHandoff()) return;
                    if (clearStalePublishedPrompt()) return;
                    if (!publishResult || publishResult.ok !== true || publishResult.archive_public_pending === true) {
                        if (receiptClearedForSelectionHandoff()) {
                            // 被选剧清除的旧回执，其迟到的失败或待发布结果不得改写当前反馈或当前回执。
                            renderActions();
                            if (promptModalOwned()) hideModal();
                            return;
                        }
                        // 只有服务端明确返回 ok 且 archive_public_pending=true 才可断言待发布；
                        // 请求失败或结果未知只提示重新打开剧本核对，不断言“尚未发布”。
                        var publishPendingConfirmed = Boolean(
                            publishResult
                            && publishResult.ok === true
                            && publishResult.archive_public_pending === true
                        );
                        var receiptSessionUnconfirmed = !state.session;
                        var currentSessionRevision = receiptSessionUnconfirmed
                            ? promptSessionRevision
                            : Math.max(Number(state.session.revision || 0), promptSessionRevision);
                        var receiptBehindCurrentSession = Number(receipt.revision || 0) < currentSessionRevision;
                        var receiptOlderOrUnconfirmed = receiptBehindCurrentSession || receiptSessionUnconfirmed;
                        // 会话仍在读取（state.session 为空）时无法判断回执是否最新：保留回执，不覆盖进度读取/错误状态，
                        // 按“较新演绎尚未核对”的文案提示；等会话加载完成后再由 pendingEnd 重新核对。
                        if (!receiptSessionUnconfirmed) state.pendingEnd = null;
                        renderActions();
                        if (promptCharacterEpoch === characterEpoch && state.storyId === promptStoryId && !state.sessionLoading && !state.sessionStatusUnknown) {
                            if (publishPendingConfirmed) {
                                setFeedback(
                                    receiptOlderOrUnconfirmed
                                        ? 'theater.memoryOlderSavedPublishPending'
                                        : 'theater.memorySavedPublishPending',
                                    receiptOlderOrUnconfirmed
                                        ? '较早的演绎已记下，但公开档案尚未发布，且较新的演绎尚未核对，请稍后重新打开剧本补发并核对。'
                                        : '本次演绎已记下，但公开档案尚未发布，请稍后重新打开剧本补发。',
                                    true
                                );
                            } else {
                                setFeedback(
                                    receiptOlderOrUnconfirmed
                                        ? 'theater.memoryOlderSavedPublishUnverified'
                                        : 'theater.memorySavedPublishUnverified',
                                    receiptOlderOrUnconfirmed
                                        ? '较早的演绎已记下，但暂时无法确认公开档案是否已发布，且较新的演绎尚未核对，请重新打开剧本核对。'
                                        : '本次演绎已记下，但暂时无法确认公开档案是否已发布，请重新打开剧本核对。',
                                    true
                                );
                            }
                        }
                        return;
                    }
                    publishedArchiveRequestEpoch = memoryArchivesRequestEpoch;
                    if (receiptClearedForSelectionHandoff()) {
                        // 旧回执已被选剧确认替换/不存在：不恢复询问或显示成功提示，只让当前详情看到刚发布的档案。
                        // 当前回执可能属于另一个剧本或更新的回执，保持不动。
                        renderActions();
                        if (promptModalOwned()) hideModal();
                        releasePromptOwnership();
                        if (promptScopeMatches()) await settlePublishedArchiveList(publishedArchiveRequestEpoch);
                        return;
                    }
                    if (!state.session) {
                        // 发布成功但同剧本重选正在读取进度：此时无法确认回执是否已是最新，先保留回执，
                        // 不调用 finishDecidedReceipt/announceDecidedSaved 清回执或覆盖进度错误。
                        renderActions();
                        if (promptCharacterEpoch === characterEpoch && state.storyId === promptStoryId && !state.sessionLoading && !state.sessionStatusUnknown) {
                            setFeedback('theater.memoryOlderPublishedUnverified', '较早的演绎已记下，但暂时无法核对较新演绎是否已记录，请重新核对。', true);
                        }
                        return;
                    }
                    var confirmedPublishedSessionRevision = Math.max(Number(state.session.revision || 0), promptSessionRevision);
                    if (Number(receipt.revision || 0) < confirmedPublishedSessionRevision) {
                        // 补发期间会话可能又结束了一次：确认当前服务端回执，若确有更新的待处理回执则交回串行流程继续询问。
                        // 旧档已经发布成功；较新演绎的核对失败不能当成“全部记下”，也不能丢掉较重查入口。
                        var publishedSelectionStale = false;
                        while (true) {
                            var publishedActive = null;
                            var publishedSelectionEpoch = storySelectionEpoch;
                            try {
                                publishedActive = await requestJson(api.active + '?story_id=' + encodeURIComponent(receipt.story_id) + castQuery('&'));
                            } catch (_) {
                                publishedActive = null;
                            }
                            if (state.pendingEnd !== receipt && !receiptClearedForSelectionHandoff()) return;
                            if (clearStalePublishedPrompt()) return;
                            // 核对期间若发生了新的选剧读取（包括再次选择同一剧本），旧快照不得覆盖当前会话或解除较新的未知锁；
                            // 旧档本身已发布成功，仍清理旧回执并刷新档案，但不能用保存成功提示覆盖较新的读取错误。
                            if (publishedSelectionEpoch !== storySelectionEpoch) {
                                publishedSelectionStale = true;
                                break;
                            }
                            if (publishedActive && publishedActive._status === 404) {
                                // 同一绑定与剧本下已没有活动会话，旧档发布即可收尾。
                                break;
                            }
                            if (publishedActive && publishedActive.ok === true && publishedActive.session) {
                                if (String(publishedActive.session.session_id || '') === String(receipt.session_id || '')) {
                                    adoptConfirmedSession(publishedActive.session);
                                    var newerReceipt = pendingReceiptFromActive(publishedActive, receipt.story_id, '');
                                    if (
                                        newerReceipt
                                        && (
                                            String(newerReceipt.end_receipt_id || '') !== String(receipt.end_receipt_id || '')
                                            || Number(newerReceipt.revision || 0) > Number(receipt.revision || 0)
                                        )
                                    ) {
                                        if (promptModalOwned()) hideModal();
                                        state.pendingEnd = newerReceipt;
                                        renderActions();
                                        return;
                                    }
                                }
                                break;
                            }
                            // 核对接口失败：保持弹窗归属，说明旧档已记下但较新演绎尚未核对，并提供重新核对入口。
                            setModalBusy(false);
                            var recheckNewer = await showModal({
                                title: t('theater.memoryOlderPublishedTitle', '较早的演绎已记下'),
                                body: t('theater.memoryOlderPublishedUnverified', '较早的演绎已记下，但暂时无法核对较新演绎是否已记录，请重新核对。'),
                                cancelLabel: t('theater.memoryCheckLater', '稍后核对'),
                                confirmLabel: t('theater.memoryNewerCheckRetry', '重新核对较新演绎'),
                                persistent: true
                            }, promptModalHooks());
                            if (stalePromptModal()) return;
                            if (clearStalePublishedPrompt()) return;
                            if (!recheckNewer) {
                                if (state.pendingEnd === receipt) state.pendingEnd = null;
                                renderActions();
                                hideModal();
                                releasePromptOwnership();
                                // 旧档已发布成功；弹窗关闭后让档案恢复在后台完成，先解除结束流程的忙碌状态，
                                // 后台恢复仍按剧本、角色和请求世代校验，不覆盖在途有效读取或已经显示的错误。
                                recoverPublishedArchivesAfterDecision();
                                return;
                            }
                            setModalBusy(true);
                            $('theater-modal-body').textContent = t('theater.memoryChecking', '正在核对本次演绎是否已记录...');
                        }
                        if (state.pendingEnd !== receipt && !receiptClearedForSelectionHandoff()) return;
                        if (promptModalOwned()) hideModal();
                        if (publishedSelectionStale) {
                            // 仅清理已发布的旧回执；较新演绎的读取错误/未知锁保持原样，档案列表按需静默刷新。
                            await finishDecidedReceipt(false);
                            releasePromptOwnership();
                            if (promptScopeMatches()) {
                                await settlePublishedArchiveList(publishedArchiveRequestEpoch);
                            }
                            return;
                        }
                    }
                    await finishDecidedReceipt(true);
                    return;
                }
                if (verifyOnly) {
                    // 保存结果尚未核对清楚前不重新提供会与 written 回执冲突的跳过选项；
                    // 玩家可以先「稍后核对」退出，不清本地回执状态也不发送跳过，重新打开剧本后再核对。
                    var retryCheck = await showModal({
                        title: t('theater.memoryOutcomeUnknownTitle', '无法确认记录状态'),
                        body: receipt.archive_status === 'writing'
                            ? t('theater.memoryWritingRecoverBody', '上次记录可能中断，重试核对会按原请求重新保存本次演绎。')
                            : t('theater.memoryOutcomeUnknown', '暂时无法确认本次演绎是否已记录，请重试核对。'),
                        cancelLabel: t('theater.memoryCheckLater', '稍后核对'),
                        confirmLabel: t('theater.memoryCheckRetry', '重试核对'),
                        persistent: true
                    }, promptModalHooks());
                    if (stalePromptModal()) break;
                    if (!retryCheck) {
                        if (state.pendingEnd === receipt) state.pendingEnd = null;
                        renderActions();
                        hideModal();
                        return;
                    }
                    setModalBusy(true);
                    $('theater-modal-body').textContent = t('theater.memoryChecking', '正在核对本次演绎是否已记录...');
                    var verifiedOutcome = await readArchiveOutcome();
                    if (state.pendingEnd !== receipt || !promptModalOwned()) {
                        // 旧回执核对期间若已换成新弹窗，不得恢复其按钮或收起它。
                        if (promptModalOwned()) hideModal();
                        return;
                    }
                    setModalBusy(false);
                    if (verifiedOutcome === 'written-pending') {
                        receipt.public_pending = true;
                        hideModal();
                        continue;
                    }
                    if (verifiedOutcome === 'written') {
                        await finishDecidedReceipt(true);
                        return;
                    }
                    if (verifiedOutcome === 'writing') {
                        // The previous process may have stopped after persisting "writing". The archive
                        // route accepts the same archive_request_id and serializes same-receipt writes,
                        // so retrying here either waits for a live write or recovers an interrupted one.
                        $('theater-modal-body').textContent = t('theater.memoryRecovering', '正在重新保存上次中断的演绎记录...');
                        setModalBusy(true);
                        var recoveryResult;
                        try {
                            recoveryResult = await requestJson(api.archive, {
                                method: 'POST',
                                body: {
                                    story_id: receipt.story_id,
                                    session_id: receipt.session_id,
                                    revision: receipt.revision,
                                    end_receipt_id: receipt.end_receipt_id,
                                    archive_request_id: receipt.archive_request_id || createId('theater_archive_')
                                }
                            });
                        } catch (_) {
                            recoveryResult = { ok: false };
                        }
                        if (state.pendingEnd !== receipt || !promptModalOwned()) {
                            if (promptModalOwned()) hideModal();
                            return;
                        }
                        setModalBusy(false);
                        if (recoveryResult && recoveryResult.ok === true) {
                            if (recoveryResult.archive_public_pending === true) {
                                receipt.public_pending = true;
                                hideModal();
                                continue;
                            }
                            await finishDecidedReceipt(true);
                            return;
                        }
                        if (recoveryResult && recoveryResult.archive_status === 'written') {
                            if (recoveryResult.archive_public_pending === true) {
                                receipt.public_pending = true;
                                hideModal();
                                continue;
                            }
                            await finishDecidedReceipt(true);
                            return;
                        }
                        if (recoveryResult && recoveryResult.reason === 'numeric_archive_already_skipped') {
                            await finishDecidedReceipt(false);
                            return;
                        }
                        if (recoveryResult && recoveryResult.archive_status === 'pending') {
                            verifyOnly = false;
                            archiveFailed = true;
                            $('theater-modal-error').hidden = false;
                            $('theater-modal-error').textContent = t('theater.memorySaveFailed', '演绎记录写入失败，请稍后重试。');
                            continue;
                        }
                        continue;
                    }
                    if (verifiedOutcome === 'skipped' || verifiedOutcome === 'stale' || verifiedOutcome === 'gone') {
                        await finishDecidedReceipt(false);
                        return;
                    }
                    if (verifiedOutcome === 'pending') {
                        verifyOnly = false;
                        archiveFailed = true;
                        $('theater-modal-error').hidden = false;
                        $('theater-modal-error').textContent = t('theater.memorySaveFailed', '演绎记录写入失败，请稍后重试。');
                        continue;
                    }
                    continue;
                }
                var remember = await showModal({
                    title: t('theater.rememberPerformanceTitle', '是否让 N.E.K.O 记下本次演绎内容？'),
                    body: t('theater.rememberPerformanceRetentionBody', '猫娘的日常记忆只保留公开摘要，这份摘要也会作为你们的共同经历长期保留，以后聊天时她可能会想起；完整公开演绎保存在小剧场档案中。隐藏数值与路线条件不会写入。选择暂不记录则不会写入；之后忘记该剧本时，这些内容会一并清除。'),
                    cancelLabel: t('theater.skipMemory', '暂不记录'), confirmLabel: t('theater.saveMemory', '记下本次演绎'),
                    persistent: true, keepError: archiveFailed
                }, promptModalHooks());
                if (stalePromptModal()) {
                    // 角色切换等程序化关闭不等于玩家选择“暂不记录”，不得发送 skip 请求。
                    break;
                }
                if (state.pendingEnd !== receipt) {
                    if (promptModalOwned()) hideModal();
                    break;
                }
                if (!promptModalOwned()) break;
                var body = { story_id: receipt.story_id, session_id: receipt.session_id, revision: receipt.revision, end_receipt_id: receipt.end_receipt_id };
                setModalBusy(true);
                $('theater-modal-body').textContent = remember
                    ? t('theater.memorySaving', '正在记录本次演绎...')
                    : t('theater.memorySkipping', '正在保留本次选择...');
                var result;
                try {
                    result = await requestJson(remember ? api.archive : api.skipArchive, {
                        method: 'POST',
                        body: Object.assign(body, remember ? { archive_request_id: receipt.archive_request_id } : {})
                    });
                } catch (_) {
                    result = { ok: false };
                }
                if (state.pendingEnd !== receipt || !promptModalOwned()) {
                    if (promptModalOwned()) hideModal();
                    break;
                }
                setModalBusy(false);
                if (!result || !result.ok) {
                    if (remember && result && result.archive_status === 'written') {
                        // 摘要已经确认写入，只缺冷档发布时继续补发；没有待发布副本则直接按已完成处理，
                        // 不再提供会与 written 回执冲突的保存/跳过。
                        if (result.archive_public_pending === true) {
                            receipt.public_pending = true;
                            hideModal();
                            continue;
                        }
                        await finishDecidedReceipt(true);
                        return;
                    }
                    if (!remember && result && result.reason === 'numeric_archive_already_written') {
                        // 跳过时发现摘要其实已写入：重新核对并结束旧询问，绝不重新提供跳过。
                        $('theater-modal-body').textContent = t('theater.memoryChecking', '正在核对本次演绎是否已记录...');
                        setModalBusy(true);
                        var skipOutcome = await readArchiveOutcome();
                        if (state.pendingEnd !== receipt || !promptModalOwned()) {
                            if (promptModalOwned()) hideModal();
                            return;
                        }
                        setModalBusy(false);
                        if (skipOutcome === 'written-pending') {
                            receipt.public_pending = true;
                            hideModal();
                            continue;
                        }
                        if (skipOutcome === 'written') {
                            await finishDecidedReceipt(true);
                            return;
                        }
                        if (skipOutcome === 'skipped' || skipOutcome === 'stale' || skipOutcome === 'gone') {
                            await finishDecidedReceipt(false);
                            return;
                        }
                        verifyOnly = true;
                        continue;
                    }
                    if (remember) {
                        // 保存结果不明（网络中断或响应未带写入状态）：先回读同一会话与回执，再决定是否恢复保存/跳过。
                        $('theater-modal-body').textContent = t('theater.memoryChecking', '正在核对本次演绎是否已记录...');
                        setModalBusy(true);
                        var outcome = await readArchiveOutcome();
                        if (state.pendingEnd !== receipt || !promptModalOwned()) {
                            if (promptModalOwned()) hideModal();
                            return;
                        }
                        setModalBusy(false);
                        if (outcome === 'written-pending') {
                            receipt.public_pending = true;
                            hideModal();
                            continue;
                        }
                        if (outcome === 'written') {
                            await finishDecidedReceipt(true);
                            return;
                        }
                        if (outcome === 'skipped' || outcome === 'stale' || outcome === 'gone') {
                            await finishDecidedReceipt(false);
                            return;
                        }
                        if (outcome === 'pending') {
                            archiveFailed = true;
                            $('theater-modal-error').hidden = false;
                            $('theater-modal-error').textContent = t('theater.memorySaveFailed', '演绎记录写入失败，请稍后重试。');
                            continue;
                        }
                        verifyOnly = true;
                        continue;
                    }
                    archiveFailed = true;
                    $('theater-modal-error').hidden = false;
                    $('theater-modal-error').textContent = t('theater.memorySaveFailed', '演绎记录写入失败，请稍后重试。');
                    continue;
                }
                if (remember && result && result.archive_public_pending === true) {
                    // 摘要已写入但仍缺冷档发布：释放回执且不在同一流程里循环补发，明确说明已记下但公开档案待补发；
                    // 重新打开剧本后由 /session/active 带回补发状态。
                    if (state.pendingEnd === receipt) state.pendingEnd = null;
                    renderActions();
                    hideModal();
                    if (promptCharacterEpoch === characterEpoch && state.storyId === promptStoryId) {
                        setFeedback('theater.memorySavedPublishPending', '本次演绎已记下，但公开档案尚未发布，请稍后重新打开剧本补发。', true);
                    }
                    return;
                }
                await finishDecidedReceipt(Boolean(remember));
                break;
            }
        } finally {
            if (memoryPromptOwnerToken === promptOwnerToken) {
                memoryPromptOwnerToken = null;
                state.memoryPromptActive = false;
                // 处理旧回执期间若收到更新回执，释放串行闸门后继续消费新事实。
                if (state.pendingEnd && state.pendingEnd !== receipt) {
                    maybePromptMemory().catch(function () {
                        setFeedback('theater.memorySaveFailed', '演绎记录写入失败，请稍后重试。', true);
                    });
                }
            }
        }
    }
    var memoryListEpoch = 0;
    async function loadMemoryStories(expectedCharacterEpoch, expectedListEpoch, preferredStoryId, expectedSelectionEpoch, expectedManualSelectionEpoch) {
        var result;
        try { result = await requestJson(api.memoryStories + castQuery('?')); } catch (_) { result = {ok: false}; }
        if (characterEpoch !== expectedCharacterEpoch || memoryListEpoch !== expectedListEpoch) return;
        if (!result.ok || result.character_id !== state.characterId) {
            setFeedback('theater.memoryStoryListFailed', '保留的剧本记忆暂时无法读取，请重新加载。', true);
            return;
        }
        (result.stories || []).forEach(function (story) {
            if (!state.stories.some(function (existing) { return existing.story_id === story.story_id; })) state.stories.push(story);
        });
        renderStories();
        // An installed fallback must not discard a requested memory-only story.
        // Any later selection, including A -> B -> A or clicking A while it loads, takes precedence.
        if (storySelectionEpoch === expectedSelectionEpoch && manualSelectionEpoch === expectedManualSelectionEpoch) {
            var preferred = state.stories.find(function (story) { return String(story.story_id) === preferredStoryId; });
            if (preferred && state.storyId !== preferredStoryId) await selectStory(preferredStoryId, true);
            else if (!state.storyId && state.stories.length) await selectStory(String(state.stories[0].story_id), true);
        }
        if (result.memory_available === false) setFeedback('theater.memoryStoryListFailed', '保留的剧本记忆暂时无法读取，请重新加载。', true);
    }
    async function loadStories(preferredStoryId, expectedCharacterEpoch, manualSelectionEpochAtStart, fromStoriesRetry) {
        var listEpoch = ++memoryListEpoch;
        if (fromStoriesRetry === true) {
            storiesRetryListEpoch = listEpoch;
            if (expectedCharacterEpoch !== undefined) storiesRetryCharacterEpoch = expectedCharacterEpoch;
        }
        var storiesCharacterEpoch = expectedCharacterEpoch === undefined
            ? characterEpoch
            : expectedCharacterEpoch;
        setStatus('theater.loading', '正在准备舞台...');
        var listCastCharacterId = state.castCharacterId;
        var inFlightEntry = { castId: listCastCharacterId, characterEpoch: storiesCharacterEpoch, listEpoch: listEpoch };
        storiesInFlightRequests.push(inFlightEntry);
        try {
            var result = await requestJson(api.stories + castQuery('?'));
            if (!result.ok || !Array.isArray(result.stories)) throw new Error('stories_failed');
            // 列表请求可能并行（如重试期间导入）：只让最后发出的列表请求提交结果或发布失败。
            if (listEpoch !== memoryListEpoch) return false;
            if (storiesCharacterEpoch !== characterEpoch) return false;
        } catch (error) {
            if (listEpoch !== memoryListEpoch) return false;
            // 失败的是旧绑定的请求时，先按当前已确认的绑定重读，不把旧请求的失败发布成本角色的列表错误。
            if (
                storiesCharacterEpoch === characterEpoch
                && String(listCastCharacterId || '') !== String(state.castCharacterId || '')
            ) {
                return loadStories(preferredStoryId, expectedCharacterEpoch, manualSelectionEpochAtStart, fromStoriesRetry);
            }
            if (storiesCharacterEpoch === characterEpoch) {
                storiesReadFailed = true;
                renderActions();
            }
            throw error;
        } finally {
            var pendingStoryIndex = storiesInFlightRequests.indexOf(inFlightEntry);
            if (pendingStoryIndex >= 0) storiesInFlightRequests.splice(pendingStoryIndex, 1);
        }
        // 读取期间登台角色变化（例如开关读取晚于列表返回），这份列表属于旧绑定，按新绑定重读。
        if (state.castCharacterId !== listCastCharacterId) return loadStories(preferredStoryId, expectedCharacterEpoch, manualSelectionEpochAtStart, fromStoriesRetry);
        storiesReadFailed = false;
        state.stories = result.stories;
        state.characterId = String(result.character_id || '');
        currentCharacterPathConfirmed = result.current_character === true;
        // 列表已按 listCastCharacterId 提交过：空列表同样算提交，调用方据此判断是否要按新绑定重读。
        storiesPublishedCastId = listCastCharacterId;
        var queryStoryId = new URLSearchParams(window.location.search).get('story_id') || '';
        var requestedStoryId = preferredStoryId || queryStoryId;
        // 重试/重读期间玩家手动选择了仍在新列表中的剧本时保留该选择；否则沿用原有回退逻辑。
        if (
            manualSelectionEpochAtStart !== undefined
            && manualSelectionEpoch !== manualSelectionEpochAtStart
            && state.stories.some(function (story) { return String(story.story_id) === String(state.storyId || ''); })
        ) {
            requestedStoryId = state.storyId;
        }
        state.storyId = requestedStoryId || String((state.stories[0] || {}).story_id || '');
        if (!state.stories.some(function (story) { return String(story.story_id) === state.storyId; })) state.storyId = String((state.stories[0] || {}).story_id || '');
        state.sessionLoading = Boolean(state.storyId && !(selectedStory() || {}).memory_only);
        state.sessionStatusUnknown = false;
        detailTransitionEpoch = 0;
        pendingLocaleDetailRender = false;
        setDetailLeaving($('theater-detail-content'), false);
        renderStories(); renderDetail();
        // 导入/删除期间 loadStories 也会在 busy 状态内运行，允许这一次内部详情刷新。
        var initialManualSelectionEpoch = manualSelectionEpoch;
        var initialSelectionEpoch = storySelectionEpoch;
        if (state.storyId) {
            var selectionPromise = selectStory(state.storyId, true);
            initialSelectionEpoch = storySelectionEpoch;
            await selectionPromise;
        } else setStatus('theater.ready', '就绪');
        // Memory-server reads do not delay starting an installed story.
        loadMemoryStories(storiesCharacterEpoch, listEpoch, requestedStoryId, initialSelectionEpoch, initialManualSelectionEpoch).catch(function () {
            if (memoryListEpoch === listEpoch) setFeedback('theater.memoryStoryListFailed', '保留的剧本记忆暂时无法读取，请重新加载。', true);
        });
        return true;
    }
    // 本体结束演绎后只传定位回执；选择页重新读取服务端状态再显示询问。
    function handleCrossWindowMessage(event) {
        if (event && event.origin && event.origin !== window.location.origin) return;
        var message = event && event.data;
        if (!message || typeof message !== 'object') return;
        if (String(message.action || '').indexOf('theater:') === 0 && message.schema !== MESSAGE_SCHEMA) return;
        if (message.action === 'theater:market-opened' && !state.busy && !hasOwnPendingEnd() && !state.memoryPromptActive) {
            // Market replaces an idle local library left behind after exit; keep unfinished memory decisions.
            window.close();
        } else if (message.action === 'theater:post-end' && message.story_id && message.session_id && message.end_receipt_id) {
            postMessage({action: 'theater:post-end-accepted', end_receipt_id: message.end_receipt_id});
            // BroadcastChannel、opener 或重复 ready 都可能重送同一事实；按服务端稳定回执 ID 去重。
            if (state.pendingEnd && state.pendingEnd.end_receipt_id === message.end_receipt_id) return;
            // 本体侧通知不带选角：按当前页面绑定的 Session 补上这场演绎的角色，核对回执时才有依据。
            state.pendingEnd = Object.assign({}, message, {
                character_id: String(message.character_id || (state.session && state.session.character_id) || ''),
                candidate: true,
            });
            if (state.busy) pendingEndSelection = state.pendingEnd;
            else selectPendingEnd(state.pendingEnd);
        } else if (message.action === 'catgirl_switched') {
            // The remembered cast choice depends on the current character; require a fresh
            // switch-state and roster read before the cast controls become available again.
            castOptionsLoaded = false;
            castRosterLoaded = false;
            castRosterReadFailed = false;
            if (castSaveVerification) {
                // 结果待核实时先作废旧角色视图并保留核实状态；新世代核对出确认绑定后再重载，
                // 不能用尚未确认的乐观绑定先请求列表。
                castCharacterReloadDeferred = true;
                invalidateCharacterView();
                return;
            }
            // 清除旧角色详情和确认框，并让所有已经发出的同 story_id 请求失效。
            // 先递增角色世代再读登台选项，读取必须落在新世代上；确认前不能按旧登台角色请求列表
            // （选角已关闭或旧候选失效时会被 409 拒绝并短暂显示加载失败）。确认结果不是过期链路时，
            // 再按确认后的绑定重载列表；过期链路直接退出，避免再次作废更新链路的视图。
            invalidateCharacterView();
            loadCastOptions().then(function (outcome) {
                // 保存期间发出的读取一定过期：保存收尾会按服务端确认的绑定重载，届时再重读列表。
                if (outcome.stale) return;
                // 确认期间已有按同一世代发出的列表请求（例如导入成功后的刷新）时，由它接手续读并保留
                // 它携带的新剧本选择；这里再重载会作废这次读取，页面提示导入成功却仍选中旧剧本。
                if (hasStoriesRequestInFlightForCurrentEpoch()) return;
                return reloadStoriesForCharacter();
            }).catch(function () {});
        }
    }
    function invalidateCharacterView() {
        characterEpoch += 1;
        // 旧角色世代的列表请求已经作废，不能再让它们把新绑定挡在未就绪状态。
        storiesInFlightRequests.splice(0);
        state.characterId = '';
        currentCharacterPathConfirmed = false;
        state.pendingEnd = null;
        state.session = null;
        state.sessionLoading = false;
        state.sessionStatusUnknown = false;
        memoryArchivesRequestEpoch += 1;
        state.archives = [];
        modalQueue.splice(0).forEach(function (request) { request.resolve(false); });
        hideModal();
        setFeedback('');
        detailTransitionEpoch = 0;
        pendingLocaleDetailRender = false;
        setDetailLeaving($('theater-detail-content'), false);
        renderDetail();
        return characterEpoch;
    }
    // 页面绑定的角色变化后（切换猫娘或改选登台角色），让所有已经发出的同 story_id 请求失效，再按新角色重新读取列表、进度与档案。
    // 名册重试触发的重载沿用列表重试的提交保护：
    // - guardDetailCommit 为真时按本次重载推进后的世代置 storiesRetryInFlight/storiesRetryOwner，
    //   并把保护绑定到这次列表请求的世代：已被更新列表取代的请求不再锁住操作；
    // - keepSession 为真时绑定未变、视图仍有效，只重读列表并保留已加载的会话与详情。
    async function reloadStoriesForCharacter(manualSelectionEpochAtStart, guardDetailCommit, keepSession) {
        var switchCharacterEpoch = keepSession === true ? characterEpoch : invalidateCharacterView();
        // 需要时按列表重试的同款提交保护：重载期间停用开演/续演/结束与确认后的提交点，
        // 免得新发起的请求落在重载推进之后的世代里被丢弃。
        var ownGuard = guardDetailCommit === true ? {} : null;
        if (ownGuard) {
            storiesRetryOwner = ownGuard;
            storiesRetryInFlight = true;
            storiesRetryCharacterEpoch = switchCharacterEpoch;
            storiesRetryListEpoch = null;
            renderActions();
        }
        var selectedStoryId = state.storyId;
        var reloadManualSelectionEpoch = manualSelectionEpochAtStart === undefined
            ? manualSelectionEpoch
            : manualSelectionEpochAtStart;
        try {
            // 第四个参数让保护绑定到这次列表请求的世代，旧请求被更新列表取代后不再锁住按钮。
            await loadStories(selectedStoryId, switchCharacterEpoch, reloadManualSelectionEpoch, ownGuard !== null);
        } catch (_) {
            // 只允许当前这次重读发布失败状态；角色再次切换后旧请求的失败不覆盖新状态。
            if (switchCharacterEpoch !== characterEpoch) return;
            setStatus('theater.failed', '出错了');
            setFeedback('theater.storyListFailed', '剧本列表加载失败，请重新加载。', true);
        } finally {
            if (ownGuard && storiesRetryOwner === ownGuard) {
                storiesRetryOwner = null;
                storiesRetryInFlight = false;
                storiesRetryListEpoch = null;
                renderActions();
            }
        }
    }
    async function retryStoryListLoad() {
        if (state.busy || storiesRetryBlocksDetailCommit()) return;
        var ownRetry = {};
        storiesRetryOwner = ownRetry;
        storiesRetryInFlight = true;
        storiesRetryCharacterEpoch = characterEpoch;
        storiesRetryListEpoch = null;
        var retryManualSelectionEpoch = manualSelectionEpoch;
        var retryCharacterEpoch = characterEpoch;
        var selectedStoryId = state.storyId;
        // 同一已确认绑定下的列表重试只重读列表，保留已加载的会话与详情；只有绑定尚未确认时才作废旧角色视图，
        // 避免列表再次失败时把原本可继续或结束的会话入口一起清掉。
        if (!bindingReady()) {
            retryCharacterEpoch = invalidateCharacterView();
            storiesRetryCharacterEpoch = retryCharacterEpoch;
            selectedStoryId = state.storyId;
        }
        renderActions();
        try {
            // 列表重试会开启新的角色世代，首次加载仍在途的选角状态读取会作为旧响应被丢弃；
            // 若开关状态尚未确认，必须在本世代补读，否则列表成功后页面仍会因绑定未确认而锁住。
            if (!castOptionsLoaded) {
                await loadCastOptions();
                if (retryCharacterEpoch !== characterEpoch) return;
            }
            await loadStories(selectedStoryId, retryCharacterEpoch, retryManualSelectionEpoch, true);
        } catch (_) {
            if (retryCharacterEpoch !== characterEpoch) return;
            setStatus('theater.failed', '出错了');
            setFeedback('theater.storyListFailed', '剧本列表加载失败，请重新加载。', true);
        } finally {
            if (storiesRetryOwner === ownRetry) {
                storiesRetryOwner = null;
                storiesRetryInFlight = false;
                storiesRetryListEpoch = null;
            }
            renderActions();
        }
    }
    function bindModalKeyboard() {
        $('theater-modal-cancel').addEventListener('click', function () { closeModal(false, this); });
        $('theater-modal-confirm').addEventListener('click', function () { closeModal(true, this); });
        document.addEventListener('keydown', function (event) {
            if ($('theater-modal').hidden) return;
            if (event.key === 'Escape') {
                event.preventDefault();
                if (!modalEscapeDisabled) closeModal(false);
                return;
            }
            if (event.key !== 'Tab') return;
            var buttons = [$('theater-modal-cancel'), $('theater-modal-confirm')].filter(function (node) { return !node.disabled && !node.hidden; });
            if (!buttons.length) return;
            var index = buttons.indexOf(document.activeElement);
            if (index < 0) { event.preventDefault(); buttons[event.shiftKey ? buttons.length - 1 : 0].focus(); return; }
            if (event.shiftKey && (index <= 0)) { event.preventDefault(); buttons[buttons.length - 1].focus(); }
            else if (!event.shiftKey && index === buttons.length - 1) { event.preventDefault(); buttons[0].focus(); }
        });
    }
    // Publish the named selector window in the shared registry used by common_dialogs.js
    // openOrFocusWindow, so windows without its handle (e.g. a market window) can focus it.
    function registerSelectorNamedWindow() {
        var name = 'neko_theater';
        if (window.name !== name) return;
        var key = 'neko:named-window:' + name;
        var focusKey = 'neko:named-window-focus:' + name;
        var timer = 0;
        var channel = null;
        function mark() {
            try { window.localStorage.setItem(key, JSON.stringify({url: window.location.href, timestamp: Date.now()})); } catch (_) {}
        }
        var handledRequestIds = [];
        function focusSelf(data) {
            if (!data || data.windowName !== name || data.type !== 'neko:named-window-focus') return;
            // The same request arrives over both BroadcastChannel and storage; handle it once.
            if (data.requestId) {
                if (handledRequestIds.indexOf(data.requestId) !== -1) return;
                handledRequestIds.push(data.requestId);
                if (handledRequestIds.length > 16) handledRequestIds.shift();
            }
            var api = window.nekoWindowControl;
            var restored = api && typeof api.restore === 'function'
                ? Promise.resolve().then(function () { return api.restore(); }).catch(function () {})
                : Promise.resolve();
            restored.then(function () {
                try { window.focus(); } catch (_) {}
                // The ack means "a live selector took over", so the market window may close.
                // A failed restore still leaves this selector open, so it is acknowledged too.
                if (data.requestId && channel) {
                    try { channel.postMessage({type: 'neko:named-window-focus-ack', windowName: name, requestId: data.requestId}); } catch (_) {}
                }
            });
        }
        function start() {
            mark();
            if (!timer) timer = window.setInterval(mark, 1000);
            if (!channel && typeof BroadcastChannel !== 'undefined') {
                try { channel = new BroadcastChannel('neko:named-window'); channel.onmessage = function (event) { focusSelf(event.data); }; } catch (_) { channel = null; }
            }
        }
        function stop() {
            if (timer) { window.clearInterval(timer); timer = 0; }
            try { window.localStorage.removeItem(key); } catch (_) {}
            if (channel) { try { channel.close(); } catch (_) {} channel = null; }
        }
        window.addEventListener('storage', function (event) {
            if (event.key !== focusKey || !event.newValue) return;
            try { focusSelf(JSON.parse(event.newValue)); } catch (_) {}
        });
        window.addEventListener('pageshow', start);
        window.addEventListener('pagehide', stop);
        // Background tabs throttle the interval; refresh whenever the selector is seen again.
        document.addEventListener('visibilitychange', function () { if (timer) mark(); });
        window.addEventListener('focus', function () { if (timer) mark(); });
        start();
    }
    document.addEventListener('DOMContentLoaded', function () {
        // Market entry is only a connection page, never a local selector or end-receipt consumer.
        if (new URLSearchParams(window.location.search).has('market') && window.nekoTheaterMarket) {
            window.nekoTheaterMarket.redirectSelector();
            return;
        }
        registerSelectorNamedWindow();
        if (typeof BroadcastChannel !== 'undefined') {
            try { state.channel = new BroadcastChannel('neko_page_channel'); state.channel.addEventListener('message', handleCrossWindowMessage); } catch (_) { state.channel = null; }
        }
        window.addEventListener('message', handleCrossWindowMessage);
        // 剧本列表通常先于 i18n 渲染完成；脚本写入的提示、徽章和记忆行没有 data-i18n，语言就绪后需重绘。
        // 切剧离场期间先只更新列表语言，详情重绘延后到当前选择提交或取消后执行，避免新剧本标题与旧会话混合渲染。
        window.addEventListener('localechange', function () {
            renderStories();
            // renderDetail() returns early for an empty story library, so refresh the cast
            // select independently to keep its "follow current character" option localized.
            renderCast();
            if (detailTransitionEpoch) {
                pendingLocaleDetailRender = true;
                return;
            }
            renderDetail();
        });
        watchStatusOverflow();
        bindModalKeyboard();
        $('theater-market-btn').addEventListener('click', function () {
            if (state.busy || hasOwnPendingEnd() || state.memoryPromptActive) return;
            // Reuse this window: closing an Electron opener also closes its market child.
            window.location.assign('/theater?market=browse');
        });
        $('theater-import-btn').addEventListener('click', function () { $('theater-import-input').click(); });
        $('theater-empty-import-btn').addEventListener('click', function () { $('theater-import-input').click(); });
        $('theater-import-input').addEventListener('change', function () { importStory(this.files && this.files[0]); });
        $('theater-start-btn').addEventListener('click', beginSession);
        $('theater-continue-btn').addEventListener('click', continueSession);
        $('theater-end-btn').addEventListener('click', endSession);
        $('theater-delete-btn').addEventListener('click', deleteStory);
        $('theater-forget-memory-btn').addEventListener('click', forgetStoryMemory);
        $('theater-cast-toggle').addEventListener('change', function () {
            saveCastOptions(this.checked, state.castCharacterId);
        });
        $('theater-cast-select').addEventListener('change', function () {
            saveCastOptions(true, this.value);
        });
        var castRetryButton = $('theater-cast-retry-btn');
        if (castRetryButton) castRetryButton.addEventListener('click', function () {
            if (castOptionsReadFailed) {
                retryLoadCastOptions().catch(function () {
                    castOptionsReadFailed = !castOptionsLoaded;
                    renderActions();
                });
                return;
            }
            if (storiesReadFailed) {
                retryStoryListLoad().catch(function () {
                    setStatus('theater.failed', '出错了');
                    setFeedback('theater.storyListFailed', '剧本列表加载失败，请重新加载。', true);
                    renderActions();
                });
            }
        });
        // 开关读取与剧本列表并行；若读取带来记忆中的登台角色，按该角色重读一次列表、进度和档案。
        // 判据不能用 state.stories.length：没有已安装剧本时列表为空，但同样已经按旧绑定提交过。
        loadCastOptions().then(function (outcome) {
            if (!outcome.ok || !outcome.bindingChanged) return;
            if (storiesPublishedCastId === state.castCharacterId) return;
            // 当前世代仍有列表请求在途（首次加载、导入或重试）时，由它在绑定变化后保留选择目标并按新绑定重读；
            // 没有在途请求接手（例如首次列表已经失败）时，才由初始化流程主动按已确认绑定重读。
            if (hasStoriesRequestInFlightForCurrentEpoch()) return;
            if (storiesPublishedCastId === null && !storiesReadFailed) return;
            return reloadStoriesForCharacter();
        }).catch(function () {});
        loadStories().catch(function () { setStatus('theater.failed', '出错了'); setFeedback('theater.storyListFailed', '剧本列表加载失败，请重新加载。', true); });
        postMessage({ action: 'theater:selector-ready' });
    });
})();

/* Tutorial day selection, persona label and reset flow. */
(function (root) {
    'use strict';

    function createMemoryBrowserTutorialSettings({
        window = root, document = window.document, translate, setElementText, showTutorialResetNotice,
    }) {
        function getTutorialDayLabel(day) {
            return translate('memory.tutorialHomeDayLabel', '第 {{day}} 天', { day: day });
        }

        function getTutorialHomeAllResetSuccessMessage() {
            const fallback = '十五天教程已重置。刷新主页即可从第 1 天开始。';
            if (!window.t || typeof window.t !== 'function') {
                return fallback;
            }
            const translated = window.t('memory.tutorialHomeAllResetSuccess', fallback);
            return translated && translated !== 'memory.tutorialHomeAllResetSuccess' ? translated : fallback;
        }

        // 日期按钮前后的那两个字，取自同一句「第 N 天」：数字前面的和后面的，哪边没有就空着（英文是「Day 1」，后面没有）
        function syncTutorialDayLabels() {
            const panel = document.getElementById('memory-guide-panel');
            if (!panel) return;
            panel.querySelectorAll('[data-tutorial-day]').forEach(function (button) {
                const day = Number(button.dataset.tutorialDay);
                const title = translate('tutorial15.days.d' + day, '');
                const label = [getTutorialDayLabel(day), title].filter(Boolean).join(' · ');
                button.setAttribute('aria-label', label);
                button.title = label;
            });
            const around = getTutorialDayLabel('#').split('#');
            panel.querySelector('[data-tutorial-day-before]').textContent = (around[0] || '').trim();
            panel.querySelector('[data-tutorial-day-after]').textContent = (around[1] || '').trim();
        }

        // 「重新选」改的是应用里当前那位角色，不一定是这一页正看着的那位：标题写谁，每次打开面板时现问一次。
        let tutorialPersonaName = '';
        let tutorialPersonaRequestId = 0;
        function renderTutorialPersonaTitle() {
            setElementText('memory-guide-persona-title', tutorialPersonaName
                ? translate('memory.guidePersonaTitle', '{{name}}的性格', { name: tutorialPersonaName })
                : translate('memory.tutorialPageCurrentPersonality', '当前角色性格'));
        }

        async function refreshTutorialPersonaName() {
            const requestId = ++tutorialPersonaRequestId;
            let name = '';
            try {
                const answer = await (await window.fetch('/api/characters/current_catgirl')).json();
                name = String((answer && answer.current_catgirl) || '');
            } catch (error) {
                console.warn('[MemoryBrowser] Failed to resolve the current character:', error);
            }
            if (requestId !== tutorialPersonaRequestId) return;
            tutorialPersonaName = name;
            renderTutorialPersonaTitle();
        }

        function setTutorialDaysOpen(open) {
            const toggle = document.getElementById('memory-guide-week-toggle');
            const days = document.getElementById('memory-guide-days');
            if (!toggle || !days) return;
            toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
            days.inert = !open;
        }

        // 「新手引导」面板：一页一行。data-tutorial-reset 写着重看的是哪一种：all 全部、home-all 十五天从头、home-day 其中一天、
        // click 点击引导、current_personality 重新选性格，别的是各页自己的引导（值就是那一页的名字）。
        function initTutorialGuide() {
            const panel = document.getElementById('memory-guide-panel');
            if (!panel) return;
            syncTutorialDayLabels();
            renderTutorialPersonaTitle();
            const weekToggle = document.getElementById('memory-guide-week-toggle');
            weekToggle?.addEventListener('click', function () {
                setTutorialDaysOpen(weekToggle.getAttribute('aria-expanded') !== 'true');
            });
            panel.addEventListener('click', function (event) {
                const button = event.target.closest('[data-tutorial-reset]');
                if (!button) return;
                runTutorialReset(button);
            });
        }

        // 一次只走一件，走完以前再点不算数。不把按钮禁用：禁用会让焦点掉回页面上，结果提示关掉以后就回不到这一行了。
        let tutorialResetRunning = false;
        async function runTutorialReset(button) {
            if (tutorialResetRunning) return;
            tutorialResetRunning = true;
            button.setAttribute('aria-busy', 'true');
            const kind = button.dataset.tutorialReset;
            try {
                if (kind === 'click') {
                    await replayClickGuide();
                } else if (kind === 'home-day') {
                    await resetTutorial({ type: 'home-day', pageKey: 'home', day: Number(button.dataset.tutorialDay) });
                } else if (kind === 'home-all') {
                    await resetTutorial({ type: 'home-all', pageKey: 'home' });
                } else {
                    await resetTutorial({ type: 'page', pageKey: kind });
                }
            } finally {
                tutorialResetRunning = false;
                button.removeAttribute('aria-busy');
            }
        }

        async function performTutorialReset(selection) {
            async function syncSevenDayChoice() {
                try {
                    await window.NekoClickGuideState.refresh();
                    await window.NekoClickGuideState.update('choose', { choice: 'seven-day' });
                } catch (error) {
                    console.warn('[MemoryBrowser] Seven-day reset committed; mode sync failed:', error);
                }
            }
            if (selection.type === 'home-day') {
                if (window.NekoYui15Schedule) {
                    await window.NekoYui15Schedule.requestReplay(selection.day);
                    await syncSevenDayChoice();
                    await showTutorialResetNotice(translate('tutorial.reset.daySuccess',
                        '已安排重播第 {{day}} 天，刷新主页即可开始。', { day: selection.day }));
                    return;
                }
                if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetAvatarFloatingGuideDay === 'function') {
                    await window.AvatarFloatingGuideReset.resetAvatarFloatingGuideDay(selection.day, {
                        source: 'memory_browser_reset_select',
                    });
                } else if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetHomeTutorialDay === 'function') {
                    await window.AvatarFloatingGuideReset.resetHomeTutorialDay(selection.day, {
                        source: 'memory_browser_reset_select',
                    });
                } else if (typeof window.resetHomeTutorialDay === 'function') {
                    await window.resetHomeTutorialDay(selection.day, {
                        source: 'memory_browser_reset_select',
                    });
                }
                await syncSevenDayChoice();
                return;
            }
            if (selection.type === 'home-all') {
                if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays === 'function') {
                    await window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays({
                        source: 'memory_browser_reset_home_all',
                    });
                } else if (typeof window.resetAllAvatarFloatingGuideDays === 'function') {
                    await window.resetAllAvatarFloatingGuideDays({
                        source: 'memory_browser_reset_home_all',
                    });
                }
                await syncSevenDayChoice();
                await showTutorialResetNotice(getTutorialHomeAllResetSuccessMessage());
                return;
            }
            if (selection.type === 'page' && typeof window.resetTutorialForPage === 'function') {
                if (selection.pageKey === 'all' && !window.NekoYui15Schedule) {
                    if (window.AvatarFloatingGuideReset && typeof window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays === 'function') {
                        await window.AvatarFloatingGuideReset.resetAllAvatarFloatingGuideDays({
                            source: 'memory_browser_reset_all',
                        });
                    } else if (typeof window.resetAllAvatarFloatingGuideDays === 'function') {
                        await window.resetAllAvatarFloatingGuideDays({
                            source: 'memory_browser_reset_all',
                        });
                    }
                }
                await window.resetTutorialForPage(selection.pageKey);
                if (selection.pageKey === 'all') await syncSevenDayChoice();
            }
        }

        // 以前「重新激活教程」是一颗按钮加二选一的弹窗，现在面板里各是各的一行。
        // 弹窗这条路还留着（window.resetClickGuide），两边选定以后做的是同一件事：commitTutorialReactivation。
        async function resetClickGuide() {
            try {
                const choice = await window.NekoTutorialReactivation.open(commitTutorialReactivation);
                if (choice) await showTutorialResetNotice(choice === 'click'
                    ? translate('clickGuide.resetSuccess', '点击引导已重置，刷新主页即可开始。十五天教程进度保持不变。')
                    : getTutorialHomeAllResetSuccessMessage());
            } catch (error) {
                console.error('[MemoryBrowser] Click guide reset failed:', error);
                await showTutorialResetNotice(translate('clickGuide.saveFailed', '保存失败，请重试。'), { variant: 'error' });
            }
        }

        async function commitTutorialReactivation(choice) {
            if (choice === 'seven-day') {
                const reset = window.AvatarFloatingGuideReset?.resetAllAvatarFloatingGuideDays
                    || window.resetAllAvatarFloatingGuideDays;
                if (!reset) throw new Error('Seven-day reset unavailable');
                await reset({ source: 'memory_browser_reactivate' });
                // The authoritative seven-day reset has committed. Its newer
                // resetHistory supersedes the old click mode even if this
                // auxiliary mode write fails; do not offer a misleading cancel.
                try {
                    await window.NekoClickGuideState.refresh();
                    await window.NekoClickGuideState.update('choose', { choice });
                } catch (error) {
                    console.warn('[MemoryBrowser] Seven-day replay activated; mode sync failed:', error);
                }
                return;
            }
            // Commit the selected mode only after its reset succeeds.
            await window.NekoClickGuideState.refresh();
            await window.NekoClickGuideState.update('choose', { choice });
        }

        // 面板里「主页的点击引导」那一行
        async function replayClickGuide() {
            try {
                await commitTutorialReactivation('click');
                await showTutorialResetNotice(
                    translate('clickGuide.resetSuccess', '点击引导已重置，刷新主页即可开始。十五天教程进度保持不变。')
                );
            } catch (error) {
                console.error('[MemoryBrowser] Click guide reset failed:', error);
                await showTutorialResetNotice(translate('clickGuide.saveFailed', '保存失败，请重试。'), { variant: 'error' });
            }
        }

        async function resetTutorial(selection) {
            try {
                return await performTutorialReset(selection);
            } catch (error) {
                console.error('[MemoryBrowser] 新手教程重置失败:', error);
                await showTutorialResetNotice(
                    translate('tutorial.reset.dayFailed', '新手教程重置失败，请稍后再试。'),
                    { variant: 'error' }
                );
                return false;
            }
        }

        return {
            syncTutorialDayLabels, renderTutorialPersonaTitle, refreshTutorialPersonaName,
            initTutorialGuide, resetClickGuide,
        };
    }

    root.createMemoryBrowserTutorialSettings = createMemoryBrowserTutorialSettings;
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = { createMemoryBrowserTutorialSettings };
    }
})(typeof window !== 'undefined' ? window : globalThis);

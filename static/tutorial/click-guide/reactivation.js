(function (root) {
    'use strict';
    let active = null;
    root.NekoTutorialReactivation = {
        open(save) {
            if (active) return active;
            const t = key => root.t?.('clickGuide.' + key) || key;
            const origin = document.activeElement;
            const wrapper = document.createElement('div');
            wrapper.className = 'click-guide-choice';
            for (const type of ['pointerdown', 'mousedown', 'touchstart', 'click']) {
                wrapper.addEventListener(type, event => event.stopPropagation(), { passive: true });
            }
            const card = document.createElement('section');
            card.className = 'click-guide-card nk-popup nk-popup--sm nk-glass--sky';
            card.setAttribute('role', 'dialog');
            card.setAttribute('aria-modal', 'true');
            card.setAttribute('aria-label', t('choice.title'));
            const head = document.createElement('header');
            head.className = 'nk-popup__head';
            const star = document.createElement('i');
            star.className = 'nk-star nk-star--mark';
            star.setAttribute('aria-hidden', 'true');
            const title = document.createElement('h2');
            title.className = 'nk-popup__title';
            title.textContent = t('choice.title');
            head.append(star, title);
            const content = document.createElement('div');
            content.className = 'nk-card nk-popup__body';
            const description = document.createElement('p');
            description.textContent = t('choice.body');
            content.append(description);
            const actions = document.createElement('div');
            actions.className = 'click-guide-actions nk-popup__foot';
            card.append(head, content, actions);
            wrapper.append(card);
            document.body.append(wrapper);
            let saving = false;
            // 她趴在上沿；窗口矮、头顶放不下时就不出来，免得只露半截（和 runner.js 同一个门槛）
            const fitLean = () => card.classList.toggle('has-lean', card.getBoundingClientRect().top >= 100);
            root.addEventListener('resize', fitLean);
            active = new Promise(resolve => {
                const close = choice => {
                    root.removeEventListener('resize', fitLean);
                    wrapper.remove();
                    origin?.focus();
                    resolve(choice);
                };
                for (const choice of ['click', 'seven-day', null]) {
                    const button = document.createElement('button');
                    button.type = 'button';
                    button.textContent = t(choice === 'click' ? 'choice.click'
                        : choice === 'seven-day' ? 'choice.sevenDay' : 'close');
                    button.className = choice === 'click' ? 'nk-btn nk-btn--primary nk-btn--sm click-guide-next'
                        : choice ? 'nk-btn nk-btn--secondary nk-btn--sm' : 'nk-btn nk-btn--ghost nk-btn--sm click-guide-skip';
                    button.onclick = async () => {
                        if (saving) return;
                        if (!choice) { close(null); return; }
                        saving = true;
                        [...actions.children].forEach(item => { item.disabled = true; });
                        let failed = false;
                        try {
                            await save(choice);
                            close(choice);
                        } catch (_) {
                            failed = true;
                            description.setAttribute('role', 'alert');
                            description.textContent = t('saveFailed');
                            fitLean();
                        } finally {
                            saving = false;
                            [...actions.children].forEach(item => { item.disabled = false; });
                            if (failed) button.focus();
                        }
                    };
                    actions.append(button);
                }
                fitLean();
                wrapper.addEventListener('keydown', event => {
                    if (event.key === 'Escape' && !saving) close(null);
                    if (event.key === 'Tab') {
                        event.preventDefault();
                        const buttons = [...actions.children];
                        const index = buttons.indexOf(document.activeElement);
                        buttons[(index + (event.shiftKey ? 2 : 1)) % 3].focus();
                    }
                });
                actions.firstElementChild.focus();
            }).finally(() => { active = null; });
            return active;
        }
    };
})(window);

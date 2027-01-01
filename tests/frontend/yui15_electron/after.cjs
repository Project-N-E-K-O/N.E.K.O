'use strict';

// Attach via --after to an actual lesson that presses Finish. No call to
// show(), no test-created offer, and no synthetic editor or submit handler.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

// The compact slot may be portalled outside the editor. Both surfaces use
// the same native choice buttons, without a second copy of the spoken line.
const panel = '.composer-choice-slot[data-yui15-after][data-story-node]';
const replyButton = '.composer-choice-option[data-yui15-reply]';
const legacy = '.after-chat-heading, [data-yui15-toggle], [data-yui15-dismiss], [data-yui15-after] .icebreaker-reply-hint';
const editor = '#react-chat-window-root textarea.composer-input';

async function diagnostics(view) {
    const api = window.nekoChatSurfaceProtocol;
    const state = view === 'pet' ? (await api?.dispatchCommand?.({kind:'get-snapshot'}))?.snapshot
        : api?.getLatestSnapshot?.();
    return {
        mode:state?.surfaceMode, visible:state?.visible, owner:state?.ownerLease?.owner,
        presentation:state?.compactPresentation, suppressions:state?.suppressions,
        role:document.body.dataset.chatHostKind, host:window.reactChatWindowHost?.getChatSurfaceMode?.(),
        overlayHidden:document.querySelector('#react-chat-window-overlay')?.hidden,
        bridge:typeof window.Yui15AfterBridge?.mounted,
        story:document.querySelector('[data-yui15-after]')?.dataset.storyNode,
        practice:!!document.querySelector('[data-yui15-practice]'),
        choices:document.querySelectorAll('.composer-choice-slot[data-yui15-after] .composer-choice-option').length,
        oldHeading:!!document.querySelector('.after-chat-heading'),
    };
}

module.exports = async function after(ctx) {
    const {root, day, locale, origin, pet, out, wait, evaluate, hover, delay, report, sameWindow} = ctx;
    const full = ctx.preset === 'full';
    const chat = full ? ctx.windows.fullChat : ctx.chat;
    assert.ok(day >= 2 && day <= 14 && chat && (full || ctx.preset === 'compact'), 'Use an expanded day 2–14 chat');
    assert.equal(ctx.selected(), ctx.preset);
    assert.ok(ctx.desktop, 'Use --same-window or --desktop');
    assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/, 'Use the disposable loopback fixture');
    const plan = ctx.storyPath || 'ABA';
    assert.match(plan, /^(?:[AB]{3}|close:[AB]{1,2})$/, 'Use --story ABA, close:A or close:AB');
    const dismiss = plan.startsWith('close:');
    const route = dismiss ? plan.slice(6) : plan;
    const steps = Array.from(route, (_, i) => route.slice(0, i + 1));
    const audit = report.after = {day, locale, sameWindow, surface:ctx.preset, plan, checks:[], layouts:[], presses:[]};
    const read = async name => {
        const response = await fetch(origin + '/qa/' + name, {redirect:'error'});
        assert.ok(response.ok, 'Use --host tests/frontend/yui15_electron/story_host.py');
        return response.json();
    };
    const noFiles = () => performance.getEntriesByType('resource').filter(entry =>
        /\/static\/assets\/tutorial\/yui15\/after\/.*\.mp3$/i.test(new URL(entry.name).pathname)).length;

    async function quiet(phase) {
        const [peer, traffic, petAudio, chatAudio] = await Promise.all([
            read('after'), read('traffic'), evaluate(pet, noFiles), evaluate(chat, noFiles)
        ]);
        const story = peer.story;
        assert.ok(story, 'Use story_host.py');
        audit.checks.push({phase, story, status:peer.status, petAudio, chatAudio, prerecorded:peer.prerecorded});
        assert.equal(peer.prerecorded, 0, 'Story MP3 requested from the fixture');
        assert.equal(petAudio + chatAudio, 0, 'Unexpected prerecorded story audio');
        assert.equal(report.external, 0);
        assert.equal(peer.controllers, 1);
        assert.ok(traffic.connections > 0);
        assert.equal(traffic.stream_data, 0, 'Unexpected real send at ' + phase);
        assert.equal(peer.stream_data, 0);
        assert.equal(peer.start_session, 0, 'Unexpected session start at ' + phase);
        if (ctx.manual) {
            assert.equal(peer.status, 'idle');
            assert.deepEqual(peer.calls, []);
            assert.equal(story.opened, 0);
        } else {
            assert.equal(peer.status, 'pending', phase);
            assert.deepEqual(peer.calls, [
                {action:'begin', ok:true, day, branch:audit.branch},
                {action:'finish', ok:true, day, branch:audit.branch, completed:true},
            ]);
            assert.equal(story.opened, 1);
            // Speech is optional. Never replay the original day 13 ending or
            // accept a second spoken copy of a previous question.
            const allowed = day === 13 ? story.steps : ['root', ...story.steps];
            assert.deepEqual(story.speeches, allowed.filter(p => story.speeches.includes(p)));
        }
        return story;
    }
    async function shot(win, label) {
        for (let attempt=0;;attempt++) {
            try {
                const image = await win.webContents.capturePage();
                assert.ok(!image.isEmpty(), label);
                fs.writeFileSync(path.join(out, 'after-' + label + '.png'), image.toPNG());
                return;
            } catch (err) {
                if (attempt >= 2 || err.message !== 'UnknownVizError') throw err;
                await delay(90);
            }
        }
    }
    async function press(selector, label) {
        const point = await wait(chat, label, sel => {
            const el = document.querySelector(sel);
            if (!el || el.disabled || !el.getClientRects().length) return;
            const r = el.getBoundingClientRect();
            const container = el.closest('[data-yui15-after]')?.getBoundingClientRect();
            const top = Math.max(0, r.top, container?.top || 0);
            const bottom = Math.min(innerHeight, r.bottom, container?.bottom || innerHeight);
            if (bottom - top < 10) return;
            const x = Math.round(r.x + r.width/2), y = Math.round((top + bottom)/2);
            return el.contains(document.elementFromPoint(x,y)) && {x,y};
        }, selector);
        await hover(chat,point.x,point.y,'after ' + label);
        const {ignored,host} = report.input.at(-1);
        // The normal full window has no transparent input arbiter.
        if (full) assert.notEqual(ignored, true, label + ' was click-through');
        else assert.equal(ignored, false, label + ' was click-through');
        if (sameWindow && !full) {
            assert.ok(host?.visible && host.input && host.contains && host.chatHit && !host.ignored);
            assert.equal(host.parent, pet.id);
            assert.equal(host.source, 'same-window-chat-hit');
        }
        assert.ok(await evaluate(chat, (sel,p) => document.querySelector(sel)?.contains(
            document.elementFromPoint(p.x,p.y)), selector,point), label + ' moved after hover');
        for (const type of ['mouseDown','mouseUp']) {
            chat.webContents.sendInputEvent({type, ...point, button:'left', clickCount:1});
            await delay(55);
        }
    }
    // Match only this locale's fixed scene. No message, draft or session ID
    // is copied into the report. Record only rendered lines and trusted input.
    function observe(lines, slot, option, obsolete, full, leaf) {
        const ctrl = new AbortController();
        const seen = {}, positions = {}, hits = [];
        const clean = text => text.normalize('NFKC').replace(/\s+/gu, '');
        const expected = Object.entries(lines).map(([id, line]) => [id, clean(line)]);
        const speech = full ? '.message-list .message-row[data-message-role="assistant"] .message-bubble-assistant'
            : '.compact-chat-speech[data-speech-content="text"] :is(.compact-chat-capsule-text, .compact-chat-speech-wrap)';
        let frame, oldControls = false, leafPanel = false;
        function check() {
            if (document.querySelector(obsolete)) oldControls = true;
            const choices = document.querySelector(slot);
            if (choices && /^[AB]{3}$/.test(choices.dataset.storyNode)) leafPanel = true;
            for (const el of document.querySelectorAll(speech)) {
                if (document.hidden || !el.checkVisibility({checkOpacity:true, checkVisibilityCSS:true})) continue;
                // Compact speech keeps a transparent copy for measuring line breaks.
                // Check the rendered text inside its actual viewport, including scroll.
                const host = el.closest(full ? '.message-list' : '.compact-chat-speech');
                const clip = host.getBoundingClientRect(), r = el.getBoundingClientRect();
                if (Math.min(r.bottom,clip.bottom,innerHeight) <= Math.max(r.top,clip.top,0) ||
                    Math.min(r.right,clip.right,innerWidth) <= Math.max(r.left,clip.left,0)) continue;
                const current = clean(el.textContent);
                for (const [id, value] of expected) {
                    if (!current.includes(value)) continue;
                    seen[id] = true;
                    positions[id] = full ? 'history' : host.dataset.speechPosition;
                    if (id === leaf && choices) leafPanel = true;
                }
            }
            frame = requestAnimationFrame(check);
        }
        window.addEventListener('click', event => {
            const button = event.target?.closest?.(option);
            const node = button?.closest(slot)?.dataset.storyNode;
            if (event.isTrusted && node) hits.push([node, button.dataset.yui15Reply]);
        }, {capture:true, signal:ctrl.signal});
        window.addEventListener('keydown', event => {
            if (event.key !== 'Escape' || event.repeat || !event.isTrusted) return;
            const node = document.querySelector(slot)?.dataset.storyNode;
            if (node) hits.push([node, 'escape']);
        }, {capture:true, signal:ctrl.signal});
        window.__storyProbe = {seen, hits, stop() {
            cancelAnimationFrame(frame);
            ctrl.abort();
            delete window.__storyProbe;
            return {seen, positions, hits, oldControls, leafPanel};
        }};
        check();
    }

    async function options(node, copy) {
        assert.equal(copy.replies.length, 2);
        const sample = await wait(chat, 'native choices ' + node, (sel, id, option, obsolete, replies) => {
            if (document.querySelector(obsolete)) return {error:'Unexpected extra story heading or controls'};
            const el = document.querySelector(sel);
            const visible = item => item?.checkVisibility({checkOpacity:true, checkVisibilityCSS:true}) &&
                item.getClientRects().length > 0;
            if (!visible(el) || document.hidden || el.dataset.storyNode !== id ||
                document.querySelectorAll('[data-yui15-after]').length !== 1 ||
                document.querySelector('[data-yui15-practice]')) return;
            const items = el.querySelectorAll(option);
            if (items.length !== 2 || el.querySelectorAll('button').length !== 2 ||
                !replies.every((s,i) => visible(items[i]) && !items[i].disabled &&
                    items[i].dataset.yui15Reply === String(i) &&
                    (items[i].querySelector('.composer-choice-option-text') || items[i]).textContent.trim() === s)) return;
            const r = el.getBoundingClientRect();
            if (r.left < -1 || r.top < -1 || r.right > innerWidth+1 || r.bottom > innerHeight+1) return;
            return {node:id, mode:'native', count:items.length, rect:[r.x,r.y,r.width,r.height],
                focused:el.contains(document.activeElement), empty:!document.querySelector('textarea.composer-input')?.value};
        }, panel, node, replyButton, legacy, copy.replies);
        assert.equal(sample.error, undefined, sample.error);
        assert.ok(sample.empty, 'A story populated the ordinary draft');
        if (!audit.layouts.length) assert.equal(sample.focused, false, 'The offer took focus');
        audit.layouts.push(sample);
        if (node !== 'root' || day !== 13) {
            await wait(chat, 'localized line ' + node, id => window.__storyProbe?.seen[id], node);
        }
    }

    async function choose(node, kind) {
        const index = audit.presses.length;
        if (kind === 'escape') {
            key('Escape');
        } else {
            if (!sameWindow && !full) {
                await hover(chat, 2, 2, 'outside story controls');
                assert.equal(ctx.pointer.ignored(chat), true);
            }
            const selector = panel + '[data-story-node="' + node + '"] .composer-choice-option[data-yui15-reply="' + kind + '"]';
            await press(selector, 'story ' + node + ' ' + kind);
        }
        const hit = await wait(chat, 'trusted story ' + kind, i => window.__storyProbe?.hits[i], index);
        assert.deepEqual(hit, [node, kind]);
        audit.presses.push(hit);
    }
    const field = (phase, expected) => wait(chat, phase, (sel, text) => {
        const input = document.querySelector(sel);
        return input && document.activeElement === input && !input.disabled && !input.readOnly &&
            input.value === text && input.getClientRects().length > 0 &&
            !document.querySelector('[data-yui15-after], [data-yui15-practice]');
    }, editor, expected);
    function key(keyCode,modifiers=[]) {
        for (const type of ['keyDown','keyUp']) chat.webContents.sendInputEvent({type,keyCode,modifiers});
    }

    let observing = false;
    try {
        await wait(pet,'normal desktop',()=>!window.NekoYui15Schedule.active && !window.isInTutorial &&
            !document.querySelector('#yui15-guide,.y15-room'));
        const completed = await evaluate(pet,async d=>{
            await window.NekoSevenDayTutorialState.flush();
            const {state} = await (await fetch('/api/seven-day-tutorial/state')).json();
            return state.completedRounds.includes(d) && !state.skippedRounds.includes(d);
        },day);
        assert.equal(completed,!ctx.manual);
        if (ctx.manual) {
            await delay(3500);
            assert.ok(!await evaluate(chat,sel=>!!document.querySelector(sel), '[data-yui15-after], ' + legacy));
            await quiet('manual replay');
            return audit;
        }
        await wait(pet, 'confirmed handoff', async () =>
            (await (await fetch('/qa/after')).json()).status === 'pending');
        const peer = await read('after');
        audit.branch = peer.calls.find(c => c.action === 'finish' && c.ok)?.branch;
        if (day === 7) assert.ok(['photo','declined'].includes(audit.branch));
        else if (day === 13) assert.equal(audit.branch, ctx.choice === 'count' ? 'one' : 'both');
        else assert.equal(audit.branch, 'default');

        const file = String(day).padStart(2,'0') + '.json';
        const initial = require(path.join(root, 'static/tutorial/yui15/after', file))[locale];
        const episode = require(path.join(root, 'static/tutorial/icebreaker/episodes', file))[locale]?.[audit.branch];
        const nodes = {root:audit.branch === 'default' ? initial : initial[audit.branch], ...episode};
        const expected = ['root', ...steps];
        assert.ok(expected.every(k => nodes[k]?.line), 'Missing localized scene for ' + locale);
        await evaluate(chat, observe, Object.fromEntries(expected.map(k => [k, nodes[k].line])),
            panel, replyButton, legacy, full, dismiss ? null : route);
        observing = true;
        await wait(chat, 'first story offer', sel => !!document.querySelector(sel), panel);
        const state = ctx.surfaceStateStore.getStateSnapshot();
        assert.ok(state.visible && !state.ownerLease);
        assert.equal(state.surfaceMode, ctx.preset);
        if (!full) assert.equal(state.compactPresentation, 'expanded');
        await shot(pet, 'desktop');
        for (let i = 0; i < steps.length + Number(dismiss); i++) {
            const node = expected[i];
            const pick = i === steps.length ? 'escape' : String(Number(route[i] === 'B'));
            await options(node, nodes[node]);
            const story = await quiet(node);
            assert.ok(story.active && !story.ended);
            assert.deepEqual(story.steps, steps.slice(0,i));
            assert.equal(story.path, route.slice(0,i));
            await shot(chat, node);
            await choose(node, pick);
        }
        await wait(pet, 'story ended', async () => {
            const {story} = await (await fetch('/qa/after')).json();
            return story?.ended === 1 && !story.active;
        });
        const final = await quiet('released');
        assert.equal(final.path, route);
        assert.deepEqual(final.steps, steps);
        assert.equal(final.reason, dismiss ? 'icebreaker_story_dismissed' : 'icebreaker_handoff');
        if (!dismiss) await wait(chat, 'visible closing line', id => window.__storyProbe?.seen[id], route);

        // No choice is a draft. Once the panel retires, edit and clear an
        // ordinary local character without ever pressing Send or Enter.
        const target = await wait(chat, 'ordinary chat released', sel => {
            if (document.querySelector('[data-yui15-after], [data-yui15-practice], [data-choice-source="new_user_icebreaker"]')) return;
            const input = document.querySelector(sel);
            if (input && !input.disabled && !input.readOnly && input.getClientRects().length &&
                input.checkVisibility({checkOpacity:true,checkVisibilityCSS:true})) {
                return document.activeElement === input ? 'focused' : sel;
            }
            const capsule = '[data-compact-hit-region-id="capsule:text"]';
            if (document.querySelector(capsule)?.getClientRects().length) return capsule;
        }, editor);
        await shot(chat, 'released');
        if (target !== 'focused') {
            if (!sameWindow && !full) await hover(chat, 2, 2, 'outside ordinary editor');
            await press(target, 'focus ordinary editor');
        }
        await field('ordinary editor has no story draft', '');
        await chat.webContents.insertText('…');
        await field('edited by user', '…');
        await shot(chat, 'edited');
        await quiet('edited');
        key('Backspace');
        await field('cleared by user','');
        await delay(900);
        await field('ordinary composer kept focus','');
        await shot(chat, 'empty');
        assert.deepEqual(await quiet('empty'), final, 'story changed after editing');
        audit.visual = await evaluate(chat, () => window.__storyProbe.stop());
        observing = false;
        assert.deepEqual(audit.visual.hits, audit.presses);
        assert.equal(audit.visual.oldControls, false, 'A second heading, inspiration toggle or close button appeared');
        assert.equal(audit.visual.leafPanel, false, 'The final line must not render a choice panel');
        audit.returned = true;
        return audit;
    } catch (error) {
        audit.pet = await evaluate(pet, diagnostics, 'pet').catch(()=>null);
        audit.chat = await evaluate(chat, diagnostics, 'chat').catch(()=>null);
        audit.peer = await read('after').catch(()=>null);
        throw error;
    } finally {
        if (observing) await evaluate(chat, () => window.__storyProbe?.stop()).catch(()=>{});
    }
};

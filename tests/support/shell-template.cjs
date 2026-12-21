'use strict';

const fs = require('node:fs');
const path = require('node:path');
const MANIFEST = path.resolve(__dirname, '../../frontend/app-shell/domain-sources.json');
const INIT = '/static/dist/app-shell/init.js';
const HOSTS = new Set(['pet-all', 'chat-all']);
const CLASSIC = new Set(['', 'text/javascript', 'application/javascript']);

function hostPlan(host, plans) {
    const plan = (plans ?? JSON.parse(fs.readFileSync(MANIFEST, 'utf8')).hostPlans)?.[host];
    if (!Array.isArray(plan) || !plan.length) throw new Error('Missing host plan for ' + host);
    const seen = new Set();
    for (const [index, step] of plan.entries()) {
        const { after, domains } = step || {};
        if (index === 0 ? after !== null : typeof after !== 'string' || !after || seen.has(after)) {
            throw new Error('Invalid ' + host + ' dependency at stage ' + index);
        }
        if (!Array.isArray(domains) || !domains.length || !domains.every(name =>
            typeof name === 'string' && name.trim() && !name.includes(',') && !HOSTS.has(name)
        )) throw new Error('Invalid ' + host + ' domains at stage ' + index);
        seen.add(after);
    }
    return plan;
}

// Keep this projection in sync with shell_template.py. Only actual, marked,
// synchronous scripts advance host startup. The manifest cannot repair HTML.
function expandInitDomains(html, hostPlans) {
    let plan, render;
    let stage = 0;
    let seenInit = false;
    let seenDependency = false;
    const scripts = /(<script\b(?:[^"'>]|"[^"]*"|'[^']*')*>)([\s\S]*?)<\/script\s*>/gi;
    const result = html.replace(/<!--[\s\S]*?-->/g, '').replace(scripts, (tag, opening, body) => {
        if (body.trim()) return tag;
        const attrs = Object.create(null);
        let start;
        for (const attr of opening.matchAll(/\s+([^\s=/>]+)(?:\s*=\s*("[^"]*"|'[^']*'|[^\s>]+))?/g)) {
            const key = attr[1].toLowerCase();
            const raw = attr[2] || '';
            const quoted = /^['"]/.test(raw);
            attrs[key] = quoted ? raw.slice(1, -1) : raw;
            if (key === 'data-init-domain') start = attr.index + attr[0].length - raw.length + Number(quoted);
        }
        const src = (attrs.src || '').split(/[?#]/, 1)[0];
        const classic = !['defer', 'async', 'nomodule'].some(name => name in attrs)
            && CLASSIC.has((attrs.type || '').toLowerCase());
        const value = attrs['data-init-domain'];
        if (src === INIT && value) {
            const names = value.split(',').map(name => name.trim());
            const tags = domains => domains.map(name =>
                tag.slice(0, start) + name + tag.slice(start + value.length)
            ).join('\n');
            if (plan) throw new Error('Additional init.js after host entry');
            if (!names.some(name => HOSTS.has(name))) {
                seenInit = true;
                return tags(names);
            }
            if (!HOSTS.has(value) || seenInit || seenDependency || !classic) {
                throw new Error('Host init.js must be synchronous, alone and before its dependencies');
            }
            plan = hostPlan(names[0], hostPlans);
            render = tags;
            stage = 1;
            return tags(plan[0].domains);
        }
        if (!src || !classic || !('data-shell-dependency' in attrs)) return tag;
        seenDependency = true;
        if (!plan) return tag;
        if (stage >= plan.length || src !== plan[stage].after) {
            throw new Error('Unexpected shell dependency ' + src + ' at stage ' + stage);
        }
        return tag + '\n' + render(plan[stage++].domains);
    });
    if (plan && stage !== plan.length) throw new Error('Missing shell dependency ' + plan[stage].after);
    return result;
}

module.exports = { expandInitDomains };

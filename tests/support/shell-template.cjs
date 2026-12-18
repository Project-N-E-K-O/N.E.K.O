'use strict';

// Keep source order and version attributes when one init.js tag calls multiple
// domains. The matching Python utility lives in shell_template.py.
function expandInitDomains(html) {
    return html.replace(/<!--[\s\S]*?-->/g, '').replace(/<script\b[^>]*>\s*<\/script\s*>/gi, tag => {
        if (!/\ssrc\s*=\s*["']\/static\/dist\/app-shell\/init\.js[?#"']/i.test(tag)) return tag;
        const attr = /(\sdata-init-domain\s*=\s*)(["'])(.*?)\2/i.exec(tag);
        if (!attr) return tag;
        const [, prefix, quote, domains] = attr;
        return domains.split(',').map(name =>
            tag.replace(attr[0], prefix + quote + name.trim() + quote)
        ).join('\n');
    });
}

module.exports = { expandInitDomains };

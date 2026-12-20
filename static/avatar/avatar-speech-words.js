/**
 * 她头边气泡里的字（window.NekoSpeechWords）。
 *
 * 分工：
 *   - avatar-reaction-bubble.js 管气泡什么时候出来、收起来、摆在她头边哪里，以及表情；
 *   - 这个文件管「里面写什么」：她这一轮说的话跟着声音一个字一个字露出来、一页一页往下翻，
 *     气泡的猫形外壳跟着字拉长（耳朵、星芒、胡须、尾巴不变形，只拉中间），表情猫趴在上沿；
 *     说完以后一颗星从她头边飞回毛线球上。
 *
 * 字从哪来：neko-compact-caption-update（和聊天条里她那一行同一份，一轮分几段，每段给的是到目前为止的全文）。
 * 代码块和表格不写内容：一轮里第一次碰到时另起一行写一句「写在聊天里了」，之后再碰到就跳过去。哪几截是代码、表格，
 * 是发字的那一头趁换行还在时分好的（app-chat-text-utils.ts 的 splitCaptionParts），这里不猜。
 * 节奏从哪来：neko-speech-playback-state（播放进度，和聊天条同一套换算）；没有声音时按固定速度走。
 *
 * 一页最多三行、每行最多 MAX_LINE 宽；短句两行以内才并成一页。一轮里气泡只长不缩：翻一页胀缩一次会晃眼。
 * 已经露出来的字不会因为后面的字到了就换行重排：翻到过的页锁住；没写完的那句先不排，等露到它时再排，
 * 排了以后句子还在长，就从露到的地方往下接，前面的不动。
 */
(function () {
    'use strict';

    const TIMING = Object.freeze({
        tickMs: 50,
        maxCharsPerSecond: 8,       // 和聊天条一样：声音再快，字也不比这个快
        catchUpRatio: 1.6,          // 翻页停顿欠下的，追着补
        afterSpeechCharsPerSecond: 12,   // 声音先停了，剩下的字走完的速度
        aheadRatio: 0.5,            // 字跑到声音前面了，慢下来等
        noSpeechDelayMs: 700,       // 这一轮的字开始来了这么久还没声音，就先按固定速度走。和聊天条一样
        overlapChars: 6,            // 从聊天条接手时往回退几个字：两边逐帧走，会差几个字，宁可重露几个也不跳过
        pageHoldMs: 520,            // 一页说完停一下再翻
        doneHoldMs: 1300,           // 全说完再停一会儿
        stalledMs: 12000,           // 这一轮的字到齐以后，字和声音都这么久没动静：当它说完了
        pausedMs: 60000             // 这一轮还没说完就没了动静，多半是在查东西，等着；这么久还没有，当收尾的事件丢了
    });
    const MAX_LINE = 248;
    const MAX_ROWS = 3;      // 一句话自己最多占几行
    const SHARED_ROWS = 2;   // 几句话并在一页里最多占几行：挤满三行的几句话不如一句一页好读
    const SVG_NS = 'http://www.w3.org/2000/svg';

    /* ---------- 外壳：avatar-reaction-bubble.js 里「扁宽」那一张轮廓，能拉长 ---------- */
    const CAT = {
        scale: 0.8,
        paths: {
            fill: 'M 36 27 Q 43 25 60 32 C 78 29 95 27 110 26 C 142 23 174 26 193 34 Q 209 26 214 29 Q 218 32 220 46 Q 223 62 226 78 C 228 92 228 103 224 114 C 235 117 246 117 254 111 C 259 106 266 100 274 102 C 285 105 284 119 273 129 C 256 142 226 141 206 133 Q 200 138 188 141 C 158 147 118 148 84 145 C 42 141 20 126 18 102 C 16 86 18 72 24 60 Q 25 52 28 41 Q 30 29 36 27 Z',
            earLeft: 'M 38 39 Q 40 36 44 37 L 51 40 Q 53 41 51 44 L 42 50 Q 39 52 38 48 Z',
            earRight: 'M 208 39 Q 206 36 202 37 L 195 40 Q 193 41 195 44 L 204 50 Q 207 52 208 48 Z',
            lineBody: 'M 60 32 Q 43 25 36 27 Q 30 29 28 41 Q 25 52 24 60 C 18 72 16 86 18 102 C 20 126 42 141 84 145 C 118 148 158 147 188 141 Q 200 138 206 133 C 226 141 256 142 273 129 C 284 119 285 105 274 102 C 266 100 259 106 254 111 C 246 117 235 117 224 114 C 227 104 228 96 227.5 87',
            lineTop: 'M 110 26 C 142 23 174 26 193 34 Q 209 26 214 29 Q 218 32 220 46 Q 222 57 224.5 66',
            starBig: 'M 66 8 Q 71 21 84 21 Q 74 28 82 42 Q 71 32 60 31 Q 69 23 66 8 Z',
            starSmall: 'M 98 18 Q 98 26 104 29 Q 97 31 94 38 Q 93 31 88 28 Q 94 26 98 18 Z'
        },
        whiskers: ['M 224 73.5 L 232.5 71', 'M 225.5 81 L 234 80'],
        // 字的左上角；原图大小时能放 132×68 的字；再小就不缩了
        left: 32, top: 36, baseWidth: 132, baseHeight: 68, minWidth: 94, minHeight: 50
    };
    const PART_CLASS = {
        fill: 'avatar-reaction-bubble-body-fill',
        earLeft: 'avatar-reaction-bubble-ear-inner', earRight: 'avatar-reaction-bubble-ear-inner',
        lineBody: 'avatar-reaction-bubble-outline', lineTop: 'avatar-reaction-bubble-outline',
        whiskerTop: 'avatar-reaction-bubble-whisker', whiskerLow: 'avatar-reaction-bubble-whisker',
        starBig: 'avatar-reaction-bubble-sparkle', starSmall: 'avatar-reaction-bubble-sparkle'
    };
    const round1 = (v) => Math.round(v * 10) / 10;

    // 给定字占多大，算外壳：横向 x≤108 不动、x≥186 整体平移、中间拉开；纵向同理。
    function catGeometry(textWidth, textHeight) {
        const width = Math.max(CAT.minWidth, textWidth);
        const height = Math.max(CAT.minHeight, textHeight);
        const dx = (width - CAT.baseWidth) / CAT.scale;
        const dy = (height - CAT.baseHeight) / CAT.scale;
        const stretchX = (78 + dx) / 78;
        const squeezeY = (38 + dy) / 38;
        const mapX = (x) => (x <= 108 ? x : x >= 186 ? x + dx : 108 + (x - 108) * stretchX);
        const mapY = dy >= 0
            ? (y) => (y <= 88 ? y : y >= 98 ? y + dy : 88 + (y - 88) * (10 + dy) / 10)
            : (y) => (y <= 60 ? y : y >= 98 ? y + dy : 60 + (y - 60) * squeezeY);
        const map = (d) => {
            let i = 0;
            return d.replace(/-?\d+(?:\.\d+)?/g, (n) => String(round1((i++ % 2 === 0 ? mapX(+n) : mapY(+n)) * CAT.scale)));
        };
        const paths = {};
        for (const name of Object.keys(CAT.paths)) paths[name] = map(CAT.paths[name]);
        if (dy >= 0 || squeezeY >= 0.8) {
            paths.whiskerTop = map(CAT.whiskers[0]);
            paths.whiskerLow = map(CAT.whiskers[1]);
        } else {
            // 只有一行字时身体矮，两根胡须从同一个根上分开
            const x = mapX(225.5) * CAT.scale;
            const y = mapY(76.5) * CAT.scale;
            paths.whiskerTop = `M ${round1(x)} ${round1(y - 0.6)} L ${round1(x + 6.6)} ${round1(y - 3.4)}`;
            paths.whiskerLow = `M ${round1(x)} ${round1(y + 0.6)} L ${round1(x + 6.6)} ${round1(y + 3.4)}`;
        }
        return {
            width: round1((300 + dx) * CAT.scale),
            height: round1((154 + dy) * CAT.scale),
            text: { left: CAT.left + (width - textWidth) / 2, top: CAT.top + (height - textHeight) / 2 },
            tip: { x: round1(width + 91.2), y: round1(height + 15.2) },
            bodyRight: width + 52,
            paths
        };
    }
    // 一轮里气泡最宽会到多少：选放哪一边时按这个留地方，说到一半不换边
    const MAX_REACH = catGeometry(MAX_LINE, 78).width;

    /* ---------- 分行、分页 ---------- */
    // 旧浏览器没有 Intl.Segmenter 时怎么认一个字：国旗两个一组；音标、变体、肤色跟着前一个；零宽连接符把前后连成一个
    const ONE_CHARACTER = '\\p{RI}{2}|[\\s\\S](?:\\p{M}|\\p{EMod}|\\u200d[\\s\\S])*';
    let wordSplitter = null;
    function splitWords(text) {
        if (!wordSplitter && typeof Intl !== 'undefined' && Intl.Segmenter) {
            wordSplitter = new Intl.Segmenter(undefined, { granularity: 'word' });
        }
        if (!wordSplitter) return text.match(new RegExp(`[A-Za-z0-9'’-]+(?:\\.[A-Za-z0-9'’-]+)*(?!\\p{M})\\s*|${ONE_CHARACTER}`, 'gu')) || [];
        const words = [];
        for (const part of wordSplitter.segment(text)) {
            // 标点、空格跟着前一个词走，不落到行首；文件名、网址里的点不断开（新版 Chrome 把 app.ts 分成三个词）
            const last = words[words.length - 1];
            const follows = !part.isWordLike || (/[A-Za-z0-9]\.$/.test(last) && /^[A-Za-z0-9]/.test(part.segment));
            if (last && follows) words[words.length - 1] += part.segment;
            else words.push(part.segment);
        }
        return words;
    }

    // 眼睛看到的一个字可能占好几个字符位（表情、带肤色的手势、加了音标的字母）：断开的地方只能落在字和字之间
    let graphemeSplitter = null;
    function splitGraphemes(text) {
        if (!graphemeSplitter && typeof Intl !== 'undefined' && Intl.Segmenter) {
            graphemeSplitter = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
        }
        if (!graphemeSplitter) return text.match(new RegExp(ONE_CHARACTER, 'gu')) || [];
        return Array.from(graphemeSplitter.segment(text), (part) => part.segment);
    }

    /**
     * 把一段话排成几行，所有字都在、顺序不变。fits(字) 回答一行放不放得下。
     * 正好两行时尽量断在标点后面、两行差不多长；更多行时逐行放满，同样行数的话优先断在标点后面。
     */
    function wrapLines(text, fits) {
        if (fits(text)) return [text];
        const words = [];
        for (const word of splitWords(text)) {
            if (fits(word)) {
                words.push(word);
                continue;
            }
            // 一整串比一行还长（网址之类）：只能从中间断
            let piece = '';
            for (const ch of splitGraphemes(word)) {
                if (piece && !fits(piece + ch)) {
                    words.push(piece);
                    piece = '';
                }
                piece += ch;
            }
            if (piece) words.push(piece);
        }
        let best = null;
        let head = '';
        for (let i = 0; i < words.length - 1; i++) {
            head += words[i];
            const tail = text.slice(head.length);
            if (!fits(head)) break;
            if (!fits(tail)) continue;
            const score = Math.abs(head.length - tail.length) - (/[，、。！？；：,.!?;:]\s*$/.test(head) ? 8 : 0)
                + (/要$/.test(head) && /^不要/.test(tail) ? 20 : 0);
            if (!best || score < best.score) best = { score, lines: [head, tail] };
        }
        if (best) return best.lines;
        const pack = (preferPunctuation) => {
            const lines = [];
            let line = '';
            for (const word of words) {
                if (line && !fits(line + word)) {
                    const cut = preferPunctuation && line.match(/^([\s\S]*[，、。！？；：,.!?;:]\s*)([^，、。！？；：,.!?;:]+)$/);
                    if (cut && cut[1].length >= line.length * 0.5 && fits(cut[2] + word)) {
                        lines.push(cut[1]);
                        line = cut[2];
                    } else {
                        lines.push(line);
                        line = '';
                    }
                }
                line += word;
            }
            if (line) lines.push(line);
            return lines;
        };
        const full = pack(false);
        const soft = pack(true);
        return soft.length <= full.length ? soft : full;
    }

    // 一句话到哪里算完。中文标点见到就算；英文句点后面得是空白或者整段的末尾（3.5、a.com 不算），「1. 」这种编号也不算
    const JOINED = '\\p{M}\\u200D';      // 和前一个字符合成一个字的记号：跟着标点走，不落到下一页开头
    const STARTS_JOINED = new RegExp(`^[${JOINED}]`, 'u');
    const CLOSERS = `"'”’」』）)\\]${JOINED}`;
    const SENTENCE_END = `(?:\\.+|[。！？；!?;…]+)[${CLOSERS}]*(?=\\s|$)|[。！？；!?;…]+[”’」』）)${JOINED}]*`;
    const SENTENCES = new RegExp(`(?:\\d{3,}|\\d{1,2}\\.\\s|(?!${SENTENCE_END})[\\s\\S])+(?:${SENTENCE_END})?\\s*|(?:${SENTENCE_END})\\s*`, 'gu');
    // 字还没到齐时，末尾的英文句点先不算：后面可能接着数字。等到空白来了才算
    const FINISHED = new RegExp(`(?:[。！？；!?;…][${CLOSERS}]*|\\.[${CLOSERS}]*\\s)\\s*$`, 'u');
    const isFinished = (text) => FINISHED.test(text) && !/^\s*\d{1,2}\.\s*$/.test(text);
    const CLAUSES = /[^，、：,:]+[，、：,:]*\s*|[，、：,:]+\s*/g;

    // 代码、表格的内容在聊天里，头边只说一声
    function noteText() {
        const key = 'chat.writtenInChat';
        const text = typeof window.t === 'function' ? window.t(key) : '';
        return typeof text === 'string' && text && text !== key ? text : '写在聊天里了';
    }

    /**
     * 几段话分成几页，每页是几行字。一段一段地接，句子尽量不拆；一句就超过一页的，在逗号处分。
     * note：「写在聊天里了」那一段，它跟着引出它的话，这一页还放得下就不另翻一页。
     */
    function paginate(paragraphs, fits, maxRows, sharedRows, note) {
        const rowsOf = (list) => list.reduce((n, part) => n + wrapLines(part, fits).length, 0);
        const pages = [];
        let page = [];
        const flush = () => {
            if (page.length) pages.push(page.flatMap((part) => wrapLines(part, fits)));
            page = [];
        };
        for (const paragraph of paragraphs) {
            if (!paragraph) continue;
            (paragraph.match(SENTENCES) || [paragraph]).forEach((sentence, i) => {
                const joined = i === 0 || !page.length
                    ? page.concat(sentence)
                    : page.slice(0, -1).concat(page[page.length - 1] + sentence);
                if (rowsOf(joined) <= (page.length && paragraph !== note ? sharedRows : maxRows)) {
                    page = joined;
                    return;
                }
                flush();
                if (rowsOf([sentence]) <= maxRows) {
                    page = [sentence];
                    return;
                }
                let part = '';
                for (const clause of sentence.match(CLAUSES) || [sentence]) {
                    if (part && rowsOf([part + clause]) > maxRows) {
                        pages.push(wrapLines(part, fits));
                        part = '';
                    }
                    part += clause;
                    const lines = wrapLines(part, fits);
                    if (lines.length > maxRows) {
                        while (lines.length > maxRows) pages.push(lines.splice(0, maxRows));
                        part = lines.join('');
                    }
                }
                if (part) page = [part];
            });
        }
        flush();
        return pages;
    }

    /* ---------- 部件 ---------- */
    function create(options) {
        const host = options.host;
        const doc = host.ownerDocument;
        const el = (tag, className, parent) => {
            const node = doc.createElement(tag);
            if (className) node.className = className;
            if (parent) parent.appendChild(node);
            return node;
        };
        const root = el('div', 'avatar-speech-words', host);
        root.setAttribute('aria-hidden', 'true');      // 字在聊天记录里有一份，读屏念那一份
        root.hidden = true;
        const svg = doc.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('class', 'avatar-speech-words-shell');
        svg.setAttribute('focusable', 'false');
        root.appendChild(svg);
        const gradient = doc.createElementNS(SVG_NS, 'linearGradient');
        gradient.id = 'neko-speech-words-fill';
        for (const [name, value] of [['x1', 0], ['y1', 0], ['x2', 0], ['y2', 1]]) gradient.setAttribute(name, value);
        for (const [offset, className] of [['0%', 'avatar-reaction-bubble-stop-top'], ['100%', 'avatar-reaction-bubble-stop-bottom']]) {
            const stop = doc.createElementNS(SVG_NS, 'stop');
            stop.setAttribute('offset', offset);
            stop.setAttribute('class', className);
            gradient.appendChild(stop);
        }
        const defs = doc.createElementNS(SVG_NS, 'defs');
        defs.appendChild(gradient);
        svg.appendChild(defs);
        const group = doc.createElementNS(SVG_NS, 'g');
        svg.appendChild(group);
        const parts = {};
        for (const name of Object.keys(PART_CLASS)) {
            const path = doc.createElementNS(SVG_NS, 'path');
            path.setAttribute('class', PART_CLASS[name]);
            path.setAttribute('fill', name === 'fill' ? 'url(#neko-speech-words-fill)' : 'none');
            group.appendChild(path);
            parts[name] = path;
        }
        parts.starSmall.classList.add('avatar-speech-words-star-small');
        // 能用 CSS 的 d 属性时形状自己过渡过去；不能用的（旧 Safari）直接换
        const cssPath = !!(window.CSS && CSS.supports && CSS.supports('d', 'path("M0 0")'));
        const body = el('div', 'avatar-speech-words-body nk-voice', root);
        // 她的话和聊天记录一样，截图给模型看之前要涂掉（app-capture-mask.ts）
        body.setAttribute('data-neko-capture-mask', 'speech');
        const dots = el('span', 'avatar-speech-words-dots', body);
        for (let i = 0; i < 3; i++) el('i', '', dots);
        const pagesEl = el('div', 'avatar-speech-words-pages', body);
        el('div', 'avatar-speech-words-face', root);

        const st = {
            active: false, turnId: null, segments: [], runs: [], note: '', noteAt: -1, settled: false, limit: Infinity,
            pages: [], total: 0, laidOut: '', shown: 0, carry: 0, pageAt: -1, pageEl: null,
            textWidth: 0, textHeight: 0, geometry: null, side: 'left',
            timer: 0, lastTick: 0, holdUntil: 0, textAt: 0, firstTextAt: 0, movedAt: 0,
            playback: null, speechStarted: false, silent: false, finished: false, doneTimer: 0
        };

        /* ---------- 量字 ---------- */
        let ruler = null;
        function measureWidth(text) {
            if (!ruler) {
                const style = getComputedStyle(body);
                const context = doc.createElement('canvas').getContext('2d');
                ruler = { context, spacing: parseFloat(style.letterSpacing) || 0, size: parseFloat(style.fontSize) || 17 };
                if (context) context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
            }
            if (!ruler.context) return Array.from(text).length * ruler.size;
            return ruler.context.measureText(text).width + ruler.spacing * text.length;
        }
        const fits = (text) => measureWidth(text.replace(/\s+$/, '')) <= MAX_LINE - 1;
        function forgetRuler() {
            ruler = null;
            st.laidOut = '';
        }
        // 手写体晚到：到了以后按它重新排（还没露出来的那些）
        if (doc.fonts && typeof doc.fonts.addEventListener === 'function') doc.fonts.addEventListener('loadingdone', forgetRuler);

        /* ---------- 排版 ---------- */
        const textLength = () => st.runs.reduce((n, run) => n + run.text.length, 0);

        /**
         * 到了的字拼成头边要写的几段（runs）：text 写什么；spoken 她念起来要念几个字。
         * 还说不准是不是代码、表格的那一截（held）先不写；那一段话说完时会再来一次定下来的。
         */
        function compose() {
            const runs = [];
            st.noteAt = -1;
            for (const segment of st.segments) {
                let words = null;
                for (const part of segment.parts) {
                    if (part.held) break;
                    if (part.block) {
                        runs.push({ block: true, text: '', spoken: part.spoken });
                        words = null;
                        continue;
                    }
                    if (!words) runs.push(words = { block: false, text: '', spoken: 0, segment });
                    words.text += part.text;
                }
            }
            let at = 0;
            let before = null;
            for (const run of runs) {
                if (!run.block) {
                    run.text = run.text.replace(/\s+/g, ' ').trim();      // 一行就是一行：里面不留换行
                    run.spoken = run.text.length;
                    // 同一段里隔着代码、表格的两段话，聊天条在中间留一个空格
                    run.gap = run.text && before === run.segment ? 1 : 0;
                    if (run.text) before = run.segment;
                } else if (st.noteAt < 0) {
                    run.text = st.note;
                    st.noteAt = at;
                }
                at += run.text.length;
            }
            st.runs = runs;
        }

        // 没写完的那句先不拿去排：它后面再来几个字，前面几行的断法就会变。露到它跟前了才排
        function readyParagraphs() {
            const paragraphs = st.runs.map((run) => run.text);
            if (st.settled || !paragraphs.length || st.runs[st.runs.length - 1].block) return paragraphs;
            const sentences = paragraphs[paragraphs.length - 1].match(SENTENCES) || [];
            if (sentences.length && !isFinished(sentences[sentences.length - 1])) sentences.pop();
            const before = paragraphs.slice(0, -1).reduce((n, text) => n + text.length, 0);
            const complete = sentences.join('');
            if (before + complete.length <= st.shown) return paragraphs;
            return paragraphs.slice(0, -1).concat(complete);
        }

        /**
         * 正看着的那一页话还没说完：已经露出来的字留在原来的行、原来的位置，后到的字从那里往下接。
         * rest：从这一页开头起的几段话。返回这一页的新几行和接在它后面的话；没法原地接的（一个字都还没露、字改了）返回 null。
         */
        function growLines(page, rest) {
            const revealed = st.shown - page.start;
            if (revealed <= 0) return null;
            let row = 0;
            let before = 0;
            while (row < page.lines.length - 1 && before + page.lines[row].length < revealed) before += page.lines[row++].length;
            const kept = page.lines.slice(0, row);
            const later = rest.slice();
            let skip = before;
            let passed = '';
            while (later.length && skip >= later[0].length) {
                skip -= later[0].length;
                passed += later.shift();
            }
            if (!later.length) return null;
            const current = later.shift();
            const old = page.lines[row];
            const here = revealed - before;      // 这一行露了几个字
            if (passed + current.slice(0, skip) !== kept.join('') || !current.startsWith(old.slice(0, here), skip)) return null;
            const ahead = current.slice(skip);
            const flow = (text) => {
                let line = '';
                if (row < page.lines.length - 1 && text.startsWith(old)) line = old;      // 这一行在哪儿断早就定了
                else {
                    for (const word of splitWords(text)) {
                        if (fits(line + word)) {
                            line += word;
                            continue;
                        }
                        // 露了一半的词放不下了：能放几个字放几个字，露出来的不挪走
                        if (line.length < here) {
                            for (const ch of splitGraphemes(word)) {
                                if (line.length >= here && !fits(line + ch)) break;
                                line += ch;
                            }
                        }
                        break;
                    }
                }
                const more = text.slice(line.length);
                return kept.concat(line, more ? wrapLines(more, fits) : []);
            };
            const sentences = ahead.match(SENTENCES) || [ahead];
            let text = '';
            let i = 0;
            while (i < sentences.length && (i === 0 || text.length < old.length)) text += sentences[i++];
            let lines = flow(text);
            for (; i < sentences.length; i++) {
                const next = flow(text + sentences[i]);
                if (next.length > SHARED_ROWS) break;
                text += sentences[i];
                lines = next;
            }
            lines = lines.slice(0, MAX_ROWS);
            const left = ahead.slice(lines.reduce((n, line) => n + line.length, 0) - before);
            if (!left && later[0] === st.note && lines.length < MAX_ROWS) lines = lines.concat(wrapLines(later.shift(), fits));
            return { lines, rest: [left].concat(later) };
        }

        function layout() {
            const paragraphs = readyParagraphs();
            const key = paragraphs.join('\n');
            if (key === st.laidOut) return;
            st.laidOut = key;
            // 已经翻到的页不动，只排它后面的字。正看着的那一页排到了最后、话还没说完，或者后面接的就是「写在聊天里了」时例外：跟着往下长
            const seen = st.pages.slice(0, st.pageAt + 1);
            const last = seen[seen.length - 1];
            let at = seen.reduce((n, page) => n + page.length, 0);
            const noted = st.noteAt >= 0 && at === st.noteAt + st.note.length;
            const unfinished = last && !noted && (at === st.noteAt || !isFinished(last.lines.join('')) || STARTS_JOINED.test(paragraphs.join('').slice(at)));
            const growing = unfinished && seen.length === st.pages.length ? seen.pop() : null;
            if (growing) at -= growing.length;
            let skip = at;
            let rest = paragraphs.map((text) => {
                const cut = Math.min(skip, text.length);
                skip -= cut;
                return text.slice(cut);
            });
            const grown = growing && growLines(growing, rest);
            if (grown) {
                const length = grown.lines.reduce((n, line) => n + line.length, 0);
                seen.push({ start: at, lines: grown.lines, length });
                at += length;
                rest = grown.rest;
            }
            st.pages = seen.concat(paginate(rest, fits, MAX_ROWS, SHARED_ROWS, st.note).map((lines) => {
                const page = { start: at, lines, length: lines.reduce((n, line) => n + line.length, 0) };
                at += page.length;
                return page;
            }));
            st.total = at;
        }

        function applyGeometry() {
            const g = catGeometry(st.textWidth, st.textHeight);
            st.geometry = g;
            const flip = st.side === 'right';
            root.style.width = g.width + 'px';
            root.style.height = g.height + 'px';
            root.style.transformOrigin = `${flip ? round1(g.width - g.tip.x) : g.tip.x}px ${g.tip.y}px`;
            group.style.transform = flip ? `translateX(${g.width}px) scaleX(-1)` : 'none';
            for (const name of Object.keys(parts)) {
                parts[name].setAttribute('d', g.paths[name]);
                if (cssPath) parts[name].style.setProperty('d', `path("${g.paths[name]}")`);
            }
            const textLeft = flip ? g.width - g.text.left - st.textWidth : g.text.left;
            body.style.left = round1(textLeft) + 'px';
            body.style.top = round1(g.text.top) + 'px';
            body.style.width = st.textWidth + 'px';
            body.style.height = st.textHeight + 'px';
            // 表情猫趴在上沿，靠近尾巴那一头
            const perch = g.bodyRight - 70;
            root.style.setProperty('--speech-face-x', round1(flip ? g.width - perch : perch) + 'px');
            root.classList.toggle('is-narrow', g.bodyRight < 190);
            if (options.onResize) options.onResize();
        }

        /* ---------- 画 ---------- */
        function showPage(index) {
            const page = st.pages[index];
            if (st.pageEl) {
                const old = st.pageEl;
                old.classList.add('is-leaving');
                setTimeout(() => old.remove(), 700);
            }
            const pageEl = el('div', 'avatar-speech-words-page', pagesEl);
            pageEl._lines = page.lines.map((text) => addLine(pageEl, text));
            st.pageEl = pageEl;
            st.pageAt = index;
            root.dataset.kind = 'words';
            renderPage(0);
            fitPage();
        }

        function addLine(pageEl, text) {
            const node = el('div', 'avatar-speech-words-line', pageEl);
            const line = {
                node, count: -1,
                said: el('span', '', node), fresh: el('span', 'avatar-speech-words-new', node), rest: el('span', 'avatar-speech-words-rest', node)
            };
            setLine(line, text);
            return line;
        }

        function setLine(line, text) {
            let end = 0;
            line.text = text;
            line.ends = splitGraphemes(text).map((ch) => (end += ch.length));
            line.rest.textContent = text.slice(Math.max(0, line.count));      // 新加的行也先填上，量宽度时才算得到它
        }

        // 一轮里只长不缩
        function fitPage() {
            const width = Math.max(st.textWidth, Math.min(MAX_LINE, Math.ceil(st.pageEl.scrollWidth)), 46);
            const height = Math.max(st.textHeight, Math.round(st.pageEl.offsetHeight));
            if (width !== st.textWidth || height !== st.textHeight || !st.geometry) {
                st.textWidth = width;
                st.textHeight = height;
                applyGeometry();
            }
        }

        // 正看着的那一页后面多了几个字：原地补上，不换一页重新淡入。露出来的字要是挪了地方就不行
        function extendPage(page) {
            const lines = st.pageEl._lines;
            if (lines.some((line, i) => line.count > 0 && !(page.lines[i] || '').startsWith(line.text.slice(0, line.count)))) return false;
            page.lines.forEach((text, i) => {
                if (!lines[i]) lines.push(addLine(st.pageEl, text));
                else if (lines[i].text !== text) setLine(lines[i], text);
            });
            while (lines.length > page.lines.length) lines.pop().node.remove();
            fitPage();
            return true;
        }

        function renderPage(count) {
            let left = count;
            for (const line of st.pageEl._lines) {
                const reached = Math.max(0, Math.min(line.text.length, left));
                left -= reached;
                // 走到一个字的中间时先不露，走完它再整个露出来
                const now = line.ends.reduce((at, end) => (end <= reached ? end : at), 0);
                if (line.count === now) continue;
                const before = line.count < 0 ? now : Math.min(line.count, now);
                line.said.textContent = line.text.slice(0, before);
                line.fresh.textContent = line.text.slice(before, now);
                line.rest.textContent = line.text.slice(now);
                if (now > before) {
                    line.fresh.style.animation = 'none';
                    void line.fresh.offsetWidth;
                    line.fresh.style.animation = '';
                }
                line.count = now;
            }
        }

        function render() {
            let index = st.pageAt;
            if (index < 0) index = 0;
            // 重新排过以后，同一个字可能换了页
            while (index > 0 && st.pages[index] && st.shown < st.pages[index].start) index--;
            const page = st.pages[index];
            if (!page) return;
            const same = index === st.pageAt && st.pageEl && st.pageEl._lines.map((line) => line.text).join('\n') === page.lines.join('\n');
            if (!same && !(index === st.pageAt && st.pageEl && extendPage(page))) showPage(index);
            renderPage(st.shown - page.start);
        }

        /* ---------- 节奏 ---------- */
        function playbackNow() {
            const state = st.playback;
            if (!state || !state.active) return null;
            const ids = [state.playbackTurnId, state.turnId].filter(Boolean).map(String);
            if (ids.length && ids.indexOf(st.turnId) < 0) return null;
            const silentFor = Math.max(0, (Date.now() - state.updatedAt) / 1000);
            const time = state.audioContextTime + silentFor;
            // 进度一直在报（每 200 毫秒一次）。几秒没报、按最后那次算声音也早该放完了：当它停了，不然气泡会一直挂着
            if (silentFor > 3 && time > state.playbackEndAudioTime) return null;
            return { time, start: state.playbackStartAudioTime, duration: state.playbackEndAudioTime - state.playbackStartAudioTime };
        }

        // 声音断了一下、后面多半还有：从她开口到现在多久。说完了、不是这一轮的返回 null（没带轮次的声音停了就是说完了）
        function voicedFor() {
            const state = st.playback;
            if (!state || state.active || state.ended === true) return null;
            if ([state.playbackTurnId, state.turnId].map(String).indexOf(st.turnId) < 0) return null;
            return state.audioContextTime - state.playbackStartAudioTime + Math.max(0, (Date.now() - state.updatedAt) / 1000);
        }

        // 声音念到第 spoken 个字时，头边该露到第几个字
        function reachedBy(spoken) {
            let shown = 0;
            for (const run of st.runs) {
                if (spoken < run.spoken) return shown + (run.block ? run.text.length : spoken);
                spoken -= run.spoken;
                shown += run.text.length;
            }
            return shown;
        }
        // 表格她还没念完，后面的话不抢着露：声音最多念到第 spoken 个字时，最多能露到第几个字
        function limitBy(spoken) {
            let end = 0;
            for (const run of st.runs) {
                end += run.text.length;
                if (run.block && run.spoken > 0 && spoken < run.spoken) return end;
                spoken -= run.spoken;
            }
            return Infinity;
        }

        function speed(now) {
            st.limit = Infinity;
            const playback = playbackNow();
            if (playback) {
                if (playback.time < playback.start) return 0;
                st.speechStarted = true;
                st.movedAt = now;
                const length = st.runs.reduce((n, run) => n + run.spoken, 0);
                if (!(playback.duration > 0.05) || !length) return TIMING.maxCharsPerSecond;
                const rate = length / Math.max(playback.duration, length / TIMING.maxCharsPerSecond);
                const elapsed = playback.time - playback.start;
                const spoken = length * Math.min(1, elapsed / playback.duration);
                const expected = reachedBy(spoken);
                // 音频是一段一段排上来的，长回复说到前面时按已经排好的那点算，会以为念到了很后面：表格按字数至少得念这么久
                st.limit = limitBy(Math.min(spoken, elapsed * TIMING.maxCharsPerSecond));
                if (expected - st.shown > 6) return rate * TIMING.catchUpRatio;
                return st.shown - expected > 8 ? rate * TIMING.aheadRatio : rate;
            }
            if (st.speechStarted) {
                const elapsed = voicedFor();
                if (elapsed !== null) st.limit = limitBy(elapsed * TIMING.maxCharsPerSecond);
                return TIMING.afterSpeechCharsPerSecond;
            }
            if (st.silent || now - st.firstTextAt >= TIMING.noSpeechDelayMs) return TIMING.maxCharsPerSecond;
            return 0;
        }

        function tick() {
            st.timer = 0;
            if (!st.active) return;
            const now = Date.now();
            const seconds = Math.min(0.5, (now - st.lastTick) / 1000);
            st.lastTick = now;
            // 每一拍都报，不等翻页：一句短话也可能说上十来秒
            if (options.onProgress) options.onProgress();
            layout();
            if (st.total > 0 && now >= st.holdUntil) {
                const rate = speed(now);
                const page = st.pages[Math.max(0, st.pageAt)];
                const pageEnd = page ? page.start + page.length : st.total;
                if (st.shown >= st.limit) st.carry = 0;
                else if (st.pageAt >= 0 && st.shown >= pageEnd && st.pageAt < st.pages.length - 1) {
                    showPage(st.pageAt + 1);
                    st.carry = 0;
                } else if (rate > 0) {
                    // 到了的字都露出来了就不再攒：攒着的话，后到的几个字会一下子全冒出来
                    st.carry = st.shown < pageEnd ? st.carry + rate * seconds : 0;
                    const step = Math.floor(st.carry);
                    if (step > 0) {
                        st.carry -= step;
                        st.shown = Math.min(pageEnd, st.limit, st.shown + step);
                        st.movedAt = now;
                        if (st.shown >= pageEnd && st.shown < st.total) st.holdUntil = now + TIMING.pageHoldMs;
                    }
                    render();
                }
            }
            const allShown = st.settled && st.shown >= textLength();
            const stalled = now - Math.max(st.textAt, st.movedAt) > (st.settled ? TIMING.stalledMs : TIMING.pausedMs);
            if ((allShown && !playbackNow()) || stalled) {
                finish();
                return;
            }
            schedule();
        }
        function schedule() {
            if (st.active && !st.timer && !st.finished) st.timer = setTimeout(tick, TIMING.tickMs);
        }

        function finish() {
            if (st.finished) return;
            st.finished = true;
            st.doneTimer = setTimeout(() => {
                st.doneTimer = 0;
                if (st.active && st.finished && options.onDone) options.onDone(st.turnId);
            }, TIMING.doneHoldMs);
        }
        function unfinish() {
            clearTimeout(st.doneTimer);
            st.doneTimer = 0;
            st.finished = false;
        }

        function clearPages() {
            pagesEl.textContent = '';
            st.pageEl = null;
            st.pageAt = -1;
        }

        const api = {
            el: root,
            maxReach: MAX_REACH,
            get active() { return st.active; },
            get turnId() { return st.turnId; },
            get hasText() { return st.segments.length > 0; },
            get size() { return st.geometry ? { width: st.geometry.width, height: st.geometry.height } : null; },
            /** 还在说（或者说完还在停着）：这时气泡不该收 */
            get speaking() { return st.active && st.segments.length > 0; },

            /** 新的一轮：先是三个点。 */
            begin(turnId) {
                api.stop();
                Object.assign(st, {
                    active: true, turnId: String(turnId), segments: [], runs: [], note: noteText(), noteAt: -1,
                    settled: false, limit: Infinity, pages: [], total: 0, laidOut: '',
                    shown: 0, carry: 0, textWidth: 46, textHeight: 26, geometry: null, lastTick: Date.now(), holdUntil: 0,
                    textAt: Date.now(), firstTextAt: 0, movedAt: 0, speechStarted: false, silent: false, finished: false
                });
                root.hidden = false;
                root.dataset.kind = 'thinking';
                applyGeometry();
            },
            /** 一段话到目前为止的全文。parts：它分成的几截（splitCaptionParts）；没给就当整段都是普通话。 */
            setText(turnId, segmentId, text, parts) {
                const clean = typeof text === 'string' ? text.replace(/\s+/g, ' ').trim() : '';
                if (!st.active || String(turnId) !== st.turnId || (!clean && !Array.isArray(parts))) return;
                const id = segmentId === undefined || segmentId === null || segmentId === '' ? '' : String(segmentId);
                const known = st.segments.find((segment) => segment.id === id);
                const heard = { text: clean, parts: Array.isArray(parts) ? parts : [{ text: clean }] };
                if (known && known.text === clean && JSON.stringify(known.parts) === JSON.stringify(heard.parts)) return;
                if (known) Object.assign(known, heard);
                else st.segments.push({ id, ...heard });
                compose();
                st.textAt = Date.now();
                if (!st.firstTextAt) st.firstTextAt = st.textAt;
                if (st.finished) unfinish();
                if (!st.timer) st.lastTick = Date.now();
                schedule();
            },
            /** 这一轮的字都到齐了。 */
            settle(turnId) {
                if (st.active && String(turnId) === st.turnId) st.settled = true;
            },
            /** 这一轮没有声音。 */
            markSilent(turnId) {
                if (st.active && (!turnId || String(turnId) === st.turnId)) st.silent = true;
            },
            setPlayback(state) {
                st.playback = state && typeof state === 'object' ? state : null;
                // 字先走完了声音才来：接着陪她说完再收
                if (st.active && st.finished && playbackNow()) {
                    unfinish();
                    st.lastTick = Date.now();
                    schedule();
                }
            },
            /** 中途才轮到头边来写（聊天条刚收成球）：从聊天条露到的第 walked 个字接着。 */
            catchUp(walked) {
                // 按这一轮已经到了的全文算，不按排好的那几页：没写完的那句还没排，走到它跟前才排（readyParagraphs）
                // 两边的字不完全一样：「写在聊天里了」聊天条里没有，代码、表格前后两段话之间聊天条多一个空格
                let left = Number(walked) || 0;
                let reached = 0;
                for (const run of st.runs) {
                    if (!run.block) left = Math.max(0, left - run.gap);
                    const passed = run.block ? run.text.length : Math.min(left, run.text.length);
                    reached += passed;
                    if (!run.block && passed < run.text.length) break;
                    if (!run.block) left -= passed;
                }
                st.shown = Math.floor(Math.max(0, reached - TIMING.overlapChars));
                if (!playbackNow() && walked > 0) st.silent = true;
                layout();
                if (!st.total) return;
                st.shown = Math.min(st.total, st.shown);
                st.pageAt = st.pages.reduce((at, page, i) => (page.start <= st.shown ? i : at), 0) - 1;
                if (st.pages.length) showPage(st.pageAt + 1);
                render();
            },
            /** left：气泡在她左边，尾巴朝右；right 镜像。 */
            setSide(side) {
                const next = side === 'right' ? 'right' : 'left';
                if (next === st.side) return;
                st.side = next;
                if (st.active) applyGeometry();
            },
            /** 尾巴尖在屏幕上的位置。 */
            tip() {
                if (!st.geometry) return null;
                const rect = root.getBoundingClientRect();
                const g = st.geometry;
                return { x: rect.left + (st.side === 'right' ? g.width - g.tip.x : g.tip.x), y: rect.top + g.tip.y };
            },
            stop() {
                clearTimeout(st.timer);
                st.timer = 0;
                unfinish();
                st.active = false;
                st.turnId = null;
                root.hidden = true;
                clearPages();
            }
        };
        return api;
    }

    /* ---------- 说完以后，那颗星飞回毛线球上 ----------
       晴窗拖着一小截毛线，慢慢打着转落下去；星辉是一道流光。from、to 是视口坐标。 */
    function flyStar(from, to) {
        const still = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
        if (still || !from || !to || typeof Element.prototype.animate !== 'function') return Promise.resolve();
        const night = getComputedStyle(document.documentElement).getPropertyValue('--nk-hang-yarn').trim() === 'none';
        const svg = document.createElementNS(SVG_NS, 'svg');
        svg.setAttribute('class', 'avatar-speech-star');
        svg.setAttribute('aria-hidden', 'true');
        svg.dataset.night = night ? '1' : '0';
        const bend = { x: Math.min(from.x, to.x) - 70, y: from.y * 0.55 + to.y * 0.45 };
        const pointAt = (k) => {
            const u = 1 - k;
            return [u * u * from.x + 2 * u * k * bend.x + k * k * to.x, u * u * from.y + 2 * u * k * bend.y + k * k * to.y];
        };
        const STEPS = 48;
        const points = Array.from({ length: STEPS + 1 }, (_, i) => pointAt(i / STEPS));
        const walked = [0];
        for (let i = 1; i <= STEPS; i++) walked.push(walked[i - 1] + Math.hypot(points[i][0] - points[i - 1][0], points[i][1] - points[i - 1][1]));
        const trail = document.createElementNS(SVG_NS, 'path');
        trail.setAttribute('class', 'avatar-speech-star-trail');
        trail.setAttribute('d', 'M' + points.map((p) => p.map((v) => v.toFixed(1)).join(' ')).join('L'));
        const star = document.createElementNS(SVG_NS, 'path');
        star.setAttribute('class', 'avatar-speech-star-body');
        const r = night ? 7 : 8.5;
        const k = r * 0.2;
        star.setAttribute('d', `M0 ${-r}Q${k} ${-k} ${r} 0Q${k} ${k} 0 ${r}Q${-k} ${k} ${-r} 0Q${-k} ${-k} 0 ${-r}Z`);
        svg.append(trail, star);
        document.body.appendChild(svg);
        const ease = night ? (t) => 1 - Math.pow(1 - t, 2) : (t) => t * t * (3 - 2 * t);
        const tail = night ? 90 : 46;
        const starFrames = [];
        const trailFrames = [];
        for (let i = 0; i <= 40; i++) {
            const t = i / 40;
            const at = ease(t);
            const [x, y] = pointAt(at);
            const distance = walked[Math.round(at * STEPS)];
            const length = Math.min(distance, tail) * (1 - Math.max(0, (t - 0.75) / 0.25));
            const size = t < 0.12 ? 0.4 + 5 * t : 1 - 0.25 * Math.max(0, (t - 0.8) / 0.2);
            starFrames.push({ transform: `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) rotate(${((night ? 90 : 360) * at).toFixed(1)}deg) scale(${size.toFixed(3)})` });
            trailFrames.push({ strokeDasharray: `${length.toFixed(1)}px ${(walked[STEPS] + 80).toFixed(1)}px`, strokeDashoffset: `${(length - distance).toFixed(1)}px` });
        }
        const timing = { duration: night ? 460 : 820, fill: 'both' };
        trail.animate(trailFrames, timing);
        return star.animate(starFrames, timing).finished.catch(() => {}).then(() => svg.remove());
    }

    window.NekoSpeechWords = Object.freeze({ create, flyStar, paginate, wrapLines, TIMING, MAX_ROWS, SHARED_ROWS });
})();

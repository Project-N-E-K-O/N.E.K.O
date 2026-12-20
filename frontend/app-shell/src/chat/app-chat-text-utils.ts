/**
 * Shared rich text detection for the chat adapter, subtitles and streaming lifecycle.
 * Installed at the original text-utils slot, before the chat adapter.
 */
import type { CaptionPart } from './adapter-contracts';

interface ChatTextUtils {
    normalizeGeminiText(s?: string | null): string;
    looksLikeStructuredRichText(text?: string | null): boolean;
    splitCaptionParts(text?: string | null): CaptionPart[];
}

export function init(): void {
    'use strict';

    // 归一化换行：CRLF → LF，保证下方正则在 Windows 输入下也稳定
    function normalizeGeminiText(s?: string | null): string {
        return (s || '').replace(/\r\n/g, '\n');
    }

    // 结构化富文本识别：命中任一则本轮字幕走 [markdown] 占位、turn_end 跳翻译。
    // 覆盖：
    //   - 代码块 ``` ... ``` / 行首 ```
    //   - 块级 LaTeX $$ ... $$ / 行内单 $ ... $
    //   - markdown 标题 / 列表 / 有序列表 / 引用
    //   - markdown 表格（至少一行带分隔线 |---|---|）
    function looksLikeStructuredRichText(text?: string | null): boolean {
        var s = normalizeGeminiText(text || '');
        return /```[\s\S]*```/.test(s)
            || /(?:^|\n)```/.test(s)
            || /\$\$[\s\S]*\$\$/.test(s)
            || /(?<!\$)\$(?!\$)[^$\n]+(?<!\$)\$(?!\$)/.test(s)
            || /(?:^|\n)\s{0,3}(?:#{1,6}\s|[-*+]\s|\d+\.\s|>\s)/.test(s)
            || /(?:^|\n)\|.+\|.+(?:\n|\r\n)\|(?:[-: ]+\|){1,}/.test(s);
    }

    // ---- 她这段话里哪几截是代码块、哪几截是表格 ----
    // 头边的气泡不写它们的内容（static/avatar/avatar-speech-words.js）。字幕文本发出去之前换行会并成空格，边界就看不出来了，
    // 所以要趁还有换行时按 Markdown 的写法分好。算不算代码块、表格，和聊天记录里渲染出来的一致（remark-gfm），
    // 只有一处不同：表格下面紧跟着、不带竖线的一行，渲染时并进表格，这里算她说的话。

    // 引用、列表里也可以写代码块：`> ```js`、`1. ```js`
    const FENCE_OPEN = /^[\s>]*(?:(?:[-*+]|\d{1,9}[.)])\s+)*(?:(`{3,})[^`]*|(~{3,}).*)$/;
    // 没写完的一行，再来几个字就可能是代码块的开头
    const FENCE_MAYBE = /^[\s>]*(?:(?:[-*+]|\d{1,9}[.)])\s+)*(?:\d{1,9}[.)]?|[-*+]|`{1,2}|~{1,2})?\s*$/;
    const TABLE_RULE = /^\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?$/;

    function tableRow(line: string): string {
        return line.replace(/^[\s>]+/, '').trimEnd();
    }

    // 一行里有几格；没有竖线的不是表格的行，算 0
    function tableCells(row: string): string[] {
        const cells = row.split(/(?<!\\)\|/);
        if (cells.length < 2) return [];
        if (!cells[0].trim()) cells.shift();
        if (cells.length > 1 && !cells[cells.length - 1].trim()) cells.pop();
        return cells;
    }

    function isTableRule(line: string, columns: number): boolean {
        const row = tableRow(line);
        return columns > 0 && /[|:]/.test(row) && TABLE_RULE.test(row) && Math.max(1, tableCells(row).length) === columns;
    }

    // 表格从这一行的第几个字算起：行首没画竖线的，第一格早就当普通话发出去了，收不回来，从第一道竖线算起
    function tableStart(line: string): number {
        return line.replace(/^[\s>]+/, '')[0] === '|' ? 0 : line.search(/(?<!\\)\|/);
    }

    /**
     * 把到目前为止的全文分成几截。普通话原样给（去掉反引号、空白并成一个）；代码块、表格只说是什么、她念它要念几个字。
     * held：再来几个字就可能变成代码块或表格的一截，按「到此为止」的读法给。这一段话说完之前先别拿去显示。
     * 后面再来字，没有标 held 的几截只会往后长，不会变。
     */
    function splitCaptionParts(text?: string | null): CaptionPart[] {
        const s = normalizeGeminiText(text);
        const parts: CaptionPart[] = [];
        const lines = s.split('\n');
        const starts: number[] = [];
        lines.reduce((at, line) => (starts.push(at), at + line.length + 1), 0);
        const lastLine = lines.length - 1;
        const lineEnd = (i: number) => starts[i] + lines[i].length;
        const squash = (part: string) => part.replace(/\s+/g, ' ');
        const push = (part: CaptionPart, from: number) => parts.push(from >= sure ? { ...part, held: true } : part);
        let sure = s.length;      // 从这里往后还可能变
        let written = 0;
        const pushText = (until: number) => {
            for (const [from, to] of [[written, Math.min(until, sure)], [Math.max(written, sure), until]]) {
                const raw = squash(s.slice(from, Math.max(from, to)));
                if (raw) push({ text: raw.replace(/`/g, ''), source: raw.length }, from);
            }
        };
        const pushBlock = (block: 'code' | 'table', from: number, to: number, spoken: number) => {
            pushText(from);
            push({ block, source: squash(s.slice(from, to)).length, spoken }, from);
            written = to;
        };

        for (let i = 0; i <= lastLine; i += 1) {
            const line = lines[i];
            const fence = line.match(FENCE_OPEN);
            if (fence) {
                // 反引号后面再冒出一个反引号，这一行就是行内代码，不是开头
                if (i === lastLine) sure = Math.min(sure, starts[i]);
                const mark = fence[1] || fence[2];
                const close = new RegExp(`^[\\s>]*\\${mark[0]}{${mark.length},}\\s*$`);
                let end = i + 1;
                while (end <= lastLine && !close.test(lines[end])) end += 1;
                const last = Math.min(end, lastLine);
                pushBlock('code', starts[i], lineEnd(last), 0);      // 代码她不念（utils/frontend_utils.py 的 TtsMarkdownStripper）
                i = last;
                continue;
            }
            const columns = tableCells(tableRow(line)).length;
            if (columns > 0) {
                const from = starts[i] + tableStart(line);
                const next = i < lastLine ? lines[i + 1] : '';
                if (i < lastLine && isTableRule(next, columns)) {
                    if (i + 1 === lastLine) sure = Math.min(sure, from);
                    const framed = from === starts[i];
                    const isRow = (row: string) => !!row && !FENCE_OPEN.test(row) && (framed ? row[0] === '|' : tableCells(row).length > 0);
                    let last = i + 1;
                    while (last < lastLine && isRow(tableRow(lines[last + 1]))) last += 1;
                    const said = [line, ...lines.slice(i + 2, last + 1)]
                        .map((row) => tableCells(tableRow(row)).map((cell) => squash(cell).trim()).filter(Boolean).join(' ')).join(' ');
                    pushBlock('table', from, lineEnd(last), said.length);
                    i = last;
                    // 没画左边框的表格，没写完的一行要等到竖线来了才知道是不是下一行
                    if (!framed && i + 1 === lastLine && lines[lastLine].trim()) sure = Math.min(sure, starts[lastLine]);
                    continue;
                }
                // 表头要看下一行是不是分隔线才知道
                if (i === lastLine || (i + 1 === lastLine && /^[\s>|:-]*$/.test(next))) sure = Math.min(sure, from);
                continue;
            }
            if (i === lastLine && line.trim() && FENCE_MAYBE.test(line)) sure = Math.min(sure, starts[i]);
        }
        pushText(s.length);
        return parts;
    }

    const host = window as Window & { appChatTextUtils?: Partial<ChatTextUtils> };
    host.appChatTextUtils = host.appChatTextUtils || {};
    host.appChatTextUtils.normalizeGeminiText = normalizeGeminiText;
    host.appChatTextUtils.looksLikeStructuredRichText = looksLikeStructuredRichText;
    host.appChatTextUtils.splitCaptionParts = splitCaptionParts;
}

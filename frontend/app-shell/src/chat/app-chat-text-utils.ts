/**
 * Shared rich text detection for the chat adapter, subtitles and streaming lifecycle.
 * Installed at the original text-utils slot, before the chat adapter.
 */
interface ChatTextUtils {
    normalizeGeminiText(s?: string | null): string;
    looksLikeStructuredRichText(text?: string | null): boolean;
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

    const host = window as Window & { appChatTextUtils?: Partial<ChatTextUtils> };
    host.appChatTextUtils = host.appChatTextUtils || {};
    host.appChatTextUtils.normalizeGeminiText = normalizeGeminiText;
    host.appChatTextUtils.looksLikeStructuredRichText = looksLikeStructuredRichText;
}

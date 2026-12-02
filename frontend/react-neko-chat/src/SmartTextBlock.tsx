import { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import rehypeKatex from 'rehype-katex';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';

import { i18n } from './i18n';
import { openExternalUrl } from './openExternal';

function ExternalAnchor(props: React.ComponentPropsWithoutRef<'a'>) {
  const { href, onClick, children, ...rest } = props;
  return (
    <a
      {...rest}
      href={href}
      target="_blank"
      rel="noreferrer"
      onClick={(event) => {
        if (onClick) onClick(event);
        if (event.defaultPrevented) return;
        if (!href) return;
        event.preventDefault();
        openExternalUrl(href);
      }}
    >
      {children}
    </a>
  );
}

function looksLikeRichText(text: string) {
  return (
    /```[\s\S]*```/.test(text)
    || /`[^`\n]+`/.test(text)
    || /(?:^|\n)\s{0,3}(?:#{1,6}\s|[-*+]\s|\d+\.\s|>\s)/.test(text)
    || /\[[^\]]+\]\((https?:\/\/|\/)[^)]+\)/.test(text)
    || /(?:^|\n)\|.+\|.+(?:\n|\r\n)\|(?:[-: ]+\|){1,}/.test(text)
    || /\$\$[\s\S]+?\$\$/.test(text)
    || /(?<!\$)\$(?!\$)[^$\n]+(?<!\$)\$(?!\$)/.test(text)
    || /https?:\/\/\S+/.test(text)
  );
}

async function copyTextToClipboard(text: string): Promise<boolean> {
  try {
    if (typeof navigator !== 'undefined' && navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to execCommand fallback.
  }
  try {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.opacity = '0';
    document.body.appendChild(textarea);
    textarea.select();
    const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
    textarea.remove();
    return Boolean(ok);
  } catch {
    return false;
  }
}

function CodeBlock({ inline, className, children }: {
  inline?: boolean;
  className?: string;
  children?: React.ReactNode;
}) {
  const language = className?.replace(/^language-/, '') || '';
  const content = String(children ?? '').replace(/\n$/, '');
  const [copied, setCopied] = useState(false);
  const resetTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => () => {
    if (resetTimerRef.current !== null) {
      clearTimeout(resetTimerRef.current);
      resetTimerRef.current = null;
    }
  }, []);

  if (inline) {
    return <code className="message-markdown-inline-code">{content}</code>;
  }

  const handleCopy = async () => {
    const ok = await copyTextToClipboard(content);
    if (!ok) return;
    setCopied(true);
    if (resetTimerRef.current !== null) {
      clearTimeout(resetTimerRef.current);
    }
    resetTimerRef.current = setTimeout(() => {
      resetTimerRef.current = null;
      setCopied(false);
    }, 1800);
  };

  return (
    <div className="message-code-block">
      <div className="message-code-header">
        {language ? <span className="message-code-language">{language}</span> : <span className="message-code-language-spacer" />}
        <button
          type="button"
          className={`message-code-copy-button${copied ? ' is-copied' : ''}`}
          data-code-copy="true"
          data-compact-history-ignore-selection="true"
          data-compact-no-drag="true"
          onClick={() => void handleCopy()}
        >
          {copied ? i18n('chat.codeCopied', 'Copied') : i18n('chat.copyCode', 'Copy')}
        </button>
      </div>
      <pre className="message-markdown-pre">
        <code className={className}>{content}</code>
      </pre>
    </div>
  );
}

/**
 * Streaming text with chunk-based reveal animation.
 *
 * Text is split into "settled" (plain text) and "fresh" (a single <span> with
 * a CSS fade-in).  Every ~200 ms the current batch settles and a new span
 * starts, giving a continuous "materialising" cadence similar to ChatGPT /
 * Claude.ai.
 *
 * Key design choices:
 * - Timer is managed via refs so that incoming streaming updates (text.length
 *   changes) do NOT cancel an in-flight timer.  The old useEffect-cleanup
 *   approach reset the 200 ms timer on every token, meaning settledLen never
 *   advanced during fast streaming.
 * - When the timer fires it reads textLenRef.current (the LATEST length), so
 *   each batch captures exactly 200 ms worth of tokens.
 * - `key={settledLen}` on the span forces React to create a fresh DOM node
 *   each batch, which re-triggers the CSS animation.
 */
function StreamingText({ text }: { text: string }) {
  const [settledLen, setSettledLen] = useState(0);
  const textLenRef = useRef(text.length);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  textLenRef.current = text.length;

  // Kick off a 200 ms settle timer whenever fresh text exists and no timer is
  // already running.  Runs after every render but the guard makes it cheap.
  useEffect(() => {
    if (textLenRef.current > settledLen && timerRef.current === null) {
      timerRef.current = setTimeout(() => {
        timerRef.current = null;
        setSettledLen(textLenRef.current);   // snapshot at fire-time
      }, 200);
    }
  });

  // Clear timer on unmount only
  useEffect(() => () => {
    if (timerRef.current !== null) clearTimeout(timerRef.current);
  }, []);

  const fresh = text.slice(settledLen);

  if (!fresh) {
    return <div className="message-block message-block-text">{text}</div>;
  }

  return (
    <div className="message-block message-block-text">
      {text.slice(0, settledLen)}
      <span key={settledLen} className="text-chunk-reveal">{fresh}</span>
    </div>
  );
}

export default function SmartTextBlock({
  text,
  isStreaming,
  disableStreamingReveal,
}: {
  text: string;
  isStreaming?: boolean;
  disableStreamingReveal?: boolean;
}) {
  if (isStreaming && disableStreamingReveal) {
    return <div className="message-block message-block-text">{text}</div>;
  }

  // Streaming: always use StreamingText for per-batch fade-in, regardless of
  // markdown content.  Once streaming ends, fall through to markdown rendering.
  if (isStreaming) {
    return <StreamingText text={text} />;
  }

  if (!looksLikeRichText(text)) {
    return <div className="message-block message-block-text">{text}</div>;
  }

  return (
    <div className="message-block message-block-markdown" data-render-mode="markdown">
      <ReactMarkdown
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={{
          code: CodeBlock,
          a: ExternalAnchor,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

import { readdirSync, readFileSync, writeFileSync, statSync } from "fs";
import { join, dirname } from "path";
import { fileURLToPath } from "url";

/**
 * KaTeX ships every glyph subset three times (woff2 + woff + truetype) inline as
 * base64. Base64 does not compress, so the legacy copies alone added ~1.09 MB to
 * the stylesheet the chat window loads. The renderer is Chromium, which always
 * picks the first supported source, so the woff2 copy is the one that is ever
 * used; drop the woff/truetype fallbacks from any @font-face that has woff2.
 */
export function stripLegacyFontSources(css) {
  return css.replace(/@font-face\{[^}]*\}/g, (block) => {
    if (!block.includes("data:font/woff2")) return block;
    return block.replace(/src:([^}]*)/g, (_match, sources) => {
      const kept = sources
        .split(/,(?=url\()/)
        .map((source) => source.trim())
        .filter((source) => source.length > 0)
        .filter((source) => !/format\((["'])(woff|truetype)\1\)/.test(source));
      return `src:${kept.join(",")}`;
    });
  });
}

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "static", "react", "neko-chat");
const assetsDir = join(root, "assets");

// 之前用 .find() 取首个 style-*.css，但 readdirSync 默认按字母排序，
// 旧 hash（如 BOci1Tpq）会先于新 hash（erkt3nz8），导致同步到旧文件。
// 改为按 mtime 取最新的；理想情况下旧 hash 应在 build 前清空。
const candidates = readdirSync(assetsDir)
  .filter((f) => f.startsWith("style-") && f.endsWith(".css"))
  .map((name) => ({ name, mtimeMs: statSync(join(assetsDir, name)).mtimeMs }))
  .sort((a, b) => b.mtimeMs - a.mtimeMs);

if (candidates.length > 0) {
  const file = candidates[0].name;
  const original = readFileSync(join(assetsDir, file), "utf8");
  const slimmed = stripLegacyFontSources(original);
  writeFileSync(join(root, "neko-chat-window.css"), slimmed);
  const saved = original.length - slimmed.length;
  console.log(
    `[sync-css] ${file} -> neko-chat-window.css (dropped ${Math.round(saved / 1024)} KiB of legacy font sources)`,
  );
} else {
  console.warn("[sync-css] no style-*.css found in assets/");
}
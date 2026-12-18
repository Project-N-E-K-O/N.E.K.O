// node adapters/media/extension/build.mjs <new unpacked extension directory>
import { copyFile, mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve, join } from "node:path";

if (process.argv.length !== 3 || !process.argv[2].trim()) {
    throw new Error("Expected a new output directory");
}
const out = resolve(process.argv[2]);
const source = file => new URL(file, import.meta.url);
const read = file => readFile(source(file), "utf8");
// Compose a single isolated script. No runtime imports from the page.
const reader = (await read("../visible-cues.mjs")).replace("export function observeVisibleCues", "function observeVisibleCues");
const player = await read("player.js");
const observer = '(() => {\n"use strict";\n' + reader + "\n" + player + "\n})();\n";
const locales = JSON.parse(await read("messages.json"));
const keys = Object.keys(locales.en);
for (const values of Object.values(locales)) {
    if (keys.some(k => !values[k]?.trim()) || Object.keys(values).length !== keys.length) {
        throw new Error("Incomplete translation");
    }
}
await mkdir(out); // Refuse to overwrite an existing tree, including an installed copy.
for (const file of ["manifest.json", "popup.html", "popup.css", "popup.mjs", "worker.mjs", "paired-channel.mjs", "pairing-store.mjs"]) {
    await copyFile(source(file), join(out, file));
}
await writeFile(join(out, "observe.js"), observer);
for (const [locale, values] of Object.entries(locales)) {
    const dir = join(out, "_locales", locale);
    await mkdir(dir, { recursive: true });
    const messages = Object.fromEntries(keys.map(key => [key, { message: values[key] }]));
    await writeFile(join(dir, "messages.json"), JSON.stringify(messages, null, 2) + "\n");
}
console.log(out);

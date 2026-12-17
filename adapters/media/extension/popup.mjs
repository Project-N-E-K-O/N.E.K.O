const get = id => document.getElementById(id);
const t = key => chrome.i18n.getMessage(key);
document.documentElement.lang = chrome.i18n.getUILanguage();
for (const node of document.querySelectorAll("[data-label]")) {
    node.textContent = t(node.dataset.label);
}
get("extensionId").textContent = chrome.runtime.id;
const panel = chrome.runtime.connect({ name: "panel" });
const form = get("choices");
const start = get("start");
panel.onMessage.addListener(state => {
    form.reset();
    start.disabled = true;
    form.hidden = state === "connecting" || state === "sharing";
    get("stop").hidden = !form.hidden;
    get("status").textContent = t(state);
});
form.onchange = () => { start.disabled = !form.checkValidity(); };
form.onsubmit = event => {
    event.preventDefault();
    if (event.submitter !== start || form.hidden || start.disabled || !form.checkValidity()) return;
    start.disabled = true;
    panel.postMessage({ kind: "start", captions: get("captions").checked, analysis: get("analysis").checked });
};
get("stop").onclick = () => panel.postMessage({ kind: "stop" });

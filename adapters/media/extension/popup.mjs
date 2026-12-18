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
const pairing = get("pairing");
const code = get("pairCode");
let invitation, revision = 0;

function render({ status, paired, role, invitation: id }) {
    invitation = status === "preview" ? id : null;
    form.reset();
    start.disabled = true;
    start.textContent = invitation ? t("start").replace("{role}", () => role) : "";
    form.hidden = !invitation;
    pairing.hidden = paired || !["unpaired", "badPairing", "offline"].includes(status);
    get("stop").hidden = status !== "connecting" && status !== "sharing";
    get("forget").hidden = status === "checking" || (!paired && status !== "storageError");
    get("status").textContent = t(status).replace("{role}", () => role || "");
}

panel.onMessage.addListener(message => {
    if (message.kind !== "bound") return render(message);
    if (invitation && message.invitation === invitation && message.revision === revision && form.checkValidity()) {
        start.disabled = false;
    }
});
panel.onDisconnect.addListener(() => {
    render({ status: "offline" });
    pairing.hidden = true;
});
pairing.onsubmit = event => {
    event.preventDefault();
    if (pairing.hidden || !pairing.checkValidity()) return;
    pairing.hidden = true;
    panel.postMessage({ kind: "pair", code: code.value });
    code.value = "";
};
function selection(kind) {
    panel.postMessage({ kind, invitation, revision, captions: get("captions").checked, analysis: get("analysis").checked });
}
form.onchange = () => {
    start.disabled = true;
    revision++;
    if (invitation) selection("choose");
};
form.onsubmit = event => {
    event.preventDefault();
    if (event.submitter !== start || form.hidden || !invitation || start.disabled || !form.checkValidity()) return;
    start.disabled = true;
    selection("start");
    invitation = null;
};
get("stop").onclick = () => panel.postMessage({ kind: "stop" });
get("forget").onclick = () => panel.postMessage({ kind: "forget" });

// Penates background: context menus + keyboard commands -> tell the content script to
// open the per-field card (ANSWER_FIELD) or run the whole-page fill (FILL_ALL). Also
// proxies the content script's fetches to serve.py (host_permissions + a background
// fetch dodge the page's CORS / mixed-content / private-network blocks).
const BASE = "http://127.0.0.1:8765";

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({ id: "answer-field", title: "Answer this field (Penates)", contexts: ["editable"] });
    chrome.contextMenus.create({ id: "fill-application", title: "Fill this application (Penates)", contexts: ["page", "selection", "editable"] });
  });
});

async function send(tabId, type) {
  if (tabId == null) return;
  // Ensure the content script is present (on ATS hosts it already is; the guard makes a
  // re-inject a no-op). activeTab grants this tab on the user's gesture - no all-sites perm.
  try {
    await chrome.scripting.executeScript({ target: { tabId, allFrames: true }, files: ["content.js"] });
  } catch (e) { /* not injectable (chrome://, web store, pdf) - ignore */ }
  chrome.tabs.sendMessage(tabId, { type }, () => void chrome.runtime.lastError);
}

chrome.contextMenus.onClicked.addListener((info, tab) => {
  const id = tab && tab.id;
  if (info.menuItemId === "answer-field") send(id, "ANSWER_FIELD");
  else if (info.menuItemId === "fill-application") send(id, "FILL_ALL");
});

chrome.commands.onCommand.addListener((cmd) => {
  const type = cmd === "fill-application" ? "FILL_ALL" : cmd === "answer-field" ? "ANSWER_FIELD" : null;
  if (!type) return;
  chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => send(tabs[0] && tabs[0].id, type));
});

// Content script -> serve.py: /answer for a value/draft, /answer-batch for the whole-page
// fill (one round-trip), /learn to remember an edit, and /resume (GET) for the resume bytes
// so the content script can attach the file.
chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg) return;
  // Resume is a GET that returns {ok, filename, mime, b64}; the content script builds a File.
  if (msg.type === "FETCH_RESUME") {
    fetch(BASE + "/resume", { method: "GET" })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true; // async
  }
  // Profile/work_history: GET that returns {profile, work_history, work_history_json?}.
  // content.js uses work_history to fill Workday's repeating Work Experience grid.
  if (msg.type === "FETCH_PROFILE") {
    fetch(BASE + "/profile", { method: "GET" })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true; // async
  }
  // Public ATS form schema (Greenhouse boards-api). GET only, JSON only; used by the adapter.
  if (msg.type === "FETCH_JSON" && msg.url && /^https:\/\/boards-api\.greenhouse\.io\//.test(msg.url)) {
    fetch(msg.url, { method: "GET" })
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data }))
      .catch((e) => sendResponse({ ok: false, error: String(e) }));
    return true; // async
  }
  // Open the standalone ATS form in a new tab (used when the launcher runs inside an embedded
  // iframe, where window.open is blocked). The URL carries #penates-fill so it auto-fills.
  if (msg.type === "OPEN_FILL_TAB" && msg.url) {
    try { chrome.tabs.create({ url: msg.url, active: true }); } catch (e) {}
    return;
  }
  let path = null;
  if (msg.type === "FETCH_ANSWER") path = "/answer";
  else if (msg.type === "FETCH_ANSWER_BATCH") path = "/answer-batch";
  else if (msg.type === "FETCH_LEARN") path = "/learn";
  else if (msg.type === "FETCH_APPLIED") path = "/applied";
  else if (msg.type === "FETCH_FILLLOG") path = "/fill-log";
  else if (msg.type === "FETCH_FOLLOWUP") path = "/api/story/followup";
  else if (msg.type === "FETCH_STORY_SAVE") path = "/api/stories";
  else return;
  fetch(BASE + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(msg.payload) })
    .then((r) => r.json())
    .then((data) => {
      // Never type a trailing required-marker "*" into a form (an answer can echo the label's).
      const scrub = (a) => { if (a && typeof a.text === "string") a.text = a.text.replace(/\s*\*+\s*$/, ""); };
      try {
        if (msg.type === "FETCH_ANSWER") scrub(data);
        else if (msg.type === "FETCH_ANSWER_BATCH" && data && Array.isArray(data.answers)) data.answers.forEach(scrub);
      } catch (_) {}
      sendResponse({ ok: true, data });
    })
    .catch((e) => sendResponse({ ok: false, error: String(e) }));
  return true; // async
});

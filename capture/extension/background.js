// Background service worker for Capture.
// Relays scraped data from content scripts to the side panel and keeps the
// pending capture state across page navigations. The panel survives
// navigation because state lives here (in chrome.storage.session), not in the
// page. The actual POST to the server is done by sidepanel.js.

importScripts("open-mode.js");

const DEFAULT_PORT = 8765;
const SERVER_URL = `http://127.0.0.1:${DEFAULT_PORT}/api/capture`;

let pendingCapture = null; // kept in memory to survive navigation within a tab
// True once the user curated comments for the pending capture; lets the panel
// tell a deliberate children change from a fresh-extract default.
let pendingChildrenExplicit = false;

// US6: background-armed auto-open. Set before creating the tab, consumed once
// when that tab finishes loading, self-cleaning. Survives panel/tab lifecycle.
const AUTO_CAPTURE_KEY = "autoCapture";

async function armAutoCapture(url) {
  try {
    await chrome.storage.session.set({ [AUTO_CAPTURE_KEY]: { url } });
  } catch (e) {
    console.error("Capture: could not arm autoCapture", e);
  }
}

async function readAutoCapture() {
  try {
    const obj = await chrome.storage.session.get(AUTO_CAPTURE_KEY);
    return (obj && obj[AUTO_CAPTURE_KEY]) || null;
  } catch (e) {
    return null;
  }
}

async function consumeAutoCapture() {
  try {
    await chrome.storage.session.remove(AUTO_CAPTURE_KEY);
  } catch (e) {
    // self-cleaning is best-effort
  }
}

function stripHash(url) {
  return String(url || "").split("#")[0];
}

// Read the tweet open-mode preference at click time (no caching, so a change
// applies immediately). Any storage failure falls back to the same-tab default
// — a click must never fail because a preference could not be read.
async function readOpenMode() {
  try {
    const obj = await chrome.storage.sync.get({ tweetOpenMode: CaptureOpenMode.DEFAULT_OPEN_MODE });
    return CaptureOpenMode.normalizeOpenMode(obj && obj.tweetOpenMode);
  } catch (e) {
    return CaptureOpenMode.DEFAULT_OPEN_MODE;
  }
}

// US6 new-tab path (and the fallback for an un-navigable same-tab click): arm
// the auto-capture slot, then open a fresh active tab.
async function createCaptureTab(target, sendResponse) {
  try {
    const tab = await chrome.tabs.create({ url: target, active: true });
    sendResponse({ ok: true, tabId: tab && tab.id });
  } catch (e) {
    sendResponse({ ok: false, error: String((e && e.message) || e) });
  }
}

// US4 trigger path: no navigation is coming, so tell the already-loaded tab's
// content script to start capture directly. Returns true on success; the
// caller falls back to the new-tab flow so the click is never a silent no-op.
async function triggerCapture(tabId, url) {
  const msg = { type: "auto-start-capture", url };
  try {
    await chrome.tabs.sendMessage(tabId, msg);
    return true;
  } catch (e) {
    if (!/Receiving end does not exist/i.test(String((e && e.message) || e))) return false;
    try {
      await chrome.scripting.executeScript({ target: { tabId }, files: ["extract.js", "content.js"] });
      await chrome.tabs.sendMessage(tabId, msg);
      return true;
    } catch (e2) {
      return false;
    }
  }
}

// Message types the panel may route to the active tab's content script.
const TAB_RELAY_TYPES = new Set(["scrape-reposts", "scroll-page"]);

// Open the side panel for the originating tab (or the active window).
async function openSidePanel(tabId) {
  try {
    if (tabId != null) {
      await chrome.sidePanel.open({ tabId });
    } else {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
      if (tab && tab.id != null) await chrome.sidePanel.open({ tabId: tab.id });
    }
  } catch (e) {
    console.error("Capture: could not open side panel", e);
  }
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message.type === "open-tweet-with-capture") {
    // US6: card click → arm, open the tab, and (on completion) attach the
    // side panel + tell the content script to start capture in interact-mode.
    // capture-tweet-open-mode: prefer the active tab (same-tab default),
    // falling back to a new tab for non-navigable tabs / new-tab mode.
    (async () => {
      if (!message.url) {
        sendResponse({ ok: false, error: "missing url" });
        return;
      }
      const mode = await readOpenMode();
      let activeTab = null;
      try {
        const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
        activeTab = tab || null;
      } catch (e) {
        activeTab = null;
      }
      const decision = CaptureOpenMode.resolveOpenTarget({
        mode,
        targetUrl: message.url,
        activeTab,
      });
      // Redundant trigger if the tabs.onUpdated message is missed: the marker
      // is consumed + stripped by the content script once used.
      const target = message.url.includes("#") ? message.url : message.url + "#capture=1";

      if (decision.action === "update") {
        await armAutoCapture(message.url);
        try {
          await chrome.tabs.update(decision.tabId, { url: target, active: true });
          sendResponse({ ok: true, tabId: decision.tabId, mode: "same-tab" });
        } catch (e) {
          // tabs.update rejected — never a dead click; open a new tab instead.
          await createCaptureTab(target, sendResponse);
        }
        return;
      }

      if (decision.action === "trigger") {
        // The tweet is already loaded — capture in place, no navigation.
        const ok = await triggerCapture(decision.tabId, message.url);
        if (ok) {
          sendResponse({ ok: true, tabId: decision.tabId, mode: "same-tab" });
          return;
        }
        // Content script unreachable — fall back to a fresh tab.
        await armAutoCapture(message.url);
        await createCaptureTab(target, sendResponse);
        return;
      }

      // create — today's US6 path (new-tab mode or non-navigable active tab).
      await armAutoCapture(message.url);
      await createCaptureTab(target, sendResponse);
    })();
    return true; // async response
  } else if (message.type === "auto-start-failed") {
    // Surface the failure in the panel — never silent (US6).
    try {
      chrome.runtime.sendMessage({ type: "open-capture-failed", url: message.url, reason: message.reason });
    } catch (e) { /* panel may be closed — fine */ }
    sendResponse({ ok: true });
  } else if (message.type === "capture-scraped") {
    pendingCapture = message.data;
    pendingChildrenExplicit = message.childrenExplicit === true;
    console.log("Capture: received capture-scraped, opening panel");
    openSidePanel(sender.tab && sender.tab.id);
    notifyPanelUpdated();
    sendResponse({ ok: true });
  } else if (message.type === "update-pending-capture") {
    // Live update while the panel is open — do not re-open the panel.
    pendingCapture = message.data;
    if (message.childrenExplicit === true) pendingChildrenExplicit = true;
    notifyPanelUpdated();
    sendResponse({ ok: true });
  } else if (message.type === "get-pending-capture") {
    sendResponse({
      data: pendingCapture,
      childrenExplicit: pendingChildrenExplicit,
      serverUrl: SERVER_URL,
    });
    return true; // async response
  } else if (message.type === "clear-pending-capture") {
    pendingCapture = null;
    pendingChildrenExplicit = false;
    notifyCaptureCleared();
    sendResponse({ ok: true });
  } else if (TAB_RELAY_TYPES.has(message.type)) {
    // Relay panel Library-ingest requests (scrape / scroll) to the active
    // tab's content script, which does the actual DOM work (auth stays in
    // the browser). The content script's response is relayed straight back
    // to the panel. Any new panel→tab message must be added here — content
    // scripts cannot receive chrome.runtime.sendMessage directly.
    forwardToActiveTab(message, sendResponse);
    return true; // async response
  }
  return undefined;
});

// Route a runtime message to the active tab's content script (if any) and
// forward its response back to the caller. Self-healing: when the content
// script is absent or orphaned ("Receiving end does not exist" — e.g. the
// tab was loaded before an extension reload), inject content.js on demand
// and retry once, instead of making the user F5 the tab manually.
async function forwardToActiveTab(message, sendResponse) {
  try {
    const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
    if (tab && tab.id != null) {
      try {
        const resp = await chrome.tabs.sendMessage(tab.id, message);
        sendResponse(resp);
      } catch (e) {
        if (!/Receiving end does not exist/i.test(String((e && e.message) || e))) throw e;
        await chrome.scripting.executeScript({
          target: { tabId: tab.id },
          files: ["extract.js", "content.js"],
        });
        const resp = await chrome.tabs.sendMessage(tab.id, message);
        sendResponse(resp);
      }
    } else {
      sendResponse({ ok: false, error: "No active browser tab." });
    }
  } catch (e) {
    // injection failed (page not x.com / no host permission) or content
    // script still unreachable
    sendResponse({ ok: false, error: String((e && e.message) || e) });
  }
}

// Tell an open side panel that the in-progress capture changed so it can
// re-render live (decision E). The panel ignores this if it isn't open.
function notifyPanelUpdated() {
  try {
    chrome.runtime.sendMessage({ type: "capture-updated" });
  } catch (e) {
    // no listener yet — fine
  }
}

// After a successful save, reset the content script (clear highlights and the
// open-capture state) and the panel (back to the empty prompt).
function notifyCaptureCleared() {
  try {
    chrome.runtime.sendMessage({ type: "capture-cleared" });
  } catch (e) {
    // no listeners — fine
  }
}

// US6: when the armed tab finishes loading, attach the panel to it and tell
// the content script to locate the tweet and enter capture.
chrome.tabs.onUpdated.addListener(async (tabId, info, tab) => {
  if (!info || info.status !== "complete") return;
  const armed = await readAutoCapture();
  if (!armed || !armed.url) return;
  const currentUrl = tab && tab.url ? tab.url : "";
  if (stripHash(currentUrl) !== stripHash(armed.url)) return;
  await consumeAutoCapture();
  try {
    await chrome.sidePanel.open({ tabId });
  } catch (e) {
    console.error("Capture: could not open side panel for new tab", e);
  }
  const msg = { type: "auto-start-capture", url: armed.url };
  try {
    await chrome.tabs.sendMessage(tabId, msg);
  } catch (e) {
    // content script not present yet (tab loaded before extension reload) —
    // inject it on demand and retry once, mirroring forwardToActiveTab.
    try {
      await chrome.scripting.executeScript({ target: { tabId }, files: ["extract.js", "content.js"] });
      await chrome.tabs.sendMessage(tabId, msg);
    } catch (e2) {
      try {
        chrome.runtime.sendMessage({
          type: "open-capture-failed",
          url: armed.url,
          reason: String((e2 && e2.message) || e2),
        });
      } catch (e3) { /* no panel */ }
    }
  }
});

// Allow opening the panel from the toolbar action as well.
chrome.action.onClicked.addListener(async (tab) => {
  if (tab && tab.id != null) await openSidePanel(tab.id);
});

console.info("Capture background service worker ready.");

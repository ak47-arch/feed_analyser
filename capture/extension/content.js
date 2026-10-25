// Content script for Capture. Runs on x.com / twitter.com.
//
// Shows a single "Capture" pill when hovering a tweet OR a comment. Because a
// comment is itself a tweet, the same pills/scraping is reused down the tree:
//   - No capture open  → clicking the pill captures the root tweet and opens
//     the side panel (a capture in progress begins).
//   - Capture open     → hovering comments shows the same pill ("Add"/"Remove");
//     clicking adds the comment (nested under its DOM parent) or removes it.
//     Hovering an unrelated tweet starts a fresh capture (replaces).
//
// The side panel is the live view of the open capture; every change is pushed
// to the background worker (which holds state across navigation) and the
// panel re-renders.

(() => {
  "use strict";

  // Double-injection guard: the background may inject this file on demand
  // (self-healing when the tab's copy is absent/orphaned after an extension
  // reload). Without the guard a re-inject would double-register listeners.
  if (window.__captureContentInjected) return;
  window.__captureContentInjected = true;

  const PILL_ID = "capture-pill";
  const ADDED_ATTR = "data-capture-added";

  let currentEl = null; // the tweet/comment the cursor is over
  let pill = null;
  // Open capture state. { rootEl, rootNode, added: Map<Element, {node,parent,depth}> }
  let capture = null;

  // Inject a subtle highlight for curated comments (decision C).
  const styleEl = document.createElement("style");
  styleEl.textContent =
    `[${ADDED_ATTR}]{box-shadow:inset 3px 0 0 #1d9bf0;}`;
  document.documentElement.appendChild(styleEl);

  // Remove any leftover pill from a previous injection. After an extension
  // reload without a page refresh, the old page may still hold a stale
  // #capture-pill whose handlers were torn down — clicking it looked like
  // "nothing happens." Removing it here prevents dead-duplicate pills.
  const stale = document.getElementById(PILL_ID);
  if (stale) stale.remove();

  // --- Scraping -----------------------------------------------------------
  // The DOM → tweet-node extract is the shared module extract.js (loaded
  // before this file). The Capture Save path and the Library ingest path both
  // funnel through `scrapeNode`, so they can never diverge on nest refs.
  const CaptureExtract = self.CaptureExtract;

  function scrapeTweetURL(tweetEl) {
    return CaptureExtract.tweetUrlFromEl(tweetEl);
  }

  function scrapeNode(tweetEl, parentUrl) {
    return CaptureExtract.parseTweetEl(tweetEl, parentUrl);
  }

  // --- Capture state machine ---------------------------------------------
  function startCapture(el) {
    capture = {
      rootEl: el,
      rootNode: scrapeNode(el, null),
      added: new Map(),
      // True once the user curates comments (add or remove) on this capture,
      // so the panel can tell a deliberate children change from a fresh
      // extract default.
      childrenExplicit: false,
    };
    console.log("Capture: starting capture on", capture.rootNode.tweet_url);
    sendCapture(true); // first message: open the panel
  }

  function sendCapture(openPanel) {
    const msg = openPanel ? "capture-scraped" : "update-pending-capture";
    chrome.runtime.sendMessage(
      { type: msg, data: capture.rootNode, childrenExplicit: capture.childrenExplicit === true },
      (resp) => {
        if (chrome.runtime.lastError) {
          console.error("Capture: background not available", chrome.runtime.lastError);
        }
      }
    );
  }

  // --- US6: auto-open / interact-mode -------------------------------------
  // Find the article element matching a status id (the card click target).
  // Anchored on the article that links to the TARGET status id — NOT on
  // [data-testid="tweetText"], which media-only tweets (image/video, no
  // text) don't render, making auto-open time out on them. Exact-id compare
  // so /status/1234 can't match /status/12345, and a quoted tweet's own
  // status id can't hijack the match.
  function findTweetByUrl(url) {
    const target = String(url || "").split("#")[0];
    const m = target.match(/\/status\/(\d+)/);
    if (m) {
      const sid = m[1];
      for (const el of document.querySelectorAll("article")) {
        for (const a of el.querySelectorAll('a[href*="/status/"]')) {
          const hm = (a.getAttribute("href") || "").match(/\/status\/(\d+)/);
          if (hm && hm[1] === sid) return el;
        }
      }
      return null;
    }
    // non-status URLs (defensive): first article whose scraped URL matches
    for (const el of document.querySelectorAll("article")) {
      if (scrapeTweetURL(el) === target) return el;
    }
    return null;
  }

  // Enter capture on a located tweet, retrying until the SPA renders it.
  // Bounded: a MutationObserver + poll until a hard 10s deadline — never an
  // unbounded watch. Failure is reported to the panel (soft error), not silent.
  const AUTO_START_WINDOW_MS = 10000;
  function autoStartCapture(url) {
    return new Promise((resolve) => {
      let finished = false;
      const finish = (ok) => {
        if (finished) return;
        finished = true;
        clearInterval(poll);
        try { obs.disconnect(); } catch (_) { /* already gone */ }
        if (!ok) {
          chrome.runtime.sendMessage({
            type: "auto-start-failed",
            url,
            reason: "tweet not rendered within 10s (deleted, login-walled, or off-screen)",
          });
        }
        resolve(ok);
      };
      const attempt = () => {
        const el = findTweetByUrl(url);
        if (el) {
          startCapture(el);
          finish(true);
        }
      };
      const obs = new MutationObserver(attempt);
      obs.observe(document.documentElement, { childList: true, subtree: true });
      const poll = setInterval(attempt, 500);
      setTimeout(() => finish(false), AUTO_START_WINDOW_MS);
      attempt();
    });
  }

  // The reply thread container on a tweet's detail page. Replies render here;
  // the root tweet usually does not. Used to decide whether a hovered element
  // is a comment of the current capture or something unrelated.
  function conversationThreadFor(rootEl) {
    const page = rootEl.closest('[data-testid="primaryColumn"]');
    if (!page || !rootEl.isConnected) return null;
    return page.querySelector('[data-testid="conversationThread"]');
  }

  function classifyHover(el) {
    if (!capture) return "root"; // nothing open → any tweet can become a root
    const rootEl = capture.rootEl;
    if (el === rootEl) return "root";
    if (!rootEl.isConnected) return "unrelated";
    const thread = conversationThreadFor(rootEl);
    if (thread && thread.contains(el)) return "comment";
    // Fallback: if we're on a status/detail page and the hovered element sits
    // in the same primary column as the root (but isn't the root), treat it as
    // a reply. X's reply-testid isn't stable, so the URL is a reliable hint
    // that we're inside a conversation.
    const page = rootEl.closest('[data-testid="primaryColumn"]');
    const elPage = el.closest('[data-testid="primaryColumn"]');
    if (page && elPage === page && isOnDetailPage()) return "comment";
    return "unrelated"; // e.g. a timeline tweet → no pill (no capture-start from hover)
  }

  function isOnDetailPage() {
    return /\/status\/\d+/.test(window.location.pathname);
  }

  function findNearestCapturedAncestor(el) {
    let cur = el.parentElement;
    while (cur) {
      if (cur === capture.rootEl) return { parent: capture.rootNode, depth: 0 };
      const entry = capture.added.get(cur);
      if (entry) return { parent: entry.node, depth: entry.depth };
      cur = cur.parentElement;
    }
    return { parent: capture.rootNode, depth: 0 };
  }

  function addComment(el) {
    const { parent, depth } = findNearestCapturedAncestor(el);
    const node = scrapeNode(el, parent.tweet_url);
    parent.children.push(node);
    capture.added.set(el, { node, parent, depth: depth + 1 });
    capture.childrenExplicit = true;
    el.setAttribute(ADDED_ATTR, "true");
    sendCapture(false); // live update, panel already open
  }

  function removeNodeFromParent(parent, node) {
    const idx = parent.children.indexOf(node);
    if (idx >= 0) parent.children.splice(idx, 1);
  }

  // Removing a comment also removes its whole subtree (children can't be
  // orphans under a removed parent).
  function unmarkSubtree(el, node) {
    el.removeAttribute(ADDED_ATTR);
    for (const childNode of node.children) {
      for (const [childEl, childEntry] of capture.added) {
        if (childEntry.node === childNode) {
          unmarkSubtree(childEl, childNode);
          capture.added.delete(childEl);
          break;
        }
      }
    }
  }

  function removeComment(el) {
    const entry = capture.added.get(el);
    if (!entry) return;
    unmarkSubtree(el, entry.node);
    removeNodeFromParent(entry.parent, entry.node);
    capture.added.delete(el);
    capture.childrenExplicit = true;
    sendCapture(false);
  }

  function onCaptureClick() {
    // The pill no longer starts captures (they start from the Library card
    // click / interact-mode). It only toggles curated comments during an
    // open capture; the passive "✓ In KB" badge is not a button.
    if (!currentEl || !capture) return;
    const el = currentEl;
    const kind = classifyHover(el);
    if (kind !== "comment") return;
    if (capture.added.has(el)) removeComment(el);
    else addComment(el);
    hidePill();
  }

  // --- Capture pill -------------------------------------------------------
  function ensurePill() {
    if (pill) return pill;
    pill = document.createElement("div");
    pill.id = PILL_ID;
    pill.setAttribute("role", "button");
    pill.style.cssText = [
      "position:fixed",
      "z-index:2147483647",
      "padding:7px 14px",
      "border-radius:9999px",
      "background:#1d9bf0",
      "color:#fff",
      "font:600 13px/1 system-ui,sans-serif",
      "white-space:nowrap",
      "cursor:pointer",
      "box-shadow:0 2px 8px rgba(0,0,0,.35)",
      "pointer-events:auto",
      "user-select:none",
      "display:none",
    ].join(";");
    pill.addEventListener("mousedown", (e) => e.preventDefault());
    pill.addEventListener("click", onCaptureClick);
    document.documentElement.appendChild(pill);
    return pill;
  }

  // --- "Already ingested?" hover badge -------------------------------------
  // Hover a tweet with no capture open → a passive (non-clickable) "✓ In KB"
  // badge when the store already holds that tweet (GET /api/capture?url=…).
  // The Capture button itself is gone — captures start from the Library card
  // click (interact-mode). Append-only store ⇒ one cache entry per tweet per
  // session. Direct fetch is fine here: host_permissions covers 127.0.0.1:8765
  // and the side panel already hardcodes the same base URL.
  const CAPTURE_LOOKUP_URL = "http://127.0.0.1:8765/api/capture";
  const kbCache = new Map(); // tweet url -> boolean
  let kbAbort = null;

  function applyPillKbState(el, found) {
    if (!found) return; // un-ingested tweets get no hover surface at all
    if (!pill || currentEl !== el || capture) return; // hover moved on / capture open
    pill.textContent = "✓ In KB";
    pill.style.background = "#5f6b7a"; // neutral — status badge, not a button
    pill.style.cursor = "default";
    const rect = el.getBoundingClientRect();
    pill.style.left = Math.max(rect.right - 96, rect.left) + "px";
    pill.style.top = Math.max(rect.top + 6, 0) + "px";
    pill.style.display = "block";
  }

  function checkIngested(el) {
    const url = scrapeTweetURL(el);
    if (!url) return;
    if (kbCache.has(url)) {
      applyPillKbState(el, kbCache.get(url));
      return;
    }
    if (kbAbort) kbAbort.abort();
    kbAbort = new AbortController();
    fetch(CAPTURE_LOOKUP_URL + "?url=" + encodeURIComponent(url), {
      signal: kbAbort.signal,
    })
      .then((r) => (r.ok ? r.json() : { found: false }))
      .then((body) => {
        kbCache.set(url, !!body.found);
        applyPillKbState(el, !!body.found);
      })
      .catch(() => {}); // server down / aborted → plain "Capture" pill
  }

  function positionPill(el) {
    // The root of an open capture is inert — hide the pill entirely.
    if (capture && el === capture.rootEl) {
      hidePill();
      return;
    }
    if (!capture) {
      // No Capture button anymore — the only hover surface is the passive
      // "✓ In KB" badge, applied asynchronously by checkIngested.
      if (pill) pill.style.display = "none";
      checkIngested(el);
      return;
    }
    if (classifyHover(el) !== "comment") {
      hidePill(); // unrelated tweet while a capture is open → nothing
      return;
    }
    ensurePill();
    pill.textContent = capture.added.has(el) ? "Remove" : "Add";
    pill.style.background = "#1d9bf0";
    pill.style.cursor = "pointer";
    const rect = el.getBoundingClientRect();
    pill.style.left = Math.max(rect.right - 96, rect.left) + "px";
    pill.style.top = Math.max(rect.top + 6, 0) + "px";
    pill.style.display = "block";
  }

  function hidePill() {
    if (pill) pill.style.display = "none";
    currentEl = null;
  }

  // --- Hover handling -----------------------------------------------------
  function handleMouseMove(e) {
    const el = document.elementFromPoint(e.clientX, e.clientY);

    if (pill && el && (el === pill || pill.contains(el))) {
      return; // cursor over the pill → keep it up, no flicker
    }

    const tweet = el ? el.closest('article[data-testid="tweet"], article') : null;
    if (tweet) {
      currentEl = tweet;
      positionPill(tweet);
    } else {
      hidePill();
    }
  }

  window.addEventListener("scroll", hidePill, { passive: true });
  document.addEventListener("mousemove", handleMouseMove, { passive: true });

  // Reset local capture state + highlights after a successful Save (the panel
  // triggers this via background).
  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.type === "capture-cleared") {
      if (capture) {
        if (capture.rootEl) capture.rootEl.removeAttribute(ADDED_ATTR);
        for (const el of capture.added.keys()) el.removeAttribute(ADDED_ATTR);
      }
      capture = null;
      kbCache.clear(); // the just-saved tweet is in the KB now — recheck on next hover
      hidePill();
    }
  });

  // --- Library ingest: scrape the currently-visible repost nodes ----------
  // The side panel's Library → "Ingest reposts" runner asks the active tab's
  // content script for the repost nodes currently in the viewport. The user
  // scrolls and repeats to cover more history (manual scroll-driven bulk
  // ingest, decision: auto-pagination is a later upgrade). Auth never leaves
  // the browser — no platform APIs.
  function scrapeVisibleReposts() {
    const nodes = [];
    const seen = new Set();
    for (const el of document.querySelectorAll('article[data-testid="tweet"], article')) {
      // skip skeleton/placeholder rows that have no tweet text and no url
      if (!el.querySelector('[data-testid="tweetText"]')) continue;
      const r = el.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) continue; // not visible
      const node = scrapeNode(el, null);
      if (!node.tweet_url || seen.has(node.tweet_url)) continue;
      seen.add(node.tweet_url);
      nodes.push(node);
    }
    return nodes;
  }

  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg && msg.type === "scroll-page") {
      // Bulk-ingest helper: jump to top or advance one screen. The panel owns
      // the scroll loop; this handler stays stateless.
      if (msg.to === "top") window.scrollTo(0, 0);
      else window.scrollBy(0, msg.px || Math.floor(window.innerHeight * 0.9));
      sendResponse({
        ok: true,
        scrollY: window.scrollY,
        scrollHeight: document.documentElement.scrollHeight,
      });
      return true; // async response
    }
    if (msg && msg.type === "scrape-reposts") {
      const nodes = scrapeVisibleReposts();
      sendResponse({
        ok: true,
        nodes,
        count: nodes.length,
        scrollHeight: document.documentElement.scrollHeight,
      });
      return true; // async response
    }
  });

  // US6: background asks us to locate a tweet and enter capture (interact-mode).
  chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
    if (msg && msg.type === "auto-start-capture") {
      if (msg.url) autoStartCapture(msg.url);
      sendResponse({ ok: true });
      return true;
    }
  });

  // US6 fallback: a `#capture=1` marker self-triggers and is consumed + stripped
  // once read (shares/bookmarks must not carry it).
  if (window.location.hash === "#capture=1") {
    const cleanUrl = window.location.href.replace(/#capture=1$/, "");
    try { history.replaceState(null, "", cleanUrl); } catch (_) { /* ignore */ }
    autoStartCapture(cleanUrl);
  }

  console.info("Capture content script ready.");
})();

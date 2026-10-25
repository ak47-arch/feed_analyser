// Side panel logic for Capture.
// Renders the in-progress capture as a live view: the root tweet plus any
// curated comments nested in an indented tree. Re-renders live when the
// content script adds/removes comments (via background broadcast). On Save it
// POSTs the whole recursive tree to the local server.

(() => {
  "use strict";

  const statusEl = document.getElementById("status");
  const contentEl = document.getElementById("content");
  const authorEl = document.getElementById("author");
  const urlEl = document.getElementById("tweet-url");
  const scrapeWarnEl = document.getElementById("scrape-warning");
  const textEl = document.getElementById("tweet-text");
  const linksEl = document.getElementById("links");
  const notesEl = document.getElementById("notes");
  const contextFieldset = document.getElementById("context-fieldset");
  const contextLegend = document.getElementById("context-legend");
  const contextTree = document.getElementById("context-tree");
  const saveBtn = document.getElementById("save");

  // ------------------------------------------------------------------------
  // Zoom — scale the whole panel via CSS `zoom` (Chromium), persisted.
  // ------------------------------------------------------------------------
  const containerEl = document.querySelector(".container");
  const zoomOutBtn = document.getElementById("zoom-out");
  const zoomPctBtn = document.getElementById("zoom-pct");
  const zoomInBtn = document.getElementById("zoom-in");
  const ZOOM_KEY = "capture.zoom";
  const ZOOM_MIN = 0.7;
  const ZOOM_MAX = 2.0;
  const ZOOM_STEP = 0.1;
  const ZOOM_DEFAULT = 1.15; // panel text is small by default; user can adjust

  function applyZoom(level) {
    containerEl.style.zoom = String(level);
    zoomPctBtn.textContent = Math.round(level * 100) + "%";
    zoomOutBtn.disabled = level <= ZOOM_MIN;
    zoomInBtn.disabled = level >= ZOOM_MAX;
  }

  function setZoom(level) {
    // Snap to the 0.1 grid then round to 2dp to wash out IEEE float noise
    // (e.g. 1.2 should persist as "1.2", never "1.2000000000000002").
    level = Math.round(level / ZOOM_STEP) * ZOOM_STEP;
    level = Math.round(level * 100) / 100;
    applyZoom(level);
    try {
      localStorage.setItem(ZOOM_KEY, String(level));
    } catch (_) { /* storage may be unavailable in some contexts */ }
  }

  function initZoom() {
    let saved = null;
    try {
      saved = parseFloat(localStorage.getItem(ZOOM_KEY));
    } catch (_) { /* ignore */ }
    const level =
      Number.isFinite(saved) && saved >= ZOOM_MIN && saved <= ZOOM_MAX ? saved : ZOOM_DEFAULT;
    applyZoom(level);
    zoomOutBtn.addEventListener("click", () =>
      setZoom(parseFloat(containerEl.style.zoom || "1") - ZOOM_STEP)
    );
    zoomInBtn.addEventListener("click", () =>
      setZoom(parseFloat(containerEl.style.zoom || "1") + ZOOM_STEP)
    );
    zoomPctBtn.addEventListener("click", () => setZoom(1));
  }
  initZoom();

  // Ask panel (agent)
  const agentFieldset = document.getElementById("agent-fieldset");
  const agentThread = document.getElementById("agent-thread");
  const agentStatus = document.getElementById("agent-status");
  const agentInput = document.getElementById("agent-input");
  const agentAskBtn = document.getElementById("agent-ask");
  const agentAbortBtn = document.getElementById("agent-abort");
  const agentUnavailable = document.getElementById("agent-unavailable");

  let agentUrl = "ws://127.0.0.1:8766";
  let agentBusy = false;
  let agentEnvelope = null; // stashed when the agent settles (attached on Save)
  let agentEverAvail = false;
  let agentPending = null; // { tree, prompt } waiting for a connection
  let agentMessages = []; // { role, content } transcript for reconnection context
  let agentClient = null;

  let serverUrl = "http://127.0.0.1:8765/api/capture";
  let current = null; // the root node of the in-progress capture (has children[])
  // Sticky fields the user deliberately changed in this capture session. Sent
  // as `sticky_explicit` so the server can tell a deliberate clear (empty) from
  // a fresh-extract default (empty) on a partial revisit.
  let notesExplicit = false;
  let childrenExplicit = false;
  // Stored curated children loaded by interact-mode prefill. A live content
  // tree only holds current-session comments, so these must be merged back in.
  let storedChildren = [];
  // True only after a successful stored-capture lookup. Without it the panel
  // cannot know the full stored child set, so it must not signal a clear.
  let childrenComplete = false;

  function setStatus(msg, kind) {
    statusEl.textContent = "";
    statusEl.className = "status " + (kind || "pending");
    statusEl.innerHTML = msg;
  }

  function clearStatus() {
    statusEl.textContent = "";
    statusEl.className = "";
  }

  function renderLinks(list) {
    linksEl.innerHTML = "";
    const arr = Array.isArray(list) ? list : [];
    if (arr.length === 0) {
      const li = document.createElement("li");
      li.className = "empty";
      li.textContent = "No links found.";
      linksEl.appendChild(li);
      return;
    }
    for (const link of arr) {
      const li = document.createElement("li");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = link;
      cb.checked = true;
      const label = document.createElement("label");
      label.textContent = link;
      li.appendChild(cb);
      li.appendChild(label);
      linksEl.appendChild(li);
    }
  }

  // Build one comment node row, indented by depth. Comment links are shown
  // plainly (captured automatically; no per-node toggles in v1).
  function nodeEl(node, depth) {
    const div = document.createElement("div");
    div.className = "cnode";
    div.style.paddingLeft = 6 + depth * 16 + "px";

    if (node.author) {
      const a = document.createElement("div");
      a.className = "c-author";
      a.textContent = node.author;
      div.appendChild(a);
    }
    const t = document.createElement("div");
    t.className = "c-text";
    t.textContent = node.tweet_text || "(no text scraped)";
    div.appendChild(t);
    if (node.tweet_url) {
      const u = document.createElement("span");
      u.className = "c-url";
      u.textContent = node.tweet_url;
      div.appendChild(u);
    }
    if (Array.isArray(node.links) && node.links.length) {
      const ul = document.createElement("ul");
      for (const link of node.links) {
        const li = document.createElement("li");
        li.textContent = link;
        ul.appendChild(li);
      }
      div.appendChild(ul);
    }
    return div;
  }

  function renderChildren(parentNode, depth, container) {
    for (const child of parentNode.children || []) {
      container.appendChild(nodeEl(child, depth));
      renderChildren(child, depth + 1, container);
    }
  }

  // Union curated children by status URL. A revisit's live content tree holds
  // only the comments added in this page session, so merging keeps the stored
  // curated children (from the interact-mode prefill) instead of dropping them.
  function mergeChildren(base, incoming) {
    const out = [];
    const seen = new Set();
    for (const child of base || []) {
      const url = child && child.tweet_url;
      if (url && seen.has(url)) continue;
      if (url) seen.add(url);
      out.push(child);
    }
    for (const child of incoming || []) {
      const url = child && child.tweet_url;
      if (url && seen.has(url)) continue;
      if (url) seen.add(url);
      out.push(child);
    }
    return out;
  }

  // Re-render the Context (comments tree) section only — called on live
  // updates so notes/text edits in the panel aren't clobbered.
  function renderContext() {
    const kids = (current && current.children) || [];
    contextFieldset.style.display = kids.length ? "block" : "none";
    contextLegend.textContent = "Context (" + kids.length + ")";
    contextTree.innerHTML = "";
    if (kids.length) renderChildren(current, 1, contextTree);
  }

  function renderRoot() {
    const node = current || {};
    authorEl.textContent = node.author || "Unknown author";
    urlEl.textContent = node.tweet_url || "";
    textEl.value = node.tweet_text || "";
    if (!node.tweet_text && !node.tweet_url) {
      scrapeWarnEl.style.display = "block";
    } else {
      scrapeWarnEl.style.display = "none";
    }
    renderLinks(node.links || []);
  }

  function render(data) {
    current = data || { tweet_url: "", author: "", tweet_text: "", links: [], parent_url: null, notes: "", children: [] };
    notesExplicit = false;
    childrenExplicit = false;
    storedChildren = [];
    childrenComplete = false;
    renderRoot();
    renderContext();
    notesEl.value = current.notes || "";
    contentEl.style.display = "block";
    clearStatus();
    resetAgentForNewCapture();
  }

  // Deep-clone current into a tree, apply panel edits (root text, notes,
  // checked root links), and return it for submission.
  function collectArtefact() {
    const tree = JSON.parse(JSON.stringify(current || {}));
    tree.tweet_text = textEl.value.trim();
    tree.notes = notesEl.value.trim();
    // Request-only hint: which sticky fields the user explicitly edited/cleared.
    const explicit = [];
    if (notesExplicit) explicit.push("notes");
    if (childrenExplicit) explicit.push("children");
    tree.sticky_explicit = explicit;
    // Request-only: an empty children list is a trusted clear only when the
    // stored lookup completed; otherwise the server preserves stored children.
    tree.children_complete = childrenComplete === true;
    const checkedLinks = [];
    for (const li of linksEl.querySelectorAll("li")) {
      const cb = li.querySelector('input[type="checkbox"]');
      if (cb && cb.checked && cb.value) checkedLinks.push(cb.value);
    }
    tree.links = checkedLinks;
    return tree;
  }

  async function submit() {
    if (!(current && current.tweet_url)) {
      setStatus("Nothing to save — no tweet URL.", "error");
      return;
    }
    const artefact = collectArtefact();
    if (agentEnvelope) artefact.agent = agentEnvelope; // link the saved evidence
    saveBtn.disabled = true;
    setStatus("Saving…", "pending");
    try {
      const resp = await fetch(serverUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(artefact),
      });
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const body = await resp.json();
      setStatus(
        "Saved ✓ " + (body.captured_at ? "at " + body.captured_at : ""),
        "ok"
      );
      chrome.runtime.sendMessage({ type: "clear-pending-capture" });
      saveBtn.disabled = false;
    } catch (e) {
      setStatus(
        "<strong>Server offline</strong> — restart and try again. Your data is still here.",
        "error"
      );
      saveBtn.disabled = false;
    }
  }

  saveBtn.addEventListener("click", submit);
  // A user edit (including deleting the text) is a deliberate notes change;
  // it must be able to clear a stored note. An untouched prefill is not.
  notesEl.addEventListener("input", () => {
    notesExplicit = true;
  });

  // ------------------------------------------------------------------------
  // Agent (Ask) — stories 1-5
  // ------------------------------------------------------------------------

  function setAgentStatus(msg, kind) {
    if (!msg) {
      agentStatus.style.display = "none";
      agentStatus.className = "status";
      agentStatus.textContent = "";
      return;
    }
    agentStatus.style.display = "block";
    agentStatus.className = "status " + (kind || "pending");
    agentStatus.textContent = msg;
  }

  function showAgentUnavailable() {
    agentUnavailable.style.display = "block";
    agentFieldset.style.opacity = "0.75";
  }

  function hideAgentUnavailable() {
    agentUnavailable.style.display = "none";
    agentFieldset.style.opacity = "";
  }

  function addAgentBubble(cls, text) {
    const div = document.createElement("div");
    div.className = "agent-msg " + cls;
    div.textContent = text || "";
    agentThread.appendChild(div);
    return div;
  }

  // --- lightweight markdown rendering (HTML-escaped, then formatted) ---
  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
  function fmtInline(s) {
    return s
      .replace(/`([^`]+)`/g, "<code>$1</code>")
      .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
      .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  }
  // Turn escaped text into HTML blocks (paragraphs / lists / headings / code).
  function renderMarkdown(text) {
    const esc = escapeHtml(text);
    const out = [];
    let listType = null; // 'ul' | 'ol' | null
    let inCode = false;
    const closeList = () => { if (listType) { out.push("</" + listType + ">"); listType = null; } };
    for (const raw of esc.split("\n")) {
      const t = raw.trim();
      if (inCode) {
        if (t.startsWith("```")) { out.push("</pre>"); inCode = false; }
        else out.push(t);
        continue;
      }
      if (t.startsWith("```")) { closeList(); out.push("<pre class='md-code'>"); inCode = true; continue; }
      if (t === "") { closeList(); continue; }
      const h = t.match(/^(#{1,4})\s+(.*)$/);
      if (h) { closeList(); out.push("<h" + h[1].length + ">" + fmtInline(h[2]) + "</h" + h[1].length + ">"); continue; }
      const ul = t.match(/^[-•*]\s+(.*)$/);
      const ol = t.match(/^\d+[.)]\s+(.*)$/);
      if (ul) {
        if (listType !== "ul") { closeList(); out.push("<ul>"); listType = "ul"; }
        out.push("<li>" + fmtInline(ul[1]) + "</li>");
      } else if (ol) {
        if (listType !== "ol") { closeList(); out.push("<ol>"); listType = "ol"; }
        out.push("<li>" + fmtInline(ol[1]) + "</li>");
      } else {
        closeList(); out.push("<p>" + fmtInline(t) + "</p>");
      }
    }
    if (inCode) out.push("</pre>");
    closeList();
    return out.join("\n");
  }

  function updateAgentControls() {
    agentAskBtn.disabled = agentBusy || !!(current && current.tweet_url) === false;
    agentAbortBtn.style.display = agentBusy ? "inline-block" : "none";
    agentAskBtn.style.display = agentBusy ? "none" : "inline-block";
  }

  function captureId() {
    return current && current.tweet_url ? "capture:" + current.tweet_url : "capture:active";
  }

  function appendDeliveredText(text) {
    if (!currentAssistantBubble) currentAssistantBubble = addAgentBubble("assistant", "");
    currentAssistantText += text;
    // Re-render markdown on each delta so the live bubble is formatted, not raw ** tokens.
    currentAssistantBubble.innerHTML = renderMarkdown(currentAssistantText);
    agentThread.scrollTop = agentThread.scrollHeight;
  }

  function flushPendingIfConnected() {
    if (agentPending && agentClient && agentClientWasOpen()) {
      agentClient.ask(agentPending.captureId, agentPending.tree, agentPending.prompt, agentPending.messages);
      agentPending = null;
    }
  }

  function agentClientWasOpen() {
    return agentClient && agentClient.ws && agentClient.ws.readyState === WebSocket.OPEN;
  }

  function initAgentClient() {
    if (agentClient) return;
    agentClient = new AgentClient({
      url: agentUrl,
      handlers: {
        onReady: () => {
          agentEverAvail = true;
          hideAgentUnavailable();
          setAgentStatus("Connected.", "ok");
          setTimeout(() => setAgentStatus(null), 1200);
          flushPendingIfConnected();
        },
        onDelta: (msg) => {
          if (msg.captureId !== captureId()) return;
          appendDeliveredText(msg.text);
        },
        onThinking: (msg) => {
          if (msg.captureId !== captureId()) return;
          if (!currentThinkingEl) currentThinkingEl = createThinkingBlock();
          currentThinkingText += msg.text;
          const body = currentThinkingEl.querySelector(".reasoning-body");
          if (body) body.textContent = currentThinkingText;
          agentThread.scrollTop = agentThread.scrollHeight;
        },
        onTool: (msg) => {
          if (msg.captureId !== captureId()) return;
          addAgentBubble("tool", "⚙ fetched " + (msg.arg || msg.tool));
        },
        onSettled: (msg) => {
          if (msg.captureId !== captureId()) return;
          // finalize assistant bubble, stash the envelope for Save
          if (!currentAssistantBubble) currentAssistantBubble = addAgentBubble("assistant", "");
          if (!currentAssistantText) {
            // Settled with no streamed text (e.g. a provider error or timed-out turn
            // that pi still reports as an agent end). Make it obvious instead of
            // silently rendering an empty bubble + a $0.00000 footer.
            currentAssistantBubble.textContent = "⚠ No reply — the model produced no text (timeout or error). Retry, and check the status line.";
            currentAssistantBubble.classList.add("empty-response");
          }
          if (msg.model) {
            const meta = document.createElement("div");
            meta.className = "muted agent-meta";
            meta.textContent = "model " + msg.model + (typeof msg.cost === "number" ? " · $" + msg.cost.toFixed(5) : "");
            currentAssistantBubble.appendChild(meta);
          }
          currentAssistantBubble = null;
          agentEnvelope = {
            sessionId: msg.sessionId,
            sessionFile: msg.sessionFile,
            prompt: lastAgentPrompt || "",
            model: msg.model || "",
            capturedAt: new Date().toISOString(),
            cost: typeof msg.cost === "number" ? msg.cost : undefined,
          };
          agentMessages.push({ role: "assistant", content: currentAssistantText });
          currentAssistantText = "";
          resetThinking();
          agentBusy = false;
          updateAgentControls();
          setAgentStatus("Answer saved with this capture.", "ok");
          setTimeout(() => setAgentStatus(null), 1500);
        },
        onError: (msg) => {
          const errMsg = (msg && msg.message) || "unknown error";
          if (/no active conversation/i.test(errMsg)) {
            // Service restarted; recover by re-delivering as a fresh ask.
            setAgentStatus("Reconnecting conversation…", "pending");
            if (resendAsAsk()) return;
          }
          agentBusy = false;
          updateAgentControls();
          if (msg && /unreachable|unavailable/i.test(errMsg)) {
            showAgentUnavailable();
            setAgentStatus("Agent unavailable. You can still save.", "error");
          } else {
            // Surface the failure in the thread so it isn't hidden behind a status line.
            addAgentBubble("error", "⚠ No reply — " + errMsg);
            setAgentStatus("Agent error: " + errMsg, "error");
          }
        },
        onDown: (msg) => {
          // service is not up yet — show the unavailable state, keep retrying
          showAgentUnavailable();
          setAgentStatus("Agent unavailable. You can still save.", "error");
        },
      },
    });
    agentClient.connect();
  }

  let currentAssistantBubble = null;
  let currentAssistantText = "";
  let lastAgentPrompt = "";
  let currentThinkingEl = null;   // collapsible <details> Reasoning block for the current turn
  let currentThinkingText = "";

  // Build the collapsible reasoning (thinking) block, inserted before the answer.
  function createThinkingBlock() {
    const details = document.createElement("details");
    details.className = "reasoning";
    details.open = true;
    const summary = document.createElement("summary");
    summary.textContent = "Reasoning";
    const body = document.createElement("div");
    body.className = "reasoning-body";
    details.appendChild(summary);
    details.appendChild(body);
    agentThread.appendChild(details);
    return details;
  }

  function resetThinking() {
    currentThinkingEl = null;
    currentThinkingText = "";
  }

  // The service restarted and dropped its in-memory handle for this capture.
  // Re-deliver the pending prompt as a fresh ask carrying the prior transcript,
  // so the conversation continues seamlessly instead of erroring permanently.
  function resendAsAsk() {
    const prompt = lastAgentPrompt;
    if (!prompt) return false;
    const tree = collectArtefact();
    const messages = agentMessages.slice();
    const last = messages[messages.length - 1];
    if (last && last.role === "user" && last.content === prompt) messages.pop(); // avoid duplicating the re-asked question
    currentAssistantBubble = null;
    currentAssistantText = "";
    resetThinking();
    if (agentClientWasOpen()) {
      agentClient.ask(captureId(), tree, prompt, messages);
    } else {
      agentPending = { captureId: captureId(), tree, prompt, messages };
    }
    return true;
  }

  function askAgent() {
    if (!(current && current.tweet_url)) {
      setStatus("Nothing to ask about — no tweet URL.", "error");
      return;
    }
    const prompt = agentInput.value.trim();
    if (!prompt) return;
    if (agentBusy) return;

    const tree = collectArtefact();
    lastAgentPrompt = prompt;
    addAgentBubble("user", prompt);
    agentMessages.push({ role: "user", content: prompt });
    agentInput.value = "";
    currentAssistantBubble = null;
    currentAssistantText = "";
    resetThinking();
    agentBusy = true;
    updateAgentControls();
    hideAgentUnavailable();

    if (agentClientWasOpen()) {
      agentClient.ask(captureId(), tree, prompt, []);
    } else {
      agentPending = { captureId: captureId(), tree, prompt, messages: agentMessages.slice() };
      setAgentStatus("Connecting to agent service…", "pending");
      initAgentClient();
    }
  }

  function followUpAgent() {
    if (agentBusy) return;
    const prompt = agentInput.value.trim();
    if (!prompt) return;
    if (!agentEverAvail) {
      askAgent();
      return;
    }
    lastAgentPrompt = prompt;
    addAgentBubble("user", prompt);
    agentMessages.push({ role: "user", content: prompt });
    agentInput.value = "";
    currentAssistantBubble = null;
    currentAssistantText = "";
    resetThinking();
    agentBusy = true;
    updateAgentControls();
    if (agentClientWasOpen()) {
      agentClient.followUp(captureId(), prompt);
    } else {
      agentPending = { captureId: captureId(), tree: collectArtefact(), prompt, messages: agentMessages.slice() };
      setAgentStatus("Reconnecting to agent service…", "pending");
      initAgentClient();
    }
  }

  agentInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      if (agentEverAvail) followUpAgent();
      else askAgent();
    }
  });
  agentAskBtn.addEventListener("click", askAgent);
  agentAbortBtn.addEventListener("click", () => {
    if (agentClient) agentClient.abort(captureId());
    agentBusy = false;
    currentAssistantBubble = null;
    currentAssistantText = "";
    resetThinking();
    updateAgentControls();
    setAgentStatus("Stopped.", "pending");
  });

  function resetAgentForNewCapture() {
    agentEnvelope = null;
    agentMessages = [];
    lastAgentPrompt = "";
    currentAssistantBubble = null;
    agentBusy = false;
    resetThinking();
    agentThread.innerHTML = "";
    updateAgentControls();
    if (agentEverAvail) hideAgentUnavailable();
    else if (agentClient) showAgentUnavailable();
  }

  // Live updates from the background (content added/removed a comment).
  chrome.runtime.onMessage.addListener((message) => {
    if (!message) return;
    if (message.type === "capture-updated") {
      chrome.runtime.sendMessage({ type: "get-pending-capture" }, (resp) => {
        if (chrome.runtime.lastError || !resp || !resp.data) return;
        const prev = current;
        if (!current || !current.tweet_url) {
          // panel opened after the content script already started the capture
          // (or the pill was clicked while the panel sat in Library mode) →
          // surface the capture view; without this the capture renders into a
          // hidden view and the pill click looks like "nothing happens".
          setMode("capture");
          render(resp.data);
          childrenExplicit = !!resp.childrenExplicit;
          interactUrl = resp.data.tweet_url || interactUrl;
          if (interactUrl) loadStoredForInteract(interactUrl);
          return;
        }
        const incoming = resp.data;
        const sameTweet = prev && prev.tweet_url && prev.tweet_url === incoming.tweet_url;
        if (sameTweet && storedChildren.length) {
          incoming.children = mergeChildren(storedChildren, incoming.children);
        } else if (!sameTweet) {
          storedChildren = [];
        }
        current = incoming;
        childrenExplicit = !!resp.childrenExplicit;
        renderContext(); // refresh tree only; keep notes/text edits
        // A new tweet's capture arrived (pill click on an unrelated tweet) →
        // surface it; same-tweet live updates never yank the view.
        if (!prev || prev.tweet_url !== current.tweet_url) setMode("capture");
        // US6: when the fresh scrape for an interact-mode open lands, overlay
        // the stored artefact (once) so the panel resumes where the user left off.
        if (interactUrl && current && current.tweet_url === interactUrl && (!prev || prev.tweet_url !== interactUrl)) {
          loadStoredForInteract(interactUrl);
        }
      });
    } else if (message.type === "open-capture-failed") {
      // US6: deleted / login-walled / not-rendered surfaces a soft error.
      setMode("capture");
      setStatus(
        "Could not auto-open that capture — " + escapeHtml(message.reason || "tweet unavailable") +
          ". You can still use the hover pill on the tweet.",
        "error"
      );
    } else if (message.type === "capture-cleared") {
      // Capture completed — reset the panel to the empty prompt.
      current = null;
      notesExplicit = false;
      childrenExplicit = false;
      storedChildren = [];
      childrenComplete = false;
      currentAssistantBubble = null;
      contentEl.style.display = "none";
      resetAgentForNewCapture();
      setStatus("Capture complete. Hover a tweet on X and click <strong>Capture</strong> to start again.", "ok");
    }
  });

  // Ask background for the pending capture (survives page navigation).
  chrome.runtime.sendMessage({ type: "get-pending-capture" }, (resp) => {
    if (chrome.runtime.lastError) {
      setStatus("Background unavailable. Reopen the panel.", "error");
      return;
    }
    if (resp && resp.serverUrl) serverUrl = resp.serverUrl;
    if (resp && resp.data) {
      render(resp.data);
      childrenExplicit = !!resp.childrenExplicit;
      // US6: interact-mode prefill — load the stored artefact for this tweet
      // (no-op for a never-captured tweet; upgrades the pill flow too).
      interactUrl = resp.data.tweet_url || null;
      if (interactUrl) loadStoredForInteract(interactUrl);
    } else {
      contentEl.style.display = "none";
      setStatus("No pending capture. Hover a tweet on X and click <strong>Capture</strong>.", "pending");
    }
  });

  // ------------------------------------------------------------------------
  // Library mode (revival): Timeline / People / Ingest reposts
  // ------------------------------------------------------------------------
  const captureView = document.getElementById("capture-view");
  const libraryView = document.getElementById("library-view");
  const modeCapture = document.getElementById("mode-capture");
  const modeLibrary = document.getElementById("mode-library");

  let timelinePage = 0;
  const TIMELINE_LIMIT = 30;

  // serverUrl is the capture endpoint ("http://127.0.0.1:8765/api/capture");
  // the Library read API lives under the same host root.
  function libApi(path) {
    return serverUrl.replace(/\/api\/capture$/i, "") + path;
  }

  // --- US6: interact-mode — open the stored artefact and prefill -----------
  let interactUrl = null;
  let pendingStored = null;

  function showCuratedHint(stored) {
    const el = document.getElementById("curated-hint");
    if (!el) return;
    const answer = stored && stored.artefact && stored.artefact.answer
      ? String(stored.artefact.answer).split("\n")[0].slice(0, 160)
      : "";
    if (!stored || (!stored.intent && !stored.tldr && !answer)) {
      el.style.display = "none";
      el.textContent = "";
      return;
    }
    const bits = [];
    if (stored.intent) bits.push("intent: " + stored.intent);
    if (stored.tldr) bits.push("tldr: " + stored.tldr);
    if (answer) bits.push("answer: " + answer);
    el.textContent = bits.join(" · ");
    el.style.display = "block";
  }

  function applyInteractPrefill() {
    if (!pendingStored) return;
    const stored = pendingStored;
    if (!current || !current.tweet_url) {
      // panel opened directly in interact-mode before the fresh scrape landed
      current = Object.assign(
        { tweet_url: "", author: "", tweet_text: "", links: [], parent_url: null, notes: "", children: [] },
        stored
      );
      storedChildren = (stored.children || []).slice();
      renderRoot();
      renderContext();
      notesEl.value = current.notes || "";
      contentEl.style.display = "block";
      clearStatus();
    } else {
      // fresh scrape is canonical content; stored user fields fill the gaps
      const merged = (current.links || []).slice();
      for (const l of stored.links || []) {
        const u = typeof l === "string" ? l : (l && l.url);
        if (u && merged.indexOf(u) === -1) merged.push(u);
      }
      current.links = merged;
      storedChildren = (stored.children || []).slice();
      if (storedChildren.length) {
        current.children = mergeChildren(storedChildren, current.children);
      }
      if (!notesEl.value && stored.notes) notesEl.value = stored.notes;
      renderRoot();
      renderContext();
      if (!notesEl.value && stored.notes) notesEl.value = stored.notes;
    }
    showCuratedHint(stored);
  }

  async function loadStoredForInteract(url) {
    try {
      const resp = await fetch(libApi("/api/capture?url=" + encodeURIComponent(url)));
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const body = await resp.json();
      // A successful lookup (found or not) means the panel now knows the
      // full stored child set; only then may it signal a deliberate clear.
      childrenComplete = true;
      pendingStored = body && body.found ? body.artefact : null;
      if (pendingStored) applyInteractPrefill();
    } catch (e) {
      // Fresh scrape still works, but the stored child set is unknown. Never
      // let an incomplete tree clear stored curated children.
      childrenComplete = false;
      setStatus("Could not load the saved capture (is the server on 8765?) — fresh scrape only.", "error");
    }
  }

  function openTweetWithCapture(url) {
    interactUrl = url;
    pendingStored = null;
    notesExplicit = false;
    childrenExplicit = false;
    storedChildren = [];
    childrenComplete = false;
    setMode("capture");
    setStatus("Opening tweet and loading the saved capture…", "pending");
    try {
      chrome.runtime.sendMessage({ type: "open-tweet-with-capture", url });
    } catch (e) {
      setStatus("Could not ask the browser to open the tweet — " + escapeHtml(String((e && e.message) || e)), "error");
      return;
    }
    loadStoredForInteract(url);
  }

  // validate + escape a provenance id into a safe badge class
  const PROVENANCE_BADGES = {
    capture: "badge-capture",
    repost: "badge-repost",
    "legacy-import": "badge-legacy-import",
  };

  function provenanceBadge(prov) {
    const cls = PROVENANCE_BADGES[prov] || "badge-capture";
    return '<span class="badge ' + cls + '">' + escapeHtml(prov || "capture") + "</span>";
  }

  function timeLabel(iso) {
    if (!iso) return "";
    try {
      const d = new Date(iso);
      if (isNaN(d.getTime())) return iso;
      return d.toLocaleString();
    } catch (_) {
      return iso;
    }
  }

  function linkListHtml(links) {
    const arr = Array.isArray(links) ? links : [];
    if (!arr.length) return "";
    let html = '<ul class="card-links">';
    for (const l of arr.slice(0, 5)) {
      const url = typeof l === "string" ? l : (l && l.url) || "";
      if (url) html += '<li><a href="' + escapeHtml(url) + '" target="_blank" rel="noopener">' + escapeHtml(url) + "</a></li>";
    }
    return html + "</ul>";
  }

  const INTENT_BADGE_LIMIT = 24;

  function intentBadge(intent) {
    if (!intent) return "";
    const label = String(intent).slice(0, INTENT_BADGE_LIMIT);
    return '<span class="badge badge-intent">' + escapeHtml(label) + "</span>";
  }

  // --- US2/US3: derived labels on timeline cards -------------------------------
  // Labels are served read-only by the server (US1). The client only reads them.
  // Chip rendering (and its display-id whitelist) lives in label-chips.js so the
  // US4 "subject facts only" contract is unit-testable: only whitelisted subject
  // ids (domain + sub-areas) ever render — plumbing can never leak.

  const labelChips = window.CaptureLabelChips || {
    labelValueText: (v) => String(v),
    labelChipsHtml: () => "",
  };
  const labelValueText = labelChips.labelValueText;
  const labelChipsHtml = labelChips.labelChipsHtml;

  function labelAnswer(labels, id) {
    return labels && labels.answers && labels.answers[id] ? labels.answers[id] : null;
  }

  function itemCardHtml(it) {
    // US7: surface the curated layer — intent badge next to provenance and the
    // tldr as a one-line summary. Rows without them render exactly as before.
    return (
      '<div class="lib-card" data-url="' + escapeHtml(it.tweet_url) + '">' +
      '<div class="card-top">' + provenanceBadge(it.provenance) +
      (it.intent ? intentBadge(it.intent) : "") +
      '<span class="card-author">' + escapeHtml(it.author || "") + "</span>" +
      '<span class="card-time">' + escapeHtml(timeLabel(it.captured_at)) + "</span></div>" +
      labelChipsHtml(it.labels) +
      (it.tldr ? '<div class="card-tldr">' + escapeHtml(String(it.tldr)) + "</div>" : "") +
      '<div class="card-text">' + escapeHtml(it.tweet_text || "(no text)") + "</div>" +
      linkListHtml(it.links) +
      "</div>"
    );
  }

  // --- US7: intent filter chip row (All + intents present in loaded data) ---
  let intentFilter = "All";
  const knownIntents = new Set();

  // --- US3: client-side label filters over already-served labels ---
  let domainFilter = "All";
  const knownDomains = new Set();

  function renderIntentFilters(items) {
    for (const it of items || []) {
      if (it && it.intent) knownIntents.add(String(it.intent));
    }
    const box = document.getElementById("lib-intent-filters");
    if (!box) return;
    const chips = ["All"].concat(Array.from(knownIntents).sort());
    box.innerHTML = chips
      .map(
        (v) =>
          '<button type="button" class="intent-chip' +
          (v === intentFilter ? " active" : "") +
          '" data-intent="' + escapeHtml(v) + '">' + escapeHtml(v) + "</button>"
      )
      .join("");
    box.querySelectorAll(".intent-chip").forEach((el) => {
      el.addEventListener("click", () => {
        intentFilter = el.getAttribute("data-intent") || "All";
        timelinePage = 0;
        loadTimeline();
      });
    });
  }

  function renderDomainFilters(items) {
    for (const it of items || []) {
      const domain = labelAnswer(it && it.labels, "domain");
      if (domain && domain.value != null) knownDomains.add(String(domain.value));
    }
    const box = document.getElementById("lib-domain-filters");
    if (!box) return;
    // no "All" chip here — the intent row above owns the single All button;
    // clicking an active domain chip clears the filter back to All.
    const chips = Array.from(knownDomains).sort();
    box.innerHTML = chips
      .map(
        (v) =>
          '<button type="button" class="intent-chip domain-chip' +
          (v === domainFilter ? " active" : "") +
          '" data-domain="' + escapeHtml(v) + '">' + escapeHtml(labelValueText(v)) + "</button>"
      )
      .join("");
    box.querySelectorAll(".domain-chip").forEach((el) => {
      el.addEventListener("click", () => {
        const v = el.getAttribute("data-domain") || "All";
        domainFilter = domainFilter === v ? "All" : v;
        timelinePage = 0;
        loadTimeline();
      });
    });
  }

  function applyLabelFilters(items) {
    return (items || []).filter((it) => {
      if (intentFilter !== "All" && String((it && it.intent) || "") !== intentFilter) return false;
      if (domainFilter !== "All") {
        const domain = labelAnswer(it && it.labels, "domain");
        if (!domain || String(domain.value) !== domainFilter) return false;
      }
      return true;
    });
  }

  // clicking any item card opens the tweet AND auto-attaches the capture panel
  // in interact-mode (US6); delegated so re-renders work.
  // US7: links/buttons inside a card keep their own behaviour — a click on one
  // must not bubble up and also open/arm the tweet.
  document.addEventListener("click", (e) => {
    if (e.target && e.target.closest("a, button")) return;
    const card = e.target && e.target.closest(".lib-card[data-url]");
    if (!card) return;
    const url = card.getAttribute("data-url");
    if (url) openTweetWithCapture(url);
  });
  function setIngestStatus(msg, kind) {
    const el = document.getElementById("ingest-status");
    el.style.display = msg ? "block" : "none";
    el.className = "status " + (kind || "pending");
    el.textContent = msg;
  }

  async function loadTimeline() {
    const list = document.getElementById("lib-timeline-list");
    list.innerHTML = '<div class="lib-empty">Loading…</div>';
    const q = (document.getElementById("lib-search").value || "").trim();
    let url = libApi("/api/timeline?limit=" + TIMELINE_LIMIT + "&offset=" + timelinePage * TIMELINE_LIMIT);
    if (q) url = libApi("/search?q=" + encodeURIComponent(q) + "&limit=" + TIMELINE_LIMIT * 2);
    try {
      const resp = await fetch(url);
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const body = await resp.json();
      const items = q ? (body.items || []) : (body.items || []);
      const total = q ? (body.total || 0) : (body.total || 0);
      renderIntentFilters(items);
      renderDomainFilters(items);
      const shown = applyLabelFilters(items);
      if (!shown.length) {
        list.innerHTML = '<div class="lib-empty">' + (q ? "No search results." : "Nothing in the knowledge base yet.") + "</div>";
      } else {
        list.innerHTML = shown.map(itemCardHtml).join("");
      }
      document.getElementById("lib-prev").disabled = timelinePage <= 0;
      document.getElementById("lib-next").disabled = (q ? items.length < 60 : (timelinePage + 1) * TIMELINE_LIMIT >= total);
    } catch (e) {
      list.innerHTML = '<div class="lib-empty">Server offline (start capture/server on 8765) — ' + escapeHtml(String((e && e.message) || e)) + "</div>";
    }
  }

  // --- People lists: persistent, user-curated groups of creators -------------
  // Lists are local curation served by the loopback server. The chip row owns
  // the ephemeral selected-list filter (a fresh panel starts at All); the same
  // list state backs the per-creator membership picker on cards and detail.
  let peopleLists = [];
  let activeListId = null; // null = All

  function showPeopleListError(msg) {
    const el = document.getElementById("people-list-error");
    if (el) {
      el.textContent = msg ? "Lists: " + msg : "";
      el.style.display = msg ? "block" : "none";
    }
    // The chip row lives on the list view; a picker/menu copy keeps the
    // feedback visible when the action came from the creator detail view.
    const inMenu = document.querySelector(".lists-menu .lists-menu-error");
    if (inMenu) {
      inMenu.textContent = msg || "";
      inMenu.style.display = msg ? "block" : "none";
    }
  }

  function clearPeopleListError() {
    showPeopleListError("");
  }

  async function listsApi(method, path, body) {
    const resp = await fetch(libApi(path), {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    let payload = null;
    try {
      payload = await resp.json();
    } catch (_) {}
    if (!resp.ok) {
      const msg = (payload && (payload.error || payload.detail)) || "HTTP " + resp.status;
      throw new Error(msg);
    }
    return payload;
  }

  async function loadPeopleLists() {
    const body = await listsApi("GET", "/api/people-lists");
    peopleLists = (body && body.lists) || [];
    renderListChips();
  }

  function renderListChips() {
    const box = document.getElementById("people-list-chips");
    if (!box) return;
    const chips = [
      '<button type="button" class="list-chip' + (activeListId === null ? " active" : "") +
        '" data-list-filter="__all__">All</button>',
    ];
    for (const l of peopleLists) {
      chips.push(
        '<span class="list-chip-wrap">' +
        '<button type="button" class="list-chip' + (activeListId === l.id ? " active" : "") +
        '" data-list-filter="' + escapeHtml(l.id) + '">' + escapeHtml(l.name) + "</button>" +
        '<button type="button" class="list-chip menu" data-list-menu="' + escapeHtml(l.id) +
        '" title="Rename or delete">⋯</button>' +
        "</span>"
      );
    }
    chips.push('<button type="button" class="list-chip" id="people-new-list">+ New list</button>');
    box.innerHTML = chips.join("");
    box.querySelectorAll("[data-list-filter]").forEach((el) => {
      el.addEventListener("click", () => {
        const v = el.getAttribute("data-list-filter");
        activeListId = v === "__all__" ? null : v;
        renderListChips();
        loadPeople();
      });
    });
    box.querySelectorAll("[data-list-menu]").forEach((el) => {
      el.addEventListener("click", (e) => {
        e.stopPropagation();
        openListChipMenu(el.getAttribute("data-list-menu"), el);
      });
    });
    const newBtn = document.getElementById("people-new-list");
    if (newBtn) {
      newBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        createListFromChips();
      });
    }
  }

  function positionMenu(menu, anchor) {
    const r = anchor.getBoundingClientRect();
    menu.style.left = Math.max(4, Math.min(r.left, window.innerWidth - 220)) + "px";
    menu.style.top = r.bottom + 4 + "px";
  }

  function closeAllListMenus() {
    document.querySelectorAll(".lists-menu").forEach((el) => el.remove());
  }

  async function createListFromChips() {
    const name = window.prompt("New list name");
    if (name === null) return;
    try {
      clearPeopleListError();
      await listsApi("POST", "/api/people-lists", { name });
      await loadPeopleLists();
    } catch (e) {
      showPeopleListError(e.message);
    }
  }

  function openListChipMenu(listId, anchor) {
    closeAllListMenus();
    const menu = document.createElement("div");
    menu.className = "lists-menu";
    menu.innerHTML =
      '<button type="button" data-action="rename">Rename</button>' +
      '<button type="button" data-action="delete">Delete</button>' +
      '<div class="warn lists-menu-error" style="display:none;"></div>';
    document.body.appendChild(menu);
    positionMenu(menu, anchor);
    menu.addEventListener("click", (e) => e.stopPropagation());
    menu.querySelector('[data-action="rename"]').addEventListener("click", () => renameList(listId));
    menu.querySelector('[data-action="delete"]').addEventListener("click", () => deleteList(listId));
  }

  async function renameList(listId) {
    const current = peopleLists.find((l) => l.id === listId);
    const name = window.prompt("Rename list", current ? current.name : "");
    if (name === null) return;
    closeAllListMenus();
    try {
      clearPeopleListError();
      await listsApi("PATCH", "/api/people-lists/" + encodeURIComponent(listId), { name });
      await loadPeopleLists();
      if (currentCreatorId) renderDetailListsControl();
    } catch (e) {
      showPeopleListError(e.message);
    }
  }

  async function deleteList(listId) {
    const current = peopleLists.find((l) => l.id === listId);
    const label = current ? current.name : listId;
    if (!window.confirm('Delete list "' + label + '"? Only the list is removed.')) return;
    closeAllListMenus();
    try {
      clearPeopleListError();
      await listsApi("DELETE", "/api/people-lists/" + encodeURIComponent(listId));
      if (activeListId === listId) activeListId = null;
      await loadPeopleLists();
      if (currentCreatorId) renderDetailListsControl();
      loadPeople();
    } catch (e) {
      showPeopleListError(e.message);
    }
  }

  function openListsPicker(creatorId, anchor) {
    closeAllListMenus();
    const menu = document.createElement("div");
    menu.className = "lists-menu";
    renderListsPicker(menu, creatorId);
    document.body.appendChild(menu);
    positionMenu(menu, anchor);
    menu.addEventListener("click", (e) => e.stopPropagation());
  }

  function renderListsPicker(menu, creatorId) {
    const rows = peopleLists.map((l) => {
      const checked = (l.creator_ids || []).indexOf(creatorId) !== -1;
      return (
        '<label><input type="checkbox" data-membership-list="' + escapeHtml(l.id) + '"' +
        (checked ? " checked" : "") + "> " + escapeHtml(l.name) + "</label>"
      );
    });
    menu.innerHTML =
      "<h4>Lists</h4>" +
      (rows.length ? rows.join("") : '<div class="lists-empty">No lists yet.</div>') +
      '<div class="lists-create"><input type="text" data-new-list-name placeholder="New list" autocomplete="off">' +
      '<button type="button" data-new-list-create>Create</button></div>' +
      '<div class="warn lists-menu-error" style="display:none;"></div>';
    menu.querySelectorAll("[data-membership-list]").forEach((cb) => {
      cb.addEventListener("change", () =>
        toggleMembership(creatorId, cb.getAttribute("data-membership-list"), cb.checked, cb)
      );
    });
    const input = menu.querySelector("[data-new-list-name]");
    const doCreate = () => createListFromPicker(creatorId, input.value, menu);
    menu.querySelector("[data-new-list-create]").addEventListener("click", doCreate);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        doCreate();
      }
    });
  }

  async function toggleMembership(creatorId, listId, member, checkbox) {
    try {
      clearPeopleListError();
      const updated = await listsApi(
        "PUT",
        "/api/people-lists/" + encodeURIComponent(listId) + "/members",
        { creator_id: creatorId, member: !!member }
      );
      const idx = peopleLists.findIndex((l) => l.id === listId);
      if (idx !== -1) peopleLists[idx] = updated;
      renderListChips();
      if (activeListId === listId) loadPeople();
    } catch (e) {
      checkbox.checked = !checkbox.checked; // revert optimistic toggle
      showPeopleListError(e.message);
    }
  }

  async function createListFromPicker(creatorId, rawName, menu) {
    const name = (rawName || "").trim();
    try {
      clearPeopleListError();
      const created = await listsApi("POST", "/api/people-lists", { name });
      // creating from the picker adds the current creator to the new list
      const updated = await listsApi(
        "PUT",
        "/api/people-lists/" + encodeURIComponent(created.id) + "/members",
        { creator_id: creatorId, member: true }
      );
      peopleLists.push(updated);
      renderListChips();
      renderListsPicker(menu, creatorId);
    } catch (e) {
      showPeopleListError(e.message);
    }
  }

  function renderDetailListsControl() {
    const box = document.getElementById("people-detail-lists");
    if (!box) return;
    if (!currentCreatorId) {
      box.innerHTML = "";
      return;
    }
    box.innerHTML = '<button type="button" class="ghost lists-btn" data-detail-lists>Lists</button>';
    const btn = box.querySelector("[data-detail-lists]");
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      openListsPicker(currentCreatorId, btn);
    });
  }

  async function openPeople() {
    try {
      clearPeopleListError();
      await loadPeopleLists();
    } catch (e) {
      showPeopleListError("could not load lists — " + e.message);
    }
    loadPeople();
  }

  async function loadPeople() {
    const list = document.getElementById("lib-people-list");
    list.innerHTML = '<div class="lib-empty">Loading…</div>';
    const q = (document.getElementById("people-search").value || "").trim();
    const params = new URLSearchParams();
    if (q) params.set("q", q);
    if (activeListId) params.set("list_id", activeListId);
    try {
      const body = await listsApi("GET", "/api/creators" + (params.toString() ? "?" + params.toString() : ""));
      const creators = body.creators || [];
      if (!creators.length) {
        const active = activeListId ? peopleLists.find((l) => l.id === activeListId) : null;
        if (active) {
          list.innerHTML =
            '<div class="lib-empty">' +
            (q ? "No matching people in " + escapeHtml(active.name) + "." : "This list is empty.") +
            ' <button type="button" class="ghost" id="people-empty-all">Back to All</button></div>';
          const back = document.getElementById("people-empty-all");
          if (back) {
            back.addEventListener("click", () => {
              activeListId = null;
              renderListChips();
              loadPeople();
            });
          }
        } else {
          list.innerHTML = '<div class="lib-empty">' + (q ? "No matching people." : "No creators found yet.") + "</div>";
        }
        return;
      }
      list.innerHTML = creators
        .map(
          (c) =>
            '<div class="lib-card" data-creator="' + escapeHtml(c.id) + '">' +
            '<div class="card-top"><span class="card-author">' + escapeHtml(c.display || c.id) + "</span>" +
            (c.fallback ? '<span class="badge badge-legacy-import">no handle</span>' : "") +
            '<button type="button" class="ghost lists-btn" data-lists-for="' + escapeHtml(c.id) + '">Lists</button>' +
            '<span class="creator-meta">' + c.count + " items · last " + escapeHtml(timeLabel(c.last_seen)) + "</span></div></div>"
        )
        .join("");
      list.querySelectorAll("[data-creator]").forEach((el) => {
        el.addEventListener("click", () => showCreator(el.getAttribute("data-creator")));
      });
      list.querySelectorAll("[data-lists-for]").forEach((el) => {
        el.addEventListener("click", (e) => {
          e.stopPropagation();
          openListsPicker(el.getAttribute("data-lists-for"), el);
        });
      });
    } catch (e) {
      list.innerHTML = '<div class="lib-empty">Server offline — ' + escapeHtml(String((e && e.message) || e)) + "</div>";
    }
  }

  let currentCreatorId = null;

  async function showCreator(creatorId) {
    currentCreatorId = creatorId;
    document.getElementById("people-detail-title").textContent = creatorId;
    document.getElementById("lib-people").style.display = "none";
    const detail = document.getElementById("lib-people-detail");
    detail.style.display = "block";
    document.getElementById("people-detail-search").value = "";
    renderDetailListsControl();
    await loadCreatorPosts(creatorId);
  }

  async function loadCreatorPosts(creatorId) {
    const detail = document.getElementById("lib-people-detail");
    detail.querySelector(".lib-list").innerHTML = '<div class="lib-empty">Loading…</div>';
    const q = (document.getElementById("people-detail-search").value || "").trim();
    try {
      const url = q
        ? libApi("/search?author=" + encodeURIComponent(creatorId) + "&q=" + encodeURIComponent(q) + "&limit=200")
        : libApi("/api/creators/" + encodeURIComponent(creatorId) + "/posts");
      const resp = await fetch(url);
      if (!resp.ok) throw new Error("HTTP " + resp.status);
      const body = await resp.json();
      const items = body.items || [];
      if (q && !items.length) {
        detail.querySelector(".lib-list").innerHTML = '<div class="lib-empty">No matching posts.</div>';
        return;
      }
      detail.querySelector(".lib-list").innerHTML = items.map(itemCardHtml).join("");
    } catch (e) {
      detail.querySelector(".lib-list").innerHTML = '<div class="lib-empty">Server offline — ' + escapeHtml(String((e && e.message) || e)) + "</div>";
    }
  }

  async function runRepostIngest() {
    setIngestStatus("Scraping visible reposts from the active x.com tab…");
    const runBtn = document.getElementById("ingest-run");
    runBtn.disabled = true;
    chrome.runtime.sendMessage({ type: "scrape-reposts" }, async (resp) => {
      try {
        if (chrome.runtime.lastError || !resp || !resp.ok) {
          setIngestStatus("Could not reach the x.com tab. Open the reposts page and try again.", "error");
          return;
        }
        const nodes = resp.nodes || [];
        if (!nodes.length) {
          setIngestStatus("No visible repost nodes found. Scroll the reposts page so some are in view, then retry.", "error");
          return;
        }
        const postResp = await fetch(libApi("/api/ingest"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ items: nodes, provenance: "repost" }),
        });
        if (!postResp.ok) throw new Error("HTTP " + postResp.status);
        const body = await postResp.json();
        setIngestStatus(
          "✓ Scraped " + nodes.length + " repost(s): " + body.saved + " saved, " + body.updated + " updated, " + body.skipped + " skipped.",
          "ok"
        );
      } catch (e) {
        setIngestStatus("Ingest failed (is the server running on 8765?) — " + escapeHtml(String((e && e.message) || e)), "error");
      } finally {
        runBtn.disabled = false;
      }
    });
  }

  // --- bulk "Ingest all": panel-driven auto-scroll loop ----------------------
  // The archived scroll-and-repeat behaviour, revived. The content script
  // stays dumb (scrape visible / scroll one screen); the panel owns the loop,
  // dedupe and incremental POSTs so the DB stays refreshed during the run —
  // X unmounts scrolled-past articles, so each batch is posted before we
  // scroll further. Eventually the paid Twitter API replaces this scraper.
  const sleepMs = (ms) => new Promise((r) => setTimeout(r, ms));
  let ingestAllRunning = false;
  let ingestAllStop = false;
  const IA_MAX_ROUNDS = 3000; // hard safety cap (~3000 screens)
  const IA_STALL_ROUNDS = 5; // no new nodes + no page growth -> end of feed
  const IA_BATCH = 12; // post size (durable progress per batch)
  const IA_WAIT_MS = 1100; // settle wait after each scroll
  const IA_STALL_WAIT_MS = 1700; // extra patience when nothing new arrives

  function sendToTab(msg) {
    // Returns the relayed response ({ok:true,…} or {ok:false,error}) — or
    // null when nothing answered at all (stale service worker, port closed).
    return new Promise((resolve) => {
      chrome.runtime.sendMessage(msg, (resp) => {
        if (chrome.runtime.lastError) {
          console.warn("Capture: relay error for " + msg.type + ":", chrome.runtime.lastError.message);
          resolve(null);
        } else resolve(resp || null);
      });
    });
  }

  async function runIngestAll() {
    if (ingestAllRunning) return;
    ingestAllRunning = true;
    ingestAllStop = false;
    const allBtn = document.getElementById("ingest-all");
    const runBtn = document.getElementById("ingest-run");
    const stopBtn = document.getElementById("ingest-stop");
    allBtn.disabled = true;
    runBtn.disabled = true;
    stopBtn.style.display = "";

    const seen = new Set();
    let pending = [];
    let scraped = 0, saved = 0, updated = 0, skipped = 0, rounds = 0;
    let stalls = 0, lastH = 0;

    async function postBatch(items) {
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          const r = await fetch(libApi("/api/ingest"), {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ items, provenance: "repost" }),
          });
          if (!r.ok) throw new Error("HTTP " + r.status);
          const body = await r.json();
          saved += body.saved || 0;
          updated += body.updated || 0;
          skipped += body.skipped || 0;
          return;
        } catch (e) {
          if (attempt) throw e;
          await sleepMs(1500); // one retry, then bubble
        }
      }
    }

    async function flush() {
      if (!pending.length) return;
      const items = pending;
      pending = [];
      try {
        await postBatch(items);
      } catch (e) {
        pending = items.concat(pending);
        throw e;
      }
    }

    const progress = (suffix) =>
      setIngestStatus(
        "Auto-ingesting… screens: " + rounds +
        " · scraped: " + scraped +
        " · db: " + saved + " saved, " + updated + " updated, " + skipped + " skipped" +
        (suffix || "")
      );

    try {
      progress(" — scrolling to top…");
      const top = await sendToTab({ type: "scroll-page", to: "top" });
      if (!top) throw new Error("could not reach the x.com tab — is the capture tab open and refreshed?");
      if (!top.ok) throw new Error(top.error || "could not reach the x.com tab — open the reposts page first");
      await sleepMs(900);
      lastH = top.scrollHeight || 0;

      while (!ingestAllStop && rounds < IA_MAX_ROUNDS) {
        const resp = await sendToTab({ type: "scrape-reposts" });
        if (!resp) throw new Error("lost contact with the x.com tab");
        if (!resp.ok) throw new Error("scrape relay failed: " + (resp.error || "unknown"));
        let fresh = 0;
        for (const n of resp.nodes || []) {
          if (n.tweet_url && !seen.has(n.tweet_url)) {
            seen.add(n.tweet_url);
            pending.push(n);
            fresh++;
            scraped++;
          }
        }
        const h = resp.scrollHeight || 0;
        const grew = h > lastH;
        lastH = h;
        if (fresh || grew) stalls = 0;
        else stalls++;
        if (pending.length >= IA_BATCH) await flush();
        progress();
        if (!fresh && !grew && stalls >= IA_STALL_ROUNDS) {
          await flush();
          break;
        }
        await sendToTab({ type: "scroll-page" });
        await sleepMs(stalls > 0 ? IA_STALL_WAIT_MS : IA_WAIT_MS);
        rounds++;
      }
      await flush();
      if (scraped === 0) {
        setIngestStatus("Nothing scraped — open x.com's reposts page (reposts visible) and retry.", "error");
      } else if (ingestAllStop) {
        setIngestStatus("■ Stopped — " + rounds + " screens · scraped " + scraped + ": " + saved + " saved, " + updated + " updated, " + skipped + " skipped.", "ok");
      } else {
        setIngestStatus("✓ Ingest all done — " + rounds + " screens · scraped " + scraped + ": " + saved + " saved, " + updated + " updated, " + skipped + " skipped.", "ok");
      }
    } catch (e) {
      const msg = String((e && e.message) || e);
      // Tab-contact failures get their own message — the server hint would be
      // misleading there (the usual cause is a stale content script: the tab
      // was already open when the extension was reloaded).
      if (msg.indexOf("x.com tab") !== -1) {
        setIngestStatus(
          "Ingest all failed — " + escapeHtml(msg) +
          " If the tab was already open, refresh it (F5) so the updated capture script loads, then retry.",
          "error"
        );
      } else {
        setIngestStatus("Ingest all failed (is the server running on 8765?) — " + escapeHtml(msg), "error");
      }
    } finally {
      ingestAllRunning = false;
      allBtn.disabled = false;
      runBtn.disabled = false;
      stopBtn.style.display = "none";
    }
  }

  function setMode(mode) {
    const isLibrary = mode === "library";
    modeCapture.classList.toggle("active", !isLibrary);
    modeLibrary.classList.toggle("active", isLibrary);
    captureView.style.display = isLibrary ? "none" : "block";
    libraryView.style.display = isLibrary ? "block" : "none";
    if (isLibrary) {
      loadTimeline();
    }
  }

  function setLibTab(tab) {
    document.querySelectorAll(".libtab").forEach((b) => b.classList.toggle("active", b.getAttribute("data-libtab") === tab));
    document.getElementById("lib-timeline").style.display = tab === "timeline" ? "block" : "none";
    document.getElementById("lib-people").style.display = tab === "people" ? "block" : "none";
    document.getElementById("lib-people-detail").style.display = "none";
    document.getElementById("lib-ingest").style.display = tab === "ingest" ? "block" : "none";
    if (tab === "timeline") timelinePage = 0, loadTimeline();
    if (tab === "people") openPeople();
  }

  modeCapture.addEventListener("click", () => setMode("capture"));
  modeLibrary.addEventListener("click", () => setMode("library"));
  document.querySelectorAll(".libtab").forEach((btn) => {
    btn.addEventListener("click", () => setLibTab(btn.getAttribute("data-libtab")));
  });

  // timeline paging + search
  document.getElementById("lib-next").addEventListener("click", () => { timelinePage += 1; loadTimeline(); });
  document.getElementById("lib-prev").addEventListener("click", () => { timelinePage = Math.max(0, timelinePage - 1); loadTimeline(); });
  let searchTimer = null;
  document.getElementById("lib-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { timelinePage = 0; loadTimeline(); }, 250);
  });
  // people search (US2) + within-person post search (US3)
  document.getElementById("people-search").addEventListener("input", () => loadPeople());
  // Any click outside an open lists menu/picker closes it (triggering clicks
  // stop propagation so they don't close the menu they just opened).
  document.addEventListener("click", (e) => {
    if (e.target && e.target.closest && e.target.closest(".lists-menu")) return;
    closeAllListMenus();
  });
  let creatorSearchTimer = null;
  document.getElementById("people-detail-search").addEventListener("input", () => {
    clearTimeout(creatorSearchTimer);
    creatorSearchTimer = setTimeout(() => loadCreatorPosts(currentCreatorId), 250);
  });
  document.getElementById("open-dashboard").addEventListener("click", () => {
    try {
      chrome.tabs.create({ url: chrome.runtime.getURL("dashboard.html") });
    } catch (e) {
      window.open(chrome.runtime.getURL("dashboard.html"));
    }
  });
  document.getElementById("people-back").addEventListener("click", () => {
    document.getElementById("lib-people-detail").style.display = "none";
    document.getElementById("lib-people").style.display = "block";
  });
  document.getElementById("ingest-run").addEventListener("click", runRepostIngest);
  document.getElementById("ingest-all").addEventListener("click", runIngestAll);
  document.getElementById("ingest-stop").addEventListener("click", () => {
    if (ingestAllRunning) {
      ingestAllStop = true;
      setIngestStatus("Stop requested — finishing the current screen…");
    }
  });
})();

// Capture agent service — WebSocket server on 127.0.0.1:8766.
//
// The side panel connects here while a capture is pending, sends an `ask`
// (capture tree + question), streams the agent's reasoning back, and on settle
// receives { sessionId, sessionFile, model, cost } so it can stash an `agent`
// envelope on the pending capture before Save.
//
// Protocol (JSON messages):
//   panel → service: { type:"ask", captureId, tree, messages?, prompt }
//                    { type:"follow_up", captureId, prompt }
//                    { type:"abort", captureId }
//   service → panel: { type:"ready" }
//                    { type:"delta", captureId, text }
//                    { type:"thinking", captureId, text }  // reasoning trace token
//                    { type:"tool", captureId, tool, arg }
//                    { type:"settled", captureId, sessionId, sessionFile, model, cost }
//                    { type:"error", captureId, message }
//
// Env:
//   AGENT_PORT        WebSocket port (default 8766)
//   AGENT_DATA_DIR    evidence root (default ../server/data under this repo)
//   AGENT_MOCK=1      stub mode: returns synthetic deltas + a settled event
//                     without hitting OpenRouter (used for tests/smoke).
//   OPENROUTER_API_KEY  required in real mode; never ships in the browser.

import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { WebSocketServer, WebSocket } from "ws";

import { CaptureAgent } from "./agent.js";
import { makeSystemPrompt } from "./agent.js";
import { costOfMessages, currentModelOf, newSessionId, persistSession } from "./persist.js";

const ROOT = path.dirname(fileURLToPath(import.meta.url));
export const DEFAULT_DATA_DIR = path.resolve(ROOT, "..", "server", "data");
export const DEFAULT_PORT = 8766;

// Key resolution: OPENROUTER_API_KEY env first; fall back to the pi coding
// agent's auth store (~/.pi/agent/auth.json, written by `/login`), which is
// where the key actually lives on this machine. Without this, every service
// restart outside the login shell starts keyless and asks fail with 'agent
// unavailable' — the exact failure seen 2026-09-27. Never logs the key.
export function ensureOpenRouterKey() {
  if (process.env.OPENROUTER_API_KEY) return true;
  try {
    const authPath = path.join(os.homedir(), ".pi", "agent", "auth.json");
    const auth = JSON.parse(fs.readFileSync(authPath, "utf8"));
    const entry = auth && auth.openrouter;
    const key = entry && typeof entry === "object" ? entry.key : entry;
    if (typeof key === "string" && key.length > 0) {
      process.env.OPENROUTER_API_KEY = key;
      return true;
    }
  } catch {
    /* no auth store / unreadable — fall through to the warning */
  }
  return false;
}

function dataDir() {
  return process.env.AGENT_DATA_DIR ? path.resolve(process.env.AGENT_DATA_DIR) : DEFAULT_DATA_DIR;
}

const IS_MOCK = process.env.AGENT_MOCK === "1";

// ---- messaging helpers ------------------------------------------------------

function send(socket, obj) {
  if (socket && socket.readyState === WebSocket.OPEN) {
    socket.send(JSON.stringify(obj));
  }
}

// A short (safe) transcript of prior turns, used to carry context when a fresh
// session is created (e.g. after a panel reconnect) via the `messages` field.
function serializeMessages(messages) {
  if (!Array.isArray(messages) || messages.length === 0) return "";
  const take = messages.slice(-40);
  const parts = [];
  for (const m of take) {
    const role = (m && m.role) || "";
    let content = m && m.content;
    if (Array.isArray(content)) {
      content = content
        .filter((c) => c && c.type === "text")
        .map((c) => c.text)
        .join(" ");
    }
    if (typeof content === "string" && content.trim()) {
      parts.push(`${role === "assistant" ? "Assistant" : role === "user" ? "User" : role}: ${content.trim()}`);
    }
  }
  return parts.length ? `\n\nPrior conversation so far:\n${parts.join("\n")}` : "";
}

// ---- mock inference (AGENT_MOCK=1) -----------------------------------------

// A tiny "assistant" that streams a deterministic answer and settles, so the
// service + panel protocol is verifiable without an OpenRouter key.
function buildMockAnswer(prompt, tree) {
  const links = [];
  const walk = (n) => {
    for (const l of n.links || []) links.push(l);
    for (const c of n.children || []) walk(c);
  };
  walk(tree || {});
  const urlLine = links.length > 0 ? `\n\nRelevant urls in the capture: ${links[0]}` : "";
  const lines = [
    "This is a stubbed agent answer (AGENT_MOCK=1; no OpenRouter call was made).\n",
    `Your question: "${prompt}".`,
    `The capture contains ${(tree && tree.tweet_text) ? "tweet text" : "a tweet"}${links.length ? ` and ${links.length} link(s)` : ""}.`,
    urlLine,
    "\nA real run would reason over the capture and its urls with the fetch_url tool.",
  ];
  return lines.join("\n");
}

class MockHandle {
  constructor({ captureId, socket, dataDir, model }) {
    this.captureId = captureId;
    this.socket = socket;
    this.dataDir = dataDir;
    this.model = model;
    this.turns = [];
    this.sessionId = newSessionId();
    this.timers = [];
  }
  run(msg) {
    const { prompt, tree } = msg;
    const answer = buildMockAnswer(prompt, tree);
    this.turns.push({ role: "user", content: prompt });
    // Emit a short reasoning trace first so the panel's Reasoning block is exercised.
    this.timers.push(
      setTimeout(() => {
        send(this.socket, { type: "thinking", captureId: this.captureId, text: "Analyzing the capture and its urls…" });
      }, 15)
    );
    const chunks = answer.match(/.{1,40}/gs) || [];
    chunks.forEach((chunk, i) => {
      this.timers.push(
        setTimeout(() => {
          send(this.socket, { type: "delta", captureId: this.captureId, text: chunk });
        }, 30 * (i + 1))
      );
    });
    const settledAt = 60 + 30 * chunks.length;
    this.timers.push(
      setTimeout(() => {
        this.turns.push({ role: "assistant", content: answer });
        const { sessionId, sessionFile } = persistSession(
          this.dataDir,
          this.sessionId,
          this.turns.slice()
        );
        send(this.socket, {
          type: "settled",
          captureId: this.captureId,
          sessionId,
          sessionFile,
          model: this.model,
          cost: 0,
        });
      }, settledAt)
    );
  }
  abort() {
    for (const t of this.timers) clearTimeout(t);
    this.timers = [];
  }
}

// ---- main service ----------------------------------------------------------

class AgentService {
  constructor(options = {}) {
    this.dataDir = options.dataDir || dataDir();
    this.cwd = options.cwd || process.cwd();
    this.handles = new Map(); // captureId -> { agent|mock, socket }
  }

  handleFor(captureId) {
    return this.handles.get(captureId);
  }

  async ask(socket, msg) {
    const { captureId, tree, messages, prompt } = msg;
    let handle = this.handles.get(captureId);

    if (handle && handle.agent && handle.agent.isStreaming) {
      send(socket, { type: "error", captureId, message: "Agent is still answering the previous question. Wait for it to finish." });
      return;
    }

    if (!handle || handle.socket !== socket || (handle.mock === false && !handle.agent)) {
      // Fresh handler for this capture (or a reconnect on a new socket).
      if (handle) this.dispose(false);
      handle = this.createHandle(socket, captureId);
    }

    const question = prompt && prompt.trim() ? prompt.trim() : "Analyse this capture.";
    const prior = serializeMessages(messages || []);

    if (handle.mock) {
      handle.mock.run({ prompt: question, tree: tree || {} });
      return;
    }

    try {
      const agent = handle.agent;
      if (!agent.session) await agent.start();
      handle.socket = socket;
      agent.setHandlers({
        onDelta: (text) => { console.log(`[event] delta captureId=${captureId} chars=${text.length}`); send(socket, { type: "delta", captureId, text }); },
        onThinking: (text) => { console.log(`[event] thinking captureId=${captureId} chars=${text.length}`); send(socket, { type: "thinking", captureId, text }); },
        onTool: ({ tool, arg }) => { console.log(`[event] tool captureId=${captureId} name=${tool}`); send(socket, { type: "tool", captureId, tool, arg }); },
        onSettled: (messagesList) => {
          console.log(`[event] settled captureId=${captureId} messages=${(messagesList || []).length} at=${new Date().toISOString()}`);
          // pi hands back only the *current* turn's messages on agent_end; accumulate so the
          // persisted session.jsonl is the full conversation (all turns).
          handle.allMessages = handle.allMessages
            ? handle.allMessages.concat(messagesList || [])
            : (messagesList || []);
          const { sessionId, sessionFile } = persistSession(this.dataDir, handle.sessionId, handle.allMessages);
          const model = String(agent.model && agent.model.id || (currentModelOf(messagesList) || "unknown"));
          const cost = costOfMessages(messagesList);
          send(socket, {
            type: "settled",
            captureId,
            sessionId,
            sessionFile,
            model,
            cost,
          });
        },
      });
      await agent.ask(tree || {}, question + prior);
      console.log(`[ask] await returned for captureId=${captureId} at=${new Date().toISOString()}`);
    } catch (e) {
      console.log(`[ask] ERROR captureId=${captureId}: ${e && e.message ? e.message : e}`);
      send(socket, { type: "error", captureId, message: `Agent unavailable: ${e && e.message ? e.message : e}` });
      this.dispose(captureId);
    }
  }

  async followUp(socket, msg) {
    const { captureId, prompt } = msg;
    const handle = this.handles.get(captureId);
    if (!handle) {
      send(socket, { type: "error", captureId, message: "No active conversation for this capture. Start with an ask." });
      return;
    }
    if (handle.mock) {
      handle.mock.run({ prompt: prompt || "Continue.", tree: {} });
      return;
    }
    const agent = handle.agent;
    if (agent.isStreaming) {
      send(socket, { type: "error", captureId, message: "Agent is still answering. Wait for it to finish." });
      return;
    }
    try {
      console.log(`[follow_up] START captureId=${captureId} prompt="${(prompt || "Continue.").slice(0, 80)}" at=${new Date().toISOString()}`);
      await agent.followUp(prompt || "Continue.");
      console.log(`[follow_up] DONE captureId=${captureId} at=${new Date().toISOString()}`);
    } catch (e) {
      console.log(`[follow_up] ERROR captureId=${captureId}: ${e && e.message ? e.message : e}`);
      send(socket, { type: "error", captureId, message: `Agent unavailable: ${e && e.message ? e.message : e}` });
    }
  }

  async abort(msg) {
    const { captureId } = msg;
    const handle = this.handles.get(captureId);
    if (!handle) return;
    if (handle.mock) {
      handle.mock.abort();
      return;
    }
    try {
      if (handle.agent) await handle.agent.abort();
    } catch {
      /* best-effort */
    }
  }

  createHandle(socket, captureId) {
    const handle = { captureId, socket };
    if (process.env.AGENT_MOCK === "1") {
      handle.mock = new MockHandle({
        captureId,
        socket,
        dataDir: this.dataDir,
        model: process.env.AGENT_MODEL || "deepseek/deepseek-v4-flash",
      });
      handle.sessionId = handle.mock.sessionId;
      this.handles.set(captureId, handle);
      return handle;
    }
    handle.agent = new CaptureAgent({ cwd: this.cwd });
    handle.sessionId = newSessionId();
    this.handles.set(captureId, handle);
    return handle;
  }

  dispose(captureId) {
    const handle = this.handles.get(captureId);
    if (!handle) return;
    if (handle.agent) handle.agent.dispose();
    if (handle.mock) handle.mock.abort();
    this.handles.delete(captureId);
  }

  disposeForSocket(socket) {
    for (const [id, handle] of this.handles) {
      if (handle.socket === socket) {
        const hadAgent = !!handle.agent;
        if (hadAgent) handle.agent.dispose();
        if (handle.mock) handle.mock.abort();
        this.handles.delete(id);
      }
    }
  }
}

function onMessage(service, ws, raw) {
  let msg;
  try {
    msg = JSON.parse(raw.toString());
  } catch {
    send(ws, { type: "error", captureId: null, message: "Invalid JSON message" });
    return;
  }
  if (!msg || typeof msg.type !== "string") {
    send(ws, { type: "error", captureId: null, message: "Message must have a type" });
    return;
  }
  const { type, captureId } = msg;
  console.log(`[ws] recv type=${type} captureId=${captureId} at=${new Date().toISOString()}`);
  switch (type) {
    case "ask":
      service.ask(ws, msg).catch((e) =>
        send(ws, { type: "error", captureId, message: `ask failed: ${e && e.message ? e.message : e}` })
      );
      break;
    case "follow_up":
      service.followUp(ws, msg).catch((e) =>
        send(ws, { type: "error", captureId, message: `follow_up failed: ${e && e.message ? e.message : e}` })
      );
      break;
    case "abort":
      service.abort(msg).catch(() => {});
      break;
    default:
      send(ws, { type: "error", captureId, message: `Unknown message type: ${type}` });
  }
}

export function startServer(options = {}) {
  const port = options.port || Number(process.env.AGENT_PORT) || DEFAULT_PORT;
  const service = new AgentService(options);

  const httpServer = http.createServer((_req, res) => {
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.end("capture agent service");
  });

  const wss = new WebSocketServer({ server: httpServer, path: options.path || "/" });

  wss.on("connection", (ws) => {
    send(ws, { type: "ready" });
    ws.on("message", (raw) => onMessage(service, ws, raw));
    ws.on("close", () => service.disposeForSocket(ws));
    ws.on("error", () => service.disposeForSocket(ws));
  });

  httpServer.listen(port, "127.0.0.1", () => {
    console.log(`>> capture agent service on ws://127.0.0.1:${port} (${IS_MOCK ? "MOCK mode" : "real mode"})`);
    console.log(`>> evidence dir: ${service.dataDir}`);
    const keyed = ensureOpenRouterKey();
    if (!IS_MOCK && !keyed) {
      console.log(">> WARNING: no OpenRouter key (env OPENROUTER_API_KEY or ~/.pi/agent/auth.json) — asks will report 'agent unavailable'.");
    }
  });

  return { httpServer, wss, service };
}

// Allow a direct `node server.js` start (and keep the module importable for tests).
if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  startServer();
}

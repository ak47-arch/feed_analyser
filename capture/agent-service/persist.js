// Persistence of agent conversations as pi-native session evidence (Decision 04).
//
// One artefact = one capture tree line with an `agent` envelope, and the full
// conversation written verbatim to `data/sessions/<uuid>/session.jsonl` in pi's
// native v3 session format — the same format the factory knowledge base stores
// and `extract-context` understands. Answers are saved verbatim, never edited.

import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export function newSessionId() {
  return crypto.randomUUID();
}

export function newEntryId() {
  return crypto.randomBytes(4).toString("hex");
}

// Sum the reported cost across assistant messages (usage.cost.total). Returns 0
// when usage data is absent (e.g. a stubbed run).
export function costOfMessages(messages) {
  let total = 0;
  for (const msg of messages || []) {
    const cost = msg && msg.usage && msg.usage.cost;
    if (cost && typeof cost.total === "number") total += cost.total;
  }
  return total;
}

export function currentModelOf(messages, fallback) {
  for (const msg of messages || []) {
    if (msg && msg.role === "assistant" && msg.model) return msg.model;
  }
  return fallback || "";
}

// Serialize a list of AgentMessages into a pi-native v3 session.jsonl string.
// First line is the session header; each subsequent line is a `message` entry
// linked by id/parentId into a linear tree (the path pi walks to rebuild the
// context window).
export function serializeSession(messages, { sessionId, cwd }) {
  const header = {
    type: "session",
    version: 3,
    id: sessionId,
    timestamp: new Date().toISOString(),
    cwd: cwd || process.cwd(),
  };
  const lines = [JSON.stringify(header)];
  let parentId = null;
  for (const msg of messages || []) {
    const id = newEntryId();
    const timestamp = new Date(
      typeof msg.timestamp === "number" ? msg.timestamp : Date.now()
    ).toISOString();
    const entry = { type: "message", id, parentId, timestamp, message: msg };
    lines.push(JSON.stringify(entry));
    parentId = id;
  }
  return lines.join("\n") + "\n";
}

// Persist messages to data/sessions/<sessionId>/session.jsonl. Returns the
// envelope fragments the capture server accepts.
export function persistSession(dataDir, sessionId, messages) {
  const dir = path.join(dataDir, "sessions", sessionId);
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, "session.jsonl");
  fs.writeFileSync(file, serializeSession(messages, { sessionId }), "utf8");
  return {
    sessionId,
    sessionFile: path.join("sessions", sessionId, "session.jsonl").split(path.sep).join("/"),
  };
}

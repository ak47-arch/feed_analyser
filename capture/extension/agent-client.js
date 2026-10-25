// Thin WebSocket client for the capture agent service (ws://127.0.0.1:8766).
//
// Connects with reconnect/backoff, sends { ask | follow_up | abort }, and
// emits the incoming protocol events (delta/tool/settled/error/ready) to
// registered handlers. Kept deliberately small and dependency-free (no
// framework) because it runs inside the MV3 side panel.

class AgentClient {
  /**
   * @param {object} opts
   * @param {string} [opts.url]   ws url (default ws://127.0.0.1:8766)
   * @param {object} [opts.handlers] { onOpen, onDelta, onTool, onSettled, onError, onReady }
   */
  constructor(opts = {}) {
    this.url = opts.url || "ws://127.0.0.1:8766";
    this.handlers = opts.handlers || {};
    this.ws = null;
    this.attempt = 0;
    this.everConnected = false;
    this.baseDelay = opts.baseDelay || 500; // ms
    this.maxDelay = opts.maxDelay || 30000; // cap backoff at 30s
    this.reconnectTimer = null;
    this.manualClose = false;
  }

  connect() {
    this.manualClose = false;
    this._open();
  }

  _open() {
    let ws;
    try {
      ws = new WebSocket(this.url);
    } catch (e) {
      this._scheduleReconnect();
      return;
    }
    this.ws = ws;

    ws.onopen = () => {
      this.attempt = 0;
      this.everConnected = true;
      if (this.handlers.onOpen) this.handlers.onOpen();
    };

    ws.onmessage = (event) => {
      let msg;
      try {
        msg = JSON.parse(event.data);
      } catch (e) {
        return;
      }
      this._dispatch(msg);
    };

    ws.onerror = () => {
      // onerror is followed by onclose; let onclose handle reconnect.
    };

    ws.onclose = () => {
      this.ws = null;
      if (this.manualClose) return;
      if (!this.everConnected && this.handlers.onDown) {
        // never managed to connect — surface "service down" right away
        this.handlers.onDown({ type: "error", message: "agent service unreachable" });
      }
      this._scheduleReconnect();
    };
  }

  _scheduleReconnect() {
    // Retry forever with capped exponential backoff. A permanent give-up here
    // would strand the panel in "Agent unavailable" after any transient service
    // restart, killing the conversation until a manual reload.
    const delay = Math.min(this.baseDelay * Math.pow(2, this.attempt), this.maxDelay);
    this.attempt += 1;
    this.reconnectTimer = setTimeout(() => this._open(), delay);
  }

  _dispatch(msg) {
    switch (msg.type) {
      case "ready":
        if (this.handlers.onReady) this.handlers.onReady();
        break;
      case "delta":
        if (this.handlers.onDelta) this.handlers.onDelta(msg);
        break;
      case "tool":
        if (this.handlers.onTool) this.handlers.onTool(msg);
        break;
      case "thinking":
        if (this.handlers.onThinking) this.handlers.onThinking(msg);
        break;
      case "settled":
        if (this.handlers.onSettled) this.handlers.onSettled(msg);
        break;
      case "error":
        if (this.handlers.onError) this.handlers.onError(msg);
        break;
      default:
        break;
    }
  }

  send(obj) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(obj));
      return true;
    }
    return false;
  }

  ask(captureId, tree, prompt, messages) {
    return this.send({ type: "ask", captureId, tree, messages: messages || [], prompt });
  }

  followUp(captureId, prompt) {
    return this.send({ type: "follow_up", captureId, prompt });
  }

  abort(captureId) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: "abort", captureId }));
    }
  }

  close() {
    this.manualClose = true;
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    if (this.ws) this.ws.close();
    this.ws = null;
  }
}

// Expose for the side panel (classic script scope).
if (typeof window !== "undefined") {
  window.AgentClient = AgentClient;
}

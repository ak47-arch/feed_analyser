// Tweet open-mode decision (capture-tweet-open-mode).
//
// Pure, chrome-free helpers behind the side panel's card click: the stored
// preference normalizer and the target resolver. Kept in a UMD module —
// mirroring label-chips.js — so the whole decision table is node-testable.
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.CaptureOpenMode = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  var DEFAULT_OPEN_MODE = "same-tab";
  var OPEN_MODES = ["same-tab", "new-tab"];

  // Unset or unknown stored values resolve to the same-tab default.
  function normalizeOpenMode(value) {
    return value === "new-tab" ? "new-tab" : DEFAULT_OPEN_MODE;
  }

  function stripHash(url) {
    return String(url || "").split("#")[0];
  }

  // Only http(s) tabs can receive a tweet; a URL hidden by missing host
  // permission is undefined and counts as non-http(s).
  function isHttpUrl(url) {
    return /^https?:\/\//i.test(String(url || ""));
  }

  // Decide how a card click opens the tweet.
  //   new-tab mode / missing tab / non-http(s) tab -> create
  //   active URL equal to target ignoring the hash only -> trigger
  //   otherwise -> update
  function resolveOpenTarget(opts) {
    var mode = normalizeOpenMode(opts && opts.mode);
    var targetUrl = (opts && opts.targetUrl) || "";
    var activeTab = opts && opts.activeTab;
    if (mode === "new-tab") return { action: "create" };
    if (!activeTab || activeTab.id == null) return { action: "create" };
    if (!isHttpUrl(activeTab.url)) return { action: "create" };
    if (stripHash(activeTab.url) === stripHash(targetUrl)) {
      return { action: "trigger", tabId: activeTab.id };
    }
    return { action: "update", tabId: activeTab.id };
  }

  return {
    DEFAULT_OPEN_MODE: DEFAULT_OPEN_MODE,
    OPEN_MODES: OPEN_MODES,
    normalizeOpenMode: normalizeOpenMode,
    stripHash: stripHash,
    isHttpUrl: isHttpUrl,
    resolveOpenTarget: resolveOpenTarget,
  };
});

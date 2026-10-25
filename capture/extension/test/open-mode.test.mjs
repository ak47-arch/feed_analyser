// capture-tweet-open-mode contract test: the open-mode normalizer and target
// resolver decision table. Run with:
//   node capture/extension/test/open-mode.test.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const open = require("../open-mode.js");

const TWEET = "https://x.com/alice/status/123";
const TWEET_HASH = "https://x.com/alice/status/123#capture=1";

// --- US1: normalize — unset and garbage fall back to same-tab --------------
for (const v of [undefined, null, "", "same-tab", "new-tab", "garbage", 42, {}, []]) {
  const got = open.normalizeOpenMode(v);
  assert.ok(got === "same-tab" || got === "new-tab", `unexpected mode: ${got}`);
}
assert.equal(open.normalizeOpenMode(undefined), "same-tab");
assert.equal(open.normalizeOpenMode(null), "same-tab");
assert.equal(open.normalizeOpenMode(""), "same-tab");
assert.equal(open.normalizeOpenMode("garbage"), "same-tab");
assert.equal(open.normalizeOpenMode("new-tab"), "new-tab");
assert.equal(open.normalizeOpenMode("same-tab"), "same-tab");

// --- resolver decision table ------------------------------------------------
const resolve = (mode, activeTab, targetUrl = TWEET) =>
  open.resolveOpenTarget({ mode, targetUrl, activeTab });

// US6: new-tab mode always creates a new tab.
assert.deepEqual(resolve("new-tab", { id: 7, url: "https://x.com/home" }), { action: "create" });

// US2/US3: same-tab, http(s) active tab, different tweet -> update in place.
assert.deepEqual(resolve("same-tab", { id: 7, url: "https://x.com/home" }), {
  action: "update",
  tabId: 7,
});

// US4: same URL ignoring the hash -> trigger (no navigation).
assert.deepEqual(resolve("same-tab", { id: 7, url: TWEET }), { action: "trigger", tabId: 7 });
assert.deepEqual(resolve("same-tab", { id: 7, url: TWEET_HASH }), { action: "trigger", tabId: 7 });
assert.deepEqual(resolve("same-tab", { id: 7, url: TWEET }, TWEET_HASH), {
  action: "trigger",
  tabId: 7,
});

// Tracking params deliberately do NOT match — those clicks navigate.
assert.deepEqual(resolve("same-tab", { id: 7, url: TWEET + "?s=20" }), {
  action: "update",
  tabId: 7,
});
assert.deepEqual(resolve("same-tab", { id: 7, url: TWEET }, TWEET + "?s=20"), {
  action: "update",
  tabId: 7,
});

// US5: missing tab / id, or non-http(s) URL -> create.
assert.deepEqual(resolve("same-tab", null), { action: "create" });
assert.deepEqual(resolve("same-tab", {}), { action: "create" });
assert.deepEqual(resolve("same-tab", { id: null, url: "https://x.com/home" }), { action: "create" });
assert.deepEqual(resolve("same-tab", { id: 7, url: undefined }), { action: "create" });
assert.deepEqual(resolve("same-tab", { id: 7, url: "chrome://extensions" }), { action: "create" });
assert.deepEqual(resolve("same-tab", { id: 7, url: "chrome-extension://abc/dashboard.html" }), {
  action: "create",
});
assert.deepEqual(resolve("same-tab", { id: 7, url: "about:blank" }), { action: "create" });

// twitter.com is http(s) too — same-tab reuse applies there as well.
assert.deepEqual(resolve("same-tab", { id: 9, url: "https://twitter.com/home" }), {
  action: "update",
  tabId: 9,
});

console.log("open-mode decision table: OK");

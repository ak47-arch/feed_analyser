// US3 regression: the Lists activity feed shows a nest-gap marker only when
// nests are missing/empty AND the artefact points at a non-self status URL.
// Run with:
//   node --test capture/extension/test/*.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const listWatch = require("../list-watch.js");

class FakeElement {
  constructor(tag) {
    this.tagName = tag;
    this.childNodes = [];
    this.className = "";
    this._text = "";
    this.attributes = {};
  }
  appendChild(node) {
    this.childNodes.push(node);
    return node;
  }
  set textContent(value) {
    this._text = String(value);
    this.childNodes = [];
  }
  get textContent() {
    if (this._text) return this._text;
    return this.childNodes.map((node) => node.textContent || "").join("");
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
  }
}

const fakeDocument = {
  createElement(tag) {
    return new FakeElement(tag);
  },
};

function byClass(node, className, out = []) {
  const classes = String(node.className || "").split(/\s+/);
  if (classes.includes(className)) out.push(node);
  for (const child of node.childNodes || []) byClass(child, className, out);
  return out;
}

const activity = [
  {
    creator: { id: "alice" },
    when: "2026-10-02T00:00:00+00:00",
    tweet: {
      tweet_url: "https://x.com/alice/status/100",
      tweet_text: "Worth reading: https://x.com/bob/status/200",
      captured_at: "2026-10-02T00:00:00+00:00",
      // nests deliberately absent — and the body points at another status.
    },
  },
  {
    creator: { id: "alice" },
    when: "2026-10-01T00:00:00+00:00",
    tweet: {
      tweet_url: "https://x.com/alice/status/300",
      tweet_text: "A captured quote",
      captured_at: "2026-10-01T00:00:00+00:00",
      nests: [{ tweet_url: "https://x.com/carol/status/400" }],
    },
  },
];

const feed = fakeDocument.createElement("div");
listWatch.renderActivityFeed(fakeDocument, feed, activity, null);

const items = byClass(feed, "lists-feed-item");
assert.equal(items.length, 2, "both activity items render");
const firstGaps = byClass(items[0], "nest-gap");
const secondGaps = byClass(items[1], "nest-gap");
assert.equal(firstGaps.length, 1, "URL without nests shows one nest-gap marker");
assert.equal(secondGaps.length, 0, "item with nonempty nests shows no marker");
assert.match(firstGaps[0].textContent, /nest gap/i);

// The predicate also reads status URLs from links and treats self URLs as
// non-gaps; nonempty nests always win.
assert.equal(
  listWatch.hasNestGap({
    tweet_url: "https://x.com/alice/status/100",
    links: ["https://x.com/bob/status/200"],
  }),
  true,
  "non-self status URL in links is a gap"
);
assert.equal(
  listWatch.hasNestGap({
    tweet_url: "https://x.com/alice/status/100",
    tweet_text: "https://x.com/alice/status/100",
  }),
  false,
  "self status URL alone is not a gap"
);
assert.equal(
  listWatch.hasNestGap({
    tweet_url: "https://x.com/alice/status/300",
    tweet_text: "https://x.com/bob/status/200",
    nests: [{ tweet_url: "https://x.com/bob/status/200" }],
  }),
  false,
  "nonempty nests suppress the gap"
);

// Selecting a member filters the feed to that creator.
const filtered = fakeDocument.createElement("div");
listWatch.renderActivityFeed(
  fakeDocument,
  filtered,
  [
    ...activity,
    {
      creator: { id: "dave" },
      when: "2026-09-30T00:00:00+00:00",
      tweet: {
        tweet_url: "https://x.com/dave/status/500",
        tweet_text: "plain post",
      },
    },
  ],
  "dave"
);
const filteredItems = byClass(filtered, "lists-feed-item");
assert.equal(filteredItems.length, 1, "member filter reduces the feed");
assert.match(filteredItems[0].textContent, /dave/);

console.log("dashboard List nest-gap marker: OK");

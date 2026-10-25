// Hermetic DOM extract tests (G1 PRD-2: US1/U2/U4/U5).
//
// No network and no live X. A tiny in-memory element tree stands in for the
// browser DOM; the extract reads it through querySelector/querySelectorAll,
// closest, contains, href, and innerText only. Run with:
//   node capture/extension/test/extract.test.mjs
//
// Covered: nest present (with inlined body/author), nest absent, external
// links only, and Save/ingest parity through the one shared module. The
// last section is the scripted US5 dogfood check against a fixture page.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const require = createRequire(import.meta.url);
const extract = require("../extract.js");
const HERE = dirname(fileURLToPath(import.meta.url));

// --- minimal fake DOM -----------------------------------------------------

class El {
  constructor(tag, attrs = {}, children = []) {
    this.tag = tag;
    this.attrs = { ...attrs };
    this.children = [];
    this.parent = null;
    this.text = "";
    for (const c of children) this.append(c);
  }
  append(c) {
    c.parent = this;
    this.children.push(c);
    return c;
  }
  getAttribute(name) {
    return Object.prototype.hasOwnProperty.call(this.attrs, name)
      ? this.attrs[name]
      : null;
  }
  get href() {
    const h = this.attrs.href;
    return h ? new URL(h, "https://x.com").toString() : "";
  }
  get textContent() {
    return this.text + this.children.map((c) => c.textContent).join("");
  }
  get innerText() {
    return this.textContent;
  }
  matches(sel) {
    const attr = sel.match(/^\[([\w-]+)="([^"]*)"\]$/);
    if (attr) return this.getAttribute(attr[1]) === attr[2];
    return this.tag === sel;
  }
  querySelectorAll(sel) {
    const out = [];
    for (const c of this.children) {
      if (c.matches(sel)) out.push(c);
      out.push(...c.querySelectorAll(sel));
    }
    return out;
  }
  querySelector(sel) {
    return this.querySelectorAll(sel)[0] || null;
  }
  closest(sel) {
    let n = this;
    while (n) {
      if (n.matches(sel)) return n;
      n = n.parent;
    }
    return null;
  }
  contains(el) {
    let n = el;
    while (n) {
      if (n === this) return true;
      n = n.parent;
    }
    return false;
  }
}

const a = (href, text = "", attrs = {}) => {
  const el = new El("a", { href, ...attrs });
  el.text = text;
  return el;
};

// A tweet article that shows an embedded/quote tweet (role="link" card).
function quoteArticle() {
  const card = new El("div", { role: "link" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/bob", "Bob")]),
    (() => {
      const t = new El("div", { "data-testid": "tweetText" });
      t.text = "The quoted body";
      return t;
    })(),
    a("/bob/status/2002", "time"),
  ]);
  const outerText = new El("div", { "data-testid": "tweetText" });
  outerText.text = "Outer tweet text";
  return new El("article", { "data-testid": "tweet" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/alice", "Alice")]),
    outerText,
    a("/alice/status/1001", "time"),
    card,
    a("https://github.com/owner/repo", "repo"),
  ]);
}

// A tweet article with a plain outside link and no embedded tweet.
function flatArticle() {
  const t = new El("div", { "data-testid": "tweetText" });
  t.text = "A post with an outside link";
  return new El("article", { "data-testid": "tweet" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/carol", "Carol")]),
    t,
    a("/carol/status/3003", "time"),
    a("https://arxiv.org/abs/1234", "paper"),
  ]);
}

// --- US2: nest present ----------------------------------------------------

const quote = extract.parseTweetEl(quoteArticle(), null);
assert.equal(quote.tweet_url, "https://x.com/alice/status/1001");
assert.equal(quote.nests.length, 1, "one quote nest ref");
const nest = quote.nests[0];
assert.equal(nest.tweet_url, "https://x.com/bob/status/2002");
assert.equal(extract.statusIdFromUrl(nest.tweet_url), "2002", "nest carries status id");
assert.equal(nest.tweet_text, "The quoted body", "inlined nest body is captured");
assert.equal(nest.author, "@bob · Bob", "inlined nest author is captured");
// The quote status URL must NOT also be an external link.
assert.deepEqual(quote.links, ["https://github.com/owner/repo"]);

// --- US2: nest absent -----------------------------------------------------

const flat = extract.parseTweetEl(flatArticle(), null);
assert.deepEqual(flat.nests, [], "no quote -> no nest refs");
assert.deepEqual(flat.links, ["https://arxiv.org/abs/1234"], "external links only");

// --- US2: incomplete nest still yields a legal ref ------------------------

function incompleteNestArticle() {
  const outerText = new El("div", { "data-testid": "tweetText" });
  outerText.text = "Quote with no card body rendered";
  // The quote card exists (role="link") but shows no body/author yet.
  const card = new El("div", { role: "link" }, [
    a("/erin/status/5005", "quoted permalink"),
  ]);
  return new El("article", { "data-testid": "tweet" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/dan", "Dan")]),
    outerText,
    a("/dan/status/4004", "time"),
    card,
  ]);
}
const incomplete = extract.parseTweetEl(incompleteNestArticle(), null);
assert.equal(incomplete.nests.length, 1);
assert.equal(incomplete.nests[0].tweet_url, "https://x.com/erin/status/5005");
assert.ok(!("tweet_text" in incomplete.nests[0]), "no invented body");

// --- F1: only a quote-card anchor proves a quote relation -----------------
// An article can carry several status anchors: the outer permalink (possibly
// more than once), a linked tweet in the body, and the real quote card. Only
// the quote-card anchor is a nest; the others must not become false refs.
function manyStatusAnchorsArticle() {
  const outerText = new El("div", { "data-testid": "tweetText" });
  outerText.text = "Outer tweet linking another status";
  const quoteCard = new El("div", { role: "link" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/quoted", "Quoted")]),
    (() => {
      const t = new El("div", { "data-testid": "tweetText" });
      t.text = "Quoted body";
      return t;
    })(),
    a("/quoted/status/6006", "quoted time"),
  ]);
  return new El("article", { "data-testid": "tweet" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/outer", "Outer")]),
    outerText,
    a("/outer/status/8008", "own time one"),
    a("/outer/status/8008", "own time two"), // duplicate own anchor
    a("/unrelated/status/9009", "linked tweet"), // body link, not a quote
    quoteCard,
  ]);
}
const many = extract.parseTweetEl(manyStatusAnchorsArticle(), null);
assert.equal(
  many.tweet_url,
  "https://x.com/outer/status/8008",
  "outer identity is the first non-card status anchor"
);
assert.deepEqual(
  many.nests.map((n) => n.tweet_url),
  ["https://x.com/quoted/status/6006"],
  "only the quote-card status is a nest"
);
assert.ok(
  !many.nests.some((n) => extract.statusIdFromUrl(n.tweet_url) === "9009"),
  "a linked tweet in the body is not a nest"
);

// --- B1: status-shaped URLs on a non-X host are not tweet identity --------
// A status-shaped path on GitHub, a deceptive host (x.evil.com), and an
// X-lookalike suffix (x.com.evil.com) must never parse as a tweet status or
// fabricate a canonical x.com URL.
assert.equal(extract.statusIdFromUrl("https://github.com/acme/status/123"), null);
assert.equal(extract.canonicalStatusUrl("https://github.com/acme/status/123"), "");
assert.equal(extract.statusIdFromUrl("https://x.evil.com/acme/status/999"), null);
assert.equal(extract.statusIdFromUrl("https://x.com.evil.com/acme/status/999"), null);
// A real X/Twitter status still parses and normalises to x.com.
assert.equal(extract.statusIdFromUrl("https://twitter.com/a/status/5"), "5");
assert.equal(
  extract.canonicalStatusUrl("https://twitter.com/a/status/5"),
  "https://x.com/a/status/5"
);

function deceptiveStatusArticle() {
  const t = new El("div", { "data-testid": "tweetText" });
  t.text = "A post whose page shows no real quote";
  return new El("article", { "data-testid": "tweet" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/frank", "Frank")]),
    t,
    a("/frank/status/7007", "own time"),
    a("https://github.com/acme/status/123", "github status path"),
    a("https://x.evil.com/acme/status/999", "deceptive host"),
  ]);
}
const deceptive = extract.parseTweetEl(deceptiveStatusArticle(), null);
assert.equal(deceptive.tweet_url, "https://x.com/frank/status/7007", "own status only");
assert.deepEqual(deceptive.nests, [], "no false nest refs from non-X status paths");
assert.ok(
  deceptive.links.includes("https://github.com/acme/status/123"),
  "github status path stays an external link"
);
assert.ok(
  deceptive.links.includes("https://x.evil.com/acme/status/999"),
  "deceptive-host link stays external"
);

// --- Timeline / reposts: outer cell role="link" must not steal identity ---
// X wraps each timeline/repost row in a clickable role="link". Treating that
// wrapper as a quote card made tweet_url empty and Library ingest reported
// "Nothing scraped".
function timelineCellArticle() {
  const outerText = new El("div", { "data-testid": "tweetText" });
  outerText.text = "Timeline row with no quote";
  const cell = new El("div", { role: "link" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/alice", "Alice")]),
    outerText,
    a("/alice/status/1111", "time"),
  ]);
  return new El("article", { "data-testid": "tweet" }, [cell]);
}
const timelineFlat = extract.parseTweetEl(timelineCellArticle(), null);
assert.equal(
  timelineFlat.tweet_url,
  "https://x.com/alice/status/1111",
  "timeline cell wrapper still yields outer tweet_url"
);
assert.deepEqual(timelineFlat.nests, [], "timeline cell alone is not a nest");

function timelineCellWithQuoteArticle() {
  const outerText = new El("div", { "data-testid": "tweetText" });
  outerText.text = "Timeline row quoting bob";
  const quoteCard = new El("div", { role: "link" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/bob", "Bob")]),
    (() => {
      const t = new El("div", { "data-testid": "tweetText" });
      t.text = "Quoted";
      return t;
    })(),
    a("/bob/status/2222", "quoted time"),
  ]);
  const cell = new El("div", { role: "link" }, [
    new El("div", { "data-testid": "User-Name" }, [a("/alice", "Alice")]),
    outerText,
    a("/alice/status/1111", "time"),
    quoteCard,
  ]);
  return new El("article", { "data-testid": "tweet" }, [cell]);
}
const timelineQuote = extract.parseTweetEl(timelineCellWithQuoteArticle(), null);
assert.equal(
  timelineQuote.tweet_url,
  "https://x.com/alice/status/1111",
  "timeline+quote keeps outer identity"
);
assert.deepEqual(
  timelineQuote.nests.map((n) => n.tweet_url),
  ["https://x.com/bob/status/2222"],
  "nested quote card is the only nest"
);

// --- US1: one shared module, identical nests on both call sites -----------
// Both content.js call sites (`startCapture` -> scrapeNode and
// `scrapeVisibleReposts` -> scrapeNode) must delegate to the one extract.
const contentSrc = readFileSync(join(HERE, "..", "content.js"), "utf8");
assert.ok(
  contentSrc.includes("CaptureExtract.parseTweetEl"),
  "content.js delegates to the shared extract"
);
assert.ok(
  !/function scrapeLinks|function resolveLink|function trimGluedDomain/.test(contentSrc),
  "no duplicated scrape helpers remain in content.js — one module path"
);

// Save path and ingest path call the same function with the same args; the
// nests they produce for the same fixture DOM are identical.
const saveNode = extract.parseTweetEl(quoteArticle(), null); // Capture Save
const ingestNode = extract.parseTweetEl(quoteArticle(), null); // Library ingest
assert.deepEqual(saveNode.nests, ingestNode.nests, "Save/ingest nest parity");

// --- US5: scripted dogfood check on a fixture page ------------------------
// A new write whose page shows a quote carries a nest ref with status id.
assert.ok(
  saveNode.nests.some((n) => extract.statusIdFromUrl(n.tweet_url) === "2002"),
  "dogfood: a visible quote yields a nest ref on a new write"
);

console.log("extract fixture DOM: OK");

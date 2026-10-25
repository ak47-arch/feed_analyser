// US1–US3: the Lists detail Projects strip renders the list-scoped projects
// payload. It never fetches or resolves; an empty payload is an explicit
// state and an error payload is shown loud.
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

// Nonempty strip: one chip per project, href from resolved_url, and the
// sighting/author counts from the server join.
const root = fakeDocument.createElement("div");
listWatch.renderProjectsStrip(fakeDocument, root, {
  projects: [
    {
      owner: "Org",
      name: "Repo",
      full_name: "Org/Repo",
      resolved_url: "https://github.com/Org/Repo",
      sightings: 2,
      author_count: 2,
    },
  ],
  unresolved: 1,
});

const chips = byClass(root, "project-chip");
assert.equal(chips.length, 1, "one resolved project renders one chip");
assert.equal(chips[0].href, "https://github.com/Org/Repo", "chip links to resolved_url");
assert.equal(chips[0].target, "_blank", "chip opens in a new tab");
assert.match(byClass(chips[0], "project-name")[0].textContent, /^Org\/Repo$/);
assert.match(byClass(chips[0], "project-count")[0].textContent, /2 posts/);
assert.match(byClass(chips[0], "project-count")[0].textContent, /2 authors/);
assert.match(root.textContent, /1 link not resolved yet/);

// Empty strip: explicit state, not a blank failure.
const emptyRoot = fakeDocument.createElement("div");
listWatch.renderProjectsStrip(fakeDocument, emptyRoot, {
  projects: [],
  unresolved: 0,
});
assert.match(emptyRoot.textContent, /No resolved GitHub projects yet/);
assert.equal(byClass(emptyRoot, "project-chip").length, 0);

// Error strip: loud.
const errorRoot = fakeDocument.createElement("div");
listWatch.renderProjectsStrip(fakeDocument, errorRoot, { error: "boom" });
assert.equal(byClass(errorRoot, "error").length, 1);
assert.match(errorRoot.textContent, /Could not load projects/);
assert.doesNotMatch(errorRoot.textContent, /No resolved GitHub projects yet/);

// US4 contract test: the card chip renderer whitelists display ids, so a
// record carrying disallowed ids renders none of them. Run with:
//   node capture/extension/test/label-chips.test.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const chips = require("../label-chips.js");

function render(answers) {
  return chips.labelChipsHtml({ profile: { id: "factory", version: 3 }, answers });
}

// Internal plumbing / rejected asker-relative facts must never render.
const disallowed = {
  learning_value: { value: 3.03, confidence: null },
  what_it_offers: { value: "to_study", confidence: 0.94 },
  reference_worth_fetching: { value: 0.79, confidence: null },
  fits_domain_list: { value: 0.4, confidence: null },
  mystery_answer: { value: "leak", confidence: 0.9 },
};
const html = render(disallowed);
assert.equal(html, "", "disallowed answers must render no chips");
for (const token of ["LV", "worth", "to_study", "to-study", "fits", "mystery", "leak"]) {
  assert.ok(!html.includes(token), `disallowed token leaked: ${token}`);
}

// Allowed subject ids do render, as subject chips.
const allowed = render({
  domain: { value: "ai_agents", confidence: 0.99 },
  ai_area: { value: "agents_orchestration", confidence: 0.8 },
  software_area: { value: "frontend", confidence: 0.8 },
  research_method: { value: "survey", confidence: 0.8 },
});
for (const token of ["ai-agents", "agents-orchestration", "frontend", "survey"]) {
  assert.ok(allowed.includes(token), `allowed chip missing: ${token}`);
}

// A mixed record keeps only the allowed ids.
const mixed = render({
  domain: { value: "ai_agents", confidence: 0.99 },
  learning_value: { value: 3.03, confidence: null },
});
assert.ok(mixed.includes("ai-agents"));
assert.ok(!mixed.includes("LV"), "mixed record must not render the LV chip");

// Missing labels / missing answers → no chips at all.
assert.equal(chips.labelChipsHtml(null), "");
assert.equal(render(undefined), "");
assert.equal(render({}), "");

console.log("label-chips whitelist: OK");

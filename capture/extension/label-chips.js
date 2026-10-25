// Subject-only label chip renderer (US4).
//
// Shared by the sidepanel cards and importable from node for the whitelist
// contract test. The renderer only ever emits chips for DISPLAY_IDS, so
// internal plumbing or asker-relative answers (learning_value, what_it_offers,
// reference_worth_fetching, fits_*, …) can never leak into the UI, whatever
// the active profile produces.
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.CaptureLabelChips = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // The only answer ids that may render as card chips.
  var DISPLAY_IDS = ["domain", "ai_area", "software_area", "research_method"];

  function escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // A choice/score answer carries a numeric confidence; a noul carries null and
  // its 0-1 value is the certainty. Dim the uncertain ones.
  function labelUncertain(answer) {
    if (!answer) return false;
    if (answer.confidence != null) return answer.confidence < 0.7;
    var v = answer.value;
    return typeof v === "number" && v > 0.25 && v < 0.75;
  }

  function labelValueText(value) {
    if (typeof value === "number") return (Math.round(value * 10) / 10).toFixed(1);
    // display-only naming: ai_agents -> ai-agents (filtering uses the raw value)
    return String(value).replace(/_/g, "-");
  }

  function labelChipHtml(text, answer, cls) {
    if (text == null || text === "") return "";
    var dim = labelUncertain(answer) ? " label-chip-dim" : "";
    return '<span class="label-chip ' + (cls || "") + dim + '">' + escapeHtml(String(text)) + "</span>";
  }

  function labelChipsHtml(labels) {
    if (!labels || !labels.answers) return "";
    var chips = [];
    for (var i = 0; i < DISPLAY_IDS.length; i++) {
      var id = DISPLAY_IDS[i];
      var answer = labels.answers[id];
      if (!answer || answer.value == null) continue;
      var cls = id === "domain" ? "label-domain" : "label-area";
      chips.push(labelChipHtml(labelValueText(answer.value), answer, cls));
    }
    if (!chips.length) return "";
    return '<div class="label-chips">' + chips.join("") + "</div>";
  }

  return {
    DISPLAY_IDS: DISPLAY_IDS,
    escapeHtml: escapeHtml,
    labelUncertain: labelUncertain,
    labelValueText: labelValueText,
    labelChipHtml: labelChipHtml,
    labelChipsHtml: labelChipsHtml,
  };
});

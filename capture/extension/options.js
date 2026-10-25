// Capture options page: persist the tweet open-mode preference.
// chrome.storage.sync key `tweetOpenMode`; unset/unknown -> "same-tab".
// Uses the same open-mode.js normalizer the background worker reads with.
(function () {
  "use strict";

  var openMode = self.CaptureOpenMode;
  var DEFAULT_OPEN_MODE = openMode.DEFAULT_OPEN_MODE;
  var KEY = "tweetOpenMode";

  function radioFor(mode) {
    return document.querySelector('input[name="tweetOpenMode"][value="' + mode + '"]');
  }

  function apply(mode) {
    var input = radioFor(openMode.normalizeOpenMode(mode));
    if (input) input.checked = true;
  }

  // Load the stored value into the radio group.
  chrome.storage.sync.get({ [KEY]: DEFAULT_OPEN_MODE }, function (obj) {
    apply(obj && obj[KEY]);
  });

  // Persist immediately on change — no save button.
  document.addEventListener("change", function (e) {
    if (!e.target || e.target.name !== "tweetOpenMode") return;
    chrome.storage.sync.set({ [KEY]: openMode.normalizeOpenMode(e.target.value) });
  });
})();

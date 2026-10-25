// Shared DOM → tweet-node extract (G1 PRD-2, US1/US2).
//
// One module path for both write paths the extension runs: the Capture Save
// path (sidepanel opens on a hovered/opened tweet) and the Library ingest
// scrape path ("Ingest reposts"). Both call sites in content.js delegate to
// `parseTweetEl`, so the two paths can never diverge on nest refs.
//
// The output obeys `capture/docs/tweet-node.md`: `links` carry external URLs
// only, and `nests` carries first-class refs for embedded/quote tweets
// (status id + tweet_url, plus body/author when the DOM already shows them).
// The server (`/api/capture`, `/api/ingest`) validates and upserts this shape.
//
// DOM selectors are known-fragile under X UI changes. The queries here prefer
// resilient shapes (`[data-testid="tweetText"]`, `[data-testid="User-Name"]`,
// status anchors, `role="link"` quote cards). A miss degrades to an incomplete
// node — an empty nest body is legal and never invents text.
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.CaptureExtract = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  // An X/Twitter host: `x.com` / `twitter.com`, optionally on a subdomain.
  var STATUS_HOST_RE = /^([^/]*\.)?(x|twitter)\.com$/i;
  // Canonical status path: /<user>/status/<digits> (optional trailing slash).
  // The host and the path are checked together, so a status-shaped path on
  // another host is not tweet identity.
  var STATUS_PATH_RE = /^\/[^/]+\/status\/(\d+)\/?$/;

  function urlParts(url) {
    try {
      var u = new URL(String(url || ""));
      if (u.protocol !== "http:" && u.protocol !== "https:") return null;
      return u;
    } catch (e) {
      return null;
    }
  }

  function isXHost(url) {
    var u = urlParts(url);
    return !!u && STATUS_HOST_RE.test(u.hostname);
  }

  function isInternalTweetLink(href) {
    return isXHost(href) && /^https?:\/\/[^/]+\//i.test(href || "");
  }

  // Parse an X/Twitter status URL into {user, id}, or null. A status-shaped
  // path on a non-X host (github.com/acme/status/123) or a deceptive host
  // (x.evil.com) is rejected: the numeric id is identity only on a real
  // X/Twitter host with the canonical status path.
  function statusParts(url) {
    var u = urlParts(url);
    if (!u || !STATUS_HOST_RE.test(u.hostname)) return null;
    var m = u.pathname.match(STATUS_PATH_RE);
    return m ? { user: u.pathname.split("/")[1], id: m[1] } : null;
  }

  // The numeric status id of an X/Twitter status URL, or null.
  function statusIdFromUrl(url) {
    var p = statusParts(url);
    return p ? p.id : null;
  }

  // Canonical `https://x.com/<user>/status/<id>` for an X/Twitter status URL.
  function canonicalStatusUrl(url) {
    var p = statusParts(url);
    return p ? "https://x.com/" + p.user + "/status/" + p.id : "";
  }

  function textOf(el) {
    if (!el) return "";
    return (el.innerText || el.textContent || "").trim();
  }

  function absoluteHref(a) {
    return (a && (a.href || a.getAttribute("href"))) || "";
  }

  // Walk parents for a role="link" ancestor inside tweetEl (not tweetEl itself).
  // Used instead of parent.closest so the hermetic test DOM (no Element) works.
  function roleLinkAncestor(start, tweetEl) {
    var n = start;
    while (n && n !== tweetEl) {
      if (n.getAttribute && n.getAttribute("role") === "link") return n;
      n = n.parentNode || n.parent || null;
    }
    return null;
  }

  // True when a status-URL anchor exists in tweetEl outside `card`.
  function hasStatusAnchorOutside(card, tweetEl) {
    var anchors = tweetEl.querySelectorAll("a");
    for (var i = 0; i < anchors.length; i++) {
      if (!statusIdFromUrl(absoluteHref(anchors[i]))) continue;
      if (card.contains && card.contains(anchors[i])) continue;
      return true;
    }
    return false;
  }

  // The quote/embedded card that scopes a nest. A status anchor proves a quote
  // relation only when it sits inside a role="link" *quote* card — not the
  // article, and not the timeline cell's outer role="link" that wraps the
  // whole tweet (that wrapper emptied tweet_url and broke Library ingest).
  function quoteCardForAnchor(anchor, tweetEl) {
    var card = anchor && anchor.closest ? anchor.closest('[role="link"]') : null;
    if (!card || card === tweetEl) return null;
    if (!(tweetEl.contains && tweetEl.contains(card))) return null;
    // Nested role="link" (quote inside timeline cell) → quote card.
    if (roleLinkAncestor(card.parentNode || card.parent, tweetEl)) return card;
    // Detail page: the quote is often the only role="link", with the outer
    // permalink outside it. Timeline cell: every status anchor sits inside
    // the one outer role="link" → not a quote card.
    if (hasStatusAnchorOutside(card, tweetEl)) return card;
    return null;
  }

  // The tweet's own URL: the first status anchor that is NOT inside a quote
  // card, so a quoted tweet's permalink can never be mistaken for the outer
  // identity when it appears first in DOM order.
  function tweetUrlFromEl(tweetEl) {
    var anchors = tweetEl.querySelectorAll("a");
    for (var i = 0; i < anchors.length; i++) {
      if (quoteCardForAnchor(anchors[i], tweetEl)) continue;
      var url = canonicalStatusUrl(absoluteHref(anchors[i]));
      if (url) return url;
    }
    return "";
  }

  // "@handle · Display Name" from a User-Name region.
  function authorFromRegion(region) {
    if (!region) return "";
    var a = region.querySelector ? region.querySelector("a") : null;
    var href = a && a.getAttribute("href");
    var handle = href && href.length > 1 ? "@" + href.replace(/^\//, "") : "";
    var display = (region.innerText || region.textContent || "").trim();
    return handle + (display ? (handle ? " · " : "") + display : "");
  }

  function scrapeAuthor(tweetEl) {
    return authorFromRegion(tweetEl.querySelector('[data-testid="User-Name"]'));
  }

  // Trim a bare word that X glues onto a domain in the display text (e.g.
  // "explee.comAutoGTM" → "explee.com"). Keeps real paths intact.
  function trimGluedDomain(url) {
    var hadScheme = /^https?:\/\//i.test(url);
    var body = url.replace(/^https?:\/\//i, "");
    var pm = body.match(/^([^/?#:]*)([\/?#:].*)?$/);
    var domain = pm ? pm[1] : body;
    var path = pm && pm[2] ? pm[2] : "";
    if (!/\./.test(domain)) return url;
    var lastDot = domain.lastIndexOf(".");
    var pre = domain.slice(0, lastDot + 1);
    var tldAndGlue = domain.slice(lastDot + 1);
    var tldMatch = tldAndGlue.match(/^([a-z]{2,24})/);
    var cleanDomain = domain;
    if (tldMatch && tldMatch[0].length < tldAndGlue.length) {
      cleanDomain = pre + tldMatch[0];
    }
    return (hadScheme ? "https://" : "") + cleanDomain + path;
  }

  // Resolve an anchor's real destination. X wraps outside links in t.co
  // shortlinks but renders the true destination as the title/display text.
  function resolveLink(a) {
    var href = a.href || "";
    if (/^https?:\/\/t\.co\//i.test(href)) {
      var title = (a.getAttribute("title") || "").trim();
      if (/^https?:\/\/[^\s]+$/i.test(title)) {
        return title.replace(/[),.'"\u201d\u2019]+$/, "");
      }
      var text = (a.textContent || "").replace(/\s+/g, " ").trim();
      var token =
        (text.match(
          /(?:https?:\/\/)?[\w-]+(?:\.[\w-]+)+(?::\d+)?(?:[\/?#][^\s…]*)?/
        ) || [""])[0];
      if (token && token.length > 4) {
        var cleaned = trimGluedDomain(token);
        return /^https?:\/\//i.test(cleaned) ? cleaned : "https://" + cleaned;
      }
    }
    return href.replace(/([?#].*)$/, "");
  }

  // External URLs only: no X/Twitter hosts and no status URLs (those are
  // nests). Each item is a plain URL string.
  function collectExternalLinks(tweetEl, ownUrl) {
    var links = [];
    var seen = Object.create(null);
    var anchors = tweetEl.querySelectorAll("a");
    for (var i = 0; i < anchors.length; i++) {
      var href = anchors[i].href || "";
      if (!/^https?:/i.test(href)) continue;
      var resolved = resolveLink(anchors[i]);
      if (!resolved) continue;
      var norm = resolved.replace(/[),.'"\u201d]+$/, "");
      if (norm === ownUrl) continue;
      if (isInternalTweetLink(norm) || isXHost(norm)) continue;
      if (seen[norm]) continue;
      seen[norm] = true;
      links.push(norm);
    }
    return links;
  }

  // First-class nest refs for embedded/quote tweets. A status anchor is a nest
  // only when it sits inside a quote card (role="link" within this tweet).
  // Reply/mention/linked-tweet status anchors elsewhere in the article are not
  // quote relations and must not become nests. Body/author are copied only
  // when the card shows them; an incomplete card yields an incomplete ref.
  function collectNests(tweetEl, ownId) {
    var nests = [];
    var seen = Object.create(null);
    var anchors = tweetEl.querySelectorAll("a");
    for (var i = 0; i < anchors.length; i++) {
      var abs = anchors[i].href || "";
      var sid = statusIdFromUrl(abs);
      if (!sid || sid === ownId || seen[sid]) continue;
      var card = quoteCardForAnchor(anchors[i], tweetEl);
      if (!card) continue;
      seen[sid] = true;
      var nest = { tweet_url: canonicalStatusUrl(abs), nests: [], children: [] };
      var t = card.querySelector('[data-testid="tweetText"]');
      var au = card.querySelector('[data-testid="User-Name"]');
      if (t) nest.tweet_text = textOf(t);
      if (au) nest.author = authorFromRegion(au);
      nests.push(nest);
    }
    return nests;
  }

  // The one extract. `parentUrl` is the curating parent for a comment node,
  // or null for a root / repost node.
  function parseTweetEl(tweetEl, parentUrl) {
    var tweetUrl = tweetUrlFromEl(tweetEl);
    return {
      tweet_url: tweetUrl,
      author: scrapeAuthor(tweetEl),
      tweet_text: textOf(tweetEl.querySelector('[data-testid="tweetText"]')),
      links: collectExternalLinks(tweetEl, tweetUrl),
      nests: collectNests(tweetEl, statusIdFromUrl(tweetUrl)),
      parent_url: parentUrl || null,
      notes: "",
      children: [],
    };
  }

  return {
    parseTweetEl: parseTweetEl,
    tweetUrlFromEl: tweetUrlFromEl,
    statusIdFromUrl: statusIdFromUrl,
    canonicalStatusUrl: canonicalStatusUrl,
    isXHost: isXHost,
  };
});

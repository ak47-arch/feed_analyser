// Lists watch surface helpers (US1–US3) shared by the dashboard and the
// hermetic component test. Kept free of dashboard state: the renderer takes a
// document, the feed element, and merged activity rows.
(function (root, factory) {
  if (typeof module === "object" && module.exports) {
    module.exports = factory();
  } else {
    root.CaptureListWatch = factory();
  }
})(typeof self !== "undefined" ? self : this, function () {
  "use strict";

  function statusIds(text) {
    var ids = [];
    var re = /\/status\/(\d+)/g;
    var value = String(text == null ? "" : text);
    var match;
    while ((match = re.exec(value)) !== null) ids.push(match[1]);
    return ids;
  }

  function selfStatusId(item) {
    var ids = statusIds(item && item.tweet_url);
    return ids.length ? ids[0] : null;
  }

  // Conservative nest-gap rule: empty nests alone is not a gap. The artefact
  // must also point at a status URL that is not its own status. Informational
  // only — the caller never fetches the missing quote.
  function hasNestGap(item) {
    if (!item) return false;
    if (Array.isArray(item.nests) && item.nests.length) return false;
    var self = selfStatusId(item);
    var candidates = [];
    var links = item.links || [];
    for (var i = 0; i < links.length; i++) {
      var raw = links[i];
      candidates.push(typeof raw === "string" ? raw : (raw && raw.url) || "");
    }
    candidates.push(item.tweet_text || "");
    for (var j = 0; j < candidates.length; j++) {
      var ids = statusIds(candidates[j]);
      for (var k = 0; k < ids.length; k++) {
        if (ids[k] !== self) return true;
      }
    }
    return false;
  }

  function el(doc, tag, className, text) {
    var node = doc.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function linkUrl(item) {
    if (typeof item === "string") return item;
    if (item && typeof item.url === "string") return item.url;
    return "";
  }

  function safeHttpUrl(url) {
    try {
      var u = new URL(String(url));
      return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
    } catch (_) {
      return null;
    }
  }

  function hostOf(url) {
    try {
      return new URL(url).hostname.replace(/^www\./, "");
    } catch (_) {
      return "";
    }
  }

  function cleanHandle(creator) {
    var id = String((creator && creator.id) || "").replace(/^@/, "");
    return id || "unknown";
  }

  function formatWhen(iso) {
    if (!iso) return "";
    var d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    return d.toLocaleDateString(undefined, {
      year: "numeric",
      month: "short",
      day: "numeric",
    });
  }

  function domainCounts(activity) {
    var counts = {};
    for (var i = 0; i < activity.length; i++) {
      var links = activity[i].tweet.links || [];
      for (var j = 0; j < links.length; j++) {
        var host = hostOf(linkUrl(links[j]));
        if (!host) continue;
        counts[host] = (counts[host] || 0) + 1;
      }
    }
    return Object.keys(counts)
      .map(function (host) {
        return { host: host, count: counts[host] };
      })
      .sort(function (a, b) {
        return b.count - a.count || a.host.localeCompare(b.host);
      })
      .slice(0, 12);
  }

  // Projects strip: read-only view over the list-scoped projects API. The
  // payload is the server join (github_repo rows only); this renderer never
  // fetches or resolves. An error payload is shown loud, not as an empty list.
  function renderProjectsStrip(doc, root, payload) {
    root.textContent = "";
    root.appendChild(el(doc, "h3", null, "Projects"));
    var data = payload || {};
    if (data.error) {
      var err = el(
        doc,
        "div",
        "error",
        "Could not load projects — " + String(data.error)
      );
      root.appendChild(err);
      return;
    }
    var projects = Array.isArray(data.projects) ? data.projects : [];
    if (!projects.length) {
      root.appendChild(
        el(doc, "div", "people-empty", "No resolved GitHub projects yet")
      );
      return;
    }
    var strip = el(doc, "div", "lists-projects");
    projects.forEach(function (project) {
      var name =
        project.full_name ||
        String(project.owner || "") + "/" + String(project.name || "");
      var href = safeHttpUrl(project.resolved_url);
      var chip = el(doc, href ? "a" : "span", "project-chip");
      if (href) {
        chip.href = href;
        chip.target = "_blank";
        chip.rel = "noopener";
      }
      chip.appendChild(el(doc, "span", "project-name", name));
      var sightings = Number(project.sightings) || 0;
      var authors = Number(project.author_count) || 0;
      chip.appendChild(
        el(
          doc,
          "span",
          "project-count",
          sightings +
            (sightings === 1 ? " post" : " posts") +
            " · " +
            authors +
            (authors === 1 ? " author" : " authors")
        )
      );
      strip.appendChild(chip);
    });
    root.appendChild(strip);
    var unresolved = Number(data.unresolved) || 0;
    if (unresolved > 0) {
      root.appendChild(
        el(
          doc,
          "div",
          "lists-projects-meta",
          unresolved + (unresolved === 1 ? " link" : " links") + " not resolved yet"
        )
      );
    }
  }

  function renderActivityFeed(doc, feed, activity, focusCreatorId) {
    feed.textContent = "";
    var scoped = focusCreatorId
      ? activity.filter(function (row) {
          return row.creator.id === focusCreatorId;
        })
      : activity;
    var domains = domainCounts(scoped);
    if (domains.length) {
      var strip = el(doc, "div", "lists-domains");
      domains.forEach(function (d) {
        var chip = el(doc, "span", "lists-domain");
        chip.appendChild(el(doc, "span", null, d.host));
        chip.appendChild(el(doc, "strong", null, String(d.count)));
        strip.appendChild(chip);
      });
      feed.appendChild(strip);
    }

    if (!scoped.length) {
      feed.appendChild(
        el(
          doc,
          "div",
          "people-empty",
          focusCreatorId
            ? "No recent captures for this author."
            : "No recent captures for this list yet."
        )
      );
      return;
    }
    for (var i = 0; i < scoped.length; i++) {
      var row = scoped[i];
      var item = el(doc, "div", "lists-feed-item");
      item.appendChild(el(doc, "div", "who", "@" + cleanHandle(row.creator)));
      item.appendChild(el(doc, "div", "when", formatWhen(row.when)));
      item.appendChild(el(doc, "p", "body", row.tweet.tweet_text || "(no text)"));
      if (hasNestGap(row.tweet)) {
        var gap = el(doc, "span", "nest-gap", "nest gap");
        gap.title =
          "This post points at another status, but no quoted post is stored.";
        item.appendChild(gap);
      }
      var href = safeHttpUrl(row.tweet.tweet_url);
      if (href) {
        var a = el(doc, "a", "tweet-link", "Open on X");
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener";
        item.appendChild(a);
      }
      var links = row.tweet.links || [];
      var child = null;
      for (var j = 0; j < links.length; j++) {
        var safe = safeHttpUrl(linkUrl(links[j]));
        if (!safe) continue;
        if (!child) child = el(doc, "ul", "child-list");
        var li = el(doc, "li");
        li.appendChild(el(doc, "span", "kind", "url"));
        var link = el(doc, "a", null, safe);
        link.href = safe;
        link.target = "_blank";
        link.rel = "noopener";
        li.appendChild(link);
        child.appendChild(li);
      }
      if (child) item.appendChild(child);
      feed.appendChild(item);
    }
  }

  return {
    statusIds: statusIds,
    selfStatusId: selfStatusId,
    hasNestGap: hasNestGap,
    renderProjectsStrip: renderProjectsStrip,
    renderActivityFeed: renderActivityFeed,
  };
});

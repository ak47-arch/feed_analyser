// Library dashboard — graph-format view of the labelled library (US3).
//
// Data flow: distil run writes capture/server/data/derived/distilled.jsonl →
// server projects it read-only into /api/viz/{summary,timeseries,composition}
// → this page draws four hand-rolled SVG graphs plus the domain share and the
// top-10 table. Vanilla DOM + SVG only: no frameworks, no chart libraries.
//
// Missing/empty stores and an offline server both render a clear state, never
// a blank page.

(() => {
  "use strict";

  // Same origin when served via the local proxy (:8003); direct loopback when
  // opened as the extension page (chrome-extension://…/dashboard.html).
  const SERVER_BASE =
    location.port === "8003" || location.port === "8002"
      ? ""
      : "http://127.0.0.1:8765";
  const content = document.getElementById("view-graphs");
  const peopleRoot = document.getElementById("view-people");
  const listsRoot = document.getElementById("view-lists");
  const meta = document.getElementById("meta");
  // Match index.db v_authors_by_repost tiers (repost_count thresholds).
  const TIER_TOP_MIN = 20;       // 1_top
  const TIER_FREQUENT_MIN = 5;   // 2_frequent
  const PEOPLE_FETCH_LIMIT = 200; // covers 1_top + 2_frequent (~132 today)
  const LIST_ACTIVITY_PER_AUTHOR = 8;
  const LIST_FEED_LIMIT = 40;

  if (!content || !peopleRoot || !listsRoot || !meta) {
    document.body.insertAdjacentHTML(
      "beforeend",
      '<div class="error">Dashboard markup is out of date — hard-refresh (Ctrl+Shift+R) or reload the unpacked extension.</div>'
    );
    throw new Error("dashboard: missing view-graphs / view-people / view-lists / meta");
  }

  const SVG_NS = "http://www.w3.org/2000/svg";
  const PALETTE = [
    "#1d9bf0", "#f59e0b", "#10b981", "#8b5cf6", "#ef4444", "#14b8a6",
    "#ec4899", "#6366f1", "#84cc16", "#f97316", "#0ea5e9", "#a855f7",
  ];
  const colors = {};
  let colorCount = 0;
  function colorFor(name) {
    if (!(name in colors)) colors[name] = PALETTE[colorCount++ % PALETTE.length];
    return colors[name];
  }

  // --- small DOM/SVG helpers ------------------------------------------------

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function humanise(value) {
    return String(value).replace(/_/g, "-");
  }

  function svgEl(tag, attrs) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const key in attrs || {}) node.setAttribute(key, attrs[key]);
    return node;
  }

  function svgText(x, y, text, anchor) {
    const node = svgEl("text", { x, y, "text-anchor": anchor || "start" });
    node.setAttribute("class", "axis");
    node.textContent = String(text);
    return node;
  }

  function hover(node, text) {
    const title = svgEl("title");
    title.textContent = text;
    node.appendChild(title);
    return node;
  }

  function panel(title, subtitle) {
    const box = el("section", "panel");
    box.appendChild(el("h2", null, title));
    if (subtitle) box.appendChild(el("div", "panel-sub", subtitle));
    return box;
  }

  function emptyNote(text) {
    return el("div", "empty-note", text);
  }

  function barRow(label, value, max, format) {
    const row = el("div", "bar-row");
    row.appendChild(el("div", "bar-label", label));
    const track = el("div", "bar-track");
    const fill = el("div", "bar-fill");
    fill.style.width = (max > 0 ? Math.round((value / max) * 100) : 0) + "%";
    track.appendChild(fill);
    row.appendChild(track);
    row.appendChild(el("div", "bar-value", typeof format === "function" ? format(value) : value));
    return row;
  }

  function legend(domains) {
    const box = el("div", "legend");
    for (const name of domains) {
      const item = el("span", "legend-item");
      const swatch = el("span", "swatch");
      swatch.style.background = colorFor(name);
      item.appendChild(swatch);
      item.appendChild(el("span", null, humanise(name)));
      box.appendChild(item);
    }
    return box;
  }

  function sortEntries(obj) {
    return Object.entries(obj || {}).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  }

  // --- the four graphs ------------------------------------------------------

  function renderRhythm(buckets) {
    const box = panel("Capture rhythm", "captures per week, stacked by domain");
    if (!buckets.length) {
      box.appendChild(emptyNote("No captures with a timestamp yet."));
      return box;
    }
    const totals = {};
    for (const b of buckets) {
      for (const [d, n] of Object.entries(b.domains)) totals[d] = (totals[d] || 0) + n;
    }
    const domains = sortEntries(totals).map(([d]) => d);

    const width = Math.max(560, buckets.length * 18 + 60);
    const height = 220;
    const padL = 36, padR = 8, padT = 10, padB = 26;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;
    const maxTotal = Math.max(1, ...buckets.map((b) => b.total));
    const colW = plotW / buckets.length;
    const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, width: "100%", height });

    for (let g = 0; g <= 4; g++) {
      const v = Math.round((maxTotal * g) / 4);
      const y = padT + plotH - (v / maxTotal) * plotH;
      svg.appendChild(svgEl("line", { x1: padL, y1: y, x2: width - padR, y2: y, class: "grid" }));
      svg.appendChild(svgText(padL - 4, y + 3, v, "end"));
    }

    const labelStep = Math.ceil(buckets.length / 8);
    buckets.forEach((bucket, i) => {
      const x = padL + i * colW;
      let cursor = padT + plotH;
      for (const domain of domains) {
        const n = bucket.domains[domain] || 0;
        if (!n) continue;
        const h = (n / maxTotal) * plotH;
        cursor -= h;
        const rect = svgEl("rect", {
          x: x + 1, y: cursor, width: Math.max(1, colW - 2), height: h,
          fill: colorFor(domain), rx: 1,
        });
        hover(rect, `${bucket.week_start} · ${humanise(domain)}: ${n}`);
        svg.appendChild(rect);
      }
      if (i % labelStep === 0) {
        svg.appendChild(svgText(x + colW / 2, height - 8, bucket.week_start.slice(5), "middle"));
      }
    });

    box.appendChild(svg);
    box.appendChild(legend(domains));
    return box;
  }

  function renderDomains(summary, composition) {
    const box = panel("Domain share", "click a domain to expand its sub-areas");
    const domains = sortEntries(summary.domains);
    if (!domains.length) {
      box.appendChild(emptyNote("No labelled domains yet."));
      return box;
    }
    const max = domains[0][1];
    const subareas = composition.subareas || {};
    for (const [name, count] of domains) {
      const row = el("div", "bar-row domain-row");
      row.appendChild(el("div", "bar-label", humanise(name)));
      const track = el("div", "bar-track");
      const fill = el("div", "bar-fill");
      fill.style.width = Math.round((count / max) * 100) + "%";
      fill.style.background = colorFor(name);
      track.appendChild(fill);
      row.appendChild(track);
      row.appendChild(el("div", "bar-value", count));
      row.addEventListener("click", () => {
        const open = detail.style.display === "block";
        detail.style.display = open ? "none" : "block";
      });

      const detail = el("div", "subarea-list");
      detail.style.display = "none";
      const subs = sortEntries(subareas[name]);
      if (subs.length) {
        const subMax = subs[0][1];
        for (const [subName, subCount] of subs) {
          detail.appendChild(barRow(humanise(subName), subCount, subMax));
        }
      } else {
        detail.appendChild(emptyNote("No sub-area labels for this domain."));
      }

      const block = el("div", "domain-block");
      block.appendChild(row);
      block.appendChild(detail);
      box.appendChild(block);
    }
    return box;
  }

  function renderHeatmap(matrix) {
    const box = panel("Domain × form", "what kinds of things live in each domain");
    const domains = sortEntries(
      Object.fromEntries(Object.entries(matrix).map(([d, row]) => [
        d, Object.values(row).reduce((a, b) => a + b, 0),
      ]))
    ).map(([d]) => d);
    if (!domains.length) {
      box.appendChild(emptyNote("No composed labels yet."));
      return box;
    }
    const formTotals = {};
    for (const row of Object.values(matrix)) {
      for (const [form, n] of Object.entries(row)) formTotals[form] = (formTotals[form] || 0) + n;
    }
    const forms = sortEntries(formTotals).map(([f]) => f);
    const max = Math.max(1, ...Object.values(matrix).flatMap((row) => Object.values(row)));

    const cell = 26, labelW = 120, headerH = 74;
    const width = labelW + forms.length * cell + 12;
    const height = headerH + domains.length * cell + 8;
    const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, width: "100%", height });

    forms.forEach((form, j) => {
      const x = labelW + j * cell + cell / 2;
      const node = svgText(x, headerH - 8, humanise(form));
      node.setAttribute("transform", `rotate(-60 ${x} ${headerH - 8})`);
      svg.appendChild(node);
    });
    domains.forEach((domain, i) => {
      const y = headerH + i * cell;
      svg.appendChild(svgText(labelW - 6, y + cell / 2 + 4, humanise(domain), "end"));
      forms.forEach((form, j) => {
        const n = (matrix[domain] || {})[form] || 0;
        const rect = svgEl("rect", {
          x: labelW + j * cell + 1, y: y + 1, width: cell - 2, height: cell - 2,
          rx: 3, fill: n ? "#1d9bf0" : "#eef2f6",
          "fill-opacity": n ? 0.15 + (0.85 * n) / max : 1,
        });
        hover(rect, `${humanise(domain)} · ${humanise(form)}: ${n}`);
        svg.appendChild(rect);
      });
    });
    box.appendChild(svg);
    return box;
  }

  function renderPulse(buckets) {
    const box = panel("Recent pulse", "captures in the last 30 days, per domain");
    const cutoff = new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10);
    const recent = buckets.filter((b) => b.week_start >= cutoff);
    const totals = {};
    for (const b of recent) {
      for (const [d, n] of Object.entries(b.domains)) totals[d] = (totals[d] || 0) + n;
    }
    const domains = sortEntries(totals).map(([d]) => d);
    if (!domains.length) {
      box.appendChild(emptyNote("No captures in the last 30 days."));
      return box;
    }
    for (const domain of domains) {
      const row = el("div", "pulse-row");
      row.appendChild(el("div", "bar-label", humanise(domain)));
      const values = recent.map((b) => b.domains[domain] || 0);
      const max = Math.max(1, ...values);
      const step = values.length > 1 ? 150 / (values.length - 1) : 0;
      const spark = svgEl("svg", { viewBox: "0 0 160 22", width: "160", height: "22" });
      values.forEach((value, i) => {
        const h = Math.max(2, (value / max) * 18);
        const w = Math.max(2, step * 0.6 || 5);
        const rect = svgEl("rect", {
          x: i * step, y: 20 - h, width: w, height: h, fill: colorFor(domain), rx: 1,
        });
        hover(rect, `${recent[i].week_start}: ${value}`);
        spark.appendChild(rect);
      });
      row.appendChild(spark);
      row.appendChild(el("div", "bar-value", totals[domain]));
      box.appendChild(row);
    }
    return box;
  }

  // --- top-10 table (kept, below the graphs) --------------------------------

  function safeHttpUrl(url) {
    try {
      const u = new URL(String(url));
      return u.protocol === "http:" || u.protocol === "https:" ? u.href : null;
    } catch (_) {
      return null;
    }
  }

  function renderTop(top) {
    if (!top.length) return null;
    const heading = el("h2", null, "Top by learning value");
    const table = el("table");
    const thead = el("thead");
    const headRow = el("tr");
    for (const label of ["#", "Post", "Author", "LV", "Domain"]) {
      headRow.appendChild(el("th", null, label));
    }
    thead.appendChild(headRow);
    table.appendChild(thead);
    const tbody = el("tbody");
    top.forEach((item, index) => {
      const tr = el("tr");
      tr.appendChild(el("td", null, index + 1));
      const postCell = el("td");
      const href = safeHttpUrl(item.url);
      if (href) {
        const a = el("a", null, item.url);
        a.href = href;
        a.target = "_blank";
        a.rel = "noopener";
        postCell.appendChild(a);
      } else {
        postCell.textContent = item.url || "";
      }
      tr.appendChild(postCell);
      tr.appendChild(el("td", null, item.author || ""));
      tr.appendChild(el("td", null,
        typeof item.learning_value === "number" ? item.learning_value.toFixed(2) : ""));
      tr.appendChild(el("td", null, item.domain != null ? humanise(item.domain) : ""));
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    const wrap = el("div");
    wrap.appendChild(heading);
    wrap.appendChild(table);
    return wrap;
  }

  // --- states + load --------------------------------------------------------

  function renderEmpty() {
    meta.textContent = "No labels yet.";
    const empty = el("div", "empty");
    empty.textContent =
      "The derived layer is empty. Run the distillation batch (distil run) to label the library, then reload this page.";
    content.appendChild(empty);
  }

  function renderError(message) {
    meta.textContent = "Server unavailable.";
    const error = el("div", "error");
    error.textContent = "Could not reach the capture server on 8765 — " + message;
    content.appendChild(error);
  }

  function render(summary, timeseries, composition) {
    const profile = summary.profile || {};
    const total = summary.total_labelled || 0;
    const buckets = timeseries.buckets || [];
    if (!total && !buckets.length) {
      renderEmpty();
      return;
    }
    meta.textContent =
      "Profile " + (profile.id || "unknown") + "@" + (profile.version != null ? profile.version : "?") +
      " · " + total + " labelled post(s) · " + buckets.length + " week(s)";

    const totalPanel = panel("Library", "labelled posts in the derived layer");
    totalPanel.appendChild(el("div", "stat", total));
    totalPanel.appendChild(el("div", "stat-label", "labelled posts"));

    const grid = el("div", "graph-grid");
    grid.appendChild(renderRhythm(buckets));
    grid.appendChild(renderDomains(summary, composition));
    grid.appendChild(renderHeatmap(composition.matrix || {}));
    grid.appendChild(renderPulse(buckets));

    content.appendChild(totalPanel);
    content.appendChild(grid);

    const top = renderTop(summary.top || []);
    if (top) content.appendChild(top);
  }

  async function fetchJSON(path) {
    const resp = await fetch(SERVER_BASE + path);
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    return resp.json();
  }

  async function apiJSON(method, path, body) {
    const resp = await fetch(SERVER_BASE + path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    let payload = null;
    try {
      payload = await resp.json();
    } catch (_) {}
    if (!resp.ok) {
      const msg =
        (payload && (payload.error || payload.detail)) || "HTTP " + resp.status;
      throw new Error(msg);
    }
    return payload;
  }

  // --- Top people: author → chrono tweets → urls / nests --------------------

  let peopleLists = [];
  let activeListFilter = null; // null = All
  let peopleUi = null; // { nav, main, filter, creators, select }

  function cleanHandle(creator) {
    const id = String((creator && creator.id) || "").replace(/^@/, "");
    return id || "unknown";
  }

  function cleanDisplay(creator) {
    const raw = String((creator && creator.display) || "");
    const first = raw.split("\n")[0].trim();
    if (first) return first;
    return "@" + cleanHandle(creator);
  }

  function listsForCreator(creatorId) {
    return peopleLists.filter(
      (l) => (l.creator_ids || []).indexOf(creatorId) !== -1
    );
  }

  function closeListsMenus() {
    document.querySelectorAll(".lists-menu").forEach((node) => node.remove());
  }

  function positionMenu(menu, anchor) {
    const r = anchor.getBoundingClientRect();
    menu.style.left =
      Math.max(4, Math.min(r.left, window.innerWidth - 240)) + "px";
    menu.style.top = r.bottom + 4 + "px";
  }

  async function loadPeopleLists() {
    const body = await apiJSON("GET", "/api/people-lists");
    peopleLists = (body && body.lists) || [];
  }

  function renderPeopleFilter(box) {
    box.textContent = "";
    const all = el("button", "list-chip" + (activeListFilter === null ? " active" : ""), "All");
    all.type = "button";
    all.addEventListener("click", () => {
      activeListFilter = null;
      if (peopleUi) renderPeopleNav(peopleUi);
    });
    box.appendChild(all);
    for (const list of peopleLists) {
      const btn = el(
        "button",
        "list-chip" + (activeListFilter === list.id ? " active" : ""),
        list.name + " (" + (list.creator_ids || []).length + ")"
      );
      btn.type = "button";
      btn.addEventListener("click", () => {
        activeListFilter = list.id;
        if (peopleUi) renderPeopleNav(peopleUi);
      });
      box.appendChild(btn);
    }
  }

  function renderMembershipChips(box, creatorId) {
    box.textContent = "";
    const memberships = listsForCreator(creatorId);
    if (!memberships.length) return;
    for (const list of memberships) {
      box.appendChild(el("span", "person-list-chip", list.name));
    }
  }

  function renderListsPicker(menu, creatorId) {
    menu.textContent = "";
    menu.appendChild(el("h4", null, "Add to lists"));
    if (!peopleLists.length) {
      menu.appendChild(el("div", "lists-empty", "No lists yet."));
    }
    for (const list of peopleLists) {
      const label = el("label");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = (list.creator_ids || []).indexOf(creatorId) !== -1;
      cb.addEventListener("change", () =>
        toggleMembership(creatorId, list.id, cb.checked, cb, menu)
      );
      label.appendChild(cb);
      label.appendChild(document.createTextNode(" " + list.name));
      menu.appendChild(label);
    }
    const createRow = el("div", "lists-create");
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "New list";
    input.autocomplete = "off";
    const createBtn = el("button", null, "Create");
    createBtn.type = "button";
    const doCreate = () => createListFromPicker(creatorId, input.value, menu);
    createBtn.addEventListener("click", doCreate);
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        doCreate();
      }
    });
    createRow.appendChild(input);
    createRow.appendChild(createBtn);
    menu.appendChild(createRow);
    const err = el("div", "lists-menu-error");
    err.style.display = "none";
    menu.appendChild(err);
  }

  function showPickerError(menu, msg) {
    const err = menu.querySelector(".lists-menu-error");
    if (!err) return;
    err.textContent = msg || "";
    err.style.display = msg ? "block" : "none";
  }

  async function toggleMembership(creatorId, listId, member, checkbox, menu) {
    try {
      showPickerError(menu, "");
      const updated = await apiJSON(
        "PUT",
        "/api/people-lists/" + encodeURIComponent(listId) + "/members",
        { creator_id: creatorId, member: !!member }
      );
      const idx = peopleLists.findIndex((l) => l.id === listId);
      if (idx !== -1) peopleLists[idx] = updated;
      if (peopleUi) {
        renderPeopleFilter(peopleUi.filter);
        refreshNavListMarks(peopleUi.nav);
        const chips = peopleUi.main.querySelector(".person-list-chips");
        if (chips) renderMembershipChips(chips, creatorId);
      }
    } catch (e) {
      checkbox.checked = !checkbox.checked;
      showPickerError(menu, String((e && e.message) || e));
    }
  }

  async function createListFromPicker(creatorId, rawName, menu) {
    const name = String(rawName || "").trim();
    try {
      showPickerError(menu, "");
      const created = await apiJSON("POST", "/api/people-lists", { name });
      const updated = await apiJSON(
        "PUT",
        "/api/people-lists/" + encodeURIComponent(created.id) + "/members",
        { creator_id: creatorId, member: true }
      );
      peopleLists.push(updated);
      renderListsPicker(menu, creatorId);
      if (peopleUi) {
        renderPeopleFilter(peopleUi.filter);
        refreshNavListMarks(peopleUi.nav);
        const chips = peopleUi.main.querySelector(".person-list-chips");
        if (chips) renderMembershipChips(chips, creatorId);
      }
    } catch (e) {
      showPickerError(menu, String((e && e.message) || e));
    }
  }

  function openListsPicker(creatorId, anchor) {
    closeListsMenus();
    const menu = el("div", "lists-menu");
    renderListsPicker(menu, creatorId);
    document.body.appendChild(menu);
    positionMenu(menu, anchor);
    menu.addEventListener("click", (e) => e.stopPropagation());
  }

  function refreshNavListMarks(nav) {
    nav.querySelectorAll("button[data-creator-id]").forEach((btn) => {
      const id = btn.getAttribute("data-creator-id");
      const n = listsForCreator(id).length;
      let mark = btn.querySelector(".list-mark");
      if (!n) {
        if (mark) mark.remove();
        return;
      }
      if (!mark) {
        mark = el("span", "list-mark");
        btn.appendChild(mark);
      }
      mark.textContent = String(n);
      mark.title = listsForCreator(id)
        .map((l) => l.name)
        .join(", ");
    });
  }

  function formatWhen(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
    return d.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
  }

  function linkUrl(item) {
    if (typeof item === "string") return item;
    if (item && typeof item.url === "string") return item.url;
    return "";
  }

  function renderTweetNode(tweet) {
    const li = el("li");
    const card = el("div", "tweet-card");
    card.appendChild(el("div", "when", formatWhen(tweet.captured_at || tweet.saved_at)));
    const body = el("p", "body", tweet.tweet_text || "(no text)");
    card.appendChild(body);
    const href = safeHttpUrl(tweet.tweet_url);
    if (href) {
      const a = el("a", "tweet-link", "Open on X");
      a.href = href;
      a.target = "_blank";
      a.rel = "noopener";
      card.appendChild(a);
    }

    const children = el("ul", "child-list");
    let childCount = 0;
    for (const raw of tweet.links || []) {
      const u = linkUrl(raw);
      const safe = safeHttpUrl(u);
      if (!safe) continue;
      const cli = el("li");
      cli.appendChild(el("span", "kind", "url"));
      const a = el("a", null, safe);
      a.href = safe;
      a.target = "_blank";
      a.rel = "noopener";
      cli.appendChild(a);
      children.appendChild(cli);
      childCount++;
    }
    for (const nest of tweet.nests || []) {
      const cli = el("li");
      cli.appendChild(el("span", "kind", "quote"));
      const nestHref = safeHttpUrl(nest.tweet_url);
      const label = (nest.author ? nest.author.split("\n")[0] + " — " : "") +
        (nest.tweet_text ? String(nest.tweet_text).replace(/\s+/g, " ").slice(0, 80) : nest.tweet_url || "embedded tweet");
      if (nestHref) {
        const a = el("a", null, label);
        a.href = nestHref;
        a.target = "_blank";
        a.rel = "noopener";
        cli.appendChild(a);
      } else {
        cli.appendChild(document.createTextNode(label));
      }
      children.appendChild(cli);
      childCount++;
    }
    if (childCount) card.appendChild(children);
    li.appendChild(card);
    return li;
  }

  function showPerson(main, creator, postsPayload) {
    main.textContent = "";
    const head = el("div", "person-head");
    const row = el("div", "person-head-row");
    const titles = el("div");
    titles.appendChild(el("h2", null, cleanDisplay(creator)));
    titles.appendChild(el("div", "meta",
      "@" + cleanHandle(creator) +
      " · " + (postsPayload.total != null ? postsPayload.total : (postsPayload.items || []).length) +
      " posts · oldest → newest"));
    row.appendChild(titles);
    const listsBtn = el("button", "lists-btn", "Lists");
    listsBtn.type = "button";
    listsBtn.addEventListener("click", (e) => {
      e.stopPropagation();
      openListsPicker(creator.id, listsBtn);
    });
    row.appendChild(listsBtn);
    head.appendChild(row);
    const chips = el("div", "person-list-chips");
    renderMembershipChips(chips, creator.id);
    head.appendChild(chips);
    main.appendChild(head);

    const items = (postsPayload.items || []).slice();
    // API is newest→oldest; flip for chronological reading
    items.reverse();
    if (!items.length) {
      main.appendChild(el("div", "people-empty", "No posts for this author."));
      return;
    }
    const tree = el("ul", "tree");
    for (const tweet of items) tree.appendChild(renderTweetNode(tweet));
    main.appendChild(tree);
  }

  function partitionPeopleTiers(creators) {
    const top = [];
    const frequent = [];
    for (const creator of creators) {
      const n = creator.count != null ? Number(creator.count) : 0;
      if (n >= TIER_TOP_MIN) top.push(creator);
      else if (n >= TIER_FREQUENT_MIN) frequent.push(creator);
    }
    return { top, frequent };
  }

  function renderPeopleNav(ui) {
    const { nav, main, creators } = ui;
    renderPeopleFilter(ui.filter);
    nav.textContent = "";

    let visible = creators;
    if (activeListFilter) {
      const list = peopleLists.find((l) => l.id === activeListFilter);
      const ids = new Set((list && list.creator_ids) || []);
      visible = creators.filter((c) => ids.has(c.id));
    }

    const tiers = partitionPeopleTiers(visible);
    const sections = [
      {
        key: "1_top",
        label: "Top",
        hint: "≥" + TIER_TOP_MIN + " posts",
        items: tiers.top,
      },
      {
        key: "2_frequent",
        label: "Frequent",
        hint: TIER_FREQUENT_MIN + "–" + (TIER_TOP_MIN - 1) + " posts",
        items: tiers.frequent,
      },
    ];

    let activeBtn = null;
    async function select(creator, btn) {
      if (activeBtn) activeBtn.removeAttribute("aria-current");
      activeBtn = btn;
      btn.setAttribute("aria-current", "true");
      main.textContent = "";
      main.appendChild(
        el("div", "people-loading", "Loading @" + cleanHandle(creator) + "…")
      );
      try {
        const posts = await fetchJSON(
          "/api/creators/" + encodeURIComponent(creator.id) + "/posts?limit=500"
        );
        showPerson(main, creator, posts);
      } catch (e) {
        main.textContent = "";
        const err = el("div", "error");
        err.textContent =
          "Could not load posts — " + String((e && e.message) || e);
        main.appendChild(err);
      }
    }
    ui.select = select;

    function appendCreatorButton(creator, autoSelect) {
      const btn = el("button");
      btn.type = "button";
      btn.setAttribute("data-creator-id", creator.id);
      const handle = el("span", "handle", "@" + cleanHandle(creator));
      const count = el(
        "span",
        "count",
        String(creator.count != null ? creator.count : "")
      );
      btn.appendChild(handle);
      btn.appendChild(count);
      const n = listsForCreator(creator.id).length;
      if (n) {
        const mark = el("span", "list-mark", String(n));
        mark.title = listsForCreator(creator.id)
          .map((l) => l.name)
          .join(", ");
        btn.appendChild(mark);
      }
      btn.addEventListener("click", () => select(creator, btn));
      nav.appendChild(btn);
      if (autoSelect) select(creator, btn);
    }

    let first = true;
    for (const section of sections) {
      if (!section.items.length) continue;
      const head = el("div", "people-tier");
      head.appendChild(el("span", "people-tier-label", section.label));
      head.appendChild(
        el(
          "span",
          "people-tier-meta",
          section.items.length + " · " + section.hint
        )
      );
      nav.appendChild(head);
      section.items.forEach((creator) => {
        appendCreatorButton(creator, first);
        first = false;
      });
    }

    if (first) {
      main.textContent = "";
      main.appendChild(
        el(
          "div",
          "people-empty",
          activeListFilter
            ? "No authors from this list in the top or frequent tiers."
            : "No authors in the top or frequent tiers."
        )
      );
    }
  }

  async function loadPeople() {
    peopleRoot.textContent = "";
    closeListsMenus();
    const filter = el("div", "people-filter");
    const layout = el("div", "people-layout");
    const nav = el("nav", "people-nav");
    nav.setAttribute("aria-label", "Authors by tier");
    const main = el("div", "people-main");
    main.appendChild(el("div", "people-loading", "Loading authors…"));
    peopleRoot.appendChild(filter);
    layout.appendChild(nav);
    layout.appendChild(main);
    peopleRoot.appendChild(layout);

    try {
      await loadPeopleLists();
      const data = await fetchJSON(
        "/api/creators?sort=count&limit=" + PEOPLE_FETCH_LIMIT
      );
      const creators = data.creators || [];
      peopleUi = { nav, main, filter, creators, select: null };
      if (!creators.length) {
        filter.textContent = "";
        main.textContent = "";
        main.appendChild(
          el("div", "people-empty", "No creators in the library yet.")
        );
        return;
      }
      renderPeopleNav(peopleUi);
    } catch (e) {
      peopleRoot.textContent = "";
      const err = el("div", "error");
      err.textContent =
        "Could not load creators — " + String((e && e.message) || e);
      peopleRoot.appendChild(err);
    }
  }

  // --- Lists: watch surface for curated people groups ---------------------

  function postWhen(tweet) {
    return tweet.captured_at || tweet.saved_at || tweet.updated_at || "";
  }

  function compareIsoDesc(a, b) {
    return String(b || "").localeCompare(String(a || ""));
  }

  async function fetchListCreators(listId) {
    const data = await fetchJSON(
      "/api/creators?list_id=" +
        encodeURIComponent(listId) +
        "&sort=count&limit=200"
    );
    return data.creators || [];
  }

  async function fetchListActivity(creators, perAuthor, maxItems) {
    const packs = await Promise.all(
      creators.map(async (creator) => {
        const posts = await fetchJSON(
          "/api/creators/" +
            encodeURIComponent(creator.id) +
            "/posts?limit=" +
            (perAuthor || LIST_ACTIVITY_PER_AUTHOR)
        );
        return (posts.items || []).map((tweet) => ({
          creator,
          tweet,
          when: postWhen(tweet),
        }));
      })
    );
    const flat = packs.flat();
    flat.sort((a, b) => compareIsoDesc(a.when, b.when));
    const cap = maxItems == null ? LIST_FEED_LIMIT : maxItems;
    return cap > 0 ? flat.slice(0, cap) : flat;
  }

  // The roster comes from sidecar membership, not from the creators response,
  // so a member with no library record stays visible with zero posts.
  function mergeRosterMembers(list, creators) {
    const byId = {};
    for (const creator of creators) byId[creator.id] = creator;
    return (list.creator_ids || []).map(
      (id) => byId[id] || { id, display: id, count: 0, last_seen: null }
    );
  }

  function uniqueActivity(activity) {
    const seen = new Set();
    return activity.filter((row) => {
      const key = row.tweet.tweet_url || row.tweet.id || row.when;
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    });
  }

  function renderListIndex(lists, summaries) {
    listsRoot.textContent = "";
    if (!lists.length) {
      listsRoot.appendChild(
        el("div", "people-empty", "No lists yet. Add people to lists from Top people.")
      );
      return;
    }
    const grid = el("div", "lists-index");
    for (const list of lists) {
      const summary = summaries[list.id] || {
        creators: [],
        posts: 0,
        lastSeen: "",
      };
      const card = el("button", "list-card");
      card.type = "button";
      card.appendChild(el("h3", null, list.name));
      card.appendChild(
        el(
          "div",
          "meta",
          summary.creators.length +
            " in library · open to watch what they share"
        )
      );
      const stats = el("div", "stat-row");
      const s1 = el("div");
      s1.appendChild(el("div", "stat", String(summary.creators.length)));
      s1.appendChild(el("div", "stat-label", "in library"));
      const s2 = el("div");
      s2.appendChild(el("div", "stat", String(summary.posts)));
      s2.appendChild(el("div", "stat-label", "posts"));
      const s3 = el("div");
      s3.appendChild(
        el("div", "stat", summary.lastSeen ? formatWhen(summary.lastSeen) : "—")
      );
      s3.appendChild(el("div", "stat-label", "last seen"));
      stats.appendChild(s1);
      stats.appendChild(s2);
      stats.appendChild(s3);
      card.appendChild(stats);
      const faces = el("div", "faces");
      summary.creators.slice(0, 8).forEach((c) => {
        faces.appendChild(el("span", "face", "@" + cleanHandle(c)));
      });
      if (summary.creators.length > 8) {
        faces.appendChild(
          el("span", "face", "+" + (summary.creators.length - 8))
        );
      }
      card.appendChild(faces);
      card.addEventListener("click", () => showListDetail(list, summary.creators));
      grid.appendChild(card);
    }
    listsRoot.appendChild(grid);
  }

  async function showListDetail(list, creatorsHint) {
    listsRoot.textContent = "";
    const head = el("div", "lists-detail-head");
    const titles = el("div");
    titles.appendChild(el("h2", null, list.name));
    titles.appendChild(
      el(
        "div",
        "meta",
        (list.creator_ids || []).length +
          " people · recent shares from your library"
      )
    );
    head.appendChild(titles);
    const back = el("button", "lists-back", "All lists");
    back.type = "button";
    back.addEventListener("click", () => loadLists());
    head.appendChild(back);
    listsRoot.appendChild(head);

    const projectsBox = el("div", "lists-projects-box");
    projectsBox.appendChild(el("div", "people-loading", "Loading projects…"));
    listsRoot.appendChild(projectsBox);

    const layout = el("div", "lists-layout");
    const roster = el("nav", "lists-roster");
    roster.setAttribute("aria-label", list.name + " members");
    const feed = el("div", "lists-feed");
    feed.appendChild(el("div", "people-loading", "Loading list activity…"));
    layout.appendChild(roster);
    layout.appendChild(feed);
    listsRoot.appendChild(layout);

    try {
      const projectsRequest = fetchJSON(
        "/api/people-lists/" +
          encodeURIComponent(list.id) +
          "/projects"
      ).then(
        (payload) =>
          CaptureListWatch.renderProjectsStrip(
            document,
            projectsBox,
            payload
          ),
        (e) =>
          CaptureListWatch.renderProjectsStrip(document, projectsBox, {
            error: String((e && e.message) || e),
          })
      );
      const creators =
        creatorsHint && creatorsHint.length
          ? creatorsHint
          : await fetchListCreators(list.id);
      const rosterMembers = mergeRosterMembers(list, creators);
      const activity = await fetchListActivity(creators);
      const totalPosts = creators.reduce(
        (sum, creator) => sum + (Number(creator.count) || 0),
        0
      );

      roster.textContent = "";
      let activeBtn = null;
      function selectMember(creatorId, btn) {
        if (activeBtn) activeBtn.removeAttribute("aria-current");
        activeBtn = btn;
        if (btn) btn.setAttribute("aria-current", "true");
        CaptureListWatch.renderActivityFeed(document, feed, activity, creatorId);
      }

      const allBtn = el("button");
      allBtn.type = "button";
      allBtn.appendChild(el("span", "handle", "Everyone"));
      allBtn.appendChild(el("span", "count", String(totalPosts)));
      allBtn.addEventListener("click", () => selectMember(null, allBtn));
      roster.appendChild(allBtn);

      rosterMembers.forEach((creator) => {
        const btn = el("button");
        btn.type = "button";
        btn.appendChild(el("span", "handle", "@" + cleanHandle(creator)));
        btn.appendChild(
          el(
            "span",
            "count",
            String(creator.count != null ? creator.count : 0)
          )
        );
        btn.addEventListener("click", () => selectMember(creator.id, btn));
        roster.appendChild(btn);
      });

      await projectsRequest;
      selectMember(null, allBtn);
    } catch (e) {
      feed.textContent = "";
      const err = el("div", "error");
      err.textContent =
        "Could not load list — " + String((e && e.message) || e);
      feed.appendChild(err);
    }
  }

  async function loadLists() {
    listsRoot.textContent = "";
    listsRoot.appendChild(el("div", "people-loading", "Loading lists…"));
    try {
      await loadPeopleLists();
      const lists = peopleLists.slice().sort((a, b) =>
        String(a.name).localeCompare(String(b.name))
      );
      const summaries = {};
      await Promise.all(
        lists.map(async (list) => {
          const creators = await fetchListCreators(list.id);
          const activity = uniqueActivity(
            await fetchListActivity(creators, 500, 0)
          );
          summaries[list.id] = {
            creators,
            posts: activity.length,
            lastSeen: activity.length ? activity[0].when : "",
          };
        })
      );
      renderListIndex(lists, summaries);
    } catch (e) {
      listsRoot.textContent = "";
      const err = el("div", "error");
      err.textContent =
        "Could not load lists — " + String((e && e.message) || e);
      listsRoot.appendChild(err);
    }
  }

  function setTab(which) {
    const tabs = ["graphs", "people", "lists"];
    tabs.forEach((name) => {
      const tab = document.getElementById("tab-" + name);
      if (tab) tab.setAttribute("aria-selected", which === name ? "true" : "false");
    });
    content.classList.toggle("is-active", which === "graphs");
    peopleRoot.classList.toggle("is-active", which === "people");
    listsRoot.classList.toggle("is-active", which === "lists");
    if (which === "people" && !peopleRoot.dataset.loaded) {
      peopleRoot.dataset.loaded = "1";
      loadPeople();
    }
    // Always refresh Lists so roster edits from Top people show up.
    if (which === "lists") loadLists();
  }

  document.getElementById("tab-graphs").addEventListener("click", () => setTab("graphs"));
  document.getElementById("tab-people").addEventListener("click", () => setTab("people"));
  document.getElementById("tab-lists").addEventListener("click", () => setTab("lists"));
  document.addEventListener("click", (e) => {
    if (e.target && e.target.closest && e.target.closest(".lists-menu")) return;
    if (e.target && e.target.closest && e.target.closest(".lists-btn")) return;
    closeListsMenus();
  });

  async function load() {
    meta.textContent = "Loading…";
    content.textContent = "";
    try {
      const [summary, timeseries, composition] = await Promise.all([
        fetchJSON("/api/viz/summary"),
        fetchJSON("/api/viz/timeseries"),
        fetchJSON("/api/viz/composition"),
      ]);
      render(summary, timeseries, composition);
    } catch (e) {
      renderError(String((e && e.message) || e));
    }
  }

  load();
})();

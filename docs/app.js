(() => {
  "use strict";

  const DATA_URL = "./data/active_jobs.json";
  const SAVED_KEY = "stm_jobs_saved_urls_v1";
  const REPO_KEY = "stm_jobs_github_repo_v1";

  const state = {
    payload: null,
    jobs: [],
    cardMap: new Map(),
    saved: new Set(),
    filters: {
      q: "",
      track: "all",
      side: "all",
      company: "all",
      location: "all",
      minScore: 0,
      sort: "score",
    },
  };

  const els = {
    lastUpdated: document.getElementById("last-updated"),
    statTotal: document.getElementById("stat-total"),
    statJmPm: document.getElementById("stat-jm-pm"),
    statPeerReview: document.getElementById("stat-peer-review"),
    statPublishers: document.getElementById("stat-publishers"),
    statVendors: document.getElementById("stat-vendors"),
    statSaved: document.getElementById("stat-saved"),
    search: document.getElementById("search-input"),
    track: document.getElementById("filter-track"),
    side: document.getElementById("filter-side"),
    company: document.getElementById("filter-company"),
    location: document.getElementById("filter-location"),
    score: document.getElementById("filter-score"),
    scoreOut: document.getElementById("score-output"),
    sort: document.getElementById("sort-select"),
    reset: document.getElementById("btn-reset"),
    emptyReset: document.getElementById("btn-empty-reset"),
    grid: document.getElementById("jobs-grid"),
    count: document.getElementById("results-count"),
    reorderStatus: document.getElementById("reorder-status"),
    emptyState: document.getElementById("empty-state"),
    errorState: document.getElementById("error-state"),
    errorMessage: document.getElementById("error-message"),
    btnAlerts: document.getElementById("btn-alerts"),
    dialogAlerts: document.getElementById("dialog-alerts"),
    pushEnvStatus: document.getElementById("push-env-status"),
    vapidPublicKey: document.getElementById("vapid-public-key"),
    btnSubscribePush: document.getElementById("btn-subscribe-push"),
    pushResultMsg: document.getElementById("push-result-msg"),
    pushSubWrap: document.getElementById("push-sub-wrap"),
    pushSubJson: document.getElementById("push-sub-json"),
    btnCopySub: document.getElementById("btn-copy-sub"),
    btnPortals: document.getElementById("btn-portals"),
    dialogPortals: document.getElementById("dialog-portals"),
    portalsDialogTitle: document.getElementById("portals-dialog-title"),
    portalsList: document.getElementById("portals-list"),
    manualCheckBar: document.getElementById("manual-check-bar"),
    manualCheckSummary: document.getElementById("manual-check-summary"),
    manualCheckLinks: document.getElementById("manual-check-links"),
    btnRefresh: document.getElementById("btn-refresh"),
    dialogRefresh: document.getElementById("dialog-refresh"),
    repoSlug: document.getElementById("repo-slug"),
    actionsLink: document.getElementById("actions-link"),
    btnReloadFeed: document.getElementById("btn-reload-feed"),
  };

  function loadSaved() {
    try {
      const raw = localStorage.getItem(SAVED_KEY);
      if (!raw) return;
      const arr = JSON.parse(raw);
      if (Array.isArray(arr)) {
        state.saved = new Set(arr.filter((v) => typeof v === "string"));
      }
    } catch {
      state.saved = new Set();
    }
  }

  function persistSaved() {
    try {
      localStorage.setItem(SAVED_KEY, JSON.stringify([...state.saved]));
    } catch {
      // Storage unavailable (private mode); ignore safely.
    }
    els.statSaved.textContent = String(state.saved.size);
  }

  function safeHttpUrl(url) {
    if (!url || typeof url !== "string") return "";
    try {
      const parsed = new URL(url, window.location.href);
      if (parsed.protocol === "https:" || parsed.protocol === "http:") {
        return parsed.href;
      }
    } catch {
      return "";
    }
    return "";
  }

  function makeEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function formatTimestamp(iso) {
    if (!iso) return "Unknown";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return iso;
    const fmt = new Intl.DateTimeFormat(undefined, {
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
    });
    const diffMins = Math.max(0, Math.round((Date.now() - dt.getTime()) / 60000));
    const rel =
      diffMins < 2 ? "just now" :
      diffMins < 60 ? `${diffMins}m ago` :
      diffMins < 1440 ? `${Math.round(diffMins / 60)}h ago` :
      `${Math.round(diffMins / 1440)}d ago`;
    return `${fmt.format(dt)} (${rel})`;
  }

  function inferRepoSlug() {
    const savedRepo = (() => {
      try { return localStorage.getItem(REPO_KEY) || ""; } catch { return ""; }
    })();
    if (savedRepo) return savedRepo;

    const host = window.location.hostname;
    const parts = window.location.pathname.split("/").filter(Boolean);
    if (host.endsWith(".github.io")) {
      const owner = host.replace(".github.io", "");
      const repo = parts[0] || "stm-job-intelligence";
      return `${owner}/${repo}`;
    }
    return "JeevanSurya-S/stm-job-intelligence";
  }

  function updateActionsHref() {
    const raw = (els.repoSlug.value || "").trim().replace(/^https?:\/\/github\.com\//, "").replace(/\/+$/, "");
    const valid = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/.test(raw);
    if (valid) {
      try { localStorage.setItem(REPO_KEY, raw); } catch {}
      els.actionsLink.href = `https://github.com/${raw}/actions/workflows/scrape_jobs.yml`;
    } else {
      els.actionsLink.href = "https://github.com";
    }
  }

  function jobId(job) {
    return `${job.company}|${job.title}|${job.location}|${job.apply_url}`;
  }

  function formatShortDate(iso) {
    if (!iso) return "";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return "";
    return new Intl.DateTimeFormat(undefined, { day: "2-digit", month: "short" }).format(dt);
  }

  function buildJobCard(job) {
    const id = jobId(job);
    const article = makeEl("article", "job-card");
    article.dataset.jobId = id;
    if (job.stale) article.dataset.stale = "true";

    // Header
    const header = makeEl("header", "card-header");
    const titleGroup = makeEl("div", "card-title-group");

    const badges = makeEl("div", "badges-row");
    const sideBadge = makeEl(
      "span",
      job.side === "Client Publisher" ? "badge badge-publisher" : "badge badge-vendor",
      job.side === "Client Publisher" ? "Tier 1 · Publisher" : "Tier 2 · Vendor"
    );
    badges.append(sideBadge);
    const trackKey = (job.track || "jm_pm") === "peer_review" ? "peer_review" : "jm_pm";
    const trackBadge = makeEl(
      "span",
      trackKey === "peer_review" ? "badge badge-track-pr" : "badge badge-track-jm",
      trackKey === "peer_review" ? "Peer Review" : "JM & PM"
    );
    trackBadge.title = job.track_label || (trackKey === "peer_review" ? "Peer Review & Editorial Office" : "JM & Publishing PM");
    badges.append(trackBadge);
    if (job.work_mode && job.work_mode !== "Unspecified" && job.work_mode !== "Onsite/Unspecified") {
      badges.append(makeEl("span", "badge badge-mode", job.work_mode));
    }
    if (job.stale) {
      const shortDate = formatShortDate(job.last_successful_fetch);
      const cachedBadge = makeEl(
        "span",
        "badge badge-cached",
        shortDate ? `Cached · ${shortDate}` : "Cached"
      );
      cachedBadge.title = job.last_successful_fetch
        ? `Preserved from last successful fetch (${job.last_successful_fetch})`
        : "Preserved from prior snapshot while portal was rate-limited";
      badges.append(cachedBadge);
    }
    titleGroup.append(badges);

    const h3 = makeEl("h3");
    const href = safeHttpUrl(job.apply_url);
    if (href) {
      const a = makeEl("a", "", job.title);
      a.href = href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      h3.append(a);
    } else {
      h3.textContent = job.title;
    }
    titleGroup.append(h3);
    titleGroup.append(makeEl("p", "company-line", job.company));

    const score = Number(job.match_score || 0);
    const scoreBox = makeEl(
      "div",
      score >= 65 ? "score-box" : score >= 45 ? "score-box score-mid" : "score-box score-low"
    );
    scoreBox.append(makeEl("span", "score-value", `${score}%`));
    scoreBox.append(makeEl("span", "score-label", "Match"));

    header.append(titleGroup, scoreBox);

    // Meta line
    const meta = makeEl("div", "card-meta");
    meta.append(makeEl("span", "", `Location: ${job.city_bucket || job.location || "India"}`));
    meta.append(makeEl("span", "", `Posted: ${job.posted_age || "Live"}`));

    // Summary
    const summary = makeEl("p", "card-summary", job.summary || "Click Direct Apply to inspect full job posting.");

    // Expandable Keyword Match Breakdown
    const details = makeEl("details", "kw-details");
    const matched = Array.isArray(job.top_matched_keywords) ? job.top_matched_keywords : [];
    const missing = Array.isArray(job.missing_keywords) ? job.missing_keywords : [];
    details.append(
      makeEl(
        "summary",
        "",
        `Keywords: ${matched.length} matched · ${missing.length} gaps`
      )
    );

    if (matched.length > 0) {
      const gHit = makeEl("div", "kw-group");
      gHit.append(makeEl("p", "kw-group-label", "Matched from your profile"));
      const ul = makeEl("ul", "chip-list");
      ul.setAttribute("role", "list");
      for (const kw of matched) {
        ul.append(makeEl("li", "chip chip-hit", kw));
      }
      gHit.append(ul);
      details.append(gHit);
    }

    if (missing.length > 0) {
      const gMiss = makeEl("div", "kw-group");
      gMiss.append(makeEl("p", "kw-group-label", "Gap keywords in this JD"));
      const ul = makeEl("ul", "chip-list");
      ul.setAttribute("role", "list");
      for (const kw of missing) {
        ul.append(makeEl("li", "chip chip-miss", kw));
      }
      gMiss.append(ul);
      details.append(gMiss);
    }

    // Footer actions
    const footer = makeEl("footer", "card-footer");
    if (href) {
      const applyBtn = makeEl("a", "btn btn-primary", "Direct Apply");
      applyBtn.href = href;
      applyBtn.target = "_blank";
      applyBtn.rel = "noopener noreferrer";
      const hidden = makeEl("span", "visually-hidden", ` for ${job.title} at ${job.company}`);
      applyBtn.append(hidden);
      footer.append(applyBtn);
    }

    const saveBtn = makeEl("button", "btn btn-ghost btn-save", state.saved.has(id) ? "Saved" : "Save");
    saveBtn.type = "button";
    saveBtn.setAttribute("aria-pressed", state.saved.has(id) ? "true" : "false");
    saveBtn.setAttribute("aria-label", `${state.saved.has(id) ? "Remove bookmark for" : "Save"} ${job.title} at ${job.company}`);
    saveBtn.addEventListener("click", () => {
      if (state.saved.has(id)) {
        state.saved.delete(id);
        saveBtn.textContent = "Save";
        saveBtn.setAttribute("aria-pressed", "false");
        saveBtn.setAttribute("aria-label", `Save ${job.title} at ${job.company}`);
      } else {
        state.saved.add(id);
        saveBtn.textContent = "Saved";
        saveBtn.setAttribute("aria-pressed", "true");
        saveBtn.setAttribute("aria-label", `Remove bookmark for ${job.title} at ${job.company}`);
      }
      persistSaved();
      if (state.filters.side === "saved") applyFiltersAndSort(false);
    });
    footer.append(saveBtn);

    article.append(header, meta, summary, details, footer);
    return article;
  }

  function populateSelectOptions(selectEl, values, allLabel) {
    const current = selectEl.value;
    selectEl.replaceChildren();
    const allOpt = document.createElement("option");
    allOpt.value = "all";
    allOpt.textContent = allLabel;
    selectEl.append(allOpt);
    for (const val of values) {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = val;
      selectEl.append(opt);
    }
    if ([...selectEl.options].some((o) => o.value === current)) {
      selectEl.value = current;
    }
  }

  function reorderNodes(container, orderedNodes) {
    const canMoveBefore = Object.hasOwn(Element.prototype, "moveBefore");
    for (const node of orderedNodes) {
      if (canMoveBefore && node.isConnected && node.parentElement === container) {
        container.moveBefore(node, null);
      } else {
        container.append(node);
      }
    }
  }

  function matchesFilter(job) {
    const f = state.filters;
    const id = jobId(job);

    if (f.track !== "all" && (job.track || "jm_pm") !== f.track) return false;

    if (f.side === "saved") {
      if (!state.saved.has(id)) return false;
    } else if (f.side !== "all" && job.side !== f.side) {
      return false;
    }

    if (f.company !== "all" && job.company !== f.company) return false;

    if (f.location !== "all") {
      const locBlob = `${job.city_bucket || ""} ${job.location || ""} ${job.work_mode || ""}`.toLowerCase();
      if (!locBlob.includes(f.location.toLowerCase())) return false;
    }

    if (Number(job.match_score || 0) < Number(f.minScore || 0)) return false;

    if (f.q) {
      const haystack = [
        job.title,
        job.company,
        job.track_label,
        job.location,
        job.city_bucket,
        job.work_mode,
        job.summary,
        ...(job.top_matched_keywords || []),
        ...(job.missing_keywords || []),
      ].join(" ").toLowerCase();
      const tokens = f.q.toLowerCase().split(/\s+/).filter(Boolean);
      for (const tok of tokens) {
        if (!haystack.includes(tok)) return false;
      }
    }
    return true;
  }

  function sortJobs(list) {
    const mode = state.filters.sort;
    return [...list].sort((a, b) => {
      if (mode === "newest") {
        const ageA = a.age_days ?? 9999;
        const ageB = b.age_days ?? 9999;
        if (ageA !== ageB) return ageA - ageB;
        return (b.match_score || 0) - (a.match_score || 0);
      }
      if (mode === "company") {
        const cmp = String(a.company || "").localeCompare(String(b.company || ""));
        if (cmp !== 0) return cmp;
        return (b.match_score || 0) - (a.match_score || 0);
      }
      // Default: highest match score
      if ((b.match_score || 0) !== (a.match_score || 0)) {
        return (b.match_score || 0) - (a.match_score || 0);
      }
      return (a.age_days ?? 9999) - (b.age_days ?? 9999);
    });
  }

  function applyFiltersAndSort(announceSort = false) {
    const filtered = sortJobs(state.jobs.filter(matchesFilter));
    const orderedNodes = [];
    const activeIds = new Set();

    for (const job of filtered) {
      const id = jobId(job);
      activeIds.add(id);
      let card = state.cardMap.get(id);
      if (!card) {
        card = buildJobCard(job);
        state.cardMap.set(id, card);
      }
      card.hidden = false;
      orderedNodes.push(card);
    }

    for (const [id, card] of state.cardMap.entries()) {
      if (!activeIds.has(id)) {
        card.hidden = true;
      }
    }

    const update = () => {
      reorderNodes(els.grid, orderedNodes);
      // Ensure hidden nodes stay detached or hidden cleanly at end
      for (const [id, card] of state.cardMap.entries()) {
        if (!activeIds.has(id) && card.parentElement === els.grid) {
          card.remove();
        }
      }
    };

    const skipTransition = orderedNodes.length > 200;
    if (!skipTransition && announceSort && els.grid.startViewTransition) {
      els.grid.startViewTransition(update);
    } else if (!skipTransition && announceSort && document.startViewTransition) {
      document.startViewTransition(update);
    } else {
      update();
    }

    els.emptyState.hidden = filtered.length !== 0;
    const msg = `${filtered.length} of ${state.jobs.length} active roles`;
    els.count.textContent = msg;
    if (announceSort) {
      const sortLabel = els.sort.options[els.sort.selectedIndex]?.textContent || state.filters.sort;
      els.reorderStatus.textContent = `Sorted by ${sortLabel}, ${filtered.length} items shown`;
    }
  }

  const MANUAL_CHECK_STATUSES = new Set([
    "blocked",
    "http_429",
    "no_public_feed",
    "error",
    "timeout",
    "partial",
  ]);

  function portalHref(ps) {
    return safeHttpUrl(ps.careers_url || ps.portal_url || "");
  }

  function renderManualCheckBar(statuses) {
    const manual = (statuses || []).filter((ps) => {
      const st = String(ps.status || "").toLowerCase();
      return MANUAL_CHECK_STATUSES.has(st) && Boolean(portalHref(ps));
    });
    els.manualCheckLinks.replaceChildren();
    if (manual.length === 0) {
      els.manualCheckBar.hidden = true;
      return;
    }
    const blockedCount = manual.filter((p) => ["blocked", "http_429", "partial", "error", "timeout"].includes(String(p.status || "").toLowerCase())).length;
    els.manualCheckSummary.textContent = `${manual.length} portal${manual.length === 1 ? "" : "s"} need manual check (${blockedCount} rate-limited/blocked) — tap to open directly`;
    for (const ps of manual) {
      const st = String(ps.status || "").toLowerCase();
      const li = makeEl("li");
      const a = makeEl(
        "a",
        st === "no_public_feed" ? "manual-chip" : "manual-chip manual-chip-alert",
        `${ps.company} ↗`
      );
      a.href = portalHref(ps);
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.title = `${ps.company} (${st.replace(/_/g, " ")}) — open official careers page`;
      li.append(a);
      els.manualCheckLinks.append(li);
    }
    els.manualCheckBar.hidden = false;
  }

  function renderPortalsDialog(statuses) {
    const list = statuses || [];
    if (els.portalsDialogTitle) {
      els.portalsDialogTitle.textContent = `Career Portal Health (${list.length} Targets)`;
    }
    els.portalsList.replaceChildren();
    for (const ps of list) {
      const row = makeEl("div", "portal-row");
      const left = makeEl("div");
      left.append(makeEl("p", "portal-name", ps.company));
      const parts = [
        ps.side,
        ps.adapter,
        `raw: ${ps.raw_listings ?? 0}`,
        `matched: ${ps.live_matches ?? 0}`,
      ];
      if (ps.preserved_stale_count) {
        parts.push(`cached: ${ps.preserved_stale_count}`);
      }
      if (ps.last_successful_fetch) {
        parts.push(`last ok: ${formatShortDate(ps.last_successful_fetch)}`);
      }
      left.append(makeEl("p", "subtitle", parts.join(" · ")));

      const st = String(ps.status || "unknown").toLowerCase();
      const needsManual = MANUAL_CHECK_STATUSES.has(st);
      const badgeLabel = ps.fallback_used
        ? `${st.replace(/_/g, " ").toUpperCase()} · CACHED`
        : st.replace(/_/g, " ").toUpperCase();
      const statusBadge = makeEl(
        "span",
        st === "ok"
          ? "portal-status portal-ok"
          : (st === "blocked" || st === "http_429" || st === "partial" || ps.fallback_used)
            ? "portal-status portal-blocked"
            : "portal-status portal-neutral",
        badgeLabel
      );

      const actions = makeEl("div", "portal-actions");
      actions.append(statusBadge);
      const href = portalHref(ps);
      if (href) {
        const link = makeEl(
          "a",
          needsManual ? "portal-link portal-link-manual" : "portal-link",
          needsManual ? "Manual Check ↗" : "Open Portal ↗"
        );
        link.href = href;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        link.setAttribute("aria-label", `${needsManual ? "Manually check" : "Open"} ${ps.company} careers page`);
        actions.append(link);
      }

      row.append(left, actions);
      if (ps.note) {
        row.append(makeEl("p", "portal-note", ps.note));
      }
      els.portalsList.append(row);
    }
  }

  async function loadFeed() {
    els.grid.setAttribute("aria-busy", "true");
    els.errorState.hidden = true;
    try {
      const resp = await fetch(DATA_URL, { cache: "no-store" });
      if (!resp.ok) {
        throw new Error(`HTTP ${resp.status} loading active_jobs.json`);
      }
      const data = await resp.json();
      state.payload = data;
      state.jobs = Array.isArray(data.jobs) ? data.jobs : [];
      state.cardMap.clear();
      els.grid.replaceChildren();

      els.lastUpdated.textContent = formatTimestamp(data.last_updated);
      els.statTotal.textContent = String(data.total_active_jobs ?? state.jobs.length);
      const jmCount = data.jm_pm_count ?? state.jobs.filter((j) => (j.track || "jm_pm") === "jm_pm").length;
      const prCount = data.peer_review_count ?? state.jobs.filter((j) => j.track === "peer_review").length;
      if (els.statJmPm) els.statJmPm.textContent = String(jmCount);
      if (els.statPeerReview) els.statPeerReview.textContent = String(prCount);
      els.statPublishers.textContent = String(data.publisher_count ?? 0);
      els.statVendors.textContent = String(data.vendor_count ?? 0);
      els.statSaved.textContent = String(state.saved.size);

      const companies = [...new Set(state.jobs.map((j) => j.company).filter(Boolean))].sort();
      const cities = new Set();
      for (const j of state.jobs) {
        const parts = String(j.city_bucket || "").split(",").map((s) => s.trim()).filter(Boolean);
        parts.forEach((p) => cities.add(p));
        if (j.work_mode === "Remote" || j.work_mode === "Hybrid") cities.add(j.work_mode);
      }

      populateSelectOptions(els.company, companies, "All Companies");
      populateSelectOptions(els.location, [...cities].sort(), "All India Locations");
      const health = Array.isArray(data.portal_health) ? data.portal_health : (data.portal_statuses || []);
      renderManualCheckBar(health);
      renderPortalsDialog(health);
      applyFiltersAndSort(false);
    } catch (err) {
      els.errorState.hidden = false;
      els.errorMessage.textContent = err instanceof Error ? err.message : String(err);
      els.count.textContent = "Feed unavailable";
    } finally {
      els.grid.setAttribute("aria-busy", "false");
    }
  }

  function urlBase64ToUint8Array(base64String) {
    const cleaned = String(base64String || "").trim().replace(/\s+/g, "");
    const padding = "=".repeat((4 - (cleaned.length % 4)) % 4);
    const base64 = (cleaned + padding).replace(/-/g, "+").replace(/_/g, "/");
    const rawData = window.atob(base64);
    const outputArray = new Uint8Array(rawData.length);
    for (let i = 0; i < rawData.length; i += 1) {
      outputArray[i] = rawData.charCodeAt(i);
    }
    return outputArray;
  }

  function updatePushEnvStatus() {
    if (!els.pushEnvStatus) return;
    const isStandalone = window.navigator.standalone === true
      || window.matchMedia("(display-mode: standalone)").matches;
    const supported = window.isSecureContext
      && "serviceWorker" in navigator
      && "PushManager" in window
      && "Notification" in window;
    if (!supported) {
      els.pushEnvStatus.textContent = "Web Push requires HTTPS and iOS 16.4+ Safari (or desktop browser). On iPhone, add this app to your Home Screen first, or use Option A (ntfy.sh).";
      if (els.btnSubscribePush) els.btnSubscribePush.disabled = true;
      return;
    }
    if (els.btnSubscribePush) els.btnSubscribePush.disabled = false;
    const perm = Notification.permission;
    const modeNote = isStandalone ? "Standalone PWA mode detected." : "Tip: On iOS 16.4+, open from Home Screen for push alerts.";
    els.pushEnvStatus.textContent = `${modeNote} Notification permission: ${perm}.`;
  }

  async function handleSubscribePush() {
    els.pushResultMsg.textContent = "";
    els.pushSubWrap.hidden = true;
    if (!("Notification" in window) || !("PushManager" in window) || !("serviceWorker" in navigator)) {
      els.pushResultMsg.textContent = "Push notifications are not supported in this browser context.";
      return;
    }
    const vapidKey = (els.vapidPublicKey.value || "").trim();
    if (!vapidKey) {
      els.pushResultMsg.textContent = "Paste your base64url VAPID public key first (see README Section 5).";
      els.vapidPublicKey.focus();
      return;
    }
    let appServerKey;
    try {
      appServerKey = urlBase64ToUint8Array(vapidKey);
      if (appServerKey.length < 32) throw new Error("Key too short");
    } catch {
      els.pushResultMsg.textContent = "Invalid VAPID public key format (expected base64url string).";
      return;
    }

    try {
      const permission = await Notification.requestPermission();
      updatePushEnvStatus();
      if (permission !== "granted") {
        els.pushResultMsg.textContent = `Permission ${permission}. Allow notifications in browser/iOS Settings to subscribe.`;
        return;
      }
      const reg = await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        sub = await reg.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: appServerKey,
        });
      }
      els.pushSubJson.value = JSON.stringify(sub.toJSON());
      els.pushSubWrap.hidden = false;
      els.pushResultMsg.textContent = "Subscribed! Copy the JSON below and save it as GitHub Actions secret PWA_PUSH_SUBSCRIPTION.";
    } catch (err) {
      els.pushResultMsg.textContent = `Subscription failed: ${err instanceof Error ? err.message : String(err)}`;
    }
  }

  async function handleCopySubscription() {
    const text = els.pushSubJson.value || "";
    if (!text) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        els.btnCopySub.textContent = "Copied!";
      } else {
        els.pushSubJson.focus();
        els.pushSubJson.select();
        document.execCommand("copy");
        els.btnCopySub.textContent = "Copied!";
      }
      window.setTimeout(() => {
        els.btnCopySub.textContent = "Copy Subscription JSON";
      }, 2000);
    } catch {
      els.pushSubJson.focus();
      els.pushSubJson.select();
      els.pushResultMsg.textContent = "Selected JSON — tap Copy to copy manually.";
    }
  }

  function resetFilters() {
    state.filters = { q: "", track: "all", side: "all", company: "all", location: "all", minScore: 0, sort: "score" };
    els.search.value = "";
    if (els.track) els.track.value = "all";
    els.side.value = "all";
    els.company.value = "all";
    els.location.value = "all";
    els.score.value = "0";
    els.scoreOut.textContent = "0%";
    els.sort.value = "score";
    applyFiltersAndSort(true);
  }

  function bindEvents() {
    let searchTimer = null;
    els.search.addEventListener("input", () => {
      window.clearTimeout(searchTimer);
      searchTimer = window.setTimeout(() => {
        state.filters.q = els.search.value.trim();
        applyFiltersAndSort(false);
      }, 120);
    });

    if (els.track) {
      els.track.addEventListener("change", () => {
        state.filters.track = els.track.value;
        applyFiltersAndSort(false);
      });
    }

    els.side.addEventListener("change", () => {
      state.filters.side = els.side.value;
      applyFiltersAndSort(false);
    });

    els.company.addEventListener("change", () => {
      state.filters.company = els.company.value;
      applyFiltersAndSort(false);
    });

    els.location.addEventListener("change", () => {
      state.filters.location = els.location.value;
      applyFiltersAndSort(false);
    });

    els.score.addEventListener("input", () => {
      state.filters.minScore = Number(els.score.value);
      els.scoreOut.textContent = `${state.filters.minScore}%`;
      applyFiltersAndSort(false);
    });

    els.sort.addEventListener("change", () => {
      state.filters.sort = els.sort.value;
      applyFiltersAndSort(true);
    });

    els.reset.addEventListener("click", resetFilters);
    els.emptyReset.addEventListener("click", resetFilters);

    if (els.btnAlerts && els.dialogAlerts) {
      els.btnAlerts.addEventListener("click", () => {
        updatePushEnvStatus();
        els.dialogAlerts.showModal();
      });
    }
    if (els.btnSubscribePush) {
      els.btnSubscribePush.addEventListener("click", handleSubscribePush);
    }
    if (els.btnCopySub) {
      els.btnCopySub.addEventListener("click", handleCopySubscription);
    }

    els.btnPortals.addEventListener("click", () => els.dialogPortals.showModal());
    els.btnRefresh.addEventListener("click", () => {
      els.repoSlug.value = inferRepoSlug();
      updateActionsHref();
      els.dialogRefresh.showModal();
    });

    els.repoSlug.addEventListener("input", updateActionsHref);
    els.btnReloadFeed.addEventListener("click", () => {
      els.dialogRefresh.close();
      loadFeed();
    });

    // Backdrop click light-dismiss fallback for browsers without closedby
    for (const dlg of [els.dialogAlerts, els.dialogPortals, els.dialogRefresh].filter(Boolean)) {
      dlg.addEventListener("click", (evt) => {
        if (evt.target === dlg) dlg.close();
      });
    }
  }

  function registerServiceWorker() {
    if ("serviceWorker" in navigator) {
      window.addEventListener("load", () => {
        navigator.serviceWorker.register("./sw.js").catch(() => {});
      });
    }
  }

  loadSaved();
  bindEvents();
  registerServiceWorker();
  loadFeed();
})();

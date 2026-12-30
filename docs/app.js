(() => {
  "use strict";

  const DATA_URL = "./data/active_jobs.json";
  const LEGACY_SAVED_KEY = "stm_jobs_saved_urls_v1";
  const PIPELINE_KEY = "stm_jobs_pipeline_v1";
  const SEEN_KEY = "stm_jobs_seen_urls_v1";
  const REPO_KEY = "stm_jobs_github_repo_v1";

  const VALID_STATUSES = ["New", "Saved", "Applied", "Referred", "Interview", "Rejected"];
  const FOLLOW_UP_DAYS = 7;

  const state = {
    payload: null,
    jobs: [],
    cardMap: new Map(),
    pipeline: {}, // { [jobKey]: { status, status_updated_at, title, company } }
    seen: new Set(),
    lastToastMessage: "",
    activeToast: null,
    activeToastTimer: null,
    filters: {
      q: "",
      track: "all",
      status: "all",
      side: "all",
      company: "all",
      location: "all",
      minScore: 0,
      onlyNew: false,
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
    pipelineSummaryText: document.getElementById("pipeline-summary-text"),
    newBanner: document.getElementById("new-jobs-banner"),
    newBannerText: document.getElementById("new-banner-text"),
    btnShowNew: document.getElementById("btn-show-new"),
    btnMarkSeen: document.getElementById("btn-mark-seen"),
    search: document.getElementById("search-input"),
    track: document.getElementById("filter-track"),
    status: document.getElementById("filter-status"),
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
    btnBackup: document.getElementById("btn-backup"),
    dialogBackup: document.getElementById("dialog-backup"),
    backupStats: document.getElementById("backup-stats"),
    btnExportTracker: document.getElementById("btn-export-tracker"),
    btnImportTracker: document.getElementById("btn-import-tracker"),
    importTrackerFile: document.getElementById("import-tracker-file"),
    backupStatusMsg: document.getElementById("backup-status-msg"),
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
    toastRegion: document.getElementById("toast-region"),
    toastLive: document.getElementById("toast-live"),
  };

  function todayIsoDate() {
    return new Date().toISOString().slice(0, 10);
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

  function jobId(job) {
    return `${job.company}|${job.title}|${job.location}|${job.apply_url}`;
  }

  function trackerKey(job) {
    const url = typeof job.apply_url === "string" ? job.apply_url.trim() : "";
    return url || jobId(job);
  }

  function loadLocalStorageState() {
    // Pipeline tracker
    try {
      const raw = localStorage.getItem(PIPELINE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          state.pipeline = sanitizePipelineMap(parsed);
        }
      }
    } catch {
      state.pipeline = {};
    }

    // One-way gentle migration from legacy saved set (never deletes legacy key)
    try {
      const legacyRaw = localStorage.getItem(LEGACY_SAVED_KEY);
      if (legacyRaw) {
        const arr = JSON.parse(legacyRaw);
        if (Array.isArray(arr)) {
          for (const item of arr) {
            if (typeof item !== "string") continue;
            const parts = item.split("|");
            const key = parts.length >= 4 && parts[3] ? parts[3].trim() : item;
            if (!state.pipeline[key]) {
              state.pipeline[key] = {
                status: "Saved",
                status_updated_at: todayIsoDate(),
              };
            }
          }
        }
      }
    } catch {
      // Ignore storage read errors safely
    }

    // Seen roles set
    try {
      const rawSeen = localStorage.getItem(SEEN_KEY);
      if (rawSeen) {
        const arr = JSON.parse(rawSeen);
        if (Array.isArray(arr)) {
          state.seen = new Set(arr.filter((v) => typeof v === "string" && v.length > 0));
        }
      }
    } catch {
      state.seen = new Set();
    }
  }

  function sanitizePipelineMap(rawObj) {
    const clean = {};
    for (const [key, val] of Object.entries(rawObj)) {
      if (typeof key !== "string" || !key.trim()) continue;
      if (!val || typeof val !== "object") continue;
      const status = VALID_STATUSES.includes(val.status) ? val.status : "New";
      if (status === "New") continue;
      const dateStr = typeof val.status_updated_at === "string" && /^\d{4}-\d{2}-\d{2}$/.test(val.status_updated_at)
        ? val.status_updated_at
        : todayIsoDate();
      clean[key] = {
        status,
        status_updated_at: dateStr,
        ...(typeof val.title === "string" ? { title: val.title.slice(0, 180) } : {}),
        ...(typeof val.company === "string" ? { company: val.company.slice(0, 120) } : {}),
      };
    }
    return clean;
  }

  function persistPipeline() {
    try {
      localStorage.setItem(PIPELINE_KEY, JSON.stringify(state.pipeline));
    } catch {
      // Storage unavailable (private mode); ignore safely.
    }
    updatePipelineSummary();
  }

  function persistSeen() {
    try {
      localStorage.setItem(SEEN_KEY, JSON.stringify([...state.seen]));
    } catch {
      // Storage unavailable (private mode); ignore safely.
    }
  }

  function getJobStatus(job) {
    const entry = state.pipeline[trackerKey(job)];
    return entry && VALID_STATUSES.includes(entry.status) ? entry.status : "New";
  }

  function isFollowUpDue(job) {
    const entry = state.pipeline[trackerKey(job)];
    if (!entry) return false;
    if (entry.status !== "Applied" && entry.status !== "Referred") return false;
    if (!entry.status_updated_at) return false;
    const updatedMs = Date.parse(`${entry.status_updated_at}T00:00:00Z`);
    if (Number.isNaN(updatedMs)) return false;
    const daysElapsed = (Date.now() - updatedMs) / 86400000;
    return daysElapsed >= FOLLOW_UP_DAYS;
  }

  function isJobUnseen(job) {
    return !state.seen.has(trackerKey(job));
  }

  function updatePipelineSummary() {
    let applied = 0;
    let referred = 0;
    let interviews = 0;
    for (const entry of Object.values(state.pipeline)) {
      if (entry.status === "Applied") applied += 1;
      else if (entry.status === "Referred") referred += 1;
      else if (entry.status === "Interview") interviews += 1;
    }
    if (els.pipelineSummaryText) {
      els.pipelineSummaryText.textContent = `Applied: ${applied} · Referred: ${referred} · Interviews: ${interviews}`;
    }
    if (els.backupStats) {
      const trackedCount = Object.keys(state.pipeline).length;
      const dueCount = state.jobs.filter(isFollowUpDue).length;
      els.backupStats.textContent = `${trackedCount} tracked role${trackedCount === 1 ? "" : "s"} · ${state.seen.size} seen marker${state.seen.size === 1 ? "" : "s"} · ${dueCount} follow-up${dueCount === 1 ? "" : "s"} due`;
    }
  }

  function updateNewJobsBanner() {
    if (!els.newBanner || !els.newBannerText) return;
    const unseenCount = state.jobs.filter(isJobUnseen).length;
    if (unseenCount === 0 && !state.filters.onlyNew) {
      els.newBanner.hidden = true;
      return;
    }
    els.newBanner.hidden = false;
    els.newBannerText.textContent = `${unseenCount} new matching role${unseenCount === 1 ? "" : "s"} since your last visit`;
    if (els.btnShowNew) {
      els.btnShowNew.setAttribute("aria-pressed", state.filters.onlyNew ? "true" : "false");
      els.btnShowNew.textContent = state.filters.onlyNew ? "Show All Roles" : "Show New Only";
    }
    if (els.btnMarkSeen) {
      els.btnMarkSeen.disabled = unseenCount === 0;
    }
  }

  // Toast notifications using popover="manual" + screen-reader fallback (no modal-background toasts)
  function dismissActiveToast() {
    if (state.activeToastTimer) {
      window.clearTimeout(state.activeToastTimer);
      state.activeToastTimer = null;
    }
    if (state.activeToast) {
      const t = state.activeToast;
      state.activeToast = null;
      try {
        if (typeof t.hidePopover === "function" && t.matches(":popover-open")) {
          t.hidePopover();
        }
      } catch {
        // Ignore if popover unsupported or already detached
      }
      t.remove();
    }
  }

  function announceSr(message) {
    let text = String(message || "").trim();
    if (!text) return;
    // Ensure VoiceOver announces repeated identical messages
    if (text === state.lastToastMessage) {
      text += "\u00A0";
    }
    state.lastToastMessage = text;

    if (typeof document.ariaNotify === "function") {
      try {
        document.ariaNotify(text);
        return;
      } catch {
        // Fall through to live region
      }
    }
    if (els.toastLive) {
      els.toastLive.textContent = "";
      window.requestAnimationFrame(() => {
        if (els.toastLive) els.toastLive.textContent = text;
      });
    }
  }

  function showToast(message, kind = "ok") {
    // Do not surface background toasts while a modal dialog is open
    const openDialog = document.querySelector("dialog[open]");
    if (openDialog) {
      announceSr(message);
      return;
    }
    dismissActiveToast();
    if (!els.toastRegion) {
      announceSr(message);
      return;
    }

    const toast = makeEl("div", "toast-item");
    toast.setAttribute("popover", "manual");
    toast.dataset.kind = kind;
    toast.append(makeEl("span", "", message));

    const closeBtn = makeEl("button", "toast-close", "Dismiss");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.addEventListener("click", () => dismissActiveToast());
    toast.append(closeBtn);

    els.toastRegion.append(toast);
    state.activeToast = toast;

    if (Object.hasOwn(HTMLElement.prototype, "popover") && typeof toast.showPopover === "function") {
      try {
        toast.showPopover();
      } catch {
        // Rendered inline inside fixed toast-region as graceful fallback
      }
    }

    announceSr(message);

    const scheduleDismiss = () => {
      if (state.activeToastTimer) window.clearTimeout(state.activeToastTimer);
      state.activeToastTimer = window.setTimeout(() => {
        if (toast.matches(":focus-within")) {
          scheduleDismiss();
          return;
        }
        if (state.activeToast === toast) dismissActiveToast();
      }, 3200);
    };
    scheduleDismiss();
  }

  function legacyCopy(text) {
    const previousFocus = document.activeElement;
    const field = Object.assign(document.createElement("textarea"), { value: text });
    field.setAttribute("readonly", "");
    field.style.cssText = "position:fixed;inset-block-start:0;opacity:0";
    document.body.append(field);
    field.select();
    try {
      return document.execCommand("copy");
    } finally {
      field.remove();
      if (previousFocus && typeof previousFocus.focus === "function") {
        previousFocus.focus({ preventScroll: true });
      }
    }
  }

  async function copyText(text, successMsg, inlineStatusEl = null) {
    if (!text) return false;
    let ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        ok = true;
      } else {
        ok = legacyCopy(text);
      }
    } catch {
      ok = legacyCopy(text);
    }

    if (ok) {
      if (inlineStatusEl) inlineStatusEl.textContent = successMsg;
      showToast(successMsg, "ok");
    } else {
      const failMsg = "Copy failed — please select and copy manually";
      if (inlineStatusEl) inlineStatusEl.textContent = failMsg;
      showToast(failMsg, "error");
    }
    return ok;
  }

  function buildReferralNote(job) {
    const company = String(job.company || "your team").trim();
    const rawTitle = String(job.title || "this role").trim();
    const facts = "5+ yrs STM journal administration on 35+ Elsevier journals at TNQTech; 1–2 day SLAs, metadata/compliance governance, UK/US stakeholder coordination";
    const suffix = `. I bring ${facts}. Open to a quick referral chat?`;
    const prefix = "Hi! Saw the ";
    const mid = ` role at ${company}`;
    const full = `${prefix}${rawTitle}${mid}${suffix}`;
    if (full.length <= 300) return full;

    const availForTitle = Math.max(10, 300 - (prefix.length + mid.length + suffix.length + 1));
    const trimmedTitle = rawTitle.slice(0, availForTitle).trim();
    const compact = `${prefix}${trimmedTitle}…${mid}${suffix}`;
    return compact.length <= 300 ? compact : compact.slice(0, 300);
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

  function formatShortDate(iso) {
    if (!iso) return "";
    const dt = new Date(iso);
    if (Number.isNaN(dt.getTime())) return "";
    return new Intl.DateTimeFormat(undefined, { day: "2-digit", month: "short" }).format(dt);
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

  function syncCardBadgesAndStatus(article, job) {
    const badges = article.querySelector(".badges-row");
    if (badges) {
      const existingNew = badges.querySelector(".badge-new");
      const unseen = isJobUnseen(job);
      if (unseen && !existingNew) {
        badges.prepend(makeEl("span", "badge badge-new", "NEW"));
      } else if (!unseen && existingNew) {
        existingNew.remove();
      }

      const existingFollow = badges.querySelector(".badge-followup");
      const due = isFollowUpDue(job);
      const entry = state.pipeline[trackerKey(job)];
      if (due && !existingFollow) {
        const badge = makeEl("span", "badge badge-followup", "Follow-up due");
        badge.title = entry && entry.status_updated_at
          ? `${entry.status} on ${entry.status_updated_at} (7+ days ago)`
          : "7+ days since Applied/Referred";
        badges.append(badge);
      } else if (!due && existingFollow) {
        existingFollow.remove();
      }
    }

    const sel = article.querySelector(".status-select");
    if (sel) {
      const st = getJobStatus(job);
      if (sel.value !== st) sel.value = st;
      sel.dataset.status = st;
    }
  }

  function buildJobCard(job) {
    const key = trackerKey(job);
    const article = makeEl("article", "job-card");
    article.dataset.jobKey = key;
    if (job.stale) article.dataset.stale = "true";

    // Header
    const header = makeEl("header", "card-header");
    const titleGroup = makeEl("div", "card-title-group");

    const badges = makeEl("div", "badges-row");
    if (isJobUnseen(job)) {
      badges.append(makeEl("span", "badge badge-new", "NEW"));
    }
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
    if (isFollowUpDue(job)) {
      const entry = state.pipeline[key];
      const followBadge = makeEl("span", "badge badge-followup", "Follow-up due");
      followBadge.title = entry && entry.status_updated_at
        ? `${entry.status} on ${entry.status_updated_at} (7+ days ago)`
        : "7+ days since Applied/Referred";
      badges.append(followBadge);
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

    // Expandable JD-to-Resume Gap & Tailoring Panel
    const details = makeEl("details", "kw-details");
    const matched = Array.isArray(job.top_matched_keywords) ? job.top_matched_keywords : [];
    const missing = Array.isArray(job.missing_keywords) ? job.missing_keywords : [];
    details.append(
      makeEl(
        "summary",
        "",
        `Tailoring: ${matched.length} matched · ${missing.length} gap${missing.length === 1 ? "" : "s"}`
      )
    );

    if (matched.length > 0) {
      const gHit = makeEl("div", "kw-group");
      gHit.append(makeEl("p", "kw-group-label", "Matched Strengths"));
      const ul = makeEl("ul", "chip-list");
      ul.setAttribute("role", "list");
      for (const kw of matched) {
        ul.append(makeEl("li", "chip chip-hit", kw));
      }
      gHit.append(ul);
      details.append(gHit);
    }

    const gMiss = makeEl("div", "kw-group");
    const missHeader = makeEl("div", "kw-group-header");
    missHeader.append(makeEl("p", "kw-group-label", "Missing Keywords for This JD"));
    if (missing.length > 0) {
      const copyGapsBtn = makeEl("button", "btn-copy-gaps", "Copy Gaps");
      copyGapsBtn.type = "button";
      copyGapsBtn.setAttribute("aria-label", `Copy missing keywords for ${job.title} at ${job.company}`);
      copyGapsBtn.addEventListener("click", () => {
        copyText(missing.join(", "), `Copied ${missing.length} gap keyword${missing.length === 1 ? "" : "s"}`);
      });
      missHeader.append(copyGapsBtn);
    }
    gMiss.append(missHeader);

    if (missing.length > 0) {
      const ul = makeEl("ul", "chip-list");
      ul.setAttribute("role", "list");
      for (const kw of missing) {
        ul.append(makeEl("li", "chip chip-miss", kw));
      }
      gMiss.append(ul);
    } else {
      gMiss.append(makeEl("p", "subtitle", "No keyword gaps detected against your profile."));
    }
    details.append(gMiss);

    // Footer actions: Direct Apply + Copy Referral Note + Pipeline Status Select
    const footer = makeEl("footer", "card-footer");
    if (href) {
      const applyBtn = makeEl("a", "btn btn-primary", "Direct Apply");
      applyBtn.href = href;
      applyBtn.target = "_blank";
      applyBtn.rel = "noopener noreferrer";
      applyBtn.append(makeEl("span", "visually-hidden", ` for ${job.title} at ${job.company}`));
      footer.append(applyBtn);
    }

    const refBtn = makeEl("button", "btn btn-subtle btn-referral", "Copy Referral Note");
    refBtn.type = "button";
    refBtn.setAttribute("aria-label", `Copy LinkedIn referral note for ${job.title} at ${job.company}`);
    refBtn.addEventListener("click", () => {
      const note = buildReferralNote(job);
      copyText(note, `Copied referral note (${note.length}/300 chars)`);
    });
    footer.append(refBtn);

    const statusSelect = makeEl("select", "status-select");
    statusSelect.setAttribute("aria-label", `Application status for ${job.title} at ${job.company}`);
    const currentStatus = getJobStatus(job);
    statusSelect.dataset.status = currentStatus;
    for (const optVal of VALID_STATUSES) {
      const opt = document.createElement("option");
      opt.value = optVal;
      opt.textContent = optVal;
      statusSelect.append(opt);
    }
    statusSelect.value = currentStatus;
    statusSelect.addEventListener("change", () => {
      const nextStatus = VALID_STATUSES.includes(statusSelect.value) ? statusSelect.value : "New";
      if (nextStatus === "New") {
        delete state.pipeline[key];
      } else {
        state.pipeline[key] = {
          status: nextStatus,
          status_updated_at: todayIsoDate(),
          title: String(job.title || "").slice(0, 180),
          company: String(job.company || "").slice(0, 120),
        };
      }
      persistPipeline();
      syncCardBadgesAndStatus(article, job);
      showToast(`Status set to ${nextStatus}`);
      if (state.filters.status !== "all") applyFiltersAndSort(false);
    });
    footer.append(statusSelect);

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

    if (f.onlyNew && !isJobUnseen(job)) return false;
    if (f.track !== "all" && (job.track || "jm_pm") !== f.track) return false;

    if (f.status === "followup") {
      if (!isFollowUpDue(job)) return false;
    } else if (f.status !== "all" && getJobStatus(job) !== f.status) {
      return false;
    }

    if (f.side !== "all" && job.side !== f.side) return false;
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
        getJobStatus(job),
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
      if ((b.match_score || 0) !== (a.match_score || 0)) {
        return (b.match_score || 0) - (a.match_score || 0);
      }
      return (a.age_days ?? 9999) - (b.age_days ?? 9999);
    });
  }

  function applyFiltersAndSort(announceSort = false) {
    const filtered = sortJobs(state.jobs.filter(matchesFilter));
    const orderedNodes = [];
    const activeKeys = new Set();

    for (const job of filtered) {
      const key = trackerKey(job);
      activeKeys.add(key);
      let card = state.cardMap.get(key);
      if (!card) {
        card = buildJobCard(job);
        state.cardMap.set(key, card);
      } else {
        syncCardBadgesAndStatus(card, job);
      }
      card.hidden = false;
      orderedNodes.push(card);
    }

    for (const [key, card] of state.cardMap.entries()) {
      if (!activeKeys.has(key)) {
        card.hidden = true;
      }
    }

    const update = () => {
      reorderNodes(els.grid, orderedNodes);
      for (const [key, card] of state.cardMap.entries()) {
        if (!activeKeys.has(key) && card.parentElement === els.grid) {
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
    els.count.textContent = `${filtered.length} of ${state.jobs.length} active roles`;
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

  function handleExportTracker() {
    const payload = {
      version: 1,
      exported_at: new Date().toISOString(),
      pipeline: state.pipeline,
      seen: [...state.seen],
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `stm-jobs-tracker-backup-${todayIsoDate()}.json`;
    document.body.append(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    const msg = `Exported ${Object.keys(state.pipeline).length} tracked roles and ${state.seen.size} seen markers.`;
    if (els.backupStatusMsg) els.backupStatusMsg.textContent = msg;
    announceSr(msg);
  }

  async function handleImportTrackerFile(file) {
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Expected a JSON object backup file.");
      }
      const rawPipeline = parsed.pipeline && typeof parsed.pipeline === "object" && !Array.isArray(parsed.pipeline)
        ? parsed.pipeline
        : {};
      const cleaned = sanitizePipelineMap(rawPipeline);
      state.pipeline = { ...state.pipeline, ...cleaned };
      if (Array.isArray(parsed.seen)) {
        for (const key of parsed.seen) {
          if (typeof key === "string" && key.trim()) state.seen.add(key);
        }
      }
      persistPipeline();
      persistSeen();
      updateNewJobsBanner();
      applyFiltersAndSort(false);
      const msg = `Imported ${Object.keys(cleaned).length} tracked entries (${Object.keys(state.pipeline).length} total tracked).`;
      if (els.backupStatusMsg) els.backupStatusMsg.textContent = msg;
      announceSr(msg);
    } catch (err) {
      const errMsg = `Import failed: ${err instanceof Error ? err.message : String(err)}`;
      if (els.backupStatusMsg) els.backupStatusMsg.textContent = errMsg;
      announceSr(errMsg);
    } finally {
      if (els.importTrackerFile) els.importTrackerFile.value = "";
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
      updatePipelineSummary();
      updateNewJobsBanner();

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

  function resetFilters() {
    state.filters = {
      q: "",
      track: "all",
      status: "all",
      side: "all",
      company: "all",
      location: "all",
      minScore: 0,
      onlyNew: false,
      sort: "score",
    };
    els.search.value = "";
    if (els.track) els.track.value = "all";
    if (els.status) els.status.value = "all";
    els.side.value = "all";
    els.company.value = "all";
    els.location.value = "all";
    els.score.value = "0";
    els.scoreOut.textContent = "0%";
    els.sort.value = "score";
    updateNewJobsBanner();
    applyFiltersAndSort(true);
  }

  function attachDialogLightDismissFallback(dlg) {
    if (!dlg || "closedBy" in HTMLDialogElement.prototype) return;
    dlg.addEventListener("click", (event) => {
      if (event.target !== dlg) return;
      const rect = dlg.getBoundingClientRect();
      const inside = (
        rect.top <= event.clientY &&
        event.clientY <= rect.top + rect.height &&
        rect.left <= event.clientX &&
        event.clientX <= rect.left + rect.width
      );
      if (!inside) dlg.close();
    });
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

    if (els.status) {
      els.status.addEventListener("change", () => {
        state.filters.status = els.status.value;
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

    if (els.btnShowNew) {
      els.btnShowNew.addEventListener("click", () => {
        state.filters.onlyNew = !state.filters.onlyNew;
        updateNewJobsBanner();
        applyFiltersAndSort(true);
      });
    }

    if (els.btnMarkSeen) {
      els.btnMarkSeen.addEventListener("click", () => {
        const count = state.jobs.length;
        for (const job of state.jobs) {
          state.seen.add(trackerKey(job));
        }
        persistSeen();
        state.filters.onlyNew = false;
        updatePipelineSummary();
        updateNewJobsBanner();
        applyFiltersAndSort(false);
        showToast(`Marked all ${count} roles as seen`);
      });
    }

    els.reset.addEventListener("click", resetFilters);
    els.emptyReset.addEventListener("click", resetFilters);

    if (els.btnBackup && els.dialogBackup) {
      els.btnBackup.addEventListener("click", () => {
        updatePipelineSummary();
        if (els.backupStatusMsg) els.backupStatusMsg.textContent = "";
        els.dialogBackup.showModal();
      });
    }
    if (els.btnExportTracker) {
      els.btnExportTracker.addEventListener("click", handleExportTracker);
    }
    if (els.btnImportTracker && els.importTrackerFile) {
      els.btnImportTracker.addEventListener("click", () => els.importTrackerFile.click());
      els.importTrackerFile.addEventListener("change", () => {
        const file = els.importTrackerFile.files && els.importTrackerFile.files[0];
        handleImportTrackerFile(file);
      });
    }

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
      els.btnCopySub.addEventListener("click", () => {
        copyText(els.pushSubJson.value || "", "Copied subscription JSON", els.pushResultMsg);
      });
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

    // Light-dismiss fallback for browsers without <dialog closedby="any">
    for (const dlg of [els.dialogBackup, els.dialogAlerts, els.dialogPortals, els.dialogRefresh]) {
      attachDialogLightDismissFallback(dlg);
    }
  }

  function registerServiceWorker() {
    if ("serviceWorker" in navigator) {
      window.addEventListener("load", () => {
        navigator.serviceWorker.register("./sw.js").catch(() => {});
      });
    }
  }

  loadLocalStorageState();
  bindEvents();
  registerServiceWorker();
  loadFeed();
})();

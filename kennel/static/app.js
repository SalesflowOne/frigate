const state = { events: [], selectedEvent: null, links: {} };

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function qs(id) { return document.getElementById(id); }

function formatTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function labelType(t) { return t.replace(/_/g, " "); }

function scoreLine(e) {
  const boost = e.ai_analysis?.content_score_boost || 0;
  const ct = (e.content_score || 0) + boost;
  return `<span class="scores"><span class="score-p">P:${e.priority_score || 0}</span><span class="score-c">C:${e.concern_score || 0}</span><span class="score-ct">Ct:${ct}</span><span>Nv:${e.novelty_score || 0}</span></span>`;
}

function mediaUrl(file) {
  if (!file) return null;
  const rel = file.replace(/^storage[\\/]/, "").replace(/\\/g, "/");
  return `/api/media?path=${encodeURIComponent(rel)}`;
}

function aiCaption(e) {
  if (!e.ai_analysis?.caption) return "";
  return `<div class="ai-caption">${e.ai_analysis.caption}</div>`;
}

function renderEventItem(e) {
  const review = e.review_status ? ` · ${e.review_status}` : "";
  return `<li data-id="${e.id}">
    <div class="event-type">${labelType(e.event_type)}${review}</div>
    <div class="event-time">${formatTime(e.start_time)} – ${formatTime(e.end_time)}</div>
    <div>${e.summary}</div>
    ${aiCaption(e)}
    ${scoreLine(e)}
  </li>`;
}

async function api(path) {
  const date = qs("report-date").value || todayIso();
  const sep = path.includes("?") ? "&" : "?";
  const res = await fetch(`${path}${sep}date=${date}`);
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

async function loadHealth() {
  const badge = qs("health-badge");
  try {
    const data = await fetch("/api/health").then(r => r.json());
    badge.textContent = data.ok ? "Frigate OK" : "Frigate Issue";
    badge.className = "badge " + (data.ok ? "ok" : "bad");
    if (data.frigate_ui) {
      qs("frigate-link").href = data.frigate_ui + "/dogs1";
      qs("frigate-link").classList.remove("hidden");
    }
  } catch {
    badge.textContent = "Health unavailable";
    badge.className = "badge bad";
  }
}

async function loadLinks() {
  state.links = await fetch("/api/links").then(r => r.json());
}

async function loadToday() {
  const data = await api("/api/today");
  const s = data.summary;
  const trends = s.trends || {};
  qs("summary-cards").innerHTML = [
    ["Events", s.total_events],
    ["Review pending", s.review_pending_count],
    ["Alerts", s.alert_count],
    ["Event types", Object.keys(s.by_type).length],
    ["7d avg events", trends.avg_events ?? "—"],
  ].map(([label, value]) => `<div class="card"><div class="value">${value}</div><div class="label">${label}</div></div>`).join("");

  qs("top-priority").innerHTML = (s.top_priority || []).map(renderEventItem).join("") || "<li>No events</li>";
  qs("top-content").innerHTML = (s.top_content || []).slice(0, 5).map(renderEventItem).join("") || "<li>No content events</li>";
  qs("zone-summary").innerHTML = Object.entries(s.zone_counts || {})
    .sort((a, b) => b[1] - a[1])
    .map(([zone, count]) => `<li>${zone}: ${count}</li>`).join("") || "<li>No zone-tagged events</li>";

  if (data.frigate_live) {
    qs("live-link").href = data.frigate_live;
    qs("live-link").classList.remove("hidden");
  }
}

async function loadTimeline() {
  const data = await api("/api/events");
  state.events = data.events || [];
  const types = [...new Set(state.events.map(e => e.event_type))].sort();
  const filter = qs("type-filter");
  const current = filter.value;
  filter.innerHTML = `<option value="">All event types</option>` + types.map(t => `<option value="${t}">${labelType(t)}</option>`).join("");
  filter.value = current;
  renderTimeline();
}

function renderTimeline() {
  const type = qs("type-filter").value;
  const items = type ? state.events.filter(e => e.event_type === type) : state.events;
  qs("timeline-list").innerHTML = items.map(renderEventItem).join("") || "<li>No events</li>";
}

async function loadContent() {
  const [top10, library, exportsData] = await Promise.all([
    api("/api/content/top10"),
    fetch("/api/content/library?limit=20").then(r => r.json()),
    api("/api/exports"),
  ]);

  qs("content-grid").innerHTML = (top10.clips || []).map((e, i) => {
    const img = e.media?.snapshot || e.source_files?.find(f => f.match(/\.(jpg|jpeg|png)$/i));
    const src = img ? mediaUrl(img) : "";
    const caption = e.ai_analysis?.caption ? `<p class="ai-caption">${e.ai_analysis.caption}</p>` : "";
    const story = e.ai_analysis?.story_seed ? `<p class="story-seed">${e.ai_analysis.story_seed}</p>` : "";
    return `<article class="content-card" data-id="${e.id}">
      ${src ? `<img src="${src}" alt="" />` : `<div style="height:160px;background:#111"></div>`}
      <div class="body">
        <div class="rank">#${i + 1} · Content ${e.content_score || 0}</div>
        <div class="event-type">${labelType(e.event_type)}</div>
        <div class="event-time">${formatTime(e.start_time)}</div>
        <div>${e.summary}</div>
        ${caption}${story}
      </div>
    </article>`;
  }).join("") || "<p>No content candidates</p>";

  qs("library-list").innerHTML = (library.items || []).slice(0, 12).map(renderEventItem).join("")
    || "<li>No library items yet</li>";

  qs("exports-list").innerHTML = (exportsData.files || []).map(f =>
    `<li><a href="/api/media?path=${encodeURIComponent(f.path.replace(/^storage[\\/]/, ""))}" target="_blank">${f.name}</a> (${Math.round(f.size_bytes / 1024)} KB)</li>`
  ).join("") || "<li>No exports for this date</li>";
}

async function loadOperations() {
  const [today, review] = await Promise.all([api("/api/today"), api("/api/review")]);
  qs("review-list").innerHTML = (review.pending || []).map(renderEventItem).join("")
    || "<li>No events pending review</li>";
  const concerns = (today.summary.top_concern || []).filter(e => e.concern_score >= 50 || e.requires_review);
  qs("concern-list").innerHTML = concerns.map(renderEventItem).join("") || "<li>No elevated concerns</li>";
}

function openModal(eventId) {
  const e = state.events.find(x => x.id === eventId);
  if (!e) return;
  state.selectedEvent = e;
  qs("modal-title").textContent = labelType(e.event_type);
  qs("modal-summary").textContent = e.summary;
  qs("modal-scores").innerHTML = scoreLine(e);

  let mediaHtml = "";
  const img = e.media?.snapshot || e.source_files?.find(f => f.match(/\.(jpg|jpeg|png)$/i));
  const clip = e.media?.clip || e.source_files?.find(f => f.match(/\.(mp4|mkv)$/i));
  const rec = e.media?.recording;

  if (img) mediaHtml += `<img src="${mediaUrl(img)}" alt="snapshot" />`;
  if (clip) mediaHtml += `<video controls src="${mediaUrl(clip)}" style="max-width:100%;margin-top:0.5rem"></video>`;
  if (rec?.path) {
    mediaHtml += `<p class="muted">Recording segment @ +${rec.offset_seconds}s</p>`;
    mediaHtml += `<video controls src="${mediaUrl(rec.path)}#t=${rec.offset_seconds}" style="max-width:100%"></video>`;
  }
  if (e.ai_analysis) {
    mediaHtml += `<div class="ai-block"><strong>AI caption</strong><p>${e.ai_analysis.caption || ""}</p>`;
    if (e.ai_analysis.story_seed) mediaHtml += `<p><em>${e.ai_analysis.story_seed}</em></p>`;
    if (e.ai_analysis.tags?.length) mediaHtml += `<p class="tags">${e.ai_analysis.tags.join(" · ")}</p>`;
    mediaHtml += `</div>`;
  }
  const live = e.media?.frigate_live_url || state.links.frigate_live;
  if (live) {
    mediaHtml += `<p><a href="${live}" target="_blank" rel="noopener">Open live Frigate view ↗</a></p>`;
  }
  qs("modal-media").innerHTML = mediaHtml || "<p>No media linked</p>";
  qs("modal").classList.remove("hidden");
}

async function submitReview(action) {
  if (!state.selectedEvent) return;
  await fetch(`/api/review/${state.selectedEvent.id}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action }),
  });
  qs("modal").classList.add("hidden");
  await refreshAll();
}

async function refreshAll() {
  const data = await api("/api/events");
  state.events = data.events || [];
  await Promise.all([loadToday(), loadTimeline(), loadContent(), loadOperations()]);
}

function setupTabs() {
  document.querySelectorAll(".tab").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
      btn.classList.add("active");
      qs(btn.dataset.tab).classList.add("active");
    });
  });
}

function setupClicks() {
  document.body.addEventListener("click", (ev) => {
    const li = ev.target.closest("[data-id]");
    if (li && li.dataset.id && !ev.target.closest("a")) openModal(li.dataset.id);
  });
  qs("modal-close").addEventListener("click", () => qs("modal").classList.add("hidden"));
  document.querySelectorAll(".modal-actions button").forEach(btn => {
    btn.addEventListener("click", () => submitReview(btn.dataset.action));
  });
  qs("type-filter").addEventListener("change", renderTimeline);
  qs("refresh-btn").addEventListener("click", refreshAll);
  qs("report-date").addEventListener("change", refreshAll);
}

async function init() {
  qs("report-date").value = todayIso();
  setupTabs();
  setupClicks();
  await loadLinks();
  await loadHealth();
  await refreshAll();
}

init().catch(err => {
  console.error(err);
  document.body.insertAdjacentHTML("beforeend", `<p style="color:#ec7063;padding:1rem">Failed to load dashboard: ${err.message}</p>`);
});

const state = { events: [], selectedEvent: null };

function todayIso() {
  return new Date().toISOString().slice(0, 10);
}

function qs(id) { return document.getElementById(id); }

function formatTime(ts) {
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

function labelType(t) { return t.replace(/_/g, " "); }

function scoreLine(e) {
  return `<span class="scores"><span class="score-p">P:${e.priority_score || 0}</span><span class="score-c">C:${e.concern_score || 0}</span><span class="score-ct">Ct:${e.content_score || 0}</span><span>Nv:${e.novelty_score || 0}</span></span>`;
}

function mediaUrl(file) {
  if (!file) return null;
  const rel = file.replace(/^storage[\\/]/, "").replace(/\\/g, "/");
  return `/api/media?path=${encodeURIComponent(rel)}`;
}

function renderEventItem(e) {
  const thumb = e.source_files?.find(f => f.match(/\.(jpg|jpeg|png)$/i));
  const review = e.review_status ? ` · ${e.review_status}` : "";
  return `<li data-id="${e.id}">
    <div class="event-type">${labelType(e.event_type)}${review}</div>
    <div class="event-time">${formatTime(e.start_time)} – ${formatTime(e.end_time)}</div>
    <div>${e.summary}</div>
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
  } catch {
    badge.textContent = "Health unavailable";
    badge.className = "badge bad";
  }
}

async function loadToday() {
  const data = await api("/api/today");
  const s = data.summary;
  qs("summary-cards").innerHTML = [
    ["Events", s.total_events],
    ["Review pending", s.review_pending_count],
    ["Alerts", s.alert_count],
    ["Event types", Object.keys(s.by_type).length],
  ].map(([label, value]) => `<div class="card"><div class="value">${value}</div><div class="label">${label}</div></div>`).join("");

  qs("top-priority").innerHTML = (s.top_priority || []).map(renderEventItem).join("") || "<li>No events</li>";
  qs("top-content").innerHTML = (s.top_content || []).slice(0, 5).map(renderEventItem).join("") || "<li>No content events</li>";
  qs("zone-summary").innerHTML = Object.entries(s.zone_counts || {})
    .sort((a, b) => b[1] - a[1])
    .map(([zone, count]) => `<li>${zone}: ${count}</li>`).join("") || "<li>No zone-tagged events</li>";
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
  const data = await api("/api/content/top10");
  qs("content-grid").innerHTML = (data.clips || []).map((e, i) => {
    const img = e.source_files?.find(f => f.match(/\.(jpg|jpeg|png)$/i));
    const src = img ? mediaUrl(img) : "";
    return `<article class="content-card" data-id="${e.id}">
      ${src ? `<img src="${src}" alt="" />` : `<div style="height:160px;background:#111"></div>`}
      <div class="body">
        <div class="rank">#${i + 1} · Content ${e.content_score || 0}</div>
        <div class="event-type">${labelType(e.event_type)}</div>
        <div class="event-time">${formatTime(e.start_time)}</div>
        <div>${e.summary}</div>
      </div>
    </article>`;
  }).join("") || "<p>No content candidates</p>";
}

async function loadOperations() {
  const [today, review] = await Promise.all([api("/api/today"), api("/api/review")]);
  qs("review-list").innerHTML = (review.pending || []).map(renderEventItem).join("")
    || "<li>No events pending review</li>";
  const concerns = (today.summary.top_concern || []).filter(e => e.concern_score >= 50 || e.requires_review);
  qs("concern-list").innerHTML = concerns.map(renderEventItem).join("") || "<li>No elevated concerns</li>";
}

function openModal(eventId) {
  const e = state.events.find(x => x.id === eventId) || findEventInDomLists(eventId);
  if (!e) return;
  state.selectedEvent = e;
  qs("modal-title").textContent = labelType(e.event_type);
  qs("modal-summary").textContent = e.summary;
  qs("modal-scores").innerHTML = scoreLine(e);
  const img = e.source_files?.find(f => f.match(/\.(jpg|jpeg|png)$/i));
  qs("modal-media").innerHTML = img ? `<img src="${mediaUrl(img)}" alt="snapshot" />` : "<p>No snapshot linked</p>";
  qs("modal").classList.remove("hidden");
}

function findEventInDomLists(eventId) {
  return null;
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
    if (li && li.dataset.id) openModal(li.dataset.id);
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
  await loadHealth();
  await refreshAll();
}

init().catch(err => {
  console.error(err);
  document.body.insertAdjacentHTML("beforeend", `<p style="color:#ec7063;padding:1rem">Failed to load dashboard: ${err.message}</p>`);
});

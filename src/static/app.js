const view = document.querySelector("#view");
const notice = document.querySelector("#notice");
const editor = document.querySelector("#editor");
const removal = document.querySelector("#removal");
const form = document.querySelector("#serviceForm");
const paths = {
  services: "M3 4h18v6H3z M3 14h18v6H3z M6 7h1 M6 17h1",
  normal: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M8 12l3 3 5-6",
  clock: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 6v6l4 2",
  unavailable: "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M9 9l6 6m0-6-6 6",
  refresh: "M20 10a8.3 8.3 0 0 0-14-4L3 9m0-6v6h6 M4 14a8.3 8.3 0 0 0 14 4l3-3m0 6v-6h-6",
  add: "M5 12h14M12 5v14",
  edit: "m4 16 12-12a2.83 2.83 0 0 1 4 4L8 20l-5 1z M14 6l4 4",
  delete: "M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7",
  back: "M20 12H4m7-7-7 7 7 7",
  endpoint: "m7 7-5 5 5 5m10-10 5 5-5 5M14 4l-4 16",
};
const icon = key => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[key]}"/></svg>`;
const escapeHTML = value => String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;")
  .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
const badge = status => `<span class="badge ${status}">${status}</span>`;
const ms = value => value == null ? "No data" : `${Number(value.toFixed(2))} ms`;
const seconds = value => value == null ? "No data" : `${Number((value / 1000).toFixed(2))} s`;
const stamp = date => date != null ? new Date(date).toISOString().slice(0, 19).replace("T", " ") : "No data";
const clock = date => stamp(date).slice(11);
const uptime = s => s.evaluated_checks ? `${s.estimated_uptime_percent.toFixed(2)}%` : "No data";
const ratio = s => `${s.successful_checks}/${s.evaluated_checks}`;
let services = [];
let selectedId;
let pending;
let chartObserver;

function responseLabel(check) {
  if (!check) return "No data";
  if (check.error_type === "timeout") return `Timeout (${check.timeout_seconds} s)`;
  if (check.error_type === "connection_failure") return "Connection failure";
  if (check.error_type === "http_error") return `HTTP ${check.http_status}`;
  return ms(check.elapsed_ms);
}

function overview(data) {
  const symbols = {"Total Services": "services", Normal: "normal", Slow: "clock", Unavailable: "unavailable"};
  const cards = Object.entries(data.counts).map(([label, count]) => `
    <article><span class="tile ${label}">${icon(symbols[label])}</span>
      <div><small>${label}</small><strong>${count}</strong></div></article>`).join("");
  const rows = data.services.map(s => `<tr>
    <td><div class="identity"><span class="tile">${icon("endpoint")}</span>
      <div><a href="#service/${s.id}">${escapeHTML(s.name)}</a><small>${escapeHTML(s.url)}</small></div></div></td>
    <td>${badge(s.status)}</td>
    <td data-label="Last response">${responseLabel(s.latest)}</td>
    <td data-label="7-day uptime">${uptime(s)} ${s.evaluated_checks ? `<small>${ratio(s)} checks passed</small>` : ""}</td>
    <td data-label="Last check (UTC)">${s.latest ? `${clock(s.latest.started_at)}<small>${stamp(s.latest.started_at).slice(0,10)}</small>` : "No data"}</td>
    <td><div class="actions">
      <a href="#service/${s.id}" aria-label="View details for ${escapeHTML(s.name)}">View details</a>
      <button data-edit="${s.id}" title="Edit service" aria-label="Edit ${escapeHTML(s.name)}">${icon("edit")}</button>
      <button data-delete="${s.id}" title="Delete service" aria-label="Delete ${escapeHTML(s.name)}">${icon("delete")}</button>
    </div></td></tr>`).join("");
  const table = `<table><thead><tr><th>Service name</th><th>Status</th><th>Last response</th>
    <th>7-day uptime</th><th>Last check (UTC)</th><th>Actions</th></tr></thead><tbody>${rows}</tbody></table>`;
  return `<div class="title"><h1>API Monitoring Dashboard</h1>
      <button data-add class="primary">${icon("add")}Add Service</button></div>
    <div class="summary">${cards}</div>
    <section class="services"><div class="section-head"><h2>Monitored services</h2>
      <span>${icon("clock")}Refreshes every 5 s</span></div>
      ${rows ? table : `<div class="empty"><span class="tile">${icon("services")}</span>
        <strong>No services yet</strong>Add a local health URL to start monitoring.</div>`}
    </section>`;
}

function statistic(label, value, extra = "") {
  return `<div><small>${label}</small><strong>${value}</strong>${extra ? `<small>${extra}</small>` : ""}</div>`;
}

function history(title, columns, rows, empty) {
  const body = rows.map(row => {
    const cells = row.map((value, index) => `<td data-label="${columns[index]}">${value}</td>`);
    return `<tr>${cells.join("")}</tr>`;
  });
  return `<section class="history"><div class="section-head"><h2>${title}</h2><span>Last 7 days · UTC</span></div>
    ${rows.length ? `<div class="scroll"><table><thead><tr>${columns.map(c => `<th>${c}</th>`).join("")}</tr></thead>
      <tbody>${body.join("")}</tbody></table></div>` : `<p class="empty">${empty}</p>`}</section>`;
}

function detail(s) {
  const period = s.observed_from ? `${stamp(s.observed_from)} – ${stamp(s.observed_to)} UTC` : "No data";
  const incidents = s.incidents.map(i => [
    badge(i.recovered_at ? "Closed" : "Open") + (i.uncertain ? '<small class="warning">Uncertain</small>' : ""),
    stamp(i.started_at), i.recovered_at ? stamp(i.recovered_at) : "Awaiting recovery",
    i.recovered_at ? seconds(i.window_duration_ms) : "Ongoing",
  ]);
  const errors = s.errors.map(e => [
    stamp(e.started_at), responseLabel(e), e.http_status ?? "No status", ms(e.elapsed_ms),
  ]);
  return `<a class="back" href="#overview">${icon("back")}Back to dashboard</a>
    <div class="title"><div><div class="service-title"><h1>${escapeHTML(s.name)}</h1>${badge(s.status)}</div>
      <p class="url">${escapeHTML(s.url)}</p></div><button data-edit="${s.id}">${icon("edit")}Edit service</button></div>
    <div class="settings"><span>Check interval <b>${s.interval_seconds} s</b></span>
      <span>Timeout <b>${s.timeout_seconds} s</b></span><span>Slow threshold <b>${s.slow_threshold_ms} ms</b></span>
      <span>Last check <b>${s.latest ? stamp(s.latest.started_at) + " UTC" : "No data"}</b></span></div>
    <section><div class="section-head"><h2>Availability</h2><span>Last 7 days</span></div>
      <div class="statistics">
        ${statistic("Estimated uptime", uptime(s), ratio(s) + " checks passed")}
        ${statistic("Skipped checks", s.skipped_checks)}
        ${statistic("Incidents", s.incident_count, s.open_incidents + " open")}
        ${statistic("Estimated downtime", seconds(s.closed_incident_duration_ms), "Closed incidents only")}
      </div><div class="coverage"><span>Observed period: ${period}</span>
        ${s.interval_changed ? '<span class="warning">Check interval changed</span>' : ""}
        ${s.observation_gap_pending || s.observation_gap_count ? '<span class="warning">Observation gap · coverage uncertain</span>' : ""}
      </div></section>
    <section><div class="section-head"><h2>Response time</h2><span>Last 24 hours · UTC</span></div>
      <div class="statistics">${statistic("Last response", responseLabel(s.latest))}
        ${statistic("Minimum", ms(s.min_successful_latency_ms))}
        ${statistic("Average", ms(s.average_successful_latency_ms))}
        ${statistic("Maximum", ms(s.max_successful_latency_ms))}</div>
      <div class="legend"><span><i class="normal"></i>Normal</span><span><i class="slow"></i>Slow</span>
        <span><i class="failed"></i>Failure</span><span><i class="limit"></i>Current threshold · ${s.slow_threshold_ms} ms</span></div>
      <div class="chart"></div></section>
    ${history("Incident history", ["Status", "Started", "Recovered", "Downtime in window"], incidents, "No incidents in the last 7 days.")}
    ${history("Error history", ["Check started", "Reason", "HTTP status", "Elapsed time"], errors, "No errors in the last 7 days.")}`;
}

function drawChart(container, service) {
  const samples = service.chart;
  if (!samples.some(p => p.result !== "Skipped")) {
    container.innerHTML = '<p class="empty">No data in the last 24 hours.</p>';
    return;
  }
  const width = Math.max(270, container.clientWidth - 34);
  const height = 245;
  const left = 60, right = width - 35, top = 26, bottom = height - 54;
  const start = Date.parse(samples[0].time);
  const end = Date.parse(samples.at(-1).time);
  const span = end - start;
  const threshold = service.slow_threshold_ms;
  const peak = samples.reduce((max, p) => Math.max(max, p.elapsed_ms ?? 0), threshold);
  const unit = Math.pow(10, Math.floor(Math.log10(peak / 4)));
  const ceiling = Math.ceil(peak / 4 / unit) * unit * 4;
  const x = time => span ? left + (time - start) / span * (right - left) : (left + right) / 2;
  const y = value => bottom - (bottom - top) * value / ceiling;
  const parts = [`<svg class="plot" role="img" aria-label="Response time in milliseconds by UTC time" viewBox="0 0 ${width} ${height}"><text x="6" y="13">ms</text>`];
  for (let i = 0; i <= 4; i++) {
    const value = ceiling * i / 4;
    parts.push(`<path stroke="#dfe6ef" d="M${left} ${y(value)}H${right}"/>
      <text x="${left-9}" y="${y(value)+4}" text-anchor="end">${Number(value.toPrecision(4))}</text>`);
  }
  const ticks = span ? Math.max(1, Math.min(8, Math.floor((right-left)/95), Math.floor(span/1000))) : 0;
  for (let i = 0; i <= ticks; i++) {
    const time = start + (ticks ? span * i / ticks : 0);
    const label = span && span < 1000 ? new Date(time).toISOString().slice(14,23) : clock(time);
    parts.push(`<text text-anchor="middle" x="${x(time)}" y="${height-23}">${label}</text>`);
  }
  parts.push(`<path stroke="#ae6807" stroke-width="1.5" stroke-dasharray="6 5" d="M${left} ${y(threshold)}H${right}"/>
    <text text-anchor="middle" x="${(left+right)/2}" y="${height-3}">Time (UTC)</text>`);
  let previous;
  let path = "";
  const marks = [];
  for (const point of samples) {
    const time = Date.parse(point.time);
    const px = x(time);
    if (point.result === "Skipped") {
      previous = null;
      continue;
    }
    const title = `<title>${stamp(time)} UTC · ${responseLabel(point)}</title>`;
    if (point.result === "Unavailable") {
      marks.push(`<path stroke="#c23239" stroke-width="2.6" d="M${px-4} ${bottom+6}l8 8m0-8-8 8">${title}</path>`);
      previous = null;
      continue;
    }
    const py = y(point.elapsed_ms);
    const connected = previous && !point.observation_gap &&
      time - previous.time <= 1500 * Math.max(previous.interval, point.interval_seconds);
    path += `${connected ? "L" : "M"}${px.toFixed(2)} ${py.toFixed(2)}`;
    if (point.result === "Slow") {
      marks.push(`<path fill="#bc7005" d="M${px} ${py-5}l5 5-5 5-5-5z">${title}</path>`);
    } else if (!connected || samples.length < 180) {
      marks.push(`<circle cx="${px}" cy="${py}" r="3.4" fill="#205ccb">${title}</circle>`);
    }
    previous = {time, interval: point.interval_seconds};
  }
  if (path) parts.push(`<path d="${path}" fill="none" stroke="#205ccb" stroke-width="2" stroke-linejoin="round"/>`);
  container.innerHTML = parts.join("") + marks.join("") + "</svg>";
}

async function request(url, options = {}) {
  const response = await fetch(url, {cache: "no-store", ...options});
  if (response.status === 204) return;
  const body = await response.json();
  if (!response.ok) {
    const message = Array.isArray(body.detail) ? body.detail[0].msg : body.detail;
    throw new Error(message || "Request failed. Please try again.");
  }
  return body;
}

function showError(element, message) {
  element.textContent = message;
  element.hidden = !message;
}

async function refresh() {
  const match = location.hash.match(/^#service\/(\d+)$/);
  const url = match ? `/dashboard/${match[1]}` : "/dashboard";
  pending?.abort();
  pending = new AbortController();
  const {signal} = pending;
  try {
    const data = await request(url, {signal});
    if (signal.aborted) return;
    const positions = [...view.querySelectorAll(".scroll")].map(element => [element.scrollLeft, element.scrollTop]);
    const focused = document.activeElement;
    const focusIndex = [...view.querySelectorAll("a,button")].indexOf(focused);
    chartObserver?.disconnect();
    services = match ? [data.service] : data.services;
    view.innerHTML = match ? detail(data.service) : overview(data);
    view.querySelectorAll(".scroll").forEach((element, i) => {
      if (positions[i]) element.scrollTo(...positions[i]);
    });
    if (focusIndex >= 0) view.querySelectorAll("a,button")[focusIndex]?.focus({preventScroll: true});
    if (match) {
      const chart = view.querySelector(".chart");
      chartObserver = new ResizeObserver(() => drawChart(chart, data.service));
      chartObserver.observe(chart);
    }
    document.querySelector("#updated").textContent = `Updated ${clock(data.as_of)} UTC`;
    showError(notice, "");
  } catch (error) {
    if (signal.aborted) return;
    if (match && error.message === "Service not found.") {
      location.hash = "overview";
      return;
    }
    showError(notice, "Could not refresh the dashboard. Check that the monitor is running.");
  }
}

function openEditor(service) {
  selectedId = service?.id;
  form.reset();
  if (service) {
    for (const input of form.querySelectorAll("[name]")) input.value = service[input.name];
  } else {
    const available = [...form.elements.url.options].find(o => !services.some(s => s.url === o.value));
    if (available) form.elements.url.value = available.value;
  }
  document.querySelector("#editorTitle").textContent = service ? "Edit service" : "Add Service";
  form.querySelector(".primary").textContent = service ? "Save changes" : "Add Service";
  showError(form.querySelector("[role=alert]"), "");
  editor.showModal();
}

view.addEventListener("click", event => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.hasAttribute("data-add")) return openEditor();
  const service = services.find(s => s.id === Number(button.dataset.edit || button.dataset.delete));
  if (!service) return;
  if (button.dataset.edit) return openEditor(service);
  selectedId = service.id;
  document.querySelector("#deleteName").textContent = service.name;
  showError(removal.querySelector("[role=alert]"), "");
  removal.showModal();
});

async function save(event) {
  event.preventDefault();
  const dialog = event.target.closest("dialog");
  const button = event.submitter || event.target.querySelector("button:last-child");
  const error = dialog.querySelector("[role=alert]");
  const options = {method: "DELETE"};
  if (dialog === editor) {
    const settings = Object.fromEntries(new FormData(form));
    settings.name = settings.name.trim();
    if (!settings.name) return showError(error, "Enter a service name.");
    for (const field of ["interval_seconds", "timeout_seconds", "slow_threshold_ms"]) {
      settings[field] = Number(settings[field]);
      if (!Number.isFinite(settings[field]) || settings[field] <= 0) {
        return showError(error, "Enter a positive number for each timing value.");
      }
    }
    if (settings.slow_threshold_ms >= settings.timeout_seconds * 1000) {
      return showError(error, "The slow threshold must be below the timeout in milliseconds.");
    }
    options.method = selectedId ? "PUT" : "POST";
    options.headers = {"Content-Type": "application/json"};
    options.body = JSON.stringify(settings);
  }
  button.disabled = true;
  try {
    await request(selectedId ? `/services/${selectedId}` : "/services", options);
    dialog.close();
    await refresh();
  } catch (err) {
    showError(error, err.message);
  } finally {
    button.disabled = false;
  }
}

for (const dialog of [editor, removal]) {
  dialog.querySelector("[data-cancel]").onclick = () => dialog.close();
  dialog.querySelector("form").onsubmit = save;
}
const refreshButton = document.querySelector("#refresh");
refreshButton.innerHTML = icon("refresh");
refreshButton.onclick = refresh;
window.addEventListener("hashchange", () => {
  window.scrollTo(0, 0);
  refresh();
});
refresh();
setInterval(refresh, 5000);

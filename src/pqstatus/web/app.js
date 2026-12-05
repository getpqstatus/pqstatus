"use strict";
const API = "api/v1/";
const SHORT = {"tls-hybrid-kex":"PQ TLS","ssh-hybrid-kex":"PQ SSH","ml-kem":"ML-KEM","ml-dsa":"ML-DSA","slh-dsa":"SLH-DSA"};
const app = document.getElementById("app");
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let INDEX = null;

function statusPill(status, dflt) {
  const label = status === "supported" ? (dflt === true ? "✓ on by default" : dflt === false ? "✓ needs config" : "✓ supported")
    : status === "unsupported" ? "✗ not supported" : "? unknown";
  return `<span class="pill s-${esc(status)} d-${dflt === true}">${label}</span>`;
}

function sinceText(since, max) {
  let parts = Object.entries(since || {}).filter(([, s]) => s.supported)
    .map(([variant, s]) => `${variant ? esc(variant) + ": " : ""}since ${esc(s.supported)}${s.confirmed ? "" : " (earlier releases not tested)"}` +
      (s.default && s.default !== s.supported ? `, default since ${esc(s.default)}` : ""));
  if (max && parts.length > max) parts = [...parts.slice(0, max), `+${parts.length - max} more lines`];
  return parts.length ? `<span class="since">${parts.join(" · ")}</span>` : "";
}

function renderIndex() {
  const caps = Object.keys(INDEX.capabilities);
  const used = caps.filter(c => INDEX.products.some(p => p.capabilities[c]));
  const cats = [...new Set(INDEX.products.map(p => p.category))].sort();
  app.innerHTML = `
    <div class="controls">
      <input type="search" id="q" placeholder="Search products… (nginx, openssl, go, java)" aria-label="Search">
      <a class="guide-link" href="#/endpoints">Public endpoints →</a>
      <select id="cat" aria-label="Category"><option value="">All categories</option>${cats.map(c => `<option>${esc(c)}</option>`).join("")}</select>
    </div>
    <table><thead><tr><th>Product</th><th>Latest tested</th>${used.map(c => `<th title="${esc(INDEX.capabilities[c])}">${esc(SHORT[c] || c)}</th>`).join("")}</tr></thead>
    <tbody id="rows"></tbody></table>
    <p class="muted small">Updated ${esc(INDEX.generated)} · ${INDEX.products.length} products ·
      ${INDEX.products.reduce((n, p) => n + p.versions, 0)} versions tracked</p>`;
  const draw = () => {
    const q = document.getElementById("q").value.toLowerCase().trim();
    const cat = document.getElementById("cat").value;
    document.getElementById("rows").innerHTML = INDEX.products
      .filter(p => (!q || (p.name + " " + p.id + " " + (p.description || "")).toLowerCase().includes(q)) && (!cat || p.category === cat))
      .map(p => `<tr class="row" data-id="${esc(p.id)}"><td><strong>${esc(p.name)}</strong><br><span class="cat">${esc(p.category)}</span></td>
        <td>${esc(p.latest_version || "–")}</td>
        ${used.map(c => { const s = p.capabilities[c]; return `<td>${s ? statusPill(s.latest_status, s.latest_default) + sinceText(s.since, 2) : '<span class="muted">n/a</span>'}</td>`; }).join("")}</tr>`).join("")
      || `<tr><td colspan="${used.length + 2}" class="muted">No matching products.</td></tr>`;
  };
  document.getElementById("q").addEventListener("input", draw);
  document.getElementById("cat").addEventListener("change", draw);
  document.getElementById("rows").addEventListener("click", e => {
    const tr = e.target.closest("tr.row"); if (tr) location.hash = "#/p/" + tr.dataset.id;
  });
  draw();
}

async function renderProduct(id) {
  app.innerHTML = '<p class="muted">Loading…</p>';
  const r = await fetch(API + "products/" + encodeURIComponent(id) + ".json");
  if (!r.ok) { app.innerHTML = `<p>Unknown product. <a href="#/">Back</a></p>`; return; }
  const p = await r.json();
  const caps = Object.keys(p.capabilities);
  const cell = res => {
    if (!res) return '<span class="muted">–</span>';
    const meta = res.method ? `<br><span class="pill ${esc(res.method)}">${esc(res.method)}</span> <span class="muted small">${esc((res.checked_at || "").slice(0, 10))}</span>` : "";
    const cfg = res.config ? `<br><code>${esc(res.config)}</code>` : "";
    const det = res.details && Object.keys(res.details).length
      ? `<details><summary>evidence</summary><div class="small">${Object.entries(res.details).map(([k, v]) => `${esc(k)}: <code>${esc(v)}</code>`).join("<br>")}${res.source ? `<br><a href="${esc(res.source)}" rel="noopener">source</a>` : ""}</div></details>`
      : (res.source ? `<br><a class="small" href="${esc(res.source)}" rel="noopener">source</a>` : "");
    const err = res.status === "unknown" && res.attempts ? `<br><span class="muted small">${res.attempts} inconclusive attempt(s)</span>` : "";
    return statusPill(res.status, res.default) + cfg + meta + det + err;
  };
  app.innerHTML = `<a class="back" href="#/">← all products</a>
    <h2>${esc(p.name)}</h2>
    <p class="muted">${esc(p.description || "")} ${p.homepage ? `· <a href="${esc(p.homepage)}" rel="noopener">homepage</a>` : ""}</p>
    ${p.notes ? `<p class="small">${esc(p.notes)}</p>` : ""}
    <p>${caps.map(c => `<strong>${esc(SHORT[c] || c)}</strong>: ${statusPill(p.capabilities[c].latest_status, p.capabilities[c].latest_default)}${sinceText(p.capabilities[c].since)}`).join("<br>")}</p>
    <p><a class="guide-link" href="guides/${esc(p.id)}/">How to enable post-quantum crypto in ${esc(p.name)} →</a></p>
    <p class="small">Badge: <code>![PQ](https://getpqstatus.github.io/pqstatus/badges/${esc(p.id)}/${esc(caps[0])}.svg)</code></p>
    <table><thead><tr><th>Version</th><th>Released</th>${caps.map(c => `<th>${esc(SHORT[c] || c)}</th>`).join("")}</tr></thead>
    <tbody>${p.version_list.map(v => `<tr><td><strong>${esc(v.version)}</strong></td><td class="small">${esc(v.released || "")}</td>${caps.map(c => `<td>${cell(v.capabilities[c])}</td>`).join("")}</tr>`).join("")}</tbody></table>`;
}

async function renderEndpoints() {
  app.innerHTML = '<p class="muted">Loading…</p>';
  const r = await fetch(API + "endpoints.json");
  if (!r.ok) { app.innerHTML = `<p>No endpoint data yet. <a href="#/">Back</a></p>`; return; }
  const d = await r.json();
  const pill = e => !e.status ? '<span class="pill s-unknown">? not checked yet</span>'
    : e.status === "supported" ? `<span class="pill s-supported d-${e.preferred === true}">✓ ${e.preferred === true ? "PQ preferred" : e.preferred === false ? "PQ if asked" : "supported"}</span>`
    : '<span class="pill s-unsupported">✗ no PQ</span>';
  const groups = [...new Set(d.endpoints.map(e => e.group))];
  app.innerHTML = `<a class="back" href="#/">← products</a><h2>Public endpoints</h2>
    <p class="muted">Observed nightly with one handshake that offers <em>only</em> post-quantum key exchange, and one that offers
    PQ and classical groups like a browser (does the endpoint <em>prefer</em> PQ?). These are dated observations: a service can change any day.</p>
    <table><thead><tr><th>Endpoint</th><th>Status</th><th>Negotiated</th><th>First seen with PQ</th><th>Last checked</th></tr></thead><tbody>
    ${groups.map(g => `<tr><th colspan="5" class="grp">${esc(g)}</th></tr>` + d.endpoints.filter(e => e.group === g).map(e => `<tr>
      <td><strong>${esc(e.name)}</strong><br><code class="small">${esc(e.endpoint)}</code></td><td>${pill(e)}</td>
      <td class="small">${esc(e.preferred_group || e.negotiated || "")}</td><td class="small">${esc(e.first_seen_supported || "")}</td>
      <td class="small">${esc((e.last_checked || "").slice(0, 10))}${e.last_error ? `<br><span class="muted">last attempt failed</span>` : ""}</td></tr>`).join("")).join("")}
    </tbody></table>`;
}

async function route() {
  if (!INDEX) INDEX = await (await fetch(API + "index.json")).json();
  const m = location.hash.match(/^#\/p\/(.+)$/);
  if (m) renderProduct(decodeURIComponent(m[1]));
  else if (location.hash === "#/endpoints") renderEndpoints();
  else renderIndex();
  window.scrollTo(0, 0);
}
window.addEventListener("hashchange", route);
route().catch(e => { app.innerHTML = `<p>Failed to load data: ${esc(e.message)}</p>`; });

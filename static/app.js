// Educated Guess: front end. Plain JS, no build step.
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const state = { screen: "today", attempt: null, case: null, timer: null, started: 0, tree0: "", traceScope: null };

async function api(path, body) {
  let r;
  try {
    r = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  } catch {
    throw new Error("Can't reach the Educated Guess server. Check it's still running, then reload this page.");
  }
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || "something went wrong");
  return j;
}

function show(name) {
  state.screen = name;
  for (const s of document.querySelectorAll(".screen")) s.hidden = s.id !== `screen-${name}`;
  for (const b of document.querySelectorAll("[data-nav]")) b.classList.toggle("active", b.dataset.nav === name || (name === "case" && b.dataset.nav === "today"));
  if (name !== "case") stopTimer();
  window.scrollTo(0, 0);
}

function fmtSecs(s) { s = Math.max(0, Math.round(s)); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; }
function stopTimer() { clearInterval(state.timer); state.timer = null; }
const dots = (n) => "●".repeat(n) + "○".repeat(5 - n);
const factorText = (f, dir) => f == null ? "?" : (f < 1.05 ? "spot on" : `${f}x ${dir === "high" ? "too high" : "too low"}`);

function setMode(d) { state.live = d.mode === "live"; }

// ---------- today ----------
async function loadToday(force) {
  const d = force ? await api("/api/set/new", {}) : await api("/api/today");
  setMode(d);
  setDue(d.due_cards);
  const s = d.set;
  const done = s.cases.filter((c) => c.attempt).length;
  const day = new Date(s.day).toLocaleDateString(undefined, { weekday: "long", day: "numeric", month: "long" });
  $("#screen-today").innerHTML = `
    <div class="page-head">
      <div><h2>Recent Guesstimate List</h2>
        <div class="sub">${esc(day)} · ${done} of ${s.cases.length} done</div></div>
      <div class="actions">${state.live ? `<button id="btn-fresh" class="ghost" title="Claude searches recently published figures for new cases">Find fresh cases</button>` : ""}
        <button id="btn-newset" class="ghost">New set</button></div>
    </div>
    <p id="fresh-msg" class="status-msg"></p>
    <div class="case-grid">${s.cases.map(caseCard).join("")}</div>
    ${s.rejected.length ? `<details class="rejected"><summary>${s.rejected.length} candidate${s.rejected.length > 1 ? "s" : ""} rejected at the quality gate</summary>
      <ul>${s.rejected.map((r) => `<li><b>${esc(r.question)}</b>: ${esc(r.problem)}. ${esc(r.detail)}</li>`).join("")}</ul></details>` : ""}
    <div class="card byo">
      <h3 class="card-title">Bring your own case</h3>
      <p class="hint">Type a topic you want to practise. The vetter checks whether there's a published answer to score you against, and whether you can reason your way to a good guess.</p>
      <div class="byo-row">
        <select id="byo-market" aria-label="Market"><option value="IN">India</option><option value="SG">Singapore</option></select>
        <input id="byo-q" placeholder="e.g. How many bird species are there in India?">
        <button id="byo-go" class="primary">Check it</button>
      </div>
      <p id="byo-err" class="error"></p>
      <div id="byo-out"></div>
    </div>`;
  $("#btn-newset").onclick = () => loadToday(true);
  if ($("#btn-fresh")) $("#btn-fresh").onclick = async () => {
    $("#btn-fresh").disabled = true; $("#fresh-msg").textContent = "Searching recent statistics and filings. This takes a minute or two…";
    try {
      const r = await api("/api/set/fresh", {});
      await loadToday();
      $("#fresh-msg").textContent = `${r.added.length} fresh case${r.added.length === 1 ? "" : "s"} added` +
        (r.rejected.length ? `; ${r.rejected.length} rejected at the quality gate (${r.rejected.map((x) => x.problem).join(", ")}).` : ".");
    } catch (e) { $("#fresh-msg").textContent = e.message; $("#btn-fresh").disabled = false; }
  };
  $("#byo-go").onclick = vetTopic;
  $("#byo-q").onkeydown = (e) => { if (e.key === "Enter") vetTopic(); };
  for (const b of document.querySelectorAll("[data-start]")) b.onclick = () => startCase(b.dataset.start);
  for (const b of document.querySelectorAll("[data-open]")) b.onclick = () => openAttempt(b.dataset.open);
}

function caseCard(c) {
  const a = c.attempt;
  return `<div class="card case-card">
    <div class="tags"><span class="tag mkt">${esc(c.market_name)}</span><span class="tag">${esc(c.industry)}</span>${c.scored ? "" : '<span class="tag warn">Logic only</span>'}${c.fresh ? '<span class="tag fresh" title="Found from a recent published source">Fresh</span>' : ""}</div>
    <div class="q">${esc(c.question)}</div>
    <div class="case-foot">
      ${a ? `<span><span class="outcome ${a.factor == null ? "" : a.factor <= 1.1 ? "near" : "far"}">${a.factor != null ? a.factor + "x off" : "Reviewed"}</span>
              <button class="link small" data-open="${a.id}" style="margin-left:8px">See the review</button></span>`
          : `<button class="primary" data-start="${c.id}">Start case</button>`}
      <span class="diff" title="Difficulty ${c.difficulty} of 5">${dots(c.difficulty)}</span>
    </div>
  </div>`;
}

// ---------- bring your own case ----------
const srcName = (a) => (a.source || "").replace(/\s*\(https?:[^)]*\)\s*$/, "") || a.url;
async function vetTopic() {
  const question = $("#byo-q").value, market = $("#byo-market").value;
  $("#byo-err").textContent = ""; $("#byo-go").disabled = true;
  $("#byo-out").innerHTML = `<p class="muted small">Looking for a published answer. This can take up to a minute…</p>`;
  try {
    const v = await api("/api/custom/vet", { question, market });
    const a = v.answerable, vd = v.verdict, p = v.proposal;
    const asked = p && p.question !== v.question ? `<p class="small">It would be asked as: <b>${esc(p.question)}</b></p>` : "";
    let body;
    if (vd.can_add && vd.scored) {
      body = `<div class="callout good"><h4>✓ Yes, a published answer was found.</h4>
          <div class="small">Source: ${a.url ? `<a href="${esc(a.url)}" target="_blank" rel="noopener noreferrer">${esc(srcName(a))}</a>` : esc(srcName(a))}</div></div>
        ${asked}
        <div class="row"><span>Add it to the list?</span><button id="byo-add" class="primary">Add it</button><button id="byo-no" class="ghost">Not now</button></div>`;
    } else if (vd.can_add) {
      body = `<div class="callout amber"><h4>✗ No, there's no published answer to score you against.</h4>
          <div class="small">You can still practise the reasoning; you'll get a logic review but no score.</div></div>
        ${asked}
        <div class="row"><span>Add it for a logic review only?</span><button id="byo-add" class="primary">Add it</button><button id="byo-no" class="ghost">Not now</button></div>`;
    } else {
      const why = a.status === "no" ? a.headline : v.reasonable.headline;
      body = `<div class="callout"><h4>✗ No, this won't work as a case.</h4><div class="small">${esc(why)}</div></div>
        ${v.rewrites.length ? `<p class="small"><b>Try instead:</b> ${v.rewrites.map((w) => `<button class="link" data-rewrite="${esc(w)}">${esc(w)}</button>`).join(" · ")}</p>` : ""}`;
    }
    $("#byo-out").innerHTML = body + `<p class="note"><button class="link" id="byo-trace">What the vetter did</button></p>`;
    for (const b of document.querySelectorAll("[data-rewrite]")) b.onclick = () => { $("#byo-q").value = b.dataset.rewrite; vetTopic(); };
    $("#byo-trace").onclick = () => openTraces(v.scope);
    if (vd.can_add) {
      $("#byo-no").onclick = () => { $("#byo-out").innerHTML = ""; };
      $("#byo-add").onclick = async () => {
        const d = await api("/api/custom/add", { question, market, scope: v.scope });
        await loadToday(); startCase(d.case_id);
      };
    }
  } catch (e) { $("#byo-err").textContent = e.message; $("#byo-out").innerHTML = ""; }
  finally { $("#byo-go").disabled = false; }
}

function setDue(n) { const p = $("#due-pill"); p.hidden = !n; p.textContent = n; }

// ---------- a case ----------
async function startCase(caseId) {
  const d = await api("/api/attempt/start", { case_id: caseId });
  state.attempt = d.attempt_id; state.case = d.case; state.traceScope = `attempt:${d.attempt_id}`;
  show("case");
  const c = d.case;
  $("#screen-case").innerHTML = `
    <div class="card case-head">
      <div class="head-row">
        <div class="tags"><span class="tag mkt">${esc(c.market_name)}</span><span class="tag">${esc(c.industry)}</span><span class="diff" title="Difficulty ${c.difficulty} of 5">${dots(c.difficulty)}</span></div>
        <div id="timer" class="timer" title="Case interviews usually give about 5 minutes">0:00</div>
      </div>
      <div class="q">${esc(c.question)}</div>
      <div class="case-meta"><span><b>What counts:</b> ${esc(c.definition)}</span><span><b>Answer in:</b> ${esc(c.unit)}</span></div>
    </div>
    <div id="warmup"></div>
    <div id="solve"></div>
    <div id="confirm"></div>
    <div id="review"></div>`;
  if (d.warmup) renderWarmup(d.warmup); else renderSolve();
}

function renderWarmup(w) {
  $("#warmup").innerHTML = `<div class="card warm step">
    <b>Warm-up from your reference deck.</b> This case needs a number you've missed before.
    <div class="recall"><div class="label">${esc(w.label)}?</div>
      <div class="row"><input id="wu-guess" placeholder="Your best recall"><button id="wu-go" class="primary">Check</button>
      <button id="wu-skip" class="link">Skip</button></div>
      <div id="wu-out" class="small"></div></div></div>`;
  $("#wu-go").onclick = async () => {
    const r = await api("/api/deck/recall", { key: w.key, guess: $("#wu-guess").value });
    $("#wu-out").innerHTML = `<p>${r.remembered ? '<span class="ok">Remembered.</span>' : '<span class="off">Not quite.</span>'}
      It's about <b>${esc(r.value_fmt)}</b>. ${esc(r.hook)}</p><button id="wu-next" class="primary">Start the case</button>`;
    $("#wu-next").onclick = () => { $("#warmup").innerHTML = ""; renderSolve(); };
  };
  $("#wu-skip").onclick = () => { $("#warmup").innerHTML = ""; renderSolve(); };
}

function renderSolve() {
  state.started = Date.now();
  stopTimer();
  state.timer = setInterval(() => {
    const t = (Date.now() - state.started) / 1000, el = $("#timer");
    if (!el) return stopTimer();
    el.textContent = fmtSecs(t); el.classList.toggle("over", t > 300);
  }, 500);
  $("#solve").innerHTML = `<div class="card step">
    <div class="field"><label for="reasoning">Talk it through, the way you would in the interview. Give a reason for each number.</label>
    <textarea id="reasoning" rows="7" placeholder="e.g. About 310M households in India, and roughly half own a two-wheeler based on NFHS, so 155M on the road. People keep them about 10 years, so ...&#10;&#10;End with a sanity check.&#10;&#10;(You can also write steps directly as  name = value  lines.)"></textarea></div>
    <div class="form-grid">
      <div><label for="final">Your answer</label><input id="final" placeholder="e.g. 18M, 2 crore, 4.5 lakh"></div>
      <div><label for="low">90% sure it's above</label><input id="low" placeholder="low end"></div>
      <div><label for="high">90% sure it's below</label><input id="high" placeholder="high end"></div>
    </div>
    <p id="solve-err" class="error"></p>
    <button id="btn-read" class="primary">Check my reasoning</button></div>`;
  $("#reasoning").focus();
  $("#btn-read").onclick = submitReasoning;
}

async function submitReasoning() {
  const body = { attempt_id: state.attempt, reasoning: $("#reasoning").value, final: $("#final").value, low: $("#low").value, high: $("#high").value };
  try {
    const d = await api("/api/attempt/read", body);
    stopTimer(); $("#timer").textContent = fmtSecs(d.seconds);
    for (const el of document.querySelectorAll("#solve textarea, #solve input, #solve button")) el.disabled = true;
    state.tree0 = d.tree;
    renderConfirm(d);
  } catch (e) { $("#solve-err").textContent = e.message; }
}

function renderConfirm(d) {
  $("#confirm").innerHTML = `<div class="card step">
    <h3 class="card-title">Is this what you meant?</h3>
    <p class="hint">Your reasoning as a driver tree. Fix anything misread before the review: it's only as good as this reading.
      One step per line (<span class="mono">name = value</span> or <span class="mono">name = a * b</span>), the last line is your answer, and text after <span class="mono">#</span> is your reason.</p>
    <div class="tree-wrap">
      <textarea id="tree" class="mono" rows="${Math.max(5, d.tree.split("\n").length + 1)}" spellcheck="false">${esc(d.tree)}</textarea>
      <div id="tree-vals" class="tree-vals"></div>
    </div>
    <p id="tree-err" class="error"></p>
    <button id="btn-review" class="primary">Looks right: review it</button></div>`;
  paintTree(d);
  let t;
  $("#tree").oninput = () => { clearTimeout(t); t = setTimeout(async () => paintTree(await api("/api/tree/eval", { tree: $("#tree").value })), 250); };
  $("#btn-review").onclick = runReview;
}

function paintTree(d) {
  $("#tree-err").textContent = d.error || "";
  $("#btn-review").disabled = !!d.error || !d.lines.length;
  const n = d.lines.length;
  $("#tree-vals").innerHTML = d.lines.map((l, i) => `<div class="${i === n - 1 ? "final" : ""}"><span>${esc(l.name)}</span><span>${esc(l.value_fmt)}</span></div>`).join("")
    || `<span class="muted">Nothing to evaluate yet.</span>`;
}

async function runReview() {
  $("#btn-review").disabled = true;
  try {
    const r = await api("/api/attempt/review", { attempt_id: state.attempt, tree: $("#tree").value, original_tree: state.tree0 });
    $("#tree").disabled = true;
    $("#review").innerHTML = reviewHtml(r, state.attempt);
    wireDisputes(state.attempt);
    $("#review").scrollIntoView({ behavior: "smooth" });
    api("/api/deck").then((d) => setDue(d.due));
  } catch (e) { $("#tree-err").textContent = e.message; $("#btn-review").disabled = false; }
}

function reviewHtml(r, aid) {
  const findings = r.findings.length ? r.findings.map((f) => `<div class="finding" data-fid="${f.id}">
      <span class="sev ${f.severity}">${f.severity}</span><b>${esc(f.title)}</b>
      <div class="small">${esc(f.detail)}</div>
      <div class="small" style="margin-top:4px"><button class="link" data-dispute="${f.id}">I disagree</button> <span class="disputed"></span></div></div>`).join("")
    : `<p class="muted">No logic problems found.</p>`;
  const rows = r.assumptions.map((a) => `<tr><td>${esc(a.label)}<div class="muted small mono">${esc(a.name)}</div></td>
      <td class="num">${esc(a.yours_fmt)}</td><td class="num">${esc(a.real_fmt)}${a.verified ? ` <a class="small" title="${esc(a.source)}" href="${esc(a.url || "#")}" target="_blank" rel="noopener noreferrer">✓ sourced</a>` : ""}</td>
      ${a.factor == null ? `<td colspan="2" class="small muted">${esc(a.note || "not comparable")}</td>`
        : `<td class="num ${a.factor >= 1.5 ? "off" : "ok"}">${a.factor}x</td>
      <td class="num">${esc(a.fixed_fmt)} ${a.fixed_factor != null ? `<span class="muted small">(${a.fixed_factor}x off)</span>` : ""}</td>`}</tr>`).join("");
  const cards = [...r.new_cards.map((c) => ["New card", c]), ...r.missed_again.map((c) => ["Missed again", c])];
  return `<div class="card step">
    <div class="head-row"><h2>Review</h2><span class="outcome o-${r.outcome}">${esc(r.outcome_label)}</span></div>
    <div class="verdict">
      <div class="stat"><div class="k">Your answer</div><div class="v">${esc(r.yours_fmt)}</div></div>
      <div class="stat"><div class="k">Real answer</div><div class="v">${esc(r.real_fmt)}</div></div>
      <div class="stat"><div class="k">How far off</div><div class="v">${r.scored === false ? "–" : esc(factorText(r.factor, r.direction))}</div></div>
      <div class="stat"><div class="k">90% range</div><div class="v">${r.scored === false ? "–" : r.in_range ? '<span class="ok">Hit</span>' : '<span class="off">Missed</span>'}</div></div>
    </div>
    ${r.scored !== false && r.in_range === false ? "" : `<p class="small muted">${esc(r.range_note)}</p>`}
    ${wrongList(r)}
    <div class="callout good"><h4>Done well</h4><div class="small">${esc(r.good)}</div></div>
    <div class="section"><h3>Logic</h3><p class="hint">${r.reviewed_by === "claude" ? "Reviewed by Claude without seeing the answer. Every number and comparison is worked out in code." : "Reviewed by rules, before looking at the real answer."}</p>${findings}</div>

    <div class="section"><h3>Your assumptions vs. benchmarks</h3>
      ${rows ? `<div class="table-wrap"><table><thead><tr><th>Driver</th><th class="num">You</th><th class="num">Benchmark</th><th class="num">Off by</th><th class="num">Fix only this one</th></tr></thead><tbody>${rows}</tbody></table></div>
        <p class="note">With every checkable driver fixed, your tree gives ${esc(r.all_fixed_fmt)}.${r.unchecked.length ? ` No benchmark to check: ${r.unchecked.map(esc).join(", ")}.` : ""}</p>`
        : `<p class="muted">None of your steps matched a benchmark I hold, so I couldn't check them. Naming steps plainly (households, ownership, lifespan) helps.</p>`}
    </div>

    ${cards.length ? `<div class="section"><h3>Added to your reference deck</h3>${cards.map(([k, c]) => `<div class="cardlet"><b>${k}:</b> ${esc(c.label)} ≈ <b>${esc(c.value_fmt)}</b> ${esc(c.unit !== "share" ? c.unit : "")}<div class="small">${esc(c.hook)} <span class="muted">(you said ${esc(c.you_said)})</span></div><div class="small muted">Source: ${c.url ? `<a href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">${esc(c.source)}</a>` : esc(c.source)}</div></div>`).join("")}</div>` : ""}

    <p class="note section">Answer source: ${esc(r.source || "none found")}. Definition: ${esc(r.definition)}
      ${r.assumptions.some((a) => !a.verified) ? "Benchmarks without ✓ sourced come from a hand-written bank and are unverified." : ""}</p>
    <div class="row"><button class="primary" data-nav-go="today">Back to the list</button><button class="ghost" data-show-traces="${aid}">What the agents did</button></div>
  </div>`;
}

const firstSentence = (t) => (String(t || "").match(/^.*?[.!?](?=\s|$)/) || [t])[0];
function wrongList(r) {
  const items = [];
  const big = r.biggest && r.biggest.title;
  if (big === "Two errors cancelled out") items.push([true, `<b>Two errors cancelled out.</b> ${esc(r.biggest.detail)}`]);
  const findings = [...r.findings].sort((x, y) => (x.severity === "major" ? 0 : 1) - (y.severity === "major" ? 0 : 1));
  for (const f of findings) items.push([f.title === big, `<b>${esc(f.title)}.</b> ${esc(firstSentence(f.detail))}`]);
  for (const a of r.assumptions.filter((a) => a.factor != null && a.factor >= 1.5)) {
    const dir = a.yours > a.real ? "too high" : "too low";
    items.push([big === `Your assumption for ${a.label.toLowerCase()}`,
      `<b>${esc(a.label)}:</b> you used ${esc(a.yours_fmt)}, but it's about ${esc(a.real_fmt)} (${a.factor}x ${dir}).` +
      (a.fixed_fmt && a.fixed_fmt !== "–" ? ` Fixing just this gives ${esc(a.fixed_fmt)}.` : "")]);
  }
  if (r.scored !== false && r.in_range === false) items.push([false, `<b>Your 90% range missed.</b> ${esc(r.range_note)}`]);
  if (!items.length) return `<div class="callout good"><h4>Where you went wrong</h4><div class="small">Nothing significant. Your logic held up and your assumptions were close.</div></div>`;
  items.sort((x, y) => (y[0] ? 1 : 0) - (x[0] ? 1 : 0));
  return `<div class="callout wrong"><h4>Where you went wrong</h4><ul class="wrong-list">${items.map(([isBig, html]) =>
    `<li>${isBig ? '<span class="big-tag">Biggest</span>' : ""}${html}</li>`).join("")}</ul></div>`;
}

function wireDisputes(aid) {
  for (const b of document.querySelectorAll("[data-dispute]")) b.onclick = async () => {
    const note = prompt("What did the reviewer get wrong? (optional)") ?? null;
    if (note === null) return;
    await api("/api/dispute", { attempt_id: aid, finding: b.dataset.dispute, note });
    b.hidden = true; b.nextElementSibling.textContent = "Disagreement logged. It counts against the reviewer's reliability.";
  };
  for (const b of document.querySelectorAll("[data-nav-go]")) b.onclick = () => go(b.dataset.navGo);
  for (const b of document.querySelectorAll("[data-show-traces]")) b.onclick = () => openTraces(`attempt:${b.dataset.showTraces}`);
}

async function openAttempt(id) {
  const d = await api(`/api/attempt?id=${id}`);
  state.traceScope = `attempt:${id}`;
  show("case");
  const r = d.review;
  $("#screen-case").innerHTML = `<div class="card case-head"><div class="q">${esc(r.question)}</div>
      <div class="muted small">Your reasoning (${fmtSecs(d.attempt.seconds)}):</div><p>${esc(d.attempt.reasoning)}</p>
      <div class="muted small">Tree reviewed:</div><pre class="mono">${esc(d.attempt.tree)}</pre></div>
    <div id="review">${reviewHtml(r, id)}</div>`;
  wireDisputes(id);
}

// ---------- deck ----------
async function loadDeck() {
  const d = await api("/api/deck");
  setDue(d.due);
  const due = d.cards.filter((c) => c.is_due);
  const fmtDue = (c) => c.is_due ? "due now" : `due in ${Math.max(1, Math.round((c.due - Date.now() / 1000) / 86400))} day(s)`;
  $("#screen-deck").innerHTML = `<div class="page-head"><div><h2>Reference deck</h2>
      <div class="sub">Benchmarks you got wrong in a case. They also come back as warm-ups before cases that need them.</div></div></div>
    ${due.length ? `<div class="card recall"><div class="muted small">${due.length} due</div>
        <div class="label">${esc(due[0].label)}?</div>
        <div class="row"><input id="rc-guess" placeholder="Your best recall"><button id="rc-go" class="primary">Check</button></div>
        <div id="rc-out" class="small"></div></div>`
      : `<div class="card empty">${d.cards.length ? "Nothing due. Come back later." : "Empty so far. A card appears when one of your assumptions is 1.5x or more off."}</div>`}
    ${d.cards.length ? `<div class="section deck-list"><h3>All cards (${d.cards.length})</h3>${d.cards.map((c) => `<div class="cardlet"><div><b>${esc(c.label)}</b> ≈ ${esc(c.value_fmt)}
        <div class="small">${esc(c.hook)}</div><div class="small muted">From: ${esc(c.case)} · you said ${esc(c.you_said)} · ${c.url ? `<a href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">${esc(c.source)}</a>` : esc(c.source)}</div></div>
        <div class="small muted" style="white-space:nowrap">${fmtDue(c)}<br>missed ${c.lapses}x</div></div>`).join("")}</div>` : ""}`;
  if (due.length) {
    $("#rc-guess").focus();
    $("#rc-go").onclick = async () => {
      const r = await api("/api/deck/recall", { key: due[0].key, guess: $("#rc-guess").value });
      $("#rc-out").innerHTML = `<p>${r.remembered ? '<span class="ok">Remembered.</span>' : `<span class="off">Not quite${r.factor ? ` (${r.factor}x off)` : ""}.</span>`}
        It's about <b>${esc(r.value_fmt)}</b>. ${esc(r.hook)} Next review in ${r.next_in_days} day(s).</p><button id="rc-next" class="primary">Next</button>`;
      $("#rc-next").onclick = loadDeck;
    };
    $("#rc-guess").onkeydown = (e) => { if (e.key === "Enter") $("#rc-go").click(); };
  }
}

function evalBlock(by, ev) {
  return `<div class="eval-block"><h4>${by === "claude" ? `Claude (${esc(ev.model || "")})` : "Rules"}</h4>
    <p>Caught <b>${ev.caught} of ${ev.planted_errors}</b> planted mistakes, raised <b>${ev.false_alarms}</b> false alarm${ev.false_alarms === 1 ? "" : "s"},
      and gave the right verdict on <b>${ev.outcomes_right} of ${ev.cases}</b> answers.</p>
    <details class="small"><summary>Per test answer</summary><div class="table-wrap"><table><thead><tr><th>Planted mistake</th><th>Caught</th><th>Missed</th><th>False alarms</th><th>Verdict</th></tr></thead><tbody>
    ${ev.rows.map((r) => `<tr><td>${esc(r.planted)}</td><td>${esc(r.caught.join(", ") || "–")}</td><td class="${r.missed.length ? "off" : ""}">${esc(r.missed.join(", ") || "–")}</td>
      <td class="${r.false_alarms.length ? "off" : ""}">${esc(r.false_alarms.join(", ") || "–")}</td><td class="${r.outcome === r.expected_outcome ? "ok" : "off"}">${esc(r.outcome)}</td></tr>`).join("")}</tbody></table></div></details></div>`;
}

// ---------- progress ----------
async function loadProgress() {
  const p = await api("/api/progress");
  setMode(p);
  const evals = p.reviewer.eval || {};
  const hit = p.range_total ? Math.round((100 * p.range_hits) / p.range_total) : null;
  const max = Math.max(1, ...p.findings.map((f) => f.count), ...p.driver_types.map((d) => d.count));
  const bars = (items, label) => items.length ? items.map((i) => `<div class="bar-row"><span>${esc(label(i))}</span>
      <div class="bar-track"><div class="bar-fill" style="width:${(100 * i.count) / max}%"></div></div><span class="num">${i.count}</span></div>`).join("")
    : `<p class="muted small">Nothing yet.</p>`;
  $("#screen-progress").innerHTML = `<div class="page-head"><h2>Progress</h2></div>
    <div class="tiles">
      <div class="tile"><div class="k">Cases reviewed</div><div class="v">${p.attempts}</div><div class="s">${Object.entries(p.markets).map(([m, f]) => `${m}: ${f}x`).join(" · ") || "&nbsp;"}</div></div>
      <div class="tile"><div class="k">Typical miss (median)</div><div class="v">${p.median_factor ? p.median_factor + "x" : "–"}</div>
        <div class="s">${p.trend.first ? `first half ${p.trend.first}x → recent ${p.trend.recent}x` : "needs 2+ cases for a trend"}</div></div>
      <div class="tile"><div class="k">90% ranges that hit</div><div class="v">${hit == null ? "–" : hit + "%"}</div><div class="s">Well calibrated is about 90%</div></div>
      <div class="tile"><div class="k">Time per case</div><div class="v">${p.avg_seconds ? fmtSecs(p.avg_seconds) : "–"}</div><div class="s">Interviews allow about 5:00</div></div>
    </div>
    <div class="card"><h3 class="card-title">How far off, case by case</h3>
      <p class="hint">1x is spot on. Below the dashed line (1.5x) counts as close. Log scale.</p>
      <div class="chart">${chart(p.history)}</div></div>
    <div class="two-col section">
      <div class="card"><h3>Logic problems you repeat</h3>${bars(p.findings, (f) => f.title)}</div>
      <div class="card"><h3>Assumptions you get wrong, by type</h3>${bars(p.driver_types, (d) => d.type)}
        <p class="note">The case setter leans towards cases that test these.</p></div>
    </div>
    <div class="card section"><div class="head-row"><h3>How reliable is the reviewer?</h3>
        <div class="actions"><button id="btn-eval" class="ghost">Test the rules</button>${state.live ? `<button id="btn-eval-live" class="ghost">Test Claude</button>` : ""}</div></div>
      <p class="hint" style="margin-top:6px">Nine test answers with deliberately planted mistakes. The rules were tuned on these same answers, so their score is flattering; Claude has never seen them.</p>
      ${Object.keys(evals).length ? Object.entries(evals).map(([by, ev]) => evalBlock(by, ev)).join("") : `<p class="muted">Not run yet.</p>`}
      <p class="note">You disagreed with ${p.reviewer.disputes} of ${p.reviewer.findings_shown} findings shown to you.</p></div>
    <div class="card section"><h3 class="card-title">History</h3>
      ${p.history.length ? `<div class="table-wrap"><table><thead><tr><th>Day</th><th>Case</th><th class="num">Off by</th><th>Range</th><th>Verdict</th><th class="num">Time</th></tr></thead><tbody>
        ${p.history.slice().reverse().map((h) => `<tr><td class="small">${esc(h.day)}</td><td><button class="link" data-open="${h.id}">${esc(h.question)}</button></td>
          <td class="num">${h.factor != null ? `${h.factor}x ${h.direction}` : "–"}</td><td>${!h.scored ? '<span class="muted">–</span>' : h.in_range ? '<span class="ok">hit</span>' : '<span class="off">miss</span>'}</td>
          <td class="small">${esc(h.outcome_label)}</td><td class="num">${fmtSecs(h.seconds)}</td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">No cases yet.</p>`}</div>`;
  $("#btn-eval").onclick = async () => { $("#btn-eval").disabled = true; await api("/api/eval/run", {}); loadProgress(); };
  if ($("#btn-eval-live")) $("#btn-eval-live").onclick = async () => {
    $("#btn-eval-live").disabled = true; $("#btn-eval-live").textContent = "Testing… a minute or two";
    try { await api("/api/eval/run", { live: true }); } finally { loadProgress(); }
  };
  for (const b of document.querySelectorAll("[data-open]")) b.onclick = () => openAttempt(b.dataset.open);
  wireChart(p.history);
}

function chart(hist) {
  const pts = hist.filter((h) => h.factor);
  if (!pts.length) return `<p class="muted small">Your first reviewed case will appear here.</p>`;
  const W = 900, H = 220, L = 44, R = 16, T = 12, B = 28;
  const maxF = Math.max(4, ...pts.map((p) => p.factor));
  const y = (f) => T + (H - T - B) * (1 - Math.log(f) / Math.log(maxF));
  const x = (i) => L + (pts.length === 1 ? (W - L - R) / 2 : ((W - L - R) * i) / (pts.length - 1));
  const ticks = [1, 1.5, 2, 4, 10, 100].filter((t) => t <= maxF);
  const grid = ticks.map((t) => `<line x1="${L}" x2="${W - R}" y1="${y(t)}" y2="${y(t)}" stroke="${t === 1.5 ? "#8a8f95" : "#e4dfd3"}" stroke-width="1" ${t === 1.5 ? 'stroke-dasharray="4 4"' : ""}/>
      <text x="${L - 8}" y="${y(t) + 4}" text-anchor="end" font-size="12" fill="#5a5e63">${t}x</text>`).join("");
  const line = pts.length > 1 ? `<polyline fill="none" stroke="#1f5f8b" stroke-width="2" points="${pts.map((p, i) => `${x(i)},${y(p.factor)}`).join(" ")}"/>` : "";
  const marks = pts.map((p, i) => `<circle cx="${x(i)}" cy="${y(p.factor)}" r="5" fill="#1f5f8b" stroke="#fffefa" stroke-width="2"/>
      <circle cx="${x(i)}" cy="${y(p.factor)}" r="14" fill="transparent" data-pt="${i}" style="cursor:pointer"/>`).join("");
  return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="How far off each case was">${grid}${line}${marks}
    <text x="${L}" y="${H - 6}" font-size="12" fill="#5a5e63">oldest</text><text x="${W - R}" y="${H - 6}" font-size="12" fill="#5a5e63" text-anchor="end">latest</text></svg>`;
}

function wireChart(hist) {
  const pts = hist.filter((h) => h.factor), tip = $("#tooltip");
  for (const c of document.querySelectorAll("[data-pt]")) {
    const p = pts[+c.dataset.pt];
    c.onmousemove = (e) => { tip.hidden = false; tip.style.left = e.clientX + 12 + "px"; tip.style.top = e.clientY + 12 + "px";
      tip.innerHTML = `<b>${p.factor}x ${p.direction}</b> · ${p.in_range ? "range hit" : "range missed"}<br>${esc(p.question)}<br>${esc(p.outcome_label)}`; };
    c.onmouseleave = () => (tip.hidden = true);
    c.onclick = () => { tip.hidden = true; openAttempt(p.id); };
  }
}

// ---------- traces drawer ----------
async function openTraces(scope) {
  scope = scope ?? (state.screen === "case" ? state.traceScope : null);
  const d = await api("/api/traces" + (scope ? `?scope=${encodeURIComponent(scope)}` : ""));
  $("#drawer").hidden = false; $("#scrim").hidden = false;
  $("#drawer-body").innerHTML = `<p class="muted">${scope ? "This case" : "Most recent activity"}: every step each agent took, in order.</p>` +
    (d.traces.length ? d.traces.slice().reverse().map((t) => `<div class="trace"><span class="agent">${esc(t.agent)}</span><b>${esc(t.event)}</b>
      <span class="muted small"> · ${new Date(t.ts * 1000).toLocaleTimeString()}</span>
      ${Object.keys(t.detail).length ? `<pre>${esc(JSON.stringify(t.detail, null, 1))}</pre>` : ""}</div>`).join("") : `<p class="muted">Nothing yet.</p>`);
}

// ---------- nav ----------
function go(name) {
  show(name);
  if (name === "today") loadToday();
  if (name === "deck") loadDeck();
  if (name === "progress") loadProgress();
}
for (const b of document.querySelectorAll("[data-nav]")) b.onclick = () => go(b.dataset.nav);
$("#btn-traces").onclick = () => openTraces();
const closeDrawer = () => { $("#drawer").hidden = true; $("#scrim").hidden = true; };
$("#drawer-close").onclick = closeDrawer;
$("#scrim").onclick = closeDrawer;
document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });
go("today");

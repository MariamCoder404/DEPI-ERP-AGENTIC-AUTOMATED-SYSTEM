/* ═══════════════════════════════════════════════════════════════════════
   SmartERP GUI — frontend controller
   No external dependencies: charts are hand-rolled SVG.
   ═══════════════════════════════════════════════════════════════════════ */
'use strict';

const $  = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const state = {
  token: null,
  profile: null,
  caps: null,
  view: 'chat',
  busy: false,
  history: [],
};

const PALETTE = {
  sky:'#38bdf8', emerald:'#34d399', violet:'#a78bfa', amber:'#fbbf24',
  rose:'#fb7185', indigo:'#6366f1', slate:'#94a3b8',
};
const SERIES_COLORS = ['#6366f1','#38bdf8','#34d399','#fbbf24','#a78bfa','#fb7185','#22d3ee','#f472b6'];

/* ─────────────────────────── utilities ─────────────────────────── */
function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, c =>
    ({ '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;' }[c]));
}
function fmt(n) {
  if (n === null || n === undefined || n === '') return '—';
  const v = Number(n);
  if (!isFinite(v)) return String(n);
  return Math.abs(v) >= 1000
    ? v.toLocaleString(undefined, { maximumFractionDigits: 0 })
    : v.toLocaleString(undefined, { maximumFractionDigits: 2 });
}
function timeNow() {
  return new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}
function toast(msg, kind = 'info') {
  const el = document.createElement('div');
  el.className = `toast toast--${kind}`;
  el.innerHTML = `<span class="toast__ico">${kind === 'ok' ? '✓' : kind === 'err' ? '!' : 'i'}</span>
                  <span class="toast__msg">${escapeHtml(msg)}</span>`;
  $('#toasts').appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; }, 3400);
  setTimeout(() => el.remove(), 3800);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* non-JSON */ }
  if (res.status === 401 && data && data.error === 'Session expired.') {
    signOut(true);
    throw new Error('Session expired.');
  }
  if (!res.ok) throw new Error((data && data.error) || `Request failed (${res.status})`);
  return data;
}

/* ─────────────────────────── markdown-lite ─────────────────────────── */
function renderRich(text) {

    // Format generated reports as organized tables.
  const raw = String(text ?? '').trim();

  const reportFields = [
    ...raw.matchAll(/\*\*([^*]+)\*\*:\s*(.*?)(?=\s+\*\*[^*]+\*\*:\s*|$)/g)
  ];

  const isReport = reportFields.some(m => m[1] === 'Report Type') &&
                   reportFields.some(m => m[1] === 'Report File');

  if (isReport) {
    const rows = reportFields.map(([_, label, value]) => `
      <tr>
        <th>${escapeHtml(label.trim())}</th>
        <td>${escapeHtml(value.trim())}</td>
      </tr>
    `).join('');

    return `
      <div class="tbl-wrap">
        <table>
          <thead>
            <tr>
              <th colspan="2">Generated Report Summary</th>
            </tr>
          </thead>
          <tbody>
            ${rows}
          </tbody>
        </table>
      </div>
    `;
  }
  
  // Add missing spaces before adjacent bold labels.
  text = String(text).replace(
    /(\S)(?=\*\*[^*]+\*\*\s*:)/g,
    '$1 '
  );

  let t = escapeHtml(text);
  // fenced / inline code
  t = t.replace(/```([\s\S]*?)```/g, (_, c) => `<pre><code>${c.trim()}</code></pre>`);
  t = t.replace(/`([^`\n]+)`/g, '<code>$1</code>');

  // headings
  t = t.replace(/^#{1,4}\s+(.+)$/gm, '<strong>$1</strong>');
  // bold + italic
  t = t.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  t = t.replace(/(\S)(?=<strong>[^<]+<\/strong>:)/g, '$1 ');
  t = t.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  // tables -> monospace block
  t = t.replace(/(?:^\|.*\|\s*$\n?)+/gm, block => {
    const rows = block.trim().split('\n')
      .filter(r => !/^\|[\s:|-]+\|$/.test(r))
      .map(r => r.replace(/^\||\|$/g, '').split('|').map(c => c.trim()));
    if (!rows.length) return block;
    const head = rows[0], body = rows.slice(1);
    return '<div class="tbl-wrap"><table>' +
      '<thead><tr>' + head.map(c => `<th>${c}</th>`).join('') + '</tr></thead><tbody>' +
      body.map(r => '<tr>' + r.map(c => `<td>${c}</td>`).join('') + '</tr>').join('') +
      '</tbody></table></div>';
  });
  // lists
  t = t.replace(/(?:^[-*]\s+.+$\n?)+/gm, b =>
    '<ul>' + b.trim().split('\n').map(l => `<li>${l.replace(/^[-*]\s+/, '')}</li>`).join('') + '</ul>');
  t = t.replace(/(?:^\d+\.\s+.+$\n?)+/gm, b =>
    '<ol>' + b.trim().split('\n').map(l => `<li>${l.replace(/^\d+\.\s+/, '')}</li>`).join('') + '</ol>');

  // paragraphs
  t = t.split(/\n{2,}/).map(p => {
    const trimmed = p.trim();
    if (!trimmed) return '';
    if (/^(<(?:ul|ol|div|pre|strong)|<table)/.test(trimmed)) return trimmed;
    return '<p>' + trimmed.replace(/\n/g, '<br>') + '</p>';
  }).join('');

  return t;
}

/* ═══════════════════════ SIGN IN ═══════════════════════ */
async function loadMeta() {
  try {
    const m = await api('/api/meta');
    $('#meta-tools').textContent = `${m.tools_registered} tools`;
    $('#meta-model').textContent = m.model || 'default model';
    $('#meta-llm').textContent = m.llm_configured ? 'LLM configured' : 'LLM not configured';
    $('#meta-llm').style.color = m.llm_configured ? 'var(--emerald)' : 'var(--amber)';
    $('#foot-tools').textContent = `${m.tools_registered} tools`;

    const grid = $('#demo-accounts');
    grid.innerHTML = '';
    (m.demo_accounts || []).forEach(a => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'demo-chip';
      b.innerHTML = `<span class="demo-chip__id">${escapeHtml(a.employee_id)}</span>
        <span class="demo-chip__role">${escapeHtml(a.role_label)} · ${escapeHtml(a.department)}</span>
        <span class="demo-chip__dept">${escapeHtml(a.email)}</span>`;
      b.addEventListener('click', () => {
        $('#in-emp').value = a.employee_id;
        $('#in-email').value = a.email;
        hideSigninError();
        $('#in-email').focus();
      });
      grid.appendChild(b);
    });
    if (!(m.demo_accounts || []).length) grid.innerHTML = '<p class="msg__muted">No demo accounts.</p>';
  } catch (e) {
    $('#meta-tools').textContent = 'offline';
    toast('Could not load application metadata.', 'err');
  }
}

function showSigninError(msg) {
  const el = $('#signin-error');
  el.textContent = msg;
  el.hidden = false;
}
function hideSigninError() { $('#signin-error').hidden = true; }

async function doLogin(ev) {
  ev.preventDefault();
  const employee_id = $('#in-emp').value.trim();
  const email = $('#in-email').value.trim();
  if (!employee_id || !email) { showSigninError('Enter both your Employee ID and company email.'); return; }

  const btn = $('#signin-submit');
  btn.disabled = true;
  $('.btn__label', btn).textContent = 'Verifying…';
  $('.btn__spinner', btn).hidden = false;
  hideSigninError();

  try {
    const data = await api('/api/login', { method: 'POST', body: { employee_id, email } });
    state.token = data.token;
    state.profile = data.profile;
    state.caps = data.capabilities;
    sessionStorage.setItem('smarterp_token', data.token);
    enterWorkspace();
    toast(`Welcome back, ${data.profile.employee_id}.`, 'ok');
  } catch (e) {
    showSigninError(e.message);
  } finally {
    btn.disabled = false;
    $('.btn__label', btn).textContent = 'Enter workspace';
    $('.btn__spinner', btn).hidden = true;
  }
}

/* ═══════════════════════ WORKSPACE ═══════════════════════ */
async function enterWorkspace() {
  $('#screen-signin').hidden = true;
  $('#screen-workspace').hidden = false;
  renderIdentity();
  renderSidebar();
  renderChips();
  updateAgentBadge();
  await restoreSession();
  loadAnalytics();
  $('#chat-input').focus();
}

function renderIdentity() {
  const p = state.profile, c = state.caps;
  if (!p) return;

  $('#badge-role-text').textContent = `${p.role_label} · ${p.department}`;
  const roleBadge = $('#badge-role');
  roleBadge.dataset.tone = c.role_tone || 'sky';
  roleBadge.title = `Verified role: ${p.role} (reloaded from employees.csv)`;
  $('#badge-dept-text').textContent = p.department_id || '—';

  $('#user-name').textContent = p.full_name || p.department;
  $('#user-id').textContent = `${p.employee_id} · ${p.role_label} · ${p.department}`;
  $('#user-avatar').textContent = p.employee_id.replace('EMP-', '');
  $('#scope-note-text').textContent = c.scope === 'company'
    ? 'Company-wide visibility — you act across every department.'
    : c.scope === 'department'
      ? `Scoped to ${p.department}. Other departments stay hidden.`
      : c.scope === 'approver'
        ? 'Scoped to the purchase-order approval queue.'
        : 'Scoped to your own records only.';

  $('#pill-scope').textContent = {
    self: 'scope: own records', department: `scope: ${p.department}`,
    approver: 'scope: PO queue', company: 'scope: company-wide',
  }[c.scope] || 'scope: —';

  $('#welcome-line').innerHTML =
    `Signed in as <strong>${escapeHtml(p.employee_id)}</strong> —
     ${escapeHtml(p.role_label)} of <strong>${escapeHtml(p.department)}</strong>.`;
}

function renderSidebar() {
  const c = state.caps;
  if (!c) return;

  $('#cap-allowed').innerHTML = (c.allowed || [])
    .map(x => `<li>${escapeHtml(x)}</li>`).join('') || '<li>No capabilities listed.</li>';

  $('#cap-restricted').innerHTML = (c.restricted || [])
    .map(x => `<li>${escapeHtml(x)}</li>`).join('') || '<li>—</li>';

  $('#agent-list').innerHTML = (c.agents || []).map(a => `
    <li>
      <div class="agent-list__name">${escapeHtml(a.name)}
        <span class="agent-list__tag">${escapeHtml(a.dept)}</span></div>
      <div class="agent-list__note">${escapeHtml(a.note)}</div>
    </li>`).join('');
}

function renderChips() {
  const c = state.caps;
  if (!c) return;
  $('#quick-chips').innerHTML = (c.quick_prompts || [])
    .map(p => `<button type="button" class="chip" data-prompt="${escapeHtml(p)}">${escapeHtml(p)}</button>`)
    .join('');
}

function updateAgentBadge(agentName) {
  const c = state.caps;
  const name = agentName || (c && c.agents && c.agents[0] ? c.agents[0].name : 'Master Orchestrator');
  $('#badge-agent-text').textContent = name;
}

async function restoreSession() {
  try {
    const s = await api(`/api/session?token=${encodeURIComponent(state.token)}`);
    state.profile = s.profile;
    state.caps = s.capabilities;
    state.history = s.history || [];
    renderIdentity(); renderSidebar(); renderChips();
    $('#chat-thread').querySelectorAll('.msg:not(#welcome-msg)').forEach(n => n.remove());
    state.history.forEach(h => {
      if (h.role === 'user') appendUser(h.content);
      else appendBot(h.content, { status: h.status, tools: h.tools, elapsed: h.elapsed_ms, llm: h.llm, silent: true });
    });
    scrollBottom();
  } catch (e) {
    if (e.message !== 'Session expired.') toast('Could not restore session.', 'err');
  }
}

/* ═══════════════════════ CHAT ═══════════════════════ */
function scrollBottom() {
  const s = $('#chat-scroll');
  s.scrollTop = s.scrollHeight;
}

function appendUser(text) {
  const el = document.createElement('div');
  el.className = 'msg msg--user';
  el.innerHTML = `
    <div class="msg__avatar msg__avatar--user">${escapeHtml((state.profile?.employee_id || '?').replace('EMP-',''))}</div>
    <div class="msg__body">
      <div class="msg__meta">
        <span class="msg__who">You</span>
        <span class="msg__time">${timeNow()}</span>
      </div>
      <div class="msg__text">${renderRich(text)}</div>
    </div>`;
  $('#chat-thread').appendChild(el);
  return el;
}

const STATUS_FLAG = {
  denied:   ['Access denied', 'denied'],
  blocked:  ['Request blocked', 'blocked'],
  error:    ['Error', 'error'],
  unavailable: ['Planner unavailable', 'blocked'],
};

function appendBot(text, opts = {}) {
  const { status = 'success', tools = [], elapsed = 0, llm = true, hint = '', silent = false } = opts;
  const el = document.createElement('div');
  const flag = STATUS_FLAG[status];
  const cls = flag ? ` msg--${flag[1]}` : '';
  el.className = `msg msg--bot${cls}`;

  const flagHtml = flag
    ? `<div class="status-flag status-flag--${flag[1]}">${status === 'denied' ? '🔒 ' : status === 'blocked' ? '⚠ ' : '! '}${flag[0]}</div>`
    : '';
  const hintHtml = hint ? `<div class="hint-line">💡 ${escapeHtml(hint)}</div>` : '';

  const toolsHtml = tools.length ? `
    <div class="tools">
      <div class="tools__summary">Tools used · ${tools.length}</div>
      <div class="tools__list">
        ${tools.map(t => `
          <div class="tool-row ${t.success ? 'tool-row--ok' : 'tool-row--err'}">
            <span class="tool-row__ico">${t.success ? '✓' : '✕'}</span>
            <div>
              <div class="tool-row__name">${escapeHtml(t.tool)}</div>
              ${t.message ? `<div class="tool-row__msg">${escapeHtml(t.message)}</div>` : ''}
            </div>
          </div>`).join('')}
      </div>
    </div>` : '';

  const foot = (!silent) ? `
    <div class="msg__foot">
      <span class="llm-tag ${llm ? 'llm-tag--on' : 'llm-tag--off'}">${llm ? 'LLM planner' : 'deterministic'}</span>
      <span>${elapsed} ms</span>
    </div>` : '';

  el.innerHTML = `
    <div class="msg__avatar msg__avatar--bot">S</div>
    <div class="msg__body">
      <div class="msg__meta">
        <span class="msg__who">SmartERP</span>
        <span class="msg__tag">${status}</span>
        <span class="msg__time">${timeNow()}</span>
      </div>
      <div class="msg__text">
        ${flagHtml}
        ${renderRich(text)}
        ${hintHtml}
        ${toolsHtml}
        ${foot}
      </div>
      <div class="msg__actions">
        <button class="mini-btn" data-act="copy">Copy</button>
      </div>
    </div>`;

    // Fix missing spaces between adjacent bold labels.
  $('.msg__text', el)?.querySelectorAll('strong').forEach(label => {
    const previous = label.previousSibling;

    if (
      previous &&
      previous.nodeType === Node.TEXT_NODE &&
      previous.textContent.length > 0 &&
      !/\s$/.test(previous.textContent)
    ) {
      previous.textContent += ' ';
    }
  });

  const toolsEl = $('.tools', el);
  if (toolsEl) {
    $('.tools__summary', el).addEventListener('click', () => toolsEl.classList.toggle('is-open'));
  }
  $('.mini-btn[data-act="copy"]', el)?.addEventListener('click', async () => {
    try { await navigator.clipboard.writeText(text); toast('Copied to clipboard.', 'ok'); }
    catch (_) { toast('Clipboard unavailable.', 'err'); }
  });

  $('#chat-thread').appendChild(el);
  if (!silent) scrollBottom();
  if (status === 'denied') toast('That request is outside your permissions.', 'err');
  return el;
}

function showTyping() {
  const el = document.createElement('div');
  el.className = 'msg msg--bot';
  el.id = 'typing-msg';
  el.innerHTML = `
    <div class="msg__avatar msg__avatar--bot">S</div>
    <div class="msg__body">
      <div class="msg__meta"><span class="msg__who">SmartERP</span>
        <span class="msg__tag">planning</span></div>
      <div class="msg__text typing"><span></span><span></span><span></span></div>
    </div>`;
  $('#chat-thread').appendChild(el);
  scrollBottom();
}
function hideTyping() { $('#typing-msg')?.remove(); }

async function sendPrompt(text) {
  if (state.busy) return;
  const msg = (text || '').trim();
  if (!msg) return;

  state.busy = true;
  $('#chat-send').disabled = true;
  appendUser(msg);
  showTyping();
  updateAgentBadge('Master Orchestrator');
  scrollBottom();

  try {
    const r = await api('/api/chat', { method: 'POST', body: { token: state.token, message: msg } });
    hideTyping();
    appendBot(r.message, {
      status: r.status, tools: r.tools, elapsed: r.elapsed_ms,
      llm: r.llm, hint: r.hint || '',
    });
    if (r.status === 'unavailable') {
      $('#pill-llm').dataset.state = 'off';
      $('#pill-llm-text').textContent = 'deterministic mode';
    }
  } catch (e) {
    hideTyping();
    if (e.message !== 'Session expired.') {
      appendBot(`Something went wrong: ${e.message}`, { status: 'error', llm: false, elapsed: 0 });
    }
  } finally {
    state.busy = false;
    $('#chat-send').disabled = false;
    $('#chat-input').focus();
  }
}

/* ═══════════════════════ ANALYTICS ═══════════════════════ */
async function loadAnalytics() {
  const grid = $('#kpi-grid');
  if (!grid.dataset.loaded) {
    grid.innerHTML = Array.from({ length: 6 },
      () => '<div class="kpi" style="--tone:var(--slate)"><div class="kpi__label">Loading…</div>' +
            '<div class="kpi__value" style="opacity:.35">—</div></div>').join('');
  }
  try {
    const d = await api(`/api/analytics?token=${encodeURIComponent(state.token)}`);
    renderAnalytics(d);
    grid.dataset.loaded = '1';
  } catch (e) {
    grid.innerHTML = `<div class="empty-state" style="grid-column:1/-1">${escapeHtml(e.message)}</div>`;
  }
}

function renderAnalytics(d) {
  $('#dash-scope').textContent = d.scope_label;
  $('#dash-time').textContent = `updated ${new Date(d.generated_at).toLocaleString()}`;

  // KPIs
  $('#kpi-grid').innerHTML = (d.kpis || []).map(k => `
    <div class="kpi ${k.locked ? 'is-locked' : ''}" data-tone="${escapeHtml(k.tone || 'sky')}">
      ${k.locked ? '<span class="kpi__lock">Restricted</span>' : ''}
      <div class="kpi__label">${escapeHtml(k.label)}</div>
      <div class="kpi__value">${k.locked ? '🔒' : fmt(k.value)}${(!k.locked && k.unit) ? `<span class="kpi__unit">${escapeHtml(k.unit)}</span>` : ''}</div>
      <div class="kpi__note">${escapeHtml(k.locked ? (k.lock_reason || 'Not available for your role') : (k.note || ''))}</div>
    </div>`).join('');

  // Charts
  const pg = $('#panel-grid');
  if (!(d.charts || []).length) {
    pg.innerHTML = '<div class="empty-state">No charts are available within your visibility scope.</div>';
  } else {
    pg.innerHTML = d.charts.map(c => `
      <section class="panel">
        <h3 class="panel__title">${escapeHtml(c.title)}</h3>
        ${c.subtitle ? `<div class="panel__sub">${escapeHtml(c.subtitle)}</div>` : ''}
        <div class="panel__chart" id="chart-${escapeHtml(c.key)}">${chartFor(c)}</div>
        ${c.note ? `<div class="panel__note">${escapeHtml(c.note)}</div>` : ''}
      </section>`).join('');
  }

  // Status
  $('#status-list').innerHTML = (d.status || []).length
    ? d.status.map(s => `
        <div class="status-item" data-tone="${escapeHtml(s.tone || 'ok')}">
          <span class="status-item__ico"></span>
          <div>
            <div class="status-item__label">${escapeHtml(s.label)}</div>
            <div class="status-item__value">${escapeHtml(s.value)}</div>
            ${s.detail ? `<div class="status-item__detail">${escapeHtml(s.detail)}</div>` : ''}
          </div>
        </div>`).join('')
    : '<div class="empty-state">No status rows for your scope.</div>';
}

/* ─────────────────────────── chart renderers ─────────────────────────── */
function chartFor(c) {
  const s = (c.series || []).filter(x => x && isFinite(Number(x.value)));
  if (!s.length) return '<div class="empty-state">No data.</div>';
  switch (c.kind) {
    case 'donut':   return chartDonut(s);
    case 'line':
    case 'area':    return chartLine(s, c.kind === 'area');
    case 'dotted':  return chartDotted(s);
    default:        return chartBars(s);
  }
}

/* Horizontal bars — best for long category labels. */
function chartBars(series) {
  const W = 480, rowH = 30, top = 6;
  const H = series.length * rowH + top;
  const labelW = 132, x0 = labelW + 8, rightPad = 62;
  const max = Math.max(...series.map(s => Math.abs(Number(s.value))), 1);
  const track = W - x0 - rightPad;

  const rows = series.map((s, i) => {
    const y = top + i * rowH;
    const w = Math.max(2, (Math.abs(Number(s.value)) / max) * track);
    const color = s.color && PALETTE[s.color] ? PALETTE[s.color] : SERIES_COLORS[i % SERIES_COLORS.length];
    const label = String(s.label).length > 19 ? String(s.label).slice(0, 18) + '…' : s.label;
    return `
      <text x="${labelW}" y="${y + 17}" text-anchor="end" font-size="11.5">${escapeHtml(label)}</text>
      <rect x="${x0}" y="${y + 6}" width="${track}" height="14" rx="7" fill="#1b2030"/>
      <rect class="bar" x="${x0}" y="${y + 6}" width="${w}" height="14" rx="7" fill="${color}" opacity=".92">
        <title>${escapeHtml(s.label)}: ${fmt(s.value)}</title>
      </rect>
      <text x="${x0 + w + 7}" y="${y + 17}" font-size="11" fill="#a4abbd"
            font-family="monospace">${fmt(s.value)}</text>`;
  }).join('');

  return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img">${rows}</svg>`;
}

/* Donut + legend. */
function chartDonut(series) {
  const total = series.reduce((a, b) => a + Number(b.value), 0) || 1;
  const R = 58, SW = 20, C = 2 * Math.PI * R;
  const size = 150, cx = size / 2, cy = size / 2;

  let offset = 0;
  const arcs = series.map((s, i) => {
    const frac = Number(s.value) / total;
    const len = frac * C;
    const color = s.color && PALETTE[s.color] ? PALETTE[s.color] : SERIES_COLORS[i % SERIES_COLORS.length];
    const seg = `<circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="${color}"
        stroke-width="${SW}" stroke-dasharray="${len} ${C - len}"
        stroke-dashoffset="${-offset}" transform="rotate(-90 ${cx} ${cy})"
        stroke-linecap="butt"><title>${escapeHtml(s.label)}: ${fmt(s.value)}</title></circle>`;
    offset += len;
    return seg;
  }).join('');

  const legend = `<div class="legend">${series.map((s, i) => {
    const color = s.color && PALETTE[s.color] ? PALETTE[s.color] : SERIES_COLORS[i % SERIES_COLORS.length];
    const pct = Math.round((Number(s.value) / total) * 100);
    return `<span class="legend__item"><i class="legend__swatch" style="background:${color}"></i>
      ${escapeHtml(s.label)} <span class="legend__val">${fmt(s.value)}</span>
      <span style="color:var(--txt-3)">(${pct}%)</span></span>`;
  }).join('')}</div>`;

  return `
    <div style="display:flex;gap:18px;align-items:center;flex-wrap:wrap">
      <svg class="chart" viewBox="0 0 ${size} ${size}" style="max-width:${size}px;flex:none" role="img">
        <circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="#1b2030" stroke-width="${SW}"/>
        ${arcs}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" font-size="24"
              font-weight="700" fill="#e8ebf5">${fmt(total)}</text>
        <text x="${cx}" y="${cy + 16}" text-anchor="middle" font-size="10.5"
              fill="#6d7488">TOTAL</text>
      </svg>
      <div style="flex:1;min-width:150px">${legend}</div>
    </div>`;
}

/* Line / area over time. */
function chartLine(series, area) {
  const W = 480, H = 190, L = 54, R = 12, T = 14, B = 34;
  const iw = W - L - R, ih = H - T - B;
  const vals = series.map(s => Number(s.value));
  const max = Math.max(...vals), min = Math.min(0, ...vals);
  const span = (max - min) || 1;

  const px = i => L + (series.length === 1 ? iw / 2 : (i / (series.length - 1)) * iw);
  const py = v => T + ih - ((v - min) / span) * ih;

  const pts = series.map((s, i) => `${px(i).toFixed(1)},${py(Number(s.value)).toFixed(1)}`);
  const line = pts.join(' ');
  const areaPath = `M${L},${T + ih} L${pts.join(' L')} L${px(series.length - 1)},${T + ih} Z`;

  const grid = [0, .25, .5, .75, 1].map(f => {
    const y = T + ih - f * ih;
    const v = min + f * span;
    return `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}" stroke="#1e2434" stroke-width="1"/>
      <text x="${L - 7}" y="${y + 3.5}" text-anchor="end" font-size="10" font-family="monospace">${
        Math.abs(v) >= 1000 ? (v / 1000).toFixed(v >= 10000 ? 0 : 1) + 'k' : Math.round(v)}</text>`;
  }).join('');

  const dots = series.map((s, i) =>
    `<circle cx="${px(i)}" cy="${py(Number(s.value))}" r="3.2" fill="#0a0c14" stroke="#818cf8" stroke-width="2">
       <title>${escapeHtml(s.label)}: ${fmt(s.value)}</title></circle>`).join('');

  // label thinning
  const step = Math.ceil(series.length / 6);
  const labels = series.map((s, i) => (i % step === 0 || i === series.length - 1)
    ? `<text x="${px(i)}" y="${H - 12}" text-anchor="middle" font-size="9.5">${
        escapeHtml(String(s.label).replace(/^\d{4}-/, ''))}</text>` : '').join('');

  const gid = 'ag' + Math.random().toString(36).slice(2, 9);
  return `
    <svg class="chart" viewBox="0 0 ${W} ${H}" role="img">
      ${area ? `<defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#6366f1" stop-opacity=".45"/>
        <stop offset="100%" stop-color="#6366f1" stop-opacity="0"/>
      </linearGradient></defs>` : ''}
      ${grid}
      ${area ? `<path d="${areaPath}" fill="url(#${gid})"/>` : ''}
      <polyline points="${line}" fill="none" stroke="#818cf8" stroke-width="2.4"
                stroke-linejoin="round" stroke-linecap="round"/>
      ${dots}${labels}
    </svg>`;
}

/* Status-dot strip (attendance). */
function chartDotted(series) {
  const cells = series.map(s =>
    `<div class="dotted-cell" data-s="${escapeHtml(s.status || 'present')}"
          title="${escapeHtml(s.label)} — ${escapeHtml(s.status)}">${escapeHtml(String(s.label))}</div>`).join('');
  return `
    <div class="dotted-row">${cells}</div>
    <div class="dotted-legend">
      <span><i style="background:rgba(52,211,153,.72)"></i>present</span>
      <span><i style="background:rgba(251,191,36,.75)"></i>late</span>
      <span><i style="background:rgba(56,189,248,.68)"></i>leave</span>
      <span><i style="background:rgba(251,113,133,.75)"></i>absent</span>
    </div>`;
}

/* ═══════════════════════ VIEW SWITCHING ═══════════════════════ */
function setView(v) {
  state.view = v;
  $('#view-chat').hidden = v !== 'chat';
  $('#view-analytics').hidden = v !== 'analytics';
  $$('.side-nav__btn').forEach(b => b.classList.toggle('is-active', b.dataset.view === v));
  if (v === 'analytics') loadAnalytics();
  else $('#chat-input').focus();
  if (window.innerWidth <= 900) $('#sidebar').classList.remove('is-open');
}

/* ═══════════════════════ AUTH ACTIONS ═══════════════════════ */
async function signOut(expired = false) {
  const token = state.token;
  try { if (token) await api('/api/logout', { method: 'POST', body: { token } }); } catch (_) {}
  sessionStorage.removeItem('smarterp_token');
  state.token = null; state.profile = null; state.caps = null; state.history = [];

  $('#screen-workspace').hidden = true;
  $('#screen-signin').hidden = false;
  $('#in-emp').value = ''; $('#in-email').value = '';
  hideSigninError();
  $('#chat-thread').querySelectorAll('.msg:not(#welcome-msg)').forEach(n => n.remove());
  $('#kpi-grid').dataset.loaded = '';
  if (expired) toast('Your session expired — please sign in again.', 'err');
}

async function resetSession() {
  try {
    await api('/api/session/reset', { method: 'POST', body: { token: state.token } });
    $('#chat-thread').querySelectorAll('.msg:not(#welcome-msg)').forEach(n => n.remove());
    state.history = [];
    toast('Conversation cleared. Your role and permissions are unchanged.', 'ok');
    $('#chat-input').focus();
  } catch (e) { toast(e.message, 'err'); }
}

/* ═══════════════════════ WIRING ═══════════════════════ */
function autoGrow(ta) {
  ta.style.height = 'auto';
  ta.style.height = Math.min(ta.scrollHeight, 150) + 'px';
  $('#char-count').textContent = `${ta.value.length} / 1000`;
}

function boot() {
  // sign-in
  $('#signin-form').addEventListener('submit', doLogin);
  loadMeta();

  // chat
  $('#chat-form').addEventListener('submit', e => { e.preventDefault(); sendPrompt($('#chat-input').value); });
  const ta = $('#chat-input');
  ta.addEventListener('input', () => autoGrow(ta));
  ta.addEventListener('keydown', e => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); $('#chat-form').requestSubmit(); }
  });

  // quick chips (delegated: composer chips are re-rendered)
  document.addEventListener('click', e => {
    const chip = e.target.closest('.chip[data-prompt]');
    if (chip) { sendPrompt(chip.dataset.prompt); return; }
    const nav = e.target.closest('.side-nav__btn');
    if (nav) { setView(nav.dataset.view); return; }
  });

  // topbar
  $('#btn-logout').addEventListener('click', () => signOut());
  $('#btn-reset').addEventListener('click', resetSession);
  $('#btn-refresh').addEventListener('click', loadAnalytics);
  $('#btn-sidebar').addEventListener('click', () => $('#sidebar').classList.toggle('is-open'));

  // LLM pill from meta
  api('/api/meta').then(m => {
    $('#pill-llm').dataset.state = m.llm_configured ? 'on' : 'off';
    $('#pill-llm-text').textContent = m.llm_configured
      ? (m.model || 'LLM ready') : 'no API key';
  }).catch(() => { $('#pill-llm').dataset.state = 'off'; $('#pill-llm-text').textContent = 'offline'; });

  // session restore across reloads
  const saved = sessionStorage.getItem('smarterp_token');
  if (saved) {
    state.token = saved;
    api(`/api/session?token=${encodeURIComponent(saved)}`)
      .then(s => {
        state.profile = s.profile; state.caps = s.capabilities; state.history = s.history || [];
        enterWorkspace();
      })
      .catch(() => { state.token = null; sessionStorage.removeItem('smarterp_token'); });
  }
}

document.addEventListener('DOMContentLoaded', boot);

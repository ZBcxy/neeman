"""Embedded dependency-free web console served by the unified API."""

from __future__ import annotations

INDEX_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>NE'EMAN 控制台</title>
  <link rel="stylesheet" href="/app.css">
  <script src="/app.js" defer></script>
</head>
<body>
  <section id="auth-screen" class="auth-screen hidden">
    <div class="auth-card">
      <div class="brand-mark">NE'EMAN</div>
      <h1>本地控制台访问令牌</h1>
      <p>控制台与 API 使用同一个 Runtime 授权、任务观测与审计语义。请输入本次启动生成的访问令牌。</p>
      <form id="auth-form" class="row">
        <input id="token-input" type="password" autocomplete="off" placeholder="Bearer token" required>
        <button type="submit" class="primary">进入控制台</button>
      </form>
      <p class="hint">令牌可通过桌面启动器或 <code>neeman.applications</code> 启动输出获得。</p>
    </div>
  </section>

  <div id="app-shell" class="app-shell hidden">
    <header class="topbar">
      <div class="brand">
        <span class="brand-mark small">NE'EMAN</span>
        <span id="status-pill" class="pill">连接中</span>
      </div>
      <nav id="tabs" class="tabs">
        <button data-tab="overview" class="tab active">概览</button>
        <button data-tab="tasks" class="tab">任务</button>
        <button data-tab="approvals" class="tab">工具审批 <span id="approval-count" class="badge hidden">0</span></button>
        <button data-tab="agents" class="tab">Agent</button>
        <button data-tab="config" class="tab">配置</button>
        <button data-tab="audit" class="tab">审计</button>
      </nav>
      <div class="top-actions">
        <button id="refresh-btn" class="ghost">刷新</button>
        <button id="logout-btn" class="ghost">更换令牌</button>
      </div>
    </header>
    <main class="content">
      <section id="toast" class="toast hidden"></section>
      <section id="view-overview" class="view"></section>
      <section id="view-tasks" class="view hidden"></section>
      <section id="view-approvals" class="view hidden"></section>
      <section id="view-agents" class="view hidden"></section>
      <section id="view-config" class="view hidden"></section>
      <section id="view-audit" class="view hidden"></section>
    </main>
  </div>
</body>
</html>
"""

APP_CSS = """
:root {
  --bg: #0b1020;
  --panel: #121a2e;
  --panel-2: #18233c;
  --border: #263553;
  --text: #e6edf7;
  --muted: #8fa3c2;
  --accent: #5eead4;
  --accent-2: #60a5fa;
  --warning: #fbbf24;
  --danger: #f87171;
  --ok: #34d399;
  --radius: 12px;
  font-family: "Segoe UI", "Microsoft YaHei", system-ui, -apple-system, sans-serif;
}
* { box-sizing: border-box; }
body { margin: 0; background: radial-gradient(circle at top, #14203a, var(--bg) 55%); color: var(--text); min-height: 100vh; }
.hidden { display: none !important; }
code, pre, .mono { font-family: Consolas, "SFMono-Regular", Menlo, monospace; }
button { font: inherit; cursor: pointer; }
input, select, textarea {
  font: inherit; color: var(--text); background: #0d1528;
  border: 1px solid var(--border); border-radius: 8px; padding: 9px 11px;
}
textarea { width: 100%; resize: vertical; }
input:focus, select:focus, textarea:focus { outline: 2px solid rgba(94,234,212,.35); border-color: var(--accent); }
.auth-screen { min-height: 100vh; display: grid; place-items: center; padding: 24px; }
.auth-card { width: min(520px, 100%); background: var(--panel); border: 1px solid var(--border); border-radius: 18px; padding: 34px; box-shadow: 0 24px 60px rgba(0,0,0,.35); }
.auth-card h1 { margin: 14px 0 8px; font-size: 22px; }
.auth-card p { color: var(--muted); line-height: 1.65; }
.row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
.hint { font-size: 13px; }
.brand-mark { font-weight: 800; letter-spacing: .16em; color: var(--accent); font-size: 22px; }
.brand-mark.small { font-size: 15px; }
.app-shell { min-height: 100vh; display: flex; flex-direction: column; }
.topbar { display: flex; align-items: center; gap: 18px; padding: 14px 22px; background: rgba(11,16,32,.88); border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 5; backdrop-filter: blur(12px); flex-wrap: wrap; }
.brand { display: flex; align-items: center; gap: 10px; }
.pill { border: 1px solid var(--border); background: var(--panel-2); border-radius: 999px; padding: 3px 9px; font-size: 12px; color: var(--muted); }
.pill.ok { color: var(--ok); border-color: rgba(52,211,153,.45); }
.pill.warn { color: var(--warning); border-color: rgba(251,191,36,.45); }
.pill.err { color: var(--danger); border-color: rgba(248,113,113,.45); }
.tabs { display: flex; gap: 6px; flex-wrap: wrap; flex: 1; }
.tab { background: transparent; border: none; color: var(--muted); padding: 8px 12px; border-radius: 8px; }
.tab:hover { background: var(--panel-2); color: var(--text); }
.tab.active { background: rgba(94,234,212,.12); color: var(--accent); }
.badge { background: var(--danger); color: #200; border-radius: 999px; min-width: 18px; height: 18px; display: inline-grid; place-items: center; font-size: 11px; font-weight: 700; padding: 0 5px; }
.top-actions { display: flex; gap: 8px; }
.content { padding: 22px; max-width: 1420px; width: 100%; margin: 0 auto; }
.view h2 { margin: 0 0 14px; font-size: 20px; }
.view h3 { margin: 0 0 12px; font-size: 15px; color: var(--muted); font-weight: 600; letter-spacing: .04em; text-transform: uppercase; }
.grid { display: grid; gap: 14px; }
.stats { grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); }
.two-col { grid-template-columns: minmax(0, 1.15fr) minmax(0, .85fr); align-items: start; }
@media (max-width: 980px) { .two-col { grid-template-columns: 1fr; } }
.card { background: var(--panel); border: 1px solid var(--border); border-radius: var(--radius); padding: 16px; margin-bottom: 14px; box-shadow: 0 8px 26px rgba(0,0,0,.14); }
.stat-label { color: var(--muted); font-size: 12px; text-transform: uppercase; letter-spacing: .06em; }
.stat-value { font-size: 26px; font-weight: 700; margin-top: 6px; }
.stat-sub { color: var(--muted); font-size: 12px; margin-top: 4px; }
button.primary { background: linear-gradient(135deg, var(--accent), var(--accent-2)); color: #08111f; border: none; border-radius: 8px; padding: 9px 14px; font-weight: 700; }
button.primary:hover { filter: brightness(1.06); }
button.ghost { background: var(--panel-2); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px 12px; }
button.ghost:hover { border-color: var(--accent); }
button.danger { background: rgba(248,113,113,.14); color: var(--danger); border: 1px solid rgba(248,113,113,.45); border-radius: 8px; padding: 8px 12px; }
button.ok { background: rgba(52,211,153,.14); color: var(--ok); border: 1px solid rgba(52,211,153,.45); border-radius: 8px; padding: 8px 12px; }
button.small { padding: 5px 9px; font-size: 12px; }
button:disabled { opacity: .45; cursor: not-allowed; }
table { width: 100%; border-collapse: collapse; }
th, td { text-align: left; padding: 9px 8px; border-bottom: 1px solid rgba(38,53,83,.7); vertical-align: top; }
th { color: var(--muted); font-size: 12px; font-weight: 600; }
tr.clickable:hover { background: rgba(96,165,250,.07); cursor: pointer; }
.muted { color: var(--muted); }
.small-text { font-size: 12px; }
.truncate { max-width: 420px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
pre { background: #0a1223; border: 1px solid var(--border); border-radius: 8px; padding: 12px; overflow: auto; max-height: 380px; font-size: 12px; line-height: 1.55; margin: 0; }
.status { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 12px; background: var(--panel-2); border: 1px solid var(--border); }
.status.completed, .status.approved, .status.enabled, .status.succeeded { color: var(--ok); border-color: rgba(52,211,153,.4); }
.status.running, .status.paused, .status.waiting_approval, .status.pending { color: var(--warning); border-color: rgba(251,191,36,.4); }
.status.failed, .status.cancelled, .status.rejected, .status.disabled { color: var(--danger); border-color: rgba(248,113,113,.4); }
.toast { max-width: 1420px; margin: 0 auto 14px; padding: 11px 14px; border-radius: 10px; border: 1px solid var(--border); background: var(--panel-2); color: var(--text); }
.toast.err { border-color: rgba(248,113,113,.55); color: #fecaca; }
.toast.ok { border-color: rgba(52,211,153,.5); color: #bbf7d0; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }
.field { display: flex; flex-direction: column; gap: 6px; }
.field label { font-size: 12px; color: var(--muted); }
.field.wide { grid-column: 1 / -1; }
.task-layout { display: grid; grid-template-columns: minmax(300px, .9fr) minmax(0, 1.35fr); gap: 14px; align-items: start; }
@media (max-width: 1050px) { .task-layout { grid-template-columns: 1fr; } }
.task-item { padding: 10px; border: 1px solid var(--border); border-radius: 10px; margin-bottom: 8px; cursor: pointer; background: var(--panel-2); }
.task-item:hover, .task-item.active { border-color: var(--accent); }
.task-meta { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 5px; }
.kv { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; }
.kv div { background: rgba(24,35,60,.6); border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.kv b { display: block; font-size: 16px; margin-top: 4px; }
.approval-card { border: 1px solid rgba(251,191,36,.4); background: rgba(251,191,36,.05); border-radius: 10px; padding: 14px; margin-bottom: 12px; }
.toolbar { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }
.steps-actions { display: flex; gap: 6px; flex-wrap: wrap; }
.mt-10 { margin-top: 10px; }
.mt-12 { margin-top: 12px; }
.checkbox { width: auto; }
.between { justify-content: space-between; }
.tight { margin: 0; }
.pre-small { margin-top: 8px; max-height: 120px; }
.kv.mid { margin: 10px 0; }
"""

APP_JS = r"""
'use strict';

const TOKEN_KEY = 'neeman_console_token';
const state = {
  token: '',
  tab: 'overview',
  overview: null,
  tasks: [],
  selectedTask: null,
  approvals: [],
  approvalHistory: [],
  agents: [],
  config: null,
  audit: [],
  auditKind: 'records',
  pollTimer: null,
};

function captureTokenFromHash() {
  const hash = window.location.hash || '';
  const match = hash.match(/[#&]token=([^&]+)/);
  if (match) {
    try {
      state.token = decodeURIComponent(match[1]);
      sessionStorage.setItem(TOKEN_KEY, state.token);
      window.history.replaceState(null, '', window.location.pathname);
    } catch (_err) {
      // Ignore malformed fragments.
    }
  }
  if (!state.token) {
    state.token = sessionStorage.getItem(TOKEN_KEY) || '';
  }
}

function el(tag, attrs, ...children) {
  const node = document.createElement(tag);
  if (attrs) {
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === 'class') node.className = value;
      else if (key === 'text') node.textContent = value;
      else if (key === 'onclick') node.addEventListener('click', value);
      else if (key === 'onsubmit') node.addEventListener('submit', value);
      else if (key === 'onchange') node.addEventListener('change', value);
      else if (key === 'disabled') node.disabled = Boolean(value);
      else if (key === 'value') node.value = value;
      else node.setAttribute(key, value);
    }
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    if (typeof child === 'string' || typeof child === 'number') {
      node.appendChild(document.createTextNode(String(child)));
    } else {
      node.appendChild(child);
    }
  }
  return node;
}

function clear(node) {
  while (node.firstChild) node.removeChild(node.firstChild);
}

function toast(message, kind) {
  const box = document.getElementById('toast');
  box.textContent = message;
  box.className = 'toast ' + (kind || '');
  box.classList.remove('hidden');
  window.clearTimeout(toast._timer);
  toast._timer = window.setTimeout(() => box.classList.add('hidden'), 4200);
}

function showAuth() {
  document.getElementById('app-shell').classList.add('hidden');
  document.getElementById('auth-screen').classList.remove('hidden');
}

function showApp() {
  document.getElementById('auth-screen').classList.add('hidden');
  document.getElementById('app-shell').classList.remove('hidden');
}

async function api(path, options) {
  const opts = options || {};
  const headers = Object.assign({}, opts.headers || {});
  if (state.token) headers['Authorization'] = 'Bearer ' + state.token;
  let body = opts.body;
  if (body !== undefined && body !== null && typeof body !== 'string') {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const response = await fetch(path, {
    method: opts.method || 'GET',
    headers,
    body,
    cache: 'no-store',
  });
  let data = {};
  try { data = await response.json(); } catch (_err) { data = {}; }
  if (response.status === 401) {
    sessionStorage.removeItem(TOKEN_KEY);
    state.token = '';
    showAuth();
    throw new Error('访问令牌无效，请重新输入。');
  }
  if (!response.ok) {
    const message = data && data.error && data.error.message
      ? data.error.message
      : ('请求失败：HTTP ' + response.status);
    throw new Error(message);
  }
  return data;
}

function isEditing() {
  const active = document.activeElement;
  return Boolean(active && ['INPUT', 'TEXTAREA', 'SELECT'].includes(active.tagName));
}

function statusBadge(status) {
  return el('span', { class: 'status ' + (status || 'unknown'), text: status || 'unknown' });
}

function formatTime(value) {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString();
}

function shortId(value) {
  if (!value) return '-';
  return value.length > 12 ? value.slice(0, 8) + '…' : value;
}

function selectTab(tab) {
  state.tab = tab;
  document.querySelectorAll('#tabs .tab').forEach((button) => {
    button.classList.toggle('active', button.dataset.tab === tab);
  });
  document.querySelectorAll('.view').forEach((section) => {
    section.classList.toggle('hidden', section.id !== 'view-' + tab);
  });
  refreshActive().catch((err) => toast(err.message, 'err'));
}

async function refreshAll() {
  await Promise.all([
    refreshOverview(),
    refreshTasks(),
    refreshApprovals(),
    refreshAgents(),
    refreshConfig(),
    refreshAudit(),
  ]);
  renderActive();
}

async function refreshOverview() {
  state.overview = await api('/api/overview');
}

async function refreshTasks() {
  const data = await api('/api/tasks');
  state.tasks = data.tasks || [];
  if (state.selectedTask) {
    try {
      state.selectedTask = await api('/api/tasks/' + encodeURIComponent(state.selectedTask.task_id));
    } catch (_err) {
      state.selectedTask = null;
    }
  }
}

async function refreshApprovals() {
  const data = await api('/api/approvals?include_history=true');
  state.approvals = data.pending || [];
  state.approvalHistory = data.history || [];
  const badge = document.getElementById('approval-count');
  if (state.approvals.length > 0) {
    badge.textContent = String(state.approvals.length);
    badge.classList.remove('hidden');
  } else {
    badge.classList.add('hidden');
  }
}

async function refreshAgents() {
  const data = await api('/api/agents?include_disabled=true');
  state.agents = data.agents || [];
}

async function refreshConfig() {
  state.config = await api('/api/config');
}

async function refreshAudit() {
  const data = await api('/api/audit?kind=' + encodeURIComponent(state.auditKind));
  state.audit = data.events || [];
}

async function refreshActive() {
  if (state.tab === 'overview') {
    await refreshOverview();
    await refreshTasks();
  } else if (state.tab === 'tasks') {
    await refreshTasks();
  } else if (state.tab === 'approvals') {
    await refreshApprovals();
  } else if (state.tab === 'agents') {
    await refreshAgents();
  } else if (state.tab === 'config') {
    await refreshConfig();
  } else if (state.tab === 'audit') {
    await refreshAudit();
  }
  renderActive();
}

function renderActive() {
  if (state.tab === 'overview') renderOverview();
  else if (state.tab === 'tasks') renderTasks();
  else if (state.tab === 'approvals') renderApprovals();
  else if (state.tab === 'agents') renderAgents();
  else if (state.tab === 'config') renderConfig();
  else if (state.tab === 'audit') renderAudit();
}

function statCard(label, value, sub) {
  return el('div', { class: 'card' },
    el('div', { class: 'stat-label', text: label }),
    el('div', { class: 'stat-value', text: String(value) }),
    sub ? el('div', { class: 'stat-sub', text: sub }) : null
  );
}

function renderOverview() {
  const view = document.getElementById('view-overview');
  clear(view);
  const overview = state.overview;
  if (!overview) {
    view.appendChild(el('div', { class: 'card muted', text: '正在加载概览…' }));
    return;
  }
  view.appendChild(el('h2', null, '运行概览'));
  const stats = el('div', { class: 'grid stats' },
    statCard('任务总数', overview.tasks.total, Object.entries(overview.tasks.by_status || {}).map(([k, v]) => k + ': ' + v).join(' · ') || '暂无任务'),
    statCard('等待计划审批', overview.tasks.waiting_approval.length, '必须由 Runtime 审批后执行'),
    statCard('待处理工具审批', overview.approvals.pending_tool_approvals, '所有 UI 共享同一审批队列'),
    statCard('Agent', overview.agents.enabled + ' / ' + overview.agents.total, '启用 / 总数'),
    statCard('工具数量', overview.runtime.tool_count, 'Planning ' + (overview.runtime.planning_enabled ? '已启用' : '未启用')),
    statCard('审计记录', overview.audit ? overview.audit.total : 0, overview.audit ? ('成功率 ' + Math.round((overview.audit.success_rate || 0) * 100) + '%') : '审计存储未配置')
  );
  view.appendChild(stats);
  view.appendChild(el('div', { class: 'card' },
    el('h3', null, '当前模型'),
    el('div', { class: 'row' },
      el('span', { class: 'pill', text: (overview.model && overview.model.protocol) || 'unknown' }),
      el('span', { class: 'mono', text: (overview.model && overview.model.model) || '-' }),
      el('span', { class: 'muted small-text', text: '配置路径：' + overview.configuration.config_path })
    )
  ));
  const recent = state.tasks.slice(0, 6);
  const card = el('div', { class: 'card' }, el('h3', null, '最近任务'));
  if (recent.length === 0) {
    card.appendChild(el('div', { class: 'muted', text: '暂无任务' }));
  } else {
    const table = el('table');
    table.appendChild(el('thead', null, el('tr', null,
      el('th', null, '任务'), el('th', null, '状态'), el('th', null, '目标'), el('th', null, '更新时间')
    )));
    const tbody = el('tbody');
    for (const task of recent) {
      tbody.appendChild(el('tr', { class: 'clickable', onclick: () => openTask(task.task_id) },
        el('td', { class: 'mono', text: shortId(task.task_id) }),
        el('td', null, statusBadge(task.status)),
        el('td', { class: 'truncate', text: task.goal }),
        el('td', { class: 'muted small-text', text: formatTime(task.updated_at) })
      ));
    }
    table.appendChild(tbody);
    card.appendChild(table);
  }
  view.appendChild(card);
}

async function openTask(taskId) {
  try {
    state.selectedTask = await api('/api/tasks/' + encodeURIComponent(taskId));
    state.tab = 'tasks';
    selectTab('tasks');
  } catch (err) {
    toast(err.message, 'err');
  }
}

function renderTasks() {
  const view = document.getElementById('view-tasks');
  clear(view);
  view.appendChild(el('h2', null, '任务监控'));
  const form = el('form', { class: 'card', onsubmit: async (event) => {
    event.preventDefault();
    const goalInput = document.getElementById('new-task-goal');
    const goal = goalInput.value.trim();
    if (!goal) { toast('请输入任务目标', 'err'); return; }
    try {
      const created = await api('/api/tasks', { method: 'POST', body: { goal } });
      goalInput.value = '';
      if (document.getElementById('new-task-run').checked) {
        await api('/api/tasks/' + encodeURIComponent(created.task.task_id) + '/run', { method: 'POST', body: { background: true } });
      }
      toast('任务已创建：' + shortId(created.task.task_id), 'ok');
      await refreshTasks();
      state.selectedTask = await api('/api/tasks/' + encodeURIComponent(created.task.task_id));
      renderTasks();
    } catch (err) { toast(err.message, 'err'); }
  }},
    el('h3', null, '新建任务'),
    el('div', { class: 'field' },
      el('textarea', { id: 'new-task-goal', rows: '3', placeholder: '描述目标。简短对话会直接回复，复杂任务会先生成计划并等待审批。' })
    ),
    el('div', { class: 'row mt-10' },
      el('label', { class: 'row small-text' },
        el('input', { id: 'new-task-run', class: 'checkbox', type: 'checkbox', checked: true }),
        '创建后立即运行'
      ),
      el('button', { type: 'submit', class: 'primary', text: '创建任务' })
    )
  );
  view.appendChild(form);

  const layout = el('div', { class: 'task-layout' });
  const listCard = el('div', { class: 'card' }, el('h3', null, '任务列表'));
  if (state.tasks.length === 0) {
    listCard.appendChild(el('div', { class: 'muted', text: '暂无任务' }));
  }
  for (const task of state.tasks) {
    const active = state.selectedTask && state.selectedTask.task_id === task.task_id;
    const item = el('div', { class: 'task-item' + (active ? ' active' : ''), onclick: () => openTask(task.task_id) },
      el('div', { class: 'truncate', text: task.goal }),
      el('div', { class: 'task-meta' },
        statusBadge(task.status),
        el('span', { class: 'muted small-text mono', text: shortId(task.task_id) }),
        task.plan ? el('span', { class: 'muted small-text', text: '计划 r' + task.plan.revision + ' ' + task.plan.completed_steps + '/' + task.plan.step_count }) : null,
        task.running ? el('span', { class: 'pill warn', text: '执行中' }) : null
      )
    );
    listCard.appendChild(item);
  }
  layout.appendChild(listCard);
  const detailCard = el('div', { class: 'card' }, el('h3', null, '任务详情'));
  if (!state.selectedTask) {
    detailCard.appendChild(el('div', { class: 'muted', text: '选择左侧任务查看计划、审批状态、观测数据与审计记录。' }));
  } else {
    renderTaskDetail(detailCard, state.selectedTask);
  }
  layout.appendChild(detailCard);
  view.appendChild(layout);
}

function renderTaskDetail(container, task) {
  clear(container);
  container.appendChild(el('div', { class: 'row between' },
    el('h3', { class: 'tight', text: '任务 ' + shortId(task.task_id) }),
    statusBadge(task.status)
  ));
  container.appendChild(el('p', { text: task.goal }));
  container.appendChild(el('div', { class: 'muted small-text mono', text: task.task_id }));

  const actions = el('div', { class: 'toolbar mt-12' });
  if (task.status === 'created' || task.status === 'paused') {
    actions.appendChild(el('button', { class: 'primary small', text: '运行 / 恢复', onclick: () => taskAction(task.task_id, 'run') }));
  }
  if (task.status === 'waiting_approval') {
    actions.appendChild(el('button', { class: 'ok small', text: '批准计划', onclick: () => taskAction(task.task_id, 'approve') }));
    actions.appendChild(el('button', { class: 'danger small', text: '拒绝计划', onclick: () => promptAction(task.task_id, 'reject', '拒绝原因（可留空）', false) }));
  }
  if (task.status === 'running') {
    actions.appendChild(el('button', { class: 'danger small', text: '取消执行', onclick: () => promptAction(task.task_id, 'cancel', '取消原因（可留空）', false) }));
  }
  if (task.status === 'created' || task.status === 'paused' || task.status === 'waiting_approval') {
    actions.appendChild(el('button', { class: 'ghost small', text: '取消任务', onclick: () => promptAction(task.task_id, 'cancel', '取消原因（可留空）', false) }));
  }
  actions.appendChild(el('button', { class: 'ghost small', text: '刷新详情', onclick: () => openTask(task.task_id) }));
  container.appendChild(actions);

  if (task.last_execution_error) {
    container.appendChild(el('div', { class: 'toast err', text: task.last_execution_error }));
  }

  if (task.plan_approval && Object.keys(task.plan_approval).length > 0) {
    const approval = task.plan_approval;
    container.appendChild(el('div', { class: 'card' },
      el('h3', null, '计划审批状态'),
      el('div', { class: 'kv' },
        el('div', null, el('span', { class: 'muted small-text', text: '状态' }), el('b', { text: approval.state || '-' })),
        el('div', null, el('span', { class: 'muted small-text', text: '决策' }), el('b', { text: approval.decision || '-' })),
        el('div', null, el('span', { class: 'muted small-text', text: '版本' }), el('b', { text: 'r' + (approval.revision || '-') })),
        el('div', null, el('span', { class: 'muted small-text', text: '摘要' }), el('b', { class: 'mono small-text', text: shortId(approval.digest) }))
      )
    ));
  }

  if (task.plan) {
    const planCard = el('div', { class: 'card' },
      el('h3', null, '执行计划 · r' + task.plan.revision + ' · ' + task.plan.status)
    );
    const table = el('table');
    table.appendChild(el('thead', null, el('tr', null,
      el('th', null, '步骤'), el('th', null, '状态'), el('th', null, '描述'), el('th', null, '尝试'), el('th', null, '操作')
    )));
    const tbody = el('tbody');
    for (const step of task.plan.steps) {
      const stepActions = el('div', { class: 'steps-actions' });
      if (task.status === 'waiting_approval') {
        stepActions.appendChild(el('button', { class: 'ghost small', text: '修改', onclick: () => reviseStep(task.task_id, step.step_id, step.description) }));
      }
      if (step.status === 'interrupted') {
        stepActions.appendChild(el('button', { class: 'ok small', text: '确认完成', onclick: () => resolveStep(task.task_id, step.step_id, true) }));
        stepActions.appendChild(el('button', { class: 'ghost small', text: '重试', onclick: () => resolveStep(task.task_id, step.step_id, false) }));
      }
      tbody.appendChild(el('tr', null,
        el('td', { class: 'mono small-text', text: step.step_id }),
        el('td', null, statusBadge(step.status)),
        el('td', null,
          el('div', { text: step.description }),
          step.error ? el('div', { class: 'muted small-text', text: step.error }) : null,
          step.result ? el('pre', { class: 'pre-small', text: step.result }) : null
        ),
        el('td', { class: 'small-text', text: step.attempts + '/' + step.max_attempts }),
        el('td', null, stepActions)
      ));
    }
    table.appendChild(tbody);
    planCard.appendChild(table);
    container.appendChild(planCard);
  }

  const obs = task.observability || {};
  container.appendChild(el('div', { class: 'card' },
    el('h3', null, '任务观测'),
    el('div', { class: 'kv' },
      el('div', null, el('span', { class: 'muted small-text', text: '模型调用' }), el('b', { text: String(obs.model_calls || 0) })),
      el('div', null, el('span', { class: 'muted small-text', text: '输入 tokens' }), el('b', { text: String(obs.input_tokens || 0) })),
      el('div', null, el('span', { class: 'muted small-text', text: '输出 tokens' }), el('b', { text: String(obs.output_tokens || 0) })),
      el('div', null, el('span', { class: 'muted small-text', text: '缓存命中率' }), el('b', { text: obs.cache_hit_rate === null || obs.cache_hit_rate === undefined ? '-' : (Math.round(obs.cache_hit_rate * 100) + '%') })),
      el('div', null, el('span', { class: 'muted small-text', text: '模型等待 ms' }), el('b', { text: String(Math.round(obs.model_wait_ms || 0)) })),
      el('div', null, el('span', { class: 'muted small-text', text: '执行模式' }), el('b', { text: String(obs.execution_mode || '-') }))
    )
  ));

  if (task.result) {
    container.appendChild(el('div', { class: 'card' }, el('h3', null, '结果'), el('pre', { text: task.result })));
  }
  if (task.error) {
    container.appendChild(el('div', { class: 'card' }, el('h3', null, '错误'), el('pre', { text: task.error })));
  }
  if (task.audit_records && task.audit_records.length > 0) {
    container.appendChild(el('div', { class: 'card' },
      el('h3', null, '关联审计记录'),
      el('pre', { text: JSON.stringify(task.audit_records, null, 2) })
    ));
  }
  if (task.observations && task.observations.length > 0) {
    container.appendChild(el('div', { class: 'card' },
      el('h3', null, '观测事件'),
      el('pre', { text: JSON.stringify(task.observations.slice(-20), null, 2) })
    ));
  }
}

async function taskAction(taskId, action, body) {
  try {
    const path = '/api/tasks/' + encodeURIComponent(taskId) + '/' + action;
    if (action === 'run') {
      await api(path, { method: 'POST', body: { background: true } });
      toast('任务已开始执行', 'ok');
    } else {
      await api(path, { method: 'POST', body: body || {} });
      toast('操作已提交', 'ok');
    }
    await refreshTasks();
    state.selectedTask = await api('/api/tasks/' + encodeURIComponent(taskId));
    renderTasks();
  } catch (err) { toast(err.message, 'err'); }
}

function promptAction(taskId, action, promptText, isBoolean) {
  const value = window.prompt(promptText, '');
  if (value === null) return;
  const body = action === 'reject' || action === 'cancel' ? { reason: value } : {};
  taskAction(taskId, action, body);
}

function reviseStep(taskId, stepId, currentDescription) {
  const description = window.prompt('新的步骤描述', currentDescription || '');
  if (description === null) return;
  taskAction(taskId, 'revise', { step_id: stepId, description });
}

function resolveStep(taskId, stepId, completed) {
  let result = null;
  if (completed) {
    result = window.prompt('确认完成的结果', '');
    if (result === null) return;
  }
  taskAction(taskId, 'resolve', { step_id: stepId, completed, result });
}

async function decideApproval(requestId, approved) {
  let reason = null;
  if (!approved) {
    reason = window.prompt('拒绝原因（可留空）', '');
    if (reason === null) return;
  }
  try {
    await api('/api/approvals/' + encodeURIComponent(requestId) + '/decision', {
      method: 'POST',
      body: { approved, reason },
    });
    toast(approved ? '已批准工具调用' : '已拒绝工具调用', 'ok');
    await refreshApprovals();
    await refreshTasks();
    renderActive();
  } catch (err) { toast(err.message, 'err'); }
}

function renderApprovals() {
  const view = document.getElementById('view-approvals');
  clear(view);
  view.appendChild(el('h2', null, '工具审批'));
  const card = el('div', { class: 'card' }, el('h3', null, '待处理审批'));
  if (state.approvals.length === 0) {
    card.appendChild(el('div', { class: 'muted', text: '当前没有等待中的工具调用审批。' }));
  }
  for (const request of state.approvals) {
    const context = request.context || {};
    const call = context.call || {};
    card.appendChild(el('div', { class: 'approval-card' },
      el('div', { class: 'row between' },
        el('strong', { text: call.name || 'unknown tool' }),
        el('span', { class: 'pill warn', text: (context.risk_level || 'unclassified').toUpperCase() })
      ),
      el('p', { class: 'small-text muted', text: context.description || '' }),
      el('div', { class: 'kv mid' },
        el('div', null, el('span', { class: 'muted small-text', text: '边界' }), el('b', { class: 'small-text', text: context.execution_boundary || '-' })),
        el('div', null, el('span', { class: 'muted small-text', text: 'OS 沙箱' }), el('b', { class: 'small-text', text: context.os_sandbox || '-' })),
        el('div', null, el('span', { class: 'muted small-text', text: '声明权限' }), el('b', { class: 'small-text', text: context.declared_permission || '-' })),
        el('div', null, el('span', { class: 'muted small-text', text: '请求时间' }), el('b', { class: 'small-text', text: formatTime(request.created_at) }))
      ),
      el('div', { class: 'small-text muted', text: '参数（已脱敏）' }),
      el('pre', { text: JSON.stringify(call.arguments || {}, null, 2) }),
      el('div', { class: 'row mt-10' },
        el('button', { class: 'ok small', text: '批准执行', onclick: () => decideApproval(request.request_id, true) }),
        el('button', { class: 'danger small', text: '拒绝执行', onclick: () => decideApproval(request.request_id, false) })
      )
    ));
  }
  view.appendChild(card);

  const historyCard = el('div', { class: 'card' }, el('h3', null, '最近决策'));
  if (state.approvalHistory.length === 0) {
    historyCard.appendChild(el('div', { class: 'muted', text: '暂无历史决策' }));
  } else {
    const pre = el('pre', { text: JSON.stringify(state.approvalHistory.slice().reverse(), null, 2) });
    historyCard.appendChild(pre);
  }
  view.appendChild(historyCard);
}

async function agentAction(agentId, action, body) {
  try {
    if (action === 'unregister') {
      await api('/api/agents/' + encodeURIComponent(agentId), { method: 'DELETE', body: body || {} });
    } else {
      await api('/api/agents/' + encodeURIComponent(agentId) + '/' + action, { method: 'POST', body: body || {} });
    }
    toast('Agent 操作已完成', 'ok');
    await refreshAgents();
    renderAgents();
  } catch (err) { toast(err.message, 'err'); }
}

function renderAgents() {
  const view = document.getElementById('view-agents');
  clear(view);
  view.appendChild(el('h2', null, 'Agent 管理'));
  const form = el('form', { class: 'card', onsubmit: async (event) => {
    event.preventDefault();
    const payload = {
      agent_id: document.getElementById('agent-id').value.trim(),
      name: document.getElementById('agent-name').value.trim(),
      description: document.getElementById('agent-desc').value.trim(),
      capabilities: document.getElementById('agent-caps').value.split(',').map((s) => s.trim()).filter(Boolean),
      tags: document.getElementById('agent-tags').value.split(',').map((s) => s.trim()).filter(Boolean),
      system_prompt: document.getElementById('agent-prompt').value.trim() || null,
    };
    try {
      await api('/api/agents', { method: 'POST', body: payload });
      toast('Agent 已注册', 'ok');
      event.target.reset();
      await refreshAgents();
      renderAgents();
    } catch (err) { toast(err.message, 'err'); }
  }},
    el('h3', null, '注册 Agent'),
    el('div', { class: 'form-grid' },
      el('div', { class: 'field' }, el('label', { text: 'Agent ID' }), el('input', { id: 'agent-id', required: true, placeholder: 'researcher' })),
      el('div', { class: 'field' }, el('label', { text: '名称' }), el('input', { id: 'agent-name', required: true, placeholder: '研究员' })),
      el('div', { class: 'field wide' }, el('label', { text: '描述' }), el('input', { id: 'agent-desc', required: true, placeholder: '负责检索与整理资料' })),
      el('div', { class: 'field' }, el('label', { text: '能力（逗号分隔）' }), el('input', { id: 'agent-caps', placeholder: 'research, summarize' })),
      el('div', { class: 'field' }, el('label', { text: '标签（逗号分隔）' }), el('input', { id: 'agent-tags', placeholder: 'team, docs' })),
      el('div', { class: 'field wide' }, el('label', { text: 'System prompt（可选）' }), el('textarea', { id: 'agent-prompt', rows: '2' }))
    ),
    el('div', { class: 'row mt-10' }, el('button', { type: 'submit', class: 'primary', text: '注册 Agent' }))
  );
  view.appendChild(form);

  const card = el('div', { class: 'card' }, el('h3', null, '已注册 Agent'));
  if (state.agents.length === 0) {
    card.appendChild(el('div', { class: 'muted', text: '暂无 Agent' }));
  } else {
    const table = el('table');
    table.appendChild(el('thead', null, el('tr', null,
      el('th', null, 'ID'), el('th', null, '名称'), el('th', null, '状态'), el('th', null, '能力'), el('th', null, '操作')
    )));
    const tbody = el('tbody');
    for (const agent of state.agents) {
      const actions = el('div', { class: 'steps-actions' });
      if (agent.enabled) {
        actions.appendChild(el('button', { class: 'ghost small', text: '禁用', onclick: () => agentAction(agent.agent_id, 'disable', { reason: 'Disabled from console' }) }));
      } else {
        actions.appendChild(el('button', { class: 'ok small', text: '启用', onclick: () => agentAction(agent.agent_id, 'enable') }));
      }
      actions.appendChild(el('button', { class: 'danger small', text: '注销', onclick: () => {
        if (!window.confirm('确认注销 Agent ' + agent.agent_id + '？')) return;
        agentAction(agent.agent_id, 'unregister', { reason: 'Unregistered from console' });
      } }));
      tbody.appendChild(el('tr', null,
        el('td', { class: 'mono small-text', text: agent.agent_id }),
        el('td', null, el('div', { text: agent.name }), el('div', { class: 'muted small-text', text: agent.description })),
        el('td', null, statusBadge(agent.enabled ? 'enabled' : 'disabled')),
        el('td', { class: 'small-text', text: (agent.capabilities || []).join(', ') || '-' }),
        el('td', null, actions)
      ));
    }
    table.appendChild(tbody);
    card.appendChild(table);
  }
  view.appendChild(card);
}

function renderConfig() {
  const view = document.getElementById('view-config');
  clear(view);
  view.appendChild(el('h2', null, '配置管理'));
  const config = state.config;
  if (!config) {
    view.appendChild(el('div', { class: 'card muted', text: '正在加载配置…' }));
    return;
  }
  view.appendChild(el('div', { class: 'card' },
    el('div', { class: 'row between' },
      el('h3', { class: 'tight', text: '当前配置（敏感字段永不返回）' }),
      el('span', { class: 'pill', text: config.apply_semantics })
    ),
    el('div', { class: 'muted small-text', text: '配置文件：' + config.config_path }),
    el('pre', { class: 'mt-10', text: JSON.stringify(config.settings, null, 2) })
  ));

  const settingsText = JSON.stringify(config.settings, null, 2);
  const editor = el('div', { class: 'card' },
    el('h3', null, '更新配置（原子写入，下次 Runtime 启动生效）'),
    el('textarea', { id: 'config-editor', rows: '14', class: 'mono' }),
    el('div', { class: 'row mt-10' },
      el('button', { class: 'primary', text: '保存配置', onclick: async () => {
        try {
          const patch = JSON.parse(document.getElementById('config-editor').value);
          await api('/api/config', { method: 'PATCH', body: patch });
          toast('配置已保存，将在下次 Runtime 启动时生效', 'ok');
          await refreshConfig();
          renderConfig();
        } catch (err) { toast(err.message, 'err'); }
      } }),
      el('button', { class: 'ghost', text: '重置为当前值', onclick: () => { document.getElementById('config-editor').value = settingsText; } })
    )
  );
  view.appendChild(editor);
  const textarea = document.getElementById('config-editor');
  textarea.value = settingsText;

  const secretCard = el('div', { class: 'card' }, el('h3', null, 'Provider 凭据状态'));
  const table = el('table');
  table.appendChild(el('thead', null, el('tr', null, el('th', null, '变量名'), el('th', null, '状态'))));
  const tbody = el('tbody');
  const options = [];
  for (const item of config.secrets.provider_keys) {
    options.push(item.name);
    tbody.appendChild(el('tr', null,
      el('td', { class: 'mono small-text', text: item.name }),
      el('td', null, statusBadge(item.configured ? 'enabled' : 'disabled'))
    ));
  }
  table.appendChild(tbody);
  secretCard.appendChild(table);
  const select = el('select', { id: 'secret-name' });
  for (const name of options) select.appendChild(el('option', { value: name, text: name }));
  secretCard.appendChild(el('div', { class: 'row mt-12' },
    select,
    el('input', { id: 'secret-value', type: 'password', placeholder: '输入新值（不会回显或写入磁盘）', autocomplete: 'off' }),
    el('button', { class: 'primary small', text: '设置', onclick: async () => {
      try {
        const value = document.getElementById('secret-value').value;
        if (!value.trim()) { toast('请输入凭据值', 'err'); return; }
        await api('/api/config/secrets', { method: 'POST', body: { name: document.getElementById('secret-name').value, value } });
        document.getElementById('secret-value').value = '';
        toast('凭据已更新（仅当前进程）', 'ok');
        await refreshConfig();
        renderConfig();
      } catch (err) { toast(err.message, 'err'); }
    } }),
    el('button', { class: 'danger small', text: '移除', onclick: async () => {
      try {
        const name = document.getElementById('secret-name').value;
        await api('/api/config/secrets/' + encodeURIComponent(name), { method: 'DELETE' });
        toast('凭据已移除', 'ok');
        await refreshConfig();
        renderConfig();
      } catch (err) { toast(err.message, 'err'); }
    } })
  ));
  secretCard.appendChild(el('p', { class: 'hint muted', text: '凭据仅保存在当前进程环境变量中，不会通过 API 返回，也不会写入 settings.json。' }));
  view.appendChild(secretCard);
}

function renderAudit() {
  const view = document.getElementById('view-audit');
  clear(view);
  view.appendChild(el('h2', null, '统一审计'));
  const select = el('select', { onchange: async (event) => {
    state.auditKind = event.target.value;
    try {
      await refreshAudit();
      renderAudit();
    } catch (err) { toast(err.message, 'err'); }
  } });
  for (const [value, label] of [['records', '工具/计划审批记录'], ['agents', 'Agent 事件'], ['lifecycle', '工具生命周期'], ['applications', '应用配置事件']]) {
    const option = el('option', { value, text: label });
    if (value === state.auditKind) option.selected = true;
    select.appendChild(option);
  }
  view.appendChild(el('div', { class: 'card' },
    el('div', { class: 'toolbar' },
      select,
      el('button', { class: 'ghost small', text: '刷新', onclick: async () => {
        try { await refreshAudit(); renderAudit(); } catch (err) { toast(err.message, 'err'); }
      } })
    ),
    state.audit.length === 0
      ? el('div', { class: 'muted', text: '暂无审计事件' })
      : el('pre', { text: JSON.stringify(state.audit, null, 2) })
  ));
}

function bindUi() {
  document.getElementById('auth-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    state.token = document.getElementById('token-input').value.trim();
    if (!state.token) return;
    sessionStorage.setItem(TOKEN_KEY, state.token);
    try {
      await enterConsole();
    } catch (err) {
      toast(err.message, 'err');
    }
  });
  document.querySelectorAll('#tabs .tab').forEach((button) => {
    button.addEventListener('click', () => selectTab(button.dataset.tab));
  });
  document.getElementById('refresh-btn').addEventListener('click', () => {
    refreshAll().then(() => toast('已刷新', 'ok')).catch((err) => toast(err.message, 'err'));
  });
  document.getElementById('logout-btn').addEventListener('click', () => {
    sessionStorage.removeItem(TOKEN_KEY);
    state.token = '';
    showAuth();
  });
}

async function enterConsole() {
  if (!state.token) {
    showAuth();
    return;
  }
  showApp();
  const health = await api('/api/health');
  const pill = document.getElementById('status-pill');
  pill.textContent = (health.model && health.model.model ? health.model.model : 'Runtime') + ' · 已连接';
  pill.className = 'pill ok';
  await refreshAll();
  selectTab(state.tab);
  if (!state.pollTimer) {
    state.pollTimer = window.setInterval(() => {
      if (document.hidden || !state.token || isEditing()) return;
      refreshOverview().catch(() => {});
      refreshApprovals().then(() => {
        if (isEditing()) return;
        if (state.tab === 'overview') renderOverview();
        else if (state.tab === 'approvals') renderApprovals();
      }).catch(() => {});
    }, 2500);
  }
}

window.addEventListener('DOMContentLoaded', () => {
  captureTokenFromHash();
  bindUi();
  enterConsole().catch((err) => {
    if (state.token) toast(err.message, 'err');
  });
});
"""


def index_html() -> str:
    return INDEX_HTML


def app_css() -> str:
    return APP_CSS


def app_js() -> str:
    return APP_JS

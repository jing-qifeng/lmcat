'use strict';

const manageState = { machines: [] };

const state = {
  machine: localStorage.getItem('hbm.machine') || null,
  date: null,          // null = 自动跟随今天
  dateAuto: true,
  data: null,
  timer: null,
  nextAt: 0,
  loading: false,
  error: null,
};

const el = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
));
const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const pad2 = (n) => String(n).padStart(2, '0');
const nf1 = (v) => (v == null ? '—' : Number(v).toFixed(1));

function hueFor(p) {
  return 210 - 2.1 * clamp(p == null ? 0 : p, 0, 100);
}

function colorFor(p, light = 40, sat = 70) {
  return p == null ? 'transparent' : `hsl(${hueFor(p).toFixed(1)}, ${sat}%, ${light}%)`;
}

function gb(mb) {
  return mb == null ? '—' : (mb / 1024).toFixed(1);
}

function timeOf(ts, withSeconds = true) {
  const d = new Date(ts * 1000);
  return withSeconds
    ? `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
    : `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function todayStr() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

function methodLabel(m) {
  return ({ local: '本地 DCMI', agent: 'Agent（SSH）', ssh: 'SSH 直采', demo: '演示数据' }[m]) || '—';
}

/* ---------------------------------------------------------------- render */

function totalChips(machines) {
  return machines.reduce((sum, m) => sum + (m.chips_total || 0), 0);
}

function totalCards(machines) {
  return machines.reduce((sum, m) => sum + (m.cards_total || 0), 0);
}

function hbmText(chips) {
  const groups = new Map();
  for (const chip of chips) {
    const key = chip.card == null ? -1 : chip.card;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(chip);
  }
  const cards = [...groups.values()];
  if (!cards.length) return '';
  const perCard = cards.map((list) => list.length);
  const sizes = [...new Set(chips.map((chip) => chip.total_mb).filter((mb) => mb > 0))]
    .map((mb) => Math.round(mb / 1024));
  const sameCount = perCard.every((count) => count === perCard[0]);
  let text = `${cards.length} 张卡`;
  text += sameCount ? ` · 每卡 ${perCard[0]} 芯片` : ` · ${chips.length} 芯片`;
  if (sizes.length === 1) text += ` · 每芯片 ${sizes[0]} GB`;
  else if (sizes.length) text += ` · 每芯片 ${sizes.join('/')} GB`;
  return text;
}

function showSetup(data) {
  el('setup').classList.remove('hidden');
  el('monitor-body').classList.add('hidden');
  el('setup-lead').textContent = data && data.collecting === false
    ? '采集已停止。添加机器后，执行 lmcat hbmm start 才会开始采样。'
    : '采集默认开着。添加一台机器后才会初始化环境并开始采样。';
}

function showMonitor() {
  el('setup').classList.add('hidden');
  el('monitor-body').classList.remove('hidden');
}

function render(data) {
  const sel = data.selected;
  if (!sel) {
    showSetup(data);
    el('subtitle').textContent = data.collecting === false ? '采集已停止' : '等待纳管机器';
    el('banner').classList.add('hidden');
    if (data.refresh_seconds) el('foot-interval').textContent = data.refresh_seconds;
    if (data.retention_days) el('foot-retention').textContent = data.retention_days;
    if (data.now) el('foot-stamp').textContent = `后端时间 ${timeOf(data.now)}`;
    setLive(data.collecting === false ? '采集已停止' : '等待纳管', data.collecting === false);
    return;
  }
  showMonitor();
  el('subtitle').textContent =
    `Ascend · ${data.machines.length} 台 · ${totalCards(data.machines)} 张卡`
    + ` · ${totalChips(data.machines)} 芯片 · 每 ${data.refresh_seconds}s 采集`
    + (data.demo ? ' · 演示数据' : '');

  renderMachines(data.machines, sel.name);
  renderBanner(sel);
  renderStats(sel);
  renderChips(sel);

  el('hist-min').textContent = data.history_minutes;
  el('foot-interval').textContent = data.refresh_seconds;
  el('foot-retention').textContent = data.retention_days;
  el('foot-stamp').textContent = `后端时间 ${timeOf(data.now)}`;
  el('snapshot-time').textContent = sel.last_ts
    ? `最后采集 ${timeOf(sel.last_ts)}`
    : '暂无采集数据';

  renderHistory(sel);
  renderDaily(sel, data);
  syncDateInput(data);
  if (data.collecting === false) {
    el('banner').textContent = '采集已停止。执行 lmcat hbmm start 后会在几秒内恢复。';
    el('banner').classList.remove('hidden');
    setLive('采集已停止', true);
  } else {
    setLive(data.demo ? '演示模式' : '实时', false);
  }
}

function renderMachines(machines, activeName) {
  const box = el('machines');
  box.innerHTML = '';
  for (const m of machines) {
    const btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'machine' + (m.name === activeName ? ' active' : '');
    btn.title = `内网 ${m.ip}${m.external_ip ? ` · 外网 ${m.external_ip}` : ''}${m.local ? ' · 后端本机' : ''}`;
    btn.innerHTML = `
      <i class="dot ${m.online ? 'on' : 'off'}"></i>
      <span class="m-name">${esc(m.label)}</span>
      <span class="m-avg">${nf1(m.avg_pct)}%</span>`;
    btn.addEventListener('click', () => {
      if (state.machine === m.name) return;
      state.machine = m.name;
      localStorage.setItem('hbm.machine', m.name);
      load();
    });
    box.appendChild(btn);
  }
}

function renderBanner(sel) {
  const banner = el('banner');
  if (sel.online) {
    banner.classList.add('hidden');
    banner.textContent = '';
    return;
  }
  const parts = [`机器 ${sel.label}（${sel.ip}）当前失联`];
  if (sel.last_ts) parts.push(`最后采集 ${timeOf(sel.last_ts)}`);
  if (sel.error) parts.push(sel.error);
  banner.textContent = parts.join(' · ');
  banner.classList.remove('hidden');
}

function renderStats(sel) {
  const chips = sel.chips || [];
  const used = chips.reduce((s, c) => s + (c.used_mb || 0), 0);
  const total = chips.reduce((s, c) => s + (c.total_mb || 0), 0);
  const pcts = chips.filter((c) => c.pct != null).map((c) => c.pct);
  const overall = total ? used * 100 / total : null;
  const hot = chips.filter((c) => c.pct != null).sort((a, b) => b.pct - a.pct)[0] || null;
  const idle = pcts.filter((p) => p < 5).length;

  const items = [
    { k: '总 HBM 占用', v: nf1(overall) + '%', cls: overall != null ? 'hue' : '', hue: hueFor(overall),
      sub: `${gb(used)} / ${gb(total)} GB` },
    { k: '内网 IP', v: sel.ip || '—', cls: 'ip', hue: null,
      sub: [sel.external_ip ? `外网 ${sel.external_ip}` : '', sel.local ? '后端本机' : '']
        .filter(Boolean).join(' · ') || '—' },
    { k: '最热卡', v: hot ? nf1(hot.pct) + '%' : '—', cls: hot ? 'hue' : '', hue: hueFor(hot ? hot.pct : null),
      sub: hot ? `NPU ${hot.card} · Chip ${hot.dev}` : '—' },
    { k: '空载芯片 (<5%)', v: String(idle), cls: '', hue: 210, sub: hbmText(chips) || `共 ${chips.length} 芯片` },
    { k: '采集方式', v: methodLabel(sel.method), cls: '', hue: null,
      sub: sel.last_ts ? `最后 ${timeOf(sel.last_ts)}` : '—' },
  ];

  el('stats').innerHTML = items.map((it) => `
    <div class="stat">
      <div class="stat-k">${it.k}</div>
      <div class="stat-v ${it.cls}" ${it.cls === 'hue' && it.hue != null ? `style="color:hsl(${it.hue.toFixed(1)}, 78%, 62%)"` : ''}>${esc(it.v)}</div>
      <div class="stat-sub">${esc(it.sub)}</div>
    </div>`).join('');
}

function chipTile(chip) {
  const pct = chip.pct;
  const hue = hueFor(pct);
  const used = gb(chip.used_mb);
  const total = gb(chip.total_mb);
  const tip = [
    `NPU ${chip.card} · Chip ${chip.dev}`,
    `HBM ${nf1(pct)}%  ${used} / ${total} GB`,
    `AICore ${chip.aicore ?? '—'}% · HBM-BW ${chip.hbm_bw ?? '—'}% · ${chip.temp ?? '—'}℃ · ${chip.procs ?? 0} 进程`,
  ].join('\n');
  return `
    <div class="chip ${pct == null ? 'empty' : ''}" style="--hue:${hue.toFixed(1)}" data-tip="${esc(tip)}">
      <div class="chip-top">
        <span class="chip-name">Chip ${chip.dev}</span>
        <span class="chip-procs">${chip.procs ?? 0} 进程</span>
      </div>
      <div class="chip-pct">${nf1(pct)}<span>%</span></div>
      <div class="chip-meter"><i style="width:${clamp(pct ?? 0, 0, 100)}%"></i></div>
      <div class="chip-mem">${used} / ${total} GB</div>
      <div class="chip-metrics">
        <span>AI ${chip.aicore ?? '—'}%</span>
        <span>BW ${chip.hbm_bw ?? '—'}%</span>
        <span>${chip.temp ?? '—'}℃</span>
      </div>
    </div>`;
}

function renderChips(sel) {
  const box = el('card-grid');
  const chips = sel.chips || [];
  if (!chips.length) {
    box.innerHTML = `<div class="empty-state">该机器暂无采集数据${sel.error ? `（${esc(sel.error)}）` : ''}</div>`;
    return;
  }
  const groups = new Map();
  for (const chip of chips) {
    const key = chip.card == null ? -1 : chip.card;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(chip);
  }
  const blocks = [...groups.entries()]
    .sort((a, b) => a[0] - b[0])
    .map(([card, list]) => {
      list.sort((a, b) => (a.dev ?? 0) - (b.dev ?? 0));
      const usedGb = list.reduce((s, c) => s + (c.used_mb || 0), 0) / 1024;
      const totalGb = list.reduce((s, c) => s + (c.total_mb || 0), 0) / 1024;
      const avg = list.reduce((s, c) => s + (c.pct ?? 0), 0) / list.length;
      const model = (list.find((chip) => chip.model) || {}).model;
      const columns = Math.max(list.length, 1);
      return `
        <div class="card-block">
          <div class="card-head">
            <span class="card-name">NPU ${card}</span>
            <span class="card-meta">${model ? `${esc(model)} · ` : ''}${usedGb.toFixed(1)} / ${totalGb.toFixed(1)} GB · 均 ${nf1(avg)}%</span>
          </div>
          <div class="chip-row" style="grid-template-columns: repeat(${columns}, minmax(0, 1fr))">${list.map(chipTile).join('')}</div>
        </div>`;
    });
  box.innerHTML = blocks.join('');
}

function renderHeat(container, sel, values, times, stepSeconds, emptyText) {
  const box = el(container);
  const chips = sel.chips_meta || [];
  if (!times.length || !chips.length) {
    box.innerHTML = `<div class="empty-state">${esc(emptyText)}</div>`;
    return;
  }
  const labelFor = (c) => pad2(c.slot);
  let html = '';
  for (let row = 0; row < chips.length; row += 1) {
    const chip = chips[row];
    let cells = '';
    for (let i = 0; i < times.length; i += 1) {
      const v = values[i] ? values[i][row] : null;
      const tip = v == null
        ? `${timeOf(times[i])} · ${chip.label} · 无数据`
        : `${timeOf(times[i])} · ${chip.label} · ${nf1(v)}%`;
      cells += `<div class="heat-cell${v == null ? ' blank' : ''}" `
        + `style="background:${colorFor(v, 40, 68)}" data-tip="${esc(tip)}"></div>`;
    }
    html += `<div class="heat-row" style="grid-template-columns:64px repeat(${times.length}, minmax(2px,1fr))">`
      + `<div class="heat-label" title="${esc(chip.label)}">${labelFor(chip)}</div>${cells}</div>`;
  }
  const foot = `<div class="heat-foot"><span>${timeOf(times[0], false)}</span>`
    + `<span>${timeOf(times[Math.floor(times.length / 2)], false)}</span>`
    + `<span>${timeOf(times[times.length - 1], false)}</span></div>`;
  box.innerHTML = html + foot;
}

function renderHistory(sel) {
  const h = sel.history || { times: [], values: [] };
  renderHeat('heat-history', sel, h.values || [], h.times || [], h.step,
    '还没有历史采样，等待下一个采集周期…');
}

function renderDaily(sel, data) {
  const d = sel.daily || { times: [], values: [] };
  const hint = d.is_today
    ? `每列 ${Math.round((d.bucket_seconds || 600) / 60)} 分钟平均 · 今天`
    : `每列 ${Math.round((d.bucket_seconds || 600) / 60)} 分钟平均 · ${d.date}`;
  el('daily-hint').textContent = hint;
  renderHeat('heat-daily', sel, d.values || [], d.times || [], d.bucket_seconds,
    `${d.date || ''} 没有采样数据（可能超出保留期）`);
}

function syncDateInput(data) {
  const input = el('date-input');
  const daily = data.selected.daily;
  input.max = data.today;
  const retention = data.retention_days || 30;
  const min = new Date((data.now - retention * 86400) * 1000);
  input.min = `${min.getFullYear()}-${pad2(min.getMonth() + 1)}-${pad2(min.getDate())}`;
  input.value = daily.date;
  state.dateAuto = daily.is_today && state.dateAuto;
}

function setLive(text, bad) {
  el('live-text').textContent = text;
  el('live-dot').className = 'dot ' + (bad ? 'off' : 'on');
}

/* ---------------------------------------------------------------- fetch */

async function load() {
  if (state.loading) return;
  state.loading = true;
  const qs = new URLSearchParams();
  if (state.machine) qs.set('machine', state.machine);
  if (state.date && !state.dateAuto) qs.set('date', state.date);
  try {
    const res = await fetch('/api/state?' + qs.toString(), { cache: 'no-store' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    const data = await res.json();
    state.data = data;
    state.error = null;
    if (data.selected) {
      state.machine = data.selected.name;
      state.date = data.selected.daily.date;
      localStorage.setItem('hbm.machine', state.machine);
    } else {
      state.machine = '';
      localStorage.removeItem('hbm.machine');
    }
    render(data);
    if (data.error) el('setup-status').textContent = data.error;
  } catch (err) {
    state.error = err;
    showSetup(null);
    setLive('服务不可用', true);
    el('setup-status').textContent = `看板暂时打不开：${err.message}`;
  } finally {
    state.loading = false;
    schedule();
  }
}

function schedule() {
  clearTimeout(state.timer);
  const secs = state.error ? 15 : (state.data ? state.data.refresh_seconds : 60);
  state.nextAt = Date.now() + secs * 1000;
  state.timer = setTimeout(load, secs * 1000);
  tickCountdown();
}

function tickCountdown() {
  if (!state.nextAt) return;
  const left = Math.max(0, Math.round((state.nextAt - Date.now()) / 1000));
  el('countdown').textContent = state.error ? `${left}s 后重试` : `${left}s 后刷新`;
}

/* ---------------------------------------------------------------- machines */

function showManageError(text) {
  const node = el('manage-error');
  node.textContent = text || '';
  node.classList.toggle('hidden', !text);
}

function hideMachineForm() {
  el('machine-form').classList.add('hidden');
  el('manage-add').classList.remove('hidden');
}

function showMachineForm(machine) {
  const form = el('machine-form');
  form.dataset.original = machine ? machine.name : '';
  form.elements.name.value = machine ? machine.name : '';
  form.elements.ip.value = machine ? machine.ip : '';
  form.elements.external_ip.value = machine ? (machine.external_ip || '') : '';
  form.elements.user.value = machine ? (machine.user || 'jqf') : 'jqf';
  form.elements.agent_group.value = machine ? (machine.agent_group || '') : '';
  form.elements.local.checked = Boolean(machine && machine.local);
  el('machine-form-title').textContent = machine ? '修改机器' : '添加机器';
  el('machine-form-submit').textContent = machine ? '保存' : '添加';
  el('manage-add').classList.add('hidden');
  form.classList.remove('hidden');
  showManageError('');
  form.elements.name.focus();
}

function renderManageList(machines) {
  manageState.machines = machines;
  const box = el('manage-list');
  box.replaceChildren();
  for (const machine of machines) {
    const row = document.createElement('div');
    row.className = 'manage-row';
    const main = document.createElement('div');
    const name = document.createElement('div');
    name.className = 'manage-name';
    name.textContent = machine.name;
    const meta = document.createElement('div');
    meta.className = 'manage-meta';
    const bits = [machine.ip];
    if (machine.external_ip) bits.push(`外网 ${machine.external_ip}`);
    bits.push(machine.user || 'jqf');
    if (machine.local) bits.push('本机直接采集');
    if (machine.setup && machine.setup.detail) bits.push(machine.setup.detail);
    if (machine.agent_group) bits.push(machine.agent_group);
    meta.textContent = bits.join(' · ');
    main.append(name, meta);
    const actions = document.createElement('div');
    actions.className = 'manage-actions';
    for (const [act, label] of [['edit', '修改'], ['delete', '删除']]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'ghost-btn';
      button.dataset.act = act;
      button.dataset.name = machine.name;
      button.textContent = label;
      actions.append(button);
    }
    row.append(main, actions);
    box.append(row);
  }
}

async function refreshManageList() {
  const res = await fetch('/api/machines', { cache: 'no-store' });
  const payload = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(payload.detail || payload.error || ('HTTP ' + res.status));
  renderManageList(payload.machines || []);
}

async function addLocal() {
  const button = el('add-local');
  button.disabled = true;
  el('setup-status').textContent = '正在添加本机…';
  try {
    const res = await fetch('/api/machines/local', { method: 'POST' });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      el('setup-status').textContent = payload.detail || payload.error || ('HTTP ' + res.status);
      return;
    }
    const detail = payload.machine.setup ? payload.machine.setup.detail : '';
    el('setup-status').textContent = detail || '本机已加入';
    state.machine = payload.machine.name;
    load();
  } catch (err) {
    el('setup-status').textContent = err.message;
  } finally {
    button.disabled = false;
  }
}

async function openManage() {
  showManageError('');
  hideMachineForm();
  el('manage-machines').showModal();
  try {
    await refreshManageList();
  } catch (err) {
    showManageError(err.message);
  }
}

async function submitMachineForm(event) {
  event.preventDefault();
  const form = el('machine-form');
  const original = form.dataset.original || '';
  const body = Object.fromEntries(new FormData(form).entries());
  body.local = form.elements.local.checked;
  const submit = el('machine-form-submit');
  submit.disabled = true;
  showManageError('');
  try {
    const res = await fetch(original ? `/api/machines/${encodeURIComponent(original)}` : '/api/machines', {
      method: original ? 'PUT' : 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      showManageError(payload.detail || payload.error || ('HTTP ' + res.status));
      return;
    }
    hideMachineForm();
    form.reset();
    await refreshManageList();
    if (!original) {
      state.machine = payload.machine.name;
      localStorage.setItem('hbm.machine', state.machine);
    } else if (state.machine === original) {
      state.machine = payload.machine.name;
      localStorage.setItem('hbm.machine', state.machine);
    }
    load();
  } catch (err) {
    showManageError(err.message);
  } finally {
    submit.disabled = false;
  }
}

async function removeMachine(machine) {
  if (!window.confirm(`从监控里去掉 ${machine.name}？已经采集的历史还留在库里。`)) return;
  showManageError('');
  try {
    const res = await fetch(`/api/machines/${encodeURIComponent(machine.name)}`, { method: 'DELETE' });
    const payload = await res.json().catch(() => ({}));
    if (!res.ok) {
      showManageError(payload.detail || payload.error || ('HTTP ' + res.status));
      return;
    }
    if (el('machine-form').dataset.original === machine.name) hideMachineForm();
    if (state.machine === machine.name) state.machine = null;
    await refreshManageList();
    load();
  } catch (err) {
    showManageError(err.message);
  }
}

/* ---------------------------------------------------------------- events */

function bindEvents() {
  el('refresh-btn').addEventListener('click', () => load());
  el('date-input').addEventListener('change', (e) => {
    const value = e.target.value;
    if (!value) return;
    state.dateAuto = value === (state.data ? state.data.today : '');
    state.date = value;
    load();
  });
  el('today-btn').addEventListener('click', () => {
    state.dateAuto = true;
    state.date = null;
    load();
  });

  const manageDialog = el('manage-machines');
  const machineForm = el('machine-form');
  const manageError = el('manage-error');
  el('manage-btn').addEventListener('click', () => openManage());
  el('add-local').addEventListener('click', () => addLocal());
  el('setup-add').addEventListener('click', () => openManage().then(() => showMachineForm(null)));
  el('manage-close').addEventListener('click', () => manageDialog.close());
  el('manage-add').addEventListener('click', () => showMachineForm(null));
  el('machine-form-cancel').addEventListener('click', () => hideMachineForm());
  machineForm.addEventListener('submit', (event) => submitMachineForm(event));
  el('manage-list').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-act]');
    if (!button) return;
    const machine = manageState.machines.find((item) => item.name === button.dataset.name);
    if (!machine) return;
    if (button.dataset.act === 'edit') showMachineForm(machine);
    if (button.dataset.act === 'delete') removeMachine(machine);
  });

  const tip = el('tooltip');
  document.addEventListener('pointerover', (e) => {
    const node = e.target.closest('[data-tip]');
    if (!node) return;
    tip.textContent = node.dataset.tip;
    tip.classList.remove('hidden');
  });
  document.addEventListener('pointermove', (e) => {
    if (tip.classList.contains('hidden')) return;
    const width = tip.offsetWidth || 180;
    const x = Math.min(window.innerWidth - width - 12, e.clientX + 14);
    const y = Math.min(window.innerHeight - (tip.offsetHeight || 48) - 12, e.clientY + 16);
    tip.style.left = `${Math.max(8, x)}px`;
    tip.style.top = `${Math.max(8, y)}px`;
  });
  document.addEventListener('pointerout', (e) => {
    if (e.target.closest('[data-tip]')) tip.classList.add('hidden');
  });
}

function startClocks() {
  const clock = el('clock');
  const update = () => {
    const d = new Date();
    clock.textContent = `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
    tickCountdown();
  };
  update();
  setInterval(update, 1000);
}

bindEvents();
startClocks();
load();

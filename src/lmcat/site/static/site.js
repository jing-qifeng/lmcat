const tabs = document.querySelectorAll(".tabs button");
const hbmView = document.querySelector("#hbm-view");
const resultsView = document.querySelector("#results-view");
const form = document.querySelector("#filters");
const runsBody = document.querySelector("#runs");
const detail = document.querySelector("#detail");
const detailBody = document.querySelector("#detail-body");

const charts = [
  ["chart-qps", "actual_qps"],
  ["chart-ttft", "average_ttft"],
  ["chart-tpot", "average_tpot_ms"],
  ["chart-output", "output_tokens_per_second"],
];

let rows = [];
let selectedId = null;
let resultsLoaded = false;

function show(name) {
  const hbm = name !== "results";
  hbmView.hidden = !hbm;
  resultsView.hidden = hbm;
  for (const tab of tabs) {
    tab.setAttribute("aria-selected", String(tab.dataset.tab === (hbm ? "hbm" : "results")));
  }
  if (location.hash !== `#${hbm ? "hbm" : "results"}`) {
    history.replaceState(null, "", hbm ? "#hbm" : "#results");
  }
  if (!hbm) loadResults();
}

for (const tab of tabs) {
  tab.addEventListener("click", () => show(tab.dataset.tab));
}

async function loadMeta() {
  const meta = document.querySelector("#nav-meta");
  try {
    const health = await (await fetch("/api/health", { cache: "no-store" })).json();
    const machines = health.machines || [];
    const online = machines.filter((item) => item.online).length;
    const prefix = health.demo ? "演示数据 · " : "";
    meta.textContent = `${prefix}${online}/${machines.length} 台在线`;
  } catch {
    meta.textContent = "站点未连接";
  }
}

function option(select, value) {
  const item = document.createElement("option");
  item.value = value;
  item.textContent = value;
  select.append(item);
}

async function loadFilters() {
  const filters = await (await fetch("/api/filters")).json();
  for (const key of ["benchmark", "model", "status"]) {
    const select = form.elements[key];
    const current = select.value;
    for (const child of [...select.options].slice(1)) child.remove();
    for (const value of filters[key] || []) option(select, value);
    select.value = [...select.options].some((item) => item.value === current) ? current : "";
  }
}

function query() {
  const params = new URLSearchParams(new FormData(form));
  for (const [key, value] of [...params]) if (!value) params.delete(key);
  params.set("full", "1");
  params.set("limit", "200");
  return params;
}

function num(value, digits) {
  if (value == null || value === "") return "—";
  const parsed = Number(value);
  if (!Number.isFinite(parsed)) return "—";
  return parsed.toLocaleString("zh-CN", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function when(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", { hour12: false });
}

function latestSucceeded() {
  return rows.find((row) => row.status === "succeeded");
}

function renderCards() {
  const latest = latestSucceeded();
  const succeeded = rows.filter((row) => row.status === "succeeded").length;
  const rate = rows.length ? `${Math.round((succeeded / rows.length) * 100)}%` : "—";
  const cards = [
    ["记录", String(rows.length)],
    ["成功占比", rate],
    ["最新 QPS", num(latest && latest.actual_qps, 2)],
    ["TTFT", num(latest && latest.average_ttft, 2)],
  ];
  const root = document.querySelector("#cards");
  root.replaceChildren();
  for (const [label, value] of cards) {
    const card = document.createElement("article");
    card.className = "card";
    const k = document.createElement("div");
    k.className = "k";
    k.textContent = label;
    const v = document.createElement("div");
    v.className = "v";
    v.textContent = value;
    card.append(k, v);
    root.append(card);
  }
}

function shortUuid(value) {
  if (!value) return "—";
  return String(value).slice(0, 10);
}

function markChartSelection() {
  const selected = rows.find((row) => row.id === selectedId);
  const token = selected ? selected.uuid : "";
  for (const tick of document.querySelectorAll(".tick")) {
    tick.classList.toggle("is-selected", Boolean(token) && tick.dataset.uuid === token);
  }
}

function selectRow(row) {
  if (selectedId === row.id) {
    closeDetail();
    return;
  }
  selectedId = row.id;
  renderTable();
}

function draw(id, key) {
  const svg = document.querySelector(`#${id}`);
  const ns = "http://www.w3.org/2000/svg";
  const data = rows
    .filter((row) => row.status === "succeeded" && row[key] != null)
    .slice()
    .reverse();
  const pad = { left: 52, right: 16, top: 16, bottom: data.length ? 88 : 28 };
  const plotH = 148;
  const hostWidth = Math.max((svg.parentElement && svg.parentElement.clientWidth) || 640, 320);
  const inner = Math.max(hostWidth - pad.left - pad.right, 1);
  const slot = data.length ? Math.max(16, inner / data.length) : inner;
  const width = Math.max(hostWidth, pad.left + pad.right + data.length * slot);
  const height = pad.top + plotH + pad.bottom;
  const baseline = pad.top + plotH;
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.style.width = `${width}px`;
  svg.style.height = `${height}px`;
  svg.replaceChildren();
  const axis = (x1, y1, x2, y2) => {
    const line = document.createElementNS(ns, "line");
    line.setAttribute("x1", x1);
    line.setAttribute("y1", y1);
    line.setAttribute("x2", x2);
    line.setAttribute("y2", y2);
    line.setAttribute("class", "axis");
    svg.append(line);
  };
  axis(pad.left, pad.top, pad.left, baseline);
  axis(pad.left, baseline, width - pad.right, baseline);
  if (!data.length) {
    const text = document.createElementNS(ns, "text");
    text.setAttribute("x", width / 2);
    text.setAttribute("y", height / 2);
    text.setAttribute("text-anchor", "middle");
    text.setAttribute("class", "chart-empty");
    text.textContent = "没有成功记录";
    svg.append(text);
    return;
  }
  const values = data.map((row) => Number(row[key]));
  const max = Math.max(...values, 0);
  const span = max || 1;
  const yLabel = (y, value) => {
    const text = document.createElementNS(ns, "text");
    text.setAttribute("x", pad.left - 6);
    text.setAttribute("y", y);
    text.setAttribute("text-anchor", "end");
    text.setAttribute("class", "chart-label");
    text.textContent = num(value, max >= 100 ? 0 : 2);
    svg.append(text);
  };
  yLabel(pad.top + 8, max);
  yLabel(baseline, 0);
  const barW = Math.min(22, slot * 0.62);
  for (const [index, row] of data.entries()) {
    const value = Number(row[key]);
    const barH = (value / span) * plotH;
    const x = pad.left + index * slot + (slot - barW) / 2;
    const rect = document.createElementNS(ns, "rect");
    rect.setAttribute("x", x);
    rect.setAttribute("y", baseline - barH);
    rect.setAttribute("width", barW);
    rect.setAttribute("height", Math.max(barH, 0));
    rect.setAttribute("rx", "2");
    rect.setAttribute("class", "bar");
    const tip = document.createElementNS(ns, "title");
    tip.textContent = `${row.uuid}  ${row[key]}`;
    rect.append(tip);
    svg.append(rect);
    const tick = document.createElementNS(ns, "g");
    tick.setAttribute("class", "tick");
    tick.dataset.uuid = row.uuid || "";
    const labelX = pad.left + index * slot + slot / 2;
    const hit = document.createElementNS(ns, "rect");
    hit.setAttribute("x", pad.left + index * slot);
    hit.setAttribute("y", baseline);
    hit.setAttribute("width", slot);
    hit.setAttribute("height", pad.bottom);
    hit.setAttribute("class", "tick-hit");
    const label = document.createElementNS(ns, "text");
    label.setAttribute("transform", `translate(${labelX},${baseline + 8}) rotate(-90)`);
    label.setAttribute("text-anchor", "end");
    label.setAttribute("x", "0");
    label.setAttribute("y", "0");
    label.setAttribute("class", "chart-tick");
    label.textContent = shortUuid(row.uuid);
    const labelTip = document.createElementNS(ns, "title");
    labelTip.textContent = row.uuid || "";
    label.append(labelTip);
    tick.append(hit, label);
    tick.addEventListener("click", () => selectRow(row));
    svg.append(tick);
  }
  markChartSelection();
}

function cell(text, mono) {
  const td = document.createElement("td");
  if (mono) td.className = "mono";
  td.textContent = text;
  return td;
}

function renderTable() {
  runsBody.replaceChildren();
  for (const row of rows) {
    const tr = document.createElement("tr");
    tr.dataset.id = String(row.id);
    if (row.id === selectedId) tr.setAttribute("aria-selected", "true");
    const status = document.createElement("td");
    const pill = document.createElement("span");
    pill.className = `pill ${row.status || ""}`;
    pill.textContent = row.status || "—";
    status.append(pill);
    tr.append(
      cell(row.uuid || "—", true),
      cell(when(row.started_at), true),
      status,
      cell(row.benchmark || "—"),
      cell(row.model || "—"),
      cell((row.source_commit || "—").slice(0, 8), true),
      cell(num(row.total_requests, 0), true),
      cell(num(row.actual_qps, 2), true),
      cell(num(row.input_tokens_per_second, 0), true),
      cell(num(row.output_tokens_per_second, 0), true),
      cell(num(row.average_generation_throughput, 1), true),
      cell(num(row.average_ttft, 2), true),
      cell(num(row.average_tpot_ms, 1), true),
    );
    tr.addEventListener("click", () => selectRow(row));
    runsBody.append(tr);
  }
  if (selectedId != null) {
    const selected = rows.find((row) => row.id === selectedId);
    if (selected) renderDetail(selected);
    else closeDetail();
  }
  markChartSelection();
}

function closeDetail() {
  selectedId = null;
  detail.hidden = true;
  resultsView.classList.remove("detail-open");
  detailBody.replaceChildren();
  for (const tr of runsBody.querySelectorAll("tr")) tr.removeAttribute("aria-selected");
  markChartSelection();
}

function addDetail(label, value) {
  const dt = document.createElement("dt");
  dt.textContent = label;
  const dd = document.createElement("dd");
  dd.textContent = value || "—";
  detailBody.append(dt, dd);
}

function renderDetail(row) {
  detail.hidden = false;
  resultsView.classList.add("detail-open");
  detailBody.replaceChildren();
  addDetail("UUID", row.uuid);
  addDetail("状态", row.status);
  addDetail("提交", row.source_commit);
  addDetail("LMCache 版本", row.lmcache_version);
  addDetail("开始", when(row.started_at));
  addDetail("结束", when(row.finished_at));
  addDetail("错误", row.error);
  addDetail("服务地址", row.base_url);
  addDetail("参数", JSON.stringify(row.parameters || {}, null, 2));
  addDetail("vLLM 命令", (row.vllm_command || []).join(" "));
  addDetail("测试命令", (row.benchmark_command || []).join(" "));
  addDetail("CSV", row.csv_path);
  addDetail("日志", row.log_path);
}

async function refresh() {
  const response = await fetch(`/api/runs?${query()}`, { cache: "no-store" });
  const payload = await response.json();
  rows = payload.rows || [];
  renderCards();
  for (const [id, key] of charts) draw(id, key);
  renderTable();
  document.querySelector("#results-updated").textContent =
    `更新于 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })} · ${rows.length} 条`;
}

async function loadResults() {
  if (!resultsLoaded) {
    await loadFilters();
    resultsLoaded = true;
  }
  await refresh();
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  refresh();
});

document.querySelector("#detail-close").addEventListener("click", closeDetail);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !detail.hidden) closeDetail();
});

loadMeta();
setInterval(loadMeta, 15000);
setInterval(() => {
  if (!resultsView.hidden && !form.contains(document.activeElement)) refresh();
}, 15000);
show(location.hash === "#hbm" ? "hbm" : "results");

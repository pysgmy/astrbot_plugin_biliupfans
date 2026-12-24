const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const byId = (id) => document.getElementById(id);
const numberFormat = new Intl.NumberFormat("zh-CN");
const dateFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const longDateFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const longTickFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "numeric", day: "numeric",
});
const tickFormats = {
  hour: new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }),
  day: new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai", month: "numeric", day: "numeric",
  }),
};

const state = {
  status: null,
  uid: "",
  hours: 168,
  points: [],
  coordinates: [],
  selectedPoint: -1,
  historyRequest: 0,
  historyLoading: false,
  exporting: false,
  importing: false,
  historyError: "",
  refreshing: false,
  polling: false,
  editId: null,
  confirm: null,
};

const chart = byId("chart");
const creator = byId("creator");
const ranges = [...byId("ranges").querySelectorAll("button")];
const editor = byId("editor");
const confirm = byId("confirm");
const editForm = byId("edit-form");

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function date(value, format = dateFormat) {
  return Number.isFinite(value) ? format.format(value * 1000) : "—";
}

function count(value) {
  return Number.isFinite(value) ? numberFormat.format(value) : "—";
}

function message(id, text = "", tone = "info") {
  const node = byId(id);
  node.textContent = text;
  node.dataset.tone = tone;
  node.hidden = !text;
}

function displayName(subscription) {
  return subscription.label || `UID ${subscription.uid}`;
}

function getError(error) {
  return error?.message || "请稍后重试。";
}

function updateControls() {
  byId("add").disabled = !state.status;
  byId("refresh").disabled = !bridge || state.refreshing || state.polling;
  byId("poll").disabled = !state.uid || state.polling || state.refreshing || state.status?.polling;
  byId("poll").textContent = state.polling || state.status?.polling ? "采样中…" : "立即采样";
  creator.disabled = !state.uid;
  const exportButton = byId("export-csv");
  exportButton.disabled = !state.uid || state.exporting;
  exportButton.textContent = state.exporting ? "导出中…" : "导出 CSV";
  const importButton = byId("import-csv");
  importButton.disabled = !state.uid || state.importing;
  importButton.textContent = state.importing ? "导入中…" : "导入 CSV";
  for (const range of ranges) {
    range.disabled = !state.uid;
    range.setAttribute("aria-pressed", Number(range.dataset.hours) === state.hours);
  }
}

function renderStatus() {
  const { subscriptions, destinations, polling, sampling_error: samplingError } = state.status;
  const upNames = new Map();
  for (const subscription of subscriptions) {
    const previous = upNames.get(subscription.uid);
    if (!previous || (!previous.label && subscription.label)) upNames.set(subscription.uid, subscription);
  }
  if (!upNames.has(state.uid)) state.uid = upNames.keys().next().value || "";
  creator.replaceChildren(...Array.from(upNames.values(), (subscription) =>
    new Option(displayName(subscription), subscription.uid)));
  if (!state.uid) creator.add(new Option("暂无 UP 主", ""));
  creator.value = state.uid;

  const active = subscriptions.filter((entry) => entry.enabled);
  const pending = subscriptions.reduce((sum, entry) => sum + (entry.pending || 0), 0);
  const last = subscriptions.reduce((latest, sub) => Math.max(latest, sub.latest_at || 0), 0);
  const next = active.reduce((earliest, sub) => Math.min(earliest, sub.next_at ?? Infinity), Infinity);
  const badge = byId("scheduler");
  badge.textContent = polling ? "采样中" : samplingError ? "采样受限" : active.length ? "监测中" : "未启用";
  badge.dataset.tone = samplingError ? "warning" : active.length || polling ? "positive" : "muted";
  message("sampling-message", samplingError, "error");
  byId("active-count").textContent = count(active.length);
  byId("pending-count").textContent = count(pending);
  byId("last-sample").textContent = date(last || null);
  byId("next-sample").textContent = date(next);
  byId("subscription-count").textContent = count(subscriptions.length);

  const knownDestinations = new Map(destinations.map((destination) => [destination.umo, destination.label]));
  byId("subscriptions").replaceChildren(...subscriptions.map((sub) =>
    renderSubscription(sub, knownDestinations.get(sub.destination))));
  byId("subscription-wrap").hidden = subscriptions.length === 0;
  const empty = byId("empty-subscriptions");
  empty.textContent = "暂无订阅。添加订阅后可开始采集粉丝数。";
  empty.hidden = subscriptions.length > 0;
  updateControls();
}

function renderSubscription(sub, destinationLabel) {
  const row = element("tr");
  const account = element("td");
  const link = element("button", displayName(sub), "creator-link");
  link.type = "button";
  link.addEventListener("click", () => {
    creator.value = sub.uid;
    selectCreator(sub.uid);
    byId("trend-title").scrollIntoView({ block: "nearest" });
    creator.focus({ preventScroll: true });
  });
  account.append(link);
  if (sub.label) account.append(element("span", `UID ${sub.uid}`, "uid"));
  const destination = element("td", destinationLabel || "待登记的 QQ 会话");
  destination.dataset.label = "推送会话";
  destination.title = sub.destination;
  const interval = element("td", `${sub.interval_minutes} 分钟`);
  interval.dataset.label = "采样 / 推送";
  const modeLabel = sub.push_mode === "digest" ? `每日 ${sub.digest_time} 摘要`
    : sub.push_mode === "silent" ? "仅采样" : "实时推送";
  interval.append(element("span", modeLabel, "row-detail"));

  const status = element("td");
  status.dataset.label = "状态";
  const badge = element("span", sub.enabled ? "已启用" : "已暂停", "badge");
  badge.dataset.tone = sub.enabled ? "positive" : "muted";
  status.append(badge);
  if (sub.digest_next_at && sub.enabled) status.append(element("span", `下次摘要 ${date(sub.digest_next_at)}`, "row-detail"));
  if (sub.last_sent_at) status.append(element("span", `上次推送 ${date(sub.last_sent_at)}`, "row-detail"));
  if (sub.pending) status.append(element("span", `待推送 ${sub.pending} 条`, "row-detail"));
  if (sub.last_error) {
    const detail = element("details", undefined, "row-detail");
    detail.append(element("summary", "查看故障"), element("p", sub.last_error));
    status.append(detail);
  }

  const actions = element("td");
  const group = element("div", undefined, "row-actions");
  const entries = [
    ["编辑", () => openEditor(sub)],
    [sub.enabled ? "暂停" : "恢复", (button) => toggleSubscription(sub, button)],
    ["测试推送", () => openConfirmation(sub, "test", destinationLabel)],
    ["删除", () => openConfirmation(sub, "remove", destinationLabel), "delete"],
  ];
  for (const [label, action, className] of entries) {
    const button = element("button", label, className);
    button.type = "button";
    button.setAttribute("aria-label", `${displayName(sub)}：${label}`);
    button.addEventListener("click", () => action(button));
    group.append(button);
  }
  actions.append(group);
  row.append(account, destination, interval, status, actions);
  return row;
}

async function refreshStatus() {
  if (state.refreshing) return;
  state.refreshing = true;
  updateControls();
  message("page-message");
  try {
    state.status = await bridge.apiGet("status");
    renderStatus();
    await loadHistory();
  } catch (error) {
    message("page-message", `读取监测状态失败。${getError(error)}`, "error");
    if (!state.status) {
      byId("scheduler").textContent = "连接失败";
      byId("empty-subscriptions").textContent = "暂时无法加载订阅。";
      state.historyError = "暂时无法加载粉丝趋势。";
      renderTrend();
    }
  } finally {
    state.refreshing = false;
    updateControls();
  }
}

function updateTrendMetrics() {
  const latest = state.status?.subscriptions
    .filter((entry) => entry.uid === state.uid && Number.isFinite(entry.latest_at))
    .reduce((current, entry) => (!current || entry.latest_at > current.latest_at) ? entry : current, null);
  byId("latest-count").textContent = count(latest?.latest_count);
  byId("latest-count").title = latest ? `采样于 ${date(latest.latest_at, longDateFormat)}` : "";
  const value = byId("range-change");
  const data = state.points;
  const delta = data.length >= 2 ? data.at(-1).count - data[0].count : null;
  value.textContent = delta === null ? "—" : `${delta > 0 ? "+" : ""}${count(delta)}`;
  value.dataset.tone = delta > 0 ? "positive" : delta < 0 ? "negative" : "";
}

function renderTrend() {
  updateTrendMetrics();
  const placeholder = byId("chart-placeholder");
  const hasPoints = state.points.length > 0;
  chart.hidden = !hasPoints;
  placeholder.hidden = hasPoints;
  placeholder.textContent = state.historyError || (
    state.historyLoading ? "正在加载粉丝数据…" :
    state.uid ? "当前范围暂无采样。可立即采样或切换时间范围。" : "添加订阅并完成采样后查看趋势。"
  );
  updateChartSummary();
  drawChart();
}

function updateChartSummary() {
  const selected = state.points[state.selectedPoint];
  const overview = state.points.length ? `显示 ${count(state.points.length)} 个采样点` : "暂无采样";
  byId("chart-summary").textContent = selected
    ? `${date(selected.at, longDateFormat)} · ${count(selected.count)} 粉丝`
    : overview;
}

async function loadHistory() {
  const request = ++state.historyRequest;
  state.points = [];
  state.selectedPoint = -1;
  state.historyError = "";
  state.historyLoading = Boolean(state.uid);
  renderTrend();
  if (!state.uid) return;
  try {
    const result = await bridge.apiGet("history", { uid: state.uid, hours: state.hours });
    if (request !== state.historyRequest) return;
    state.points = result.points
      .filter((point) => Number.isFinite(point.at) && Number.isFinite(point.count))
      .sort((left, right) => left.at - right.at);
  } catch (error) {
    if (request !== state.historyRequest) return;
    state.historyError = `读取粉丝趋势失败。${getError(error)}`;
  } finally {
    if (request === state.historyRequest) {
      state.historyLoading = false;
      renderTrend();
    }
  }
}

function selectCreator(uid) {
  if (uid === state.uid) return;
  state.uid = uid;
  message("poll-message");
  updateControls();
  void loadHistory();
}

async function sampleNow() {
  if (!state.uid || state.polling) return;
  state.polling = true;
  updateControls();
  message("poll-message", "正在采样…");
  try {
    const result = await bridge.apiPost("poll", { uid: state.uid });
    const sampleErrors = result.errors?.join("；");
    if (result.failed || sampleErrors) {
      message("poll-message", sampleErrors || `采样失败 ${result.failed} 项。`, "error");
    } else {
      message("poll-message", result.checked ? "采样完成，已更新趋势图。" : "暂无可采样的订阅。");
    }
    await refreshStatus();
  } catch (error) {
    message("poll-message", `采样失败。${getError(error)}`, "error");
  } finally {
    state.polling = false;
    updateControls();
  }
}

function updatePushFields() {
  const mode = byId("push-mode").value;
  byId("digest-time-field").hidden = mode !== "digest";
  byId("digest-time").disabled = mode !== "digest";
  byId("notify-field").hidden = mode !== "realtime";
  byId("notify").disabled = mode !== "realtime";
  byId("push-hint").textContent = mode === "digest"
    ? "每日按北京时间发送摘要，包含最新粉丝数、净变化与增长率；没有新采样时跳过。"
    : mode === "silent" ? "继续记录粉丝历史，不自动发送 QQ 消息。"
    : "采样按所选间隔持续进行，实时通知按粉丝变化发送。";
}

function openEditor(subscription = null) {
  state.editId = subscription?.id ?? null;
  const known = state.status.destinations;
  editForm.reset();
  message("edit-message");
  byId("edit-title").textContent = subscription ? "编辑订阅" : "添加订阅";
  byId("uid").value = subscription?.uid || "";
  byId("label").value = subscription?.label || "";
  byId("interval").value = subscription?.interval_minutes ?? state.status.default_interval_minutes ?? 60;
  byId("push-mode").value = subscription?.push_mode ?? "realtime";
  byId("digest-time").value = subscription?.digest_time ?? "21:00";
  byId("notify").checked = Boolean(subscription?.notify_unchanged);
  updatePushFields();
  byId("enabled").checked = subscription?.enabled ?? true;
  const select = byId("destinations");
  const placeholder = new Option(known.length ? "选择已登记的 QQ 会话" : "暂无已登记的 QQ 会话", "");
  placeholder.disabled = true;
  select.replaceChildren(placeholder, ...known.map(({ label, umo }) => new Option(label || umo, umo)));
  select.value = subscription && known.some((entry) => entry.umo === subscription.destination)
    ? subscription.destination : "";
  byId("save").disabled = known.length === 0;
  editor.showModal();
}

function editPayload() {
  const values = new FormData(editForm);
  const payload = {
    uid: values.get("uid").trim(),
    label: values.get("label").trim(),
    destination: values.get("destination"),
    interval_minutes: Number(values.get("interval_minutes")),
    push_mode: values.get("push_mode"),
    digest_time: byId("digest-time").value || "21:00",
    notify_unchanged: byId("notify").checked,
    enabled: values.has("enabled"),
  };
  if (state.editId !== null) payload.id = state.editId;
  return payload;
}

function toggleDialogBusy(dialog, busy) {
  dialog.dataset.busy = String(busy);
  for (const button of dialog.querySelectorAll("button")) button.disabled = busy;
}

async function saveSubscription(event) {
  event.preventDefault();
  if (editor.dataset.busy === "true") return;
  const payload = editPayload();
  toggleDialogBusy(editor, true);
  message("edit-message");
  try {
    const saved = await bridge.apiPost("save", payload);
    editor.close();
    state.uid = saved?.uid || payload.uid;
    await refreshStatus();
  } catch (error) {
    message("edit-message", `保存失败。${getError(error)}`, "error");
  } finally {
    toggleDialogBusy(editor, false);
  }
}

function subscriptionPayload(sub) {
  const { id, uid, label, destination, interval_minutes, notify_unchanged, enabled, push_mode, digest_time } = sub;
  return { id, uid, label, destination, interval_minutes, notify_unchanged, enabled, push_mode, digest_time };
}

async function toggleSubscription(sub, button) {
  const payload = subscriptionPayload(sub);
  payload.enabled = !payload.enabled;
  button.disabled = true;
  message("page-message");
  try {
    await bridge.apiPost("save", payload);
    await refreshStatus();
  } catch (error) {
    message("page-message", `更新订阅失败。${getError(error)}`, "error");
  } finally {
    button.disabled = false;
  }
}

function openConfirmation(subscription, action, destinationLabel) {
  const name = displayName(subscription);
  state.confirm = { action, id: subscription.id };
  const removes = action === "remove";
  byId("confirm-title").textContent = removes ? "删除订阅" : "测试推送";
  byId("confirm-text").textContent = removes
    ? `删除后将停止向此 QQ 会话发送 ${name} 的粉丝变化通知。`
    : `向「${destinationLabel || "此订阅的 QQ 会话"}」实际发送一条 ${name} 的测试消息。`;
  const submit = byId("confirm-action");
  submit.textContent = removes ? "删除订阅" : "发送测试消息";
  submit.className = removes ? "destructive" : "primary";
  message("confirm-message");
  confirm.showModal();
}

async function submitConfirmation(event) {
  event.preventDefault();
  if (confirm.dataset.busy === "true" || !state.confirm) return;
  const { action, id } = state.confirm;
  toggleDialogBusy(confirm, true);
  message("confirm-message");
  try {
    await bridge.apiPost(action, { id });
    confirm.close();
    await refreshStatus();
    if (action === "test") message("page-message", "QQ 接口已接受测试消息。");
  } catch (error) {
    message("confirm-message", `操作失败。${getError(error)}`, "error");
  } finally {
    toggleDialogBusy(confirm, false);
  }
}

function yTicks(points) {
  const values = points.map((point) => point.count);
  const minCount = Math.min(...values);
  const maxCount = Math.max(...values);
  const rawStep = Math.max(1, (maxCount - minCount) / 3);
  const scale = 10 ** Math.floor(Math.log10(rawStep));
  const step = ([1, 2, 5, 10].find((factor) => factor * scale >= rawStep) || 10) * scale;
  let minTick = Math.floor(minCount / step) * step;
  let maxTick = Math.ceil(maxCount / step) * step;
  if (minTick === minCount) minTick = Math.max(0, minTick - step);
  if (maxTick === maxCount) maxTick += step;
  return { minTick, maxTick, step };
}

function drawChart() {
  const tooltip = byId("chart-tooltip");
  tooltip.hidden = true;
  if (chart.hidden || !state.points.length) return;
  const width = chart.clientWidth;
  const height = chart.clientHeight;
  if (!width || !height) return;

  const ratio = window.devicePixelRatio || 1;
  const pixelWidth = Math.round(width * ratio);
  const pixelHeight = Math.round(height * ratio);
  if (chart.width !== pixelWidth || chart.height !== pixelHeight) {
    chart.width = pixelWidth;
    chart.height = pixelHeight;
  }
  const ctx = chart.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.lineWidth = 1;
  ctx.font = '12px system-ui, "PingFang SC", sans-serif';
  const styles = getComputedStyle(chart);
  const color = (token) => styles.getPropertyValue(token).trim();

  const { minTick, maxTick, step } = yTicks(state.points);
  const left = ctx.measureText(count(maxTick)).width + 13;
  const right = Math.max(left + 1, width - 10);
  const top = 13;
  const bottom = height - 27;
  const y = (value) => bottom - (value - minTick) / (maxTick - minTick) * (bottom - top);
  const end = Math.max(Date.now() / 1000, state.points.at(-1).at);
  const start = Math.min(end - state.hours * 3600, state.points[0].at);
  const x = (value) => left + (value - start) / (end - start) * (right - left);
  const amountTicks = width > 590 ? 5 : width > 350 ? 4 : 3;
  const timeFormatter = state.hours === 24 ? tickFormats.hour
    : end - start >= 180 * 86400 ? longTickFormat : tickFormats.day;

  ctx.textBaseline = "middle";
  ctx.textAlign = "right";
  ctx.fillStyle = color("--muted");
  ctx.strokeStyle = color("--line");
  for (let tick = minTick; tick <= maxTick; tick += step) {
    const lineY = Math.round(y(tick)) + 0.5;
    ctx.beginPath();
    ctx.moveTo(left, lineY);
    ctx.lineTo(right, lineY);
    ctx.stroke();
    ctx.fillText(count(tick), left - 8, lineY);
  }
  for (let i = 0; i < amountTicks; i++) {
    const fraction = i / (amountTicks - 1);
    ctx.textAlign = i === 0 ? "left" : i === amountTicks - 1 ? "right" : "center";
    ctx.fillText(date(start + fraction * (end - start), timeFormatter), left + fraction * (right - left), bottom + 17);
  }

  state.coordinates = state.points.map((point) => ({ x: x(point.at), y: y(point.count) }));
  const positions = state.coordinates;
  const first = positions[0];
  const last = positions.at(-1);
  trace(ctx, positions);
  ctx.lineTo(last.x, bottom);
  ctx.lineTo(first.x, bottom);
  ctx.closePath();
  const fill = ctx.createLinearGradient(0, top, 0, bottom);
  fill.addColorStop(0, color("--chart-fill"));
  fill.addColorStop(1, "transparent");
  ctx.fillStyle = fill;
  ctx.fill();

  trace(ctx, positions);
  ctx.strokeStyle = color("--accent-bright");
  ctx.lineWidth = 2;
  ctx.lineJoin = "round";
  ctx.stroke();

  const active = positions[state.selectedPoint];
  if (active) {
    ctx.strokeStyle = color("--muted");
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 4]);
    ctx.beginPath();
    ctx.moveTo(active.x, top);
    ctx.lineTo(active.x, bottom);
    ctx.stroke();
    ctx.setLineDash([]);
  }
  const dot = active || last;
  ctx.beginPath();
  ctx.arc(dot.x, dot.y, active ? 5 : 4, 0, Math.PI * 2);
  ctx.fillStyle = color("--accent-bright");
  ctx.fill();

  if (active) {
    const point = state.points[state.selectedPoint];
    tooltip.querySelector("time").textContent = date(point.at, longDateFormat);
    tooltip.querySelector("strong").textContent = `${count(point.count)} 粉丝`;
    tooltip.hidden = false;
    tooltip.style.left = `${Math.max(0, Math.min(width - tooltip.offsetWidth, active.x + 12))}px`;
    tooltip.style.top = `${Math.max(0, active.y - tooltip.offsetHeight - 8)}px`;
  }
}

function trace(ctx, positions) {
  ctx.beginPath();
  ctx.moveTo(positions[0].x, positions[0].y);
  for (const point of positions.slice(1)) ctx.lineTo(point.x, point.y);
}

function choosePoint(index) {
  if (index === state.selectedPoint) return;
  state.selectedPoint = index;
  updateChartSummary();
  drawChart();
}

function chartPointer(event) {
  if (!state.coordinates.length) return;
  const mouseX = event.clientX - chart.getBoundingClientRect().left;
  let nearest = 0;
  for (let i = 1; i < state.coordinates.length; i++) {
    if (Math.abs(state.coordinates[i].x - mouseX) < Math.abs(state.coordinates[nearest].x - mouseX)) nearest = i;
  }
  choosePoint(nearest);
}

function chartKeyboard(event) {
  const controls = ["ArrowLeft", "ArrowRight", "Home", "End", "Escape"];
  if (!state.points.length || !controls.includes(event.key)) return;
  event.preventDefault();
  const last = state.points.length - 1;
  const moves = {
    ArrowLeft: state.selectedPoint < 0 ? last : Math.max(0, state.selectedPoint - 1),
    ArrowRight: Math.min(last, state.selectedPoint + 1),
    Home: 0,
    End: last,
    Escape: -1,
  };
  choosePoint(moves[event.key]);
}

for (const close of document.querySelectorAll("[data-close]")) {
  close.addEventListener("click", () => byId(close.dataset.close).close());
}
for (const dialog of [editor, confirm]) {
  dialog.addEventListener("cancel", (event) => {
    if (dialog.dataset.busy === "true") event.preventDefault();
  });
}
async function exportCsv() {
  if (!state.uid || state.exporting) return;
  const { uid, hours } = state;
  state.exporting = true;
  updateControls();
  message("page-message");
  try {
    const csv = ["\uFEFF北京时间,粉丝数\r\n"];
    const params = { uid, hours };
    let total = 0;
    do {
      const result = await bridge.apiGet("export-history", params);
      const lines = result.points.map(([at, followers]) => {
        const local = new Date((at + 8 * 3600) * 1000).toISOString();
        return `${local.slice(0, 10)} ${local.slice(11, 19)},${followers}\r\n`;
      });
      csv.push(lines.join(""));
      total += lines.length;
      if (!result.next_cursor) break;
      params.until = result.until;
      [params.after_at, params.after_id] = result.next_cursor;
    } while (true);
    if (!total) {
      message("page-message", "当前范围暂无可导出的采样。");
      return;
    }
    const href = URL.createObjectURL(new Blob(csv, { type: "text/csv;charset=utf-8" }));
    const link = element("a");
    link.href = href;
    link.download = `biliupfans-${uid}-${hours === 0 ? "all" : hours + "h"}.csv`;
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(href), 60000);
    message("page-message", `已生成 ${count(total)} 条采样的 CSV。`);
  } catch (error) {
    message("page-message", `导出失败。${getError(error)}`, "error");
  } finally {
    state.exporting = false;
    updateControls();
  }
}

const importFile = byId("import-file");
let importUid;
byId("import-csv").addEventListener("click", () => {
  importUid = state.uid;
  importFile.click();
});
importFile.addEventListener("change", async () => {
  const file = importFile.files[0];
  const uid = importUid;
  importFile.value = "";
  if (!uid || !file || state.importing) return;
  state.importing = true;
  updateControls();
  message("page-message");
  try {
    if (file.size > 1024 * 1024) throw new Error("CSV 文件不能超过 1 MiB。");
    const namedUid = /^bilibili_(\d+)_history\.csv$/i.exec(file.name)?.[1];
    if (namedUid && namedUid !== uid) throw new Error(`这个文件属于 UID ${namedUid}，请先切换到对应的 UP 主。`);
    const csv = new TextDecoder("utf-8", { fatal: true }).decode(await file.arrayBuffer());
    const result = await bridge.apiPost("import-history", { uid, csv });
    await refreshStatus();
    const note = result.outside_retention
      ? `其中 ${count(result.outside_retention)} 条超出当前保留期，仍会自动清理。` : "";
    message("page-message", `UID ${uid}：已导入 ${count(result.imported)} 条，跳过 ${count(result.skipped)} 条同一时间的记录。${note}`);
  } catch (error) {
    message("page-message", `导入失败，请检查 UTF-8 CSV 格式。 ${getError(error)}`, "error");
  } finally {
    state.importing = false;
    updateControls();
  }
});
byId("export-csv").addEventListener("click", exportCsv);
byId("refresh").addEventListener("click", refreshStatus);
byId("add").addEventListener("click", () => openEditor());
byId("poll").addEventListener("click", sampleNow);
creator.addEventListener("change", () => selectCreator(creator.value));
byId("push-mode").addEventListener("change", updatePushFields);
editForm.addEventListener("submit", saveSubscription);
byId("confirm-form").addEventListener("submit", submitConfirmation);
for (const button of ranges) {
  button.addEventListener("click", () => {
    state.hours = Number(button.dataset.hours);
    updateControls();
    void loadHistory();
  });
}
chart.addEventListener("pointermove", chartPointer);
chart.addEventListener("pointerdown", chartPointer);
chart.addEventListener("pointerleave", () => choosePoint(-1));
chart.addEventListener("keydown", chartKeyboard);
chart.addEventListener("blur", () => choosePoint(-1));
new ResizeObserver(drawChart).observe(chart);
new MutationObserver(drawChart).observe(document.documentElement, {
  attributes: true, attributeFilter: ["data-theme"],
});

async function start() {
  if (!bridge) {
    byId("refresh").disabled = true;
    byId("scheduler").textContent = "等待打开";
    byId("empty-subscriptions").textContent = "请从 AstrBot WebUI 打开粉丝监测页面。";
    state.historyError = "请从 AstrBot WebUI 打开粉丝监测页面。";
    renderTrend();
    return;
  }
  try {
    await bridge.ready();
    await refreshStatus();
  } catch (error) {
    message("page-message", `连接 AstrBot 失败。${getError(error)}`, "error");
  }
}

void start();

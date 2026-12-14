/* ShotCall Web 前端：无框架、无构建，直接读 /api/*。 */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
}[c]));

let state = null;
let toastTimer = null;

async function api(path, body) {
  const res = await fetch(path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json();
  if (!data.ok) throw new Error(data.error || "请求失败");
  return data;
}

/* ---------------- 渲染 ---------------- */

function renderStats(d) {
  const days = d.days.length;
  const shots = d.days.reduce((n, x) => n + x.slots.length, 0);
  const minutes = d.days.reduce((n, x) => n + x.minutes, 0);
  const open = d.unscheduled.length;
  $("stats").innerHTML = `
    <div><b>${days}</b>拍摄日</div>
    <div><b>${shots}</b>已排镜头</div>
    <div><b>${Math.round(minutes / 60)}h</b>总工时</div>
    <div><b style="color:${open ? "var(--danger)" : "var(--ok)"}">${open}</b>待解决</div>`;
}

function renderResources(d) {
  $("resources").innerHTML = d.resources.map((g) => `
    <div class="res-group">
      <div class="res-title">${esc(g.label)}</div>
      ${g.items.map((it) => `
        <div class="res">
          <div class="res-name">${esc(it.name)}</div>
          <span class="res-span">${esc(it.spans)}</span>
        </div>`).join("")}
    </div>`).join("");
}

function renderPrefs(d) {
  const p = d.prefs;
  $("prefs").innerHTML = `
    <dt>工作时段</dt><dd>${esc(p.day)}</dd>
    <dt>午休</dt><dd>${esc(p.lunch)}</dd>
    <dt>每日上限</dt><dd>${p.max_shots} 镜</dd>
    <dt>镜间缓冲</dt><dd>${p.buffer} 分钟</dd>`;
}

function renderAlert(d) {
  const box = $("alert");
  if (!d.unscheduled.length) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.innerHTML = `
    <h3>${d.unscheduled.length} 个镜头排不进</h3>
    <ul>${d.unscheduled.map((s) => `
      <li><b>${esc(s.id)}</b>（${esc(s.size)}/${esc(s.technique)}）${esc(s.why)}</li>`).join("")}
    </ul>`;
}

function dayCard(day) {
  const wx = day.weather
    ? `<span class="chip wx ${day.rain ? "bad" : ""}">${esc(day.weather.split("，")[0])}</span>`
    : `<span class="chip wx">天气未知</span>`;

  const rows = day.slots.map((s) => `
    <tr>
      <td class="time">${esc(s.start)}<small>${esc(s.end)}</small></td>
      <td class="shot-id">
        <b>${esc(s.id)}</b>
        <div class="tags">
          <span class="tag">${esc(s.size)}</span>
          <span class="tag tech">${esc(s.technique)}</span>
        </div>
      </td>
      <td class="what">
        <p>${esc(s.desc)}</p>
        ${s.props.length || s.equip.length ? `<div class="chips">
          ${s.props.map((x) => `<span class="tag">${esc(x)}</span>`).join("")}
          ${s.equip.map((x) => `<span class="tag tech">${esc(x)}</span>`).join("")}
        </div>` : ""}
      </td>
      <td class="people">
        ${s.cast.length ? `<span><b>${esc(s.cast.join("、"))}</b></span>` : "<span>无演员</span>"}
      </td>
    </tr>`).join("");

  return `
  <article class="day" data-date="${esc(day.date)}">
    <header class="day-head">
      <div class="date"><b>${esc(day.short)}</b><span>${esc(day.weekday)}</span></div>
      <div class="day-meta">
        <span class="loc">${esc(day.locations.join(" → "))}</span>
        <span class="chip">${day.slots.length} 镜 · ${day.minutes} 分钟</span>
        ${wx}
      </div>
      <div class="day-actions">
        <button data-act="rain">雨天改期</button>
        <button data-act="delay">推迟…</button>
      </div>
    </header>
    ${day.notes.length ? `<div class="notes">${day.notes.map((n) => `<p>· ${esc(n)}</p>`).join("")}</div>` : ""}
    <table class="shots">
      <thead><tr><th>时间</th><th>镜号</th><th>画面 / 道具</th><th>演员</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  </article>`;
}

function renderDays(d) {
  $("days").innerHTML = d.days.map(dayCard).join("");
  $("empty").hidden = d.days.length > 0;
}

function renderObjective(d) {
  const o = d.objective || {};
  const items = [
    `天数 ${o["天数"] ?? "-"}`,
    `同场地跨天 ${o["同场地跨天"] ?? "-"}`,
    `场地切换 ${o["场地切换"] ?? "-"}`,
    `转场 ${o["转场分钟"] ?? 0} 分钟`,
  ];
  $("objective").innerHTML = items.map((x) => `<span>${esc(x)}</span>`).join("");
}

function render(d) {
  state = d;
  document.title = `${d.title} · ShotCall`;
  renderStats(d);
  renderResources(d);
  renderPrefs(d);
  renderAlert(d);
  renderObjective(d);
  renderDays(d);
}

/* ---------------- 交互 ---------------- */

function toast(title, lines) {
  const box = $("toast");
  box.hidden = false;
  box.innerHTML = `<h4>${esc(title)}</h4>${lines.length ? `<ul>${lines.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>` : ""}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { box.hidden = true; }, 7000);
}

async function busy(btn, fn) {
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "处理中…";
  try {
    await fn();
  } catch (err) {
    toast("出错了", [err.message]);
  } finally {
    btn.disabled = false;
    btn.textContent = old;
  }
}

async function replan() {
  const strategy = $("strategy").value;
  const data = await api("/api/schedule", { strategy });
  render(data.data);
  toast(strategy === "csp" ? "已按约束搜索重排" : "已按场次顺序硬排", ["策略：按场次顺序填日历，只用来对比，日常请用约束搜索"]);
}

async function exportSheet() {
  const data = await api("/api/export", {});
  const links = data.files.map((f) => `${f.name} → ${f.url}`).join(" · ");
  toast("通告表已导出", data.files.map((f) => `${f.name}：${location.origin}${f.url}`));
  // 同时开两个文件，方便直接看
  data.files.forEach((f, i) => setTimeout(() => window.open(f.url, "_blank"), i * 300));
  return links;
}

async function doRain(date) {
  const data = await api("/api/rain", { date });
  render(data.data);
  toast(`${data.message}`, data.diff.length ? data.diff : ["没有外景镜头受影响"]);
}

async function doDelay(date, minutes) {
  const data = await api("/api/delay", { date, minutes });
  render(data.data);
  toast(data.message, data.diff.length ? data.diff : ["没有变化"]);
}

/* ---------------- 绑定 ---------------- */

document.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-act]");
  if (!btn) return;
  const card = btn.closest(".day");
  const date = card?.dataset.date;
  if (!date) return;

  if (btn.dataset.act === "rain") {
    busy(btn, () => doRain(date));
  }
  if (btn.dataset.act === "delay") {
    const dialog = $("delayDialog");
    $("delayDate").textContent = `${date} 全天顺延`;
    $("delayMinutes").value = 120;
    dialog.showModal();
    dialog.addEventListener("close", () => {
      if (dialog.returnValue !== "ok") return;
      const minutes = Number($("delayMinutes").value) || 120;
      doDelay(date, minutes).catch((err) => toast("出错了", [err.message]));
    }, { once: true });
  }
});

$("replan").addEventListener("click", (e) => busy(e.currentTarget, replan));
$("export").addEventListener("click", (e) => busy(e.currentTarget, exportSheet));

(async function boot() {
  try {
    const data = await api("/api/state");
    render(data.data);
  } catch (err) {
    toast("服务没连上", [err.message]);
  }

  // 深链接：#agent 直接打开抽屉；?demo=1 自动跑一次演示对话
  const params = new URLSearchParams(location.search);
  if (location.hash === "#import") {
    resetImport();
    $("importDialog").showModal();
    if (params.get("importdemo")) {
      fetch("/api/template")
        .then((r) => r.blob())
        .then((blob) => handleFile(new File([blob], "分镜表-模板.xlsx", { type: blob.type })))
        .catch(() => {});
    }
  }
  if (location.hash === "#agent" || params.get("demo")) {
    panel.hidden = false;
    loadSettings().catch(() => {});
  }
  if (params.get("demo")) {
    setTimeout(() => sendMessage(params.get("demo") || "28号下雨了怎么办"), 500);
  }
})();

/* ---------------- 智能体抽屉 ---------------- */

const panel = $("agentPanel");

function setMode(mode, hasKey) {
  const el = $("agentMode");
  if (mode === "model") {
    el.textContent = hasKey ? "模型模式 · 已配置 key" : "模型模式 · 缺 API key";
    el.className = "agent-mode" + (hasKey ? " model" : "");
  } else {
    el.textContent = "演示模式 · 未接模型";
    el.className = "agent-mode";
  }
}

async function loadSettings() {
  const r = await api("/api/settings");
  const s = r.settings;
  $("cfgMode").value = s.mode;
  $("cfgBase").value = s.base_url || "";
  $("cfgModel").value = s.model || "";
  $("cfgKey").value = "";
  $("cfgKey").placeholder = s.has_key ? "已保存，留空不修改" : "sk-...";
  setMode(s.mode, s.has_key);
  return s;
}

function bubble(cls, html) {
  const div = document.createElement("div");
  div.className = "msg " + cls;
  div.innerHTML = html;
  $("agentLog").appendChild(div);
  $("agentLog").scrollTop = $("agentLog").scrollHeight;
  return div;
}

function eventsHtml(events) {
  return events.map((e) => {
    if (e.type === "thought") {
      return `<div class="step thought">想：${esc(e.text)}</div>`;
    }
    const args = Object.keys(e.args || {}).length ? JSON.stringify(e.args, null, 0) : "—";
    return `<details class="step tool">
      <summary>调 ${esc(e.name)}</summary>
      <pre>参数：${esc(args)}\n结果：${esc(e.result)}</pre>
    </details>`;
  }).join("");
}

async function sendMessage(text) {
  bubble("user", `<p>${esc(text)}</p>`);
  const box = bubble("bot thinking", `<p>处理中…</p>`);
  $("agentText").disabled = true;

  try {
    const r = await api("/api/chat", { message: text });
    box.classList.remove("thinking");
    box.innerHTML = eventsHtml(r.events) + `<p>${esc(r.final).replace(/\n/g, "<br>")}</p>`;
    render(r.data);
    setMode(r.mode, true);
  } catch (err) {
    box.classList.remove("thinking");
    box.innerHTML = `<p style="color:var(--danger)">出错了：${esc(err.message)}</p>`;
  } finally {
    $("agentText").disabled = false;
    $("agentLog").scrollTop = $("agentLog").scrollHeight;
  }
}

$("agentToggle").addEventListener("click", () => {
  panel.hidden = !panel.hidden;
  if (!panel.hidden) loadSettings().catch(() => {});
});

$("agentClose").addEventListener("click", () => { panel.hidden = true; });

$("agentSettingsBtn").addEventListener("click", async () => {
  await loadSettings();
  $("agentSettings").showModal();
});

$("agentSettings").addEventListener("close", async () => {
  const dialog = $("agentSettings");
  if (dialog.returnValue !== "ok") return;
  const body = {
    mode: $("cfgMode").value,
    base_url: $("cfgBase").value.trim(),
    model: $("cfgModel").value.trim(),
  };
  if ($("cfgKey").value.trim()) body.api_key = $("cfgKey").value.trim();
  try {
    const r = await api("/api/settings", body);
    setMode(r.settings.mode, r.settings.has_key);
    toast("设置已保存", [r.settings.mode === "model" ? "切到模型模式，下次提问会调用真实模型" : "演示模式：用固定策略走同一条循环"]);
  } catch (err) {
    toast("保存失败", [err.message]);
  }
});

$("agentForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const text = $("agentText").value.trim();
  if (!text) return;
  $("agentText").value = "";
  sendMessage(text);
});

$("agentText").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    $("agentForm").requestSubmit();
  }
});
/* ---------------- 导入 ---------------- */

let importKind = "shots";
let importToken = null;

function resetImport() {
  importToken = null;
  $("importPreview").hidden = true;
  $("importPreview").innerHTML = "";
  $("importApply").disabled = true;
  $("fileInput").value = "";
}

function switchKind(kind) {
  importKind = kind;
  document.querySelectorAll(".tab").forEach((el) => el.classList.toggle("active", el.dataset.kind === kind));
  resetImport();
}

document.querySelectorAll(".tab").forEach((el) => {
  el.addEventListener("click", () => switchKind(el.dataset.kind));
});

$("importBtn").addEventListener("click", () => {
  resetImport();
  $("importDialog").showModal();
});

$("importCancel").addEventListener("click", () => $("importDialog").close());

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(new Error("读文件失败"));
    reader.readAsDataURL(file);
  });
}

function renderImport(result) {
  const map = result.mapping || {};
  const fields = importKind === "shots"
    ? [["scene", "场次"], ["shot", "镜号"], ["size", "景别"], ["technique", "手法"], ["desc", "画面"], ["location", "场地"], ["cast", "演员"]]
    : [["name", "名称"], ["kind", "类型"], ["start", "开始"], ["end", "结束"]];

  const chips = fields.map(([key, label]) =>
    map[key]
      ? `<span class="map-chip">${esc(label)} ← ${esc(map[key])}</span>`
      : `<span class="map-chip miss">${esc(label)} 未识别</span>`
  ).join("");

  const cols = importKind === "shots"
    ? [["shot", "镜号"], ["scene", "场次"], ["size", "景别"], ["technique", "手法"], ["desc", "画面"], ["location", "场地"], ["cast", "演员"]]
    : [["name", "名称"], ["kind", "类型"], ["start", "开始"], ["end", "结束"]];

  const head = cols.map(([, label]) => `<th>${esc(label)}</th>`).join("");
  const body = (result.rows || []).map((row) => {
    const cells = cols.map(([key]) => {
      const v = row[key];
      return `<td>${esc(Array.isArray(v) ? v.join("、") : v ?? "")}</td>`;
    }).join("");
    return `<tr>${cells}</tr>`;
  }).join("");

  const warns = (result.warnings || []).length
    ? `<ul class="warn-list">${result.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>`
    : "";

  $("importPreview").hidden = false;
  $("importPreview").innerHTML = `
    <div class="preview-sum"><b>${esc(result.summary)}</b><span class="hint">共 ${result.total} 行</span></div>
    <div class="chips-line">${chips}</div>
    <table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>
    ${warns}`;
  $("importApply").disabled = !result.total;
}

async function handleFile(file) {
  if (!file) return;
  const box = $("importPreview");
  box.hidden = false;
  box.innerHTML = "<p class='hint'>正在解析…</p>";
  try {
    const data = await fileToBase64(file);
    const r = await api("/api/import/preview", { name: file.name, kind: importKind, data });
    importToken = r.token;
    renderImport(r);
  } catch (err) {
    box.innerHTML = `<p style="color:var(--danger)">解析失败：${esc(err.message)}</p>`;
  }
}

$("fileInput").addEventListener("change", (e) => handleFile(e.target.files[0]));

const drop = $("dropZone");
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => {
  e.preventDefault();
  drop.classList.add("over");
}));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => {
  e.preventDefault();
  drop.classList.remove("over");
}));
drop.addEventListener("drop", (e) => {
  const file = e.dataTransfer?.files?.[0];
  if (file) handleFile(file);
});

$("importApply").addEventListener("click", async () => {
  if (!importToken) return;
  const btn = $("importApply");
  btn.disabled = true;
  btn.textContent = "导入中…";
  try {
    const r = await api("/api/import/apply", { token: importToken });
    render(r.data);
    $("importDialog").close();
    toast(r.message, ["已用新数据重新排程"]);
    resetImport();
  } catch (err) {
    toast("导入失败", [err.message]);
  } finally {
    btn.disabled = false;
    btn.textContent = "确认导入";
  }
});
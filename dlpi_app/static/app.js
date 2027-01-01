"use strict";

const $ = (sel) => document.querySelector(sel);

const STATUS_LABELS = {
  queued: "в очереди",
  running: "скачивается",
  done: "готово",
  error: "ошибка",
  cancelled: "отменено",
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

function fmtBytes(n) {
  if (n == null) return "";
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return `${v.toFixed(i ? 1 : 0)} ${units[i]}`;
}

function fmtSpeed(bps) {
  return bps == null ? "" : `${fmtBytes(bps)}/с`;
}

function fmtEta(sec) {
  if (sec == null) return "";
  sec = Math.round(sec);
  const pad = (x) => String(x).padStart(2, "0");
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  return h ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

function modeLabel(job) {
  if (job.mode === "video") {
    return job.quality === "best" ? "видео, без ограничений" : `видео ${job.quality}p`;
  }
  return job.audio_format === "best" ? "аудио, оригинал" : "аудио mp3";
}

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  let data = null;
  try { data = await res.json(); } catch { /* пустое тело */ }
  if (!res.ok) throw new Error((data && data.error) || `Ошибка ${res.status}`);
  return data;
}

// ---------------------------------------------------------------- рендер

function jobCard(job) {
  const title = job.title || job.url;
  const live = job.live || {};
  const isRunning = job.status === "running";

  let percent = job.progress;
  if (isRunning && live.percent != null) percent = live.percent;

  let progressHtml = "";
  if (isRunning || job.status === "queued") {
    const width = percent != null ? Math.max(2, Math.min(100, percent)) : 0;
    const cls = isRunning && percent == null ? "indeterminate" : "";
    progressHtml = `<div class="progress-wrap"><div class="progress-bar ${cls}" style="width:${width}%"></div></div>`;
  }

  const meta = [];
  if (isRunning) {
    if (live.stage) meta.push(esc(live.stage));
    if (percent != null) meta.push(`${percent.toFixed(0)}%`);
    if (live.speed != null) meta.push(esc(fmtSpeed(live.speed)));
    if (live.eta != null) meta.push(`осталось ${esc(fmtEta(live.eta))}`);
  } else if (job.status === "queued") {
    meta.push("ожидает очереди");
  } else if (job.status === "done") {
    if (job.filesize != null) meta.push(fmtBytes(job.filesize));
    if (job.filename) meta.push(esc(job.filename));
  } else if (job.status === "error" && job.error) {
    // ошибка отдельным блоком ниже
  }

  let actions = `<a class="btn small" href="/api/files/${job.id}/download">Скачать</a>`;
  if (job.status === "queued" || job.status === "running") {
    actions = `<button class="btn small danger" data-action="cancel" data-id="${job.id}">Отменить</button>`;
  } else if (job.status === "error" || job.status === "cancelled") {
    actions = `
      <button class="btn small" data-action="retry" data-id="${job.id}">Повторить</button>
      <button class="btn small danger" data-action="delete" data-id="${job.id}">Удалить</button>`;
  } else if (job.status === "done") {
    actions += ` <button class="btn small danger" data-action="delete" data-id="${job.id}">Удалить</button>`;
  }

  return `
    <div class="job">
      <div class="job-top">
        <span class="badge ${job.status}">${STATUS_LABELS[job.status] || job.status}</span>
        <span class="muted">${esc(modeLabel(job))}</span>
        <span class="job-title">${esc(title)}</span>
      </div>
      ${job.title ? `<div class="job-url">${esc(job.url)}</div>` : ""}
      ${progressHtml}
      ${meta.length ? `<div class="job-meta">${meta.map((m) => `<span>${m}</span>`).join("")}</div>` : ""}
      ${job.status === "error" && job.error ? `<div class="error-text">${esc(job.error)}</div>` : ""}
      <div class="job-actions">${actions}</div>
    </div>`;
}

function render(jobs) {
  const active = jobs.filter((j) => j.status === "running" || j.status === "queued");
  active.sort((a, b) => (a.status === b.status ? a.id - b.id : a.status === "running" ? -1 : 1));
  const history = jobs.filter((j) => !["running", "queued"].includes(j.status)).slice(0, 50);

  $("#activeSection").classList.toggle("hidden", active.length === 0);
  $("#activeList").innerHTML = active.map(jobCard).join("");
  $("#historyList").innerHTML = history.length
    ? history.map(jobCard).join("")
    : `<span class="muted">пока пусто</span>`;
}

function renderHealth(health) {
  $("#version").textContent = health.ytdlp_version
    ? `yt-dlp: ${health.ytdlp_version}`
    : "yt-dlp: версия неизвестна";
  const btn = $("#updateBtn");
  btn.disabled = !!health.update.running;
  btn.textContent = health.update.running ? "обновление…" : "обновить yt-dlp";
  btn.title = health.update.last_result
    ? `Последнее обновление: ${health.update.last_time || ""}\n${health.update.last_result.slice(-500)}`
    : "Обновить yt-dlp (ждёт освобождения очереди)";
}

async function refresh() {
  try {
    const [jobsData, health] = await Promise.all([api("/api/jobs"), api("/api/health")]);
    render(jobsData.jobs);
    renderHealth(health);
    $("#connError").classList.add("hidden");
  } catch {
    $("#connError").classList.remove("hidden");
  }
}

// ---------------------------------------------------------------- события

$("#addForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const mode = $("#mode").value;
  const body = {
    url: $("#url").value.trim(),
    mode,
    quality: $("#quality").value,
    audio_format: $("#audioFormat").value,
  };
  try {
    await api("/api/jobs", { method: "POST", body: JSON.stringify(body) });
    $("#url").value = "";
    $("#formError").classList.add("hidden");
    await refresh();
  } catch (e) {
    const el = $("#formError");
    el.textContent = e.message;
    el.classList.remove("hidden");
  }
});

function updateFormVisibility() {
  const isVideo = $("#mode").value === "video";
  $("#quality").classList.toggle("hidden", !isVideo);
  $("#audioFormat").classList.toggle("hidden", isVideo);
}
$("#mode").addEventListener("change", updateFormVisibility);

document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-action]");
  if (!btn) return;
  const { action, id } = btn.dataset;
  try {
    if (action === "cancel") await api(`/api/jobs/${id}/cancel`, { method: "POST" });
    else if (action === "retry") await api(`/api/jobs/${id}/retry`, { method: "POST" });
    else if (action === "delete") {
      if (!confirm("Удалить задачу и её файл?")) return;
      await api(`/api/jobs/${id}`, { method: "DELETE" });
    }
    await refresh();
  } catch (e) {
    alert(e.message);
  }
});

$("#updateBtn").addEventListener("click", async () => {
  try {
    await api("/api/ytdlp/update", { method: "POST" });
    await refresh();
  } catch (e) {
    alert(e.message);
  }
});

// ---------------------------------------------------------------- настройки хранения

let settingsLoaded = false;

async function loadSettings() {
  const data = await api("/api/settings");
  const disks = data.disks || [];

  const diskButtons = disks
    .map((d) => {
      const note = d.mounted ? (d.writable ? "запись есть" : "только чтение") : "не смонтирован";
      return (
        `<button class="btn small disk-btn" data-disk="${esc(d.path)}/downloads" ` +
        `${d.mounted ? "" : "disabled"} title="${esc(d.device)} · ${esc(d.fstype)}">` +
        `${esc(d.path)}/downloads <span class="muted">(${note})</span></button>`
      );
    })
    .join("");

  $("#settingsBody").innerHTML = `
    <div class="settings-row">
      <span>Сейчас: <code>${esc(data.download_dir)}</code></span>
      <span class="muted">${esc(data.download_dir_source)}</span>
    </div>
    ${
      disks.length
        ? `<div class="muted settings-label">Диски из fstab (нажмите, чтобы подставить путь):</div>
           <div class="row disk-row">${diskButtons}</div>`
        : `<div class="muted settings-label">Дисков в /mnt не найдено — укажите путь вручную.</div>`
    }
    <div class="row">
      <input type="text" id="dirInput" value="${esc(data.download_dir)}" spellcheck="false">
      <button class="btn primary small" id="saveDirBtn">Сохранить</button>
    </div>
    <div id="settingsError" class="error-text hidden"></div>
  `;

  $("#settingsBody").querySelectorAll(".disk-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("#dirInput").value = btn.dataset.disk;
    });
  });

  $("#saveDirBtn").addEventListener("click", async () => {
    const errEl = $("#settingsError");
    errEl.classList.add("hidden");
    try {
      await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({ download_dir: $("#dirInput").value.trim() }),
      });
      await loadSettings();
    } catch (e) {
      errEl.textContent = e.message;
      errEl.classList.remove("hidden");
    }
  });
}

$("#settingsBox").addEventListener("toggle", async () => {
  if ($("#settingsBox").open && !settingsLoaded) {
    settingsLoaded = true;
    try {
      await loadSettings();
    } catch (e) {
      $("#settingsBody").innerHTML =
        `<div class="error-text">${esc(e.message)}</div>`;
      settingsLoaded = false;
    }
  }
});

// ---------------------------------------------------------------- старт

updateFormVisibility();
refresh();
setInterval(refresh, 2000);
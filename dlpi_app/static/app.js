"use strict";

/**
 * Фронтенд DLPI: React 18 + Ant Design 5 (UMD-бандлы, без сборки).
 *
 * Разметка — через htm (альтернатива JSX без компилятора).
 * Данные опрашиваются каждые 2 секунды: /api/jobs + /api/health.
 */

const {
  ConfigProvider,
  App: AntApp,
  Layout,
  Typography,
  Card,
  Space,
  Button,
  Input,
  InputNumber,
  Select,
  Form,
  Progress,
  Tag,
  Tooltip,
  Collapse,
  Alert,
  Empty,
  theme,
  Popconfirm,
} = antd;
const { Title, Text } = Typography;
const { Header: AntHeader, Content, Footer: AntFooter } = Layout;

const html = htm.bind(React.createElement);
const { useState, useEffect, useRef, useCallback } = React;
const Ic = icons; // библиотека иконок @ant-design/icons

// ---------------------------------------------------------------- справочники

const STATUS = {
  queued: { label: "в очереди", color: "default" },
  running: { label: "скачивается", color: "processing" },
  done: { label: "готово", color: "success" },
  error: { label: "ошибка", color: "error" },
  cancelled: { label: "отменено", color: "warning" },
  expired: { label: "срок истёк", color: "default" },
};

// Границы срока хранения (совпадают с проверкой на сервере).
const MIN_RETENTION = 1;
const MAX_RETENTION = 48;

const MODE_OPTIONS = [
  { value: "video", label: "Видео" },
  { value: "audio", label: "Аудио" },
];

const QUALITY_OPTIONS = [
  { value: "720", label: "720p (рекомендуется)" },
  { value: "480", label: "480p" },
  { value: "1080", label: "1080p (может быть медленно)" },
  { value: "best", label: "Без ограничений" },
];

const AUDIO_OPTIONS = [
  { value: "mp3", label: "MP3 128k" },
  { value: "best", label: "Оригинальный звук (без перекодирования)" },
];

// ---------------------------------------------------------------- утилиты

function fmtBytes(n) {
  if (n == null) return "";
  const units = ["Б", "КБ", "МБ", "ГБ", "ТБ"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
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

function fmtUntil(expiresAt) {
  if (!expiresAt) return "";
  const end = new Date(String(expiresAt).replace(" ", "T"));
  if (isNaN(end.getTime())) return "";
  const diffMin = Math.round((end.getTime() - Date.now()) / 60000);
  if (diffMin <= 0) return "файл удалится вот-вот";
  if (diffMin < 60) return `файл удалится через ${diffMin} мин`;
  const h = Math.floor(diffMin / 60);
  const m = diffMin % 60;
  return m ? `файл удалится через ${h} ч ${m} м` : `файл удалится через ${h} ч`;
}

function modeLabel(job) {
  if (job.mode === "video") {
    return job.quality === "best" ? "видео, без ограничений" : `видео ${job.quality}p`;
  }
  return job.audio_format === "best" ? "аудио, оригинал" : "аудио mp3";
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    /* пустое тело */
  }
  if (!res.ok) throw new Error((data && data.error) || `Ошибка ${res.status}`);
  return data;
}

// ---------------------------------------------------------------- карточка задачи

function JobCard({ job, onCancel, onRetry, onDelete }) {
  const st = STATUS[job.status] || { label: job.status, color: "default" };
  const live = job.live || {};
  const isRunning = job.status === "running";
  const isQueued = job.status === "queued";

  let percent = job.progress;
  if (isRunning && live.percent != null) percent = live.percent;

  const meta = [];
  if (isRunning) {
    if (live.stage) meta.push(live.stage);
    if (percent != null) meta.push(`${percent.toFixed(0)}%`);
    if (live.speed != null) meta.push(fmtSpeed(live.speed));
    if (live.eta != null) meta.push(`осталось ${fmtEta(live.eta)}`);
  } else if (isQueued) {
    meta.push("ожидает очереди");
  } else if (job.status === "done") {
    if (job.filesize != null) meta.push(fmtBytes(job.filesize));
    if (job.filename) meta.push(job.filename);
    if (job.expires_at) meta.push(fmtUntil(job.expires_at));
  } else if (job.status === "expired") {
    meta.push("файл удалён автоматически (истёк срок хранения)");
    if (job.filename) meta.push(job.filename);
  }

  return html`
    <div className="job-card">
      <${Space} wrap size=${6} style=${{ marginBottom: 6 }}>
        <${Tag} color=${st.color}>${st.label}<//>
        <${Text} type="secondary">${modeLabel(job)}<//>
        <${Text} strong ellipsis=${{ tooltip: job.title || job.url }}
                 style=${{ maxWidth: 420 }}>
          ${job.title || job.url}
        <//>
      <//>
      ${job.title &&
      html`
        <${Text} type="secondary" ellipsis=${{ tooltip: job.url }}
                 style=${{ display: "block", maxWidth: 480, marginBottom: 6 }}>
          ${job.url}
        <//>
      `}
      ${(isRunning || isQueued) &&
      html`
        <${Progress}
          percent=${percent != null ? Math.max(2, Math.min(100, percent)) : 0}
          status=${isRunning ? "active" : "normal"}
          size="small"
          format=${() => (percent != null ? `${percent.toFixed(0)}%` : "…")}
        />
      `}
      ${meta.length > 0 &&
      html`
        <${Space} wrap size=${6} style=${{ marginTop: 4 }}>
          ${meta.map((m, i) => html`<${Text} key=${i} type="secondary">${m}<//>`)}
        <//>
      `}
      ${job.status === "error" &&
      job.error &&
      html`<${Alert} type="error" message=${job.error}
                     style=${{ marginTop: 8 }} />`}
      <${Space} wrap style=${{ marginTop: 8 }}>
        ${job.status === "done" &&
        html`
          <${Button} size="small" href=${`/api/files/${job.id}/download`}
                     icon=${html`<${Ic.DownloadOutlined} />`}>
            Скачать
          <//>
        `}
        ${(isRunning || isQueued) &&
        html`
          <${Button} size="small" danger icon=${html`<${Ic.CloseCircleOutlined} />`}
                     onClick=${() => onCancel(job.id)}>
            Отменить
          <//>
        `}
        ${["error", "cancelled", "expired"].includes(job.status) &&
        html`
          <${Button} size="small" icon=${html`<${Ic.RedoOutlined} />`}
                     onClick=${() => onRetry(job.id)}>
            ${job.status === "expired" ? "Скачать заново" : "Повторить"}
          <//>
        `}
        ${!isRunning &&
        !isQueued &&
        html`
          <${Popconfirm}
            title="Удалить задачу и её файл?"
            okText="Удалить"
            cancelText="Отмена"
            okButtonProps=${{ danger: true }}
            onConfirm=${() => onDelete(job.id)}
          >
            <${Button} size="small" danger icon=${html`<${Ic.DeleteOutlined} />`}>
              Удалить
            <//>
          <//>
        `}
      <//>
    </div>
  `;
}

// ---------------------------------------------------------------- форма добавления

function AddJobForm({ onAdded }) {
  const { message } = AntApp.useApp();
  const [form] = Form.useForm();
  const mode = Form.useWatch("mode", form) || "video";
  const [busy, setBusy] = useState(false);

  const onFinish = async (values) => {
    setBusy(true);
    try {
      await api("/api/jobs", {
        method: "POST",
        body: JSON.stringify({
          url: (values.url || "").trim(),
          mode: values.mode,
          quality: values.quality,
          audio_format: values.audio_format,
          retention_hours: values.retention_hours,
        }),
      });
      message.success("Задача добавлена в очередь");
      form.resetFields(["url"]);
      onAdded();
    } catch (e) {
      message.error(e.message);
      form.setFields([{ name: "url", errors: [e.message] }]);
    } finally {
      setBusy(false);
    }
  };

  return html`
    <${Card}
      title=${html`<${Space}><${Ic.CloudDownloadOutlined} /><span>Скачать</span><//>`}
    >
      <${Form}
        form=${form}
        layout="vertical"
        onFinish=${onFinish}
        initialValues=${{
          mode: "video",
          quality: "720",
          audio_format: "mp3",
          retention_hours: 24,
        }}
      >
        <${Form.Item} name="url" noStyle
           rules=${[{ required: true, message: "Введите ссылку" }]}>
          <${Input}
            placeholder="Ссылка: YouTube, VK, Rutube…"
            autoComplete="off"
            allowClear
          />
        <//>
        <${Form.Item}
          name="retention_hours"
          label="Хранить готовый файл (часов)"
          style=${{ marginTop: 12, marginBottom: 12 }}
          rules=${[
            {
              type: "number",
              min: MIN_RETENTION,
              max: MAX_RETENTION,
              message: `Срок хранения — от ${MIN_RETENTION} до ${MAX_RETENTION} часов`,
            },
          ]}
        >
          <${InputNumber}
            min=${MIN_RETENTION}
            max=${MAX_RETENTION}
            precision=${0}
            style=${{ width: 140 }}
          />
        <//>
        <${Space} wrap size=${8} style=${{ marginTop: 12 }}>
          <${Form.Item} name="mode" noStyle>
            <${Select} style=${{ width: 130 }} options=${MODE_OPTIONS} />
          <//>
          ${mode === "video" &&
          html`
            <${Form.Item} name="quality" noStyle>
              <${Select} style=${{ width: 240 }} options=${QUALITY_OPTIONS} />
            <//>
          `}
          ${mode === "audio" &&
          html`
            <${Form.Item} name="audio_format" noStyle>
              <${Select} style=${{ width: 320 }} options=${AUDIO_OPTIONS} />
            <//>
          `}
          <${Button} type="primary" htmlType="submit" loading=${busy}
                     icon=${html`<${Ic.DownloadOutlined} />`}>
            Скачать
          <//>
        <//>
      <//>
    <//>
  `;
}

// ---------------------------------------------------------------- настройки хранения

function SettingsPanel({ settings, onSaved }) {
  const { message } = AntApp.useApp();
  const [dir, setDir] = useState("");
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    if (settings) setDir(settings.download_dir);
  }, [settings]);

  const save = async () => {
    setSaving(true);
    try {
      await api("/api/settings", {
        method: "POST",
        body: JSON.stringify({ download_dir: dir.trim() }),
      });
      message.success("Каталог загрузок изменён");
      onSaved();
    } catch (e) {
      message.error(e.message);
    } finally {
      setSaving(false);
    }
  };

  const disks = (settings && settings.disks) || [];

  const body = !settings
    ? html`<${Text} type="secondary">загрузка…<//>`
    : html`
        <${Space} direction="vertical" size=${10} style=${{ width: "100%" }}>
          <${Space} wrap>
            <span>
              Сейчас: <${Text} code>${settings.download_dir}<//>
            </span>
            <${Text} type="secondary">${settings.download_dir_source}<//>
          <//>
          ${disks.length > 0
            ? html`
                <${Space} direction="vertical" size=${6} style=${{ width: "100%" }}>
                  <${Text} type="secondary">
                    Диски из fstab (нажмите, чтобы подставить путь):
                  <//>
                  ${disks.map(
                    (d) => html`
                      <${Button} key=${d.path} block
                                 disabled=${!d.mounted}
                                 title=${`${d.device} · ${d.fstype}`}
                                 onClick=${() => setDir(d.path + "/downloads")}
                                 icon=${html`<${Ic.HddOutlined} />`}>
                        ${d.path}/downloads
                        <${Text} type="secondary">
                          ($${
                            d.mounted
                              ? d.writable
                                ? "запись есть"
                                : "только чтение"
                              : "не смонтирован"
                          })
                        <//>
                      <//>
                    `
                  )}
                <//>
              `
            : html`
                <${Text} type="secondary">
                  Дисков в /mnt не найдено — укажите путь вручную.
                <//>
              `}
          <${Space.Compact} style=${{ width: "100%", maxWidth: 560 }}>
            <${Input}
              value=${dir}
              spellCheck=${false}
              placeholder="/mnt/usb/downloads"
              onChange=${(e) => setDir(e.target.value)}
              onPressEnter=${save}
            />
            <${Button} type="primary" loading=${saving} onClick=${save}
                       icon=${html`<${Ic.SaveOutlined} />`}>
              Сохранить
            <//>
          <//>
        <//>
      `;

  return html`
    <${Collapse}
      ghost
      activeKey=${open ? ["settings"] : []}
      onChange=${(keys) => setOpen(keys.length > 0)}
      items=${[
        {
          key: "settings",
          label: html`<${Space}>
            <${Ic.SettingOutlined} /><span>Настройки хранения</span>
          <//>`,
          children: body,
        },
      ]}
    />
  `;
}

// ---------------------------------------------------------------- шапка

function HeaderBar({ health, onUpdate }) {
  const updating = !!(health && health.update && health.update.running);
  const tip =
    health && health.update && health.update.last_result
      ? `Последнее обновление: ${health.update.last_time || ""}\n${health.update.last_result.slice(-500)}`
      : "Обновить yt-dlp (ждёт освобождения очереди)";
  return html`
    <${AntHeader} style=${{ display: "flex", alignItems: "center", gap: 16 }}>
      <${Title} level=${4} style=${{ margin: 0, color: "inherit", whiteSpace: "nowrap" }}>
        <${Ic.CloudDownloadOutlined} /> DLPI
      <//>
      <span style=${{ flex: 1 }} />
      <${Text} type="secondary" style=${{ whiteSpace: "nowrap" }}>
        ${health && health.ytdlp_version
          ? `yt-dlp: ${health.ytdlp_version}`
          : "yt-dlp: версия неизвестна"}
      <//>
      <${Tooltip} title=${tip}>
        <${Button} size="small" loading=${updating} onClick=${onUpdate}
                   icon=${html`<${Ic.SyncOutlined} />`}>
          ${updating ? "обновление…" : "обновить yt-dlp"}
        <//>
      <//>
    <//>
  `;
}

// ---------------------------------------------------------------- главное приложение

function Main() {
  const { message } = AntApp.useApp();
  const [jobs, setJobs] = useState([]);
  const [health, setHealth] = useState(null);
  const [settings, setSettings] = useState(null);
  const [connOk, setConnOk] = useState(true);
  const busy = useRef(false);

  const refresh = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    try {
      const [jobsData, healthData] = await Promise.all([
        api("/api/jobs"),
        api("/api/health"),
      ]);
      setJobs(jobsData.jobs);
      setHealth(healthData);
      setConnOk(true);
    } catch {
      setConnOk(false);
    } finally {
      busy.current = false;
    }
  }, []);

  const loadSettings = useCallback(() => {
    api("/api/settings").then(setSettings).catch(() => {});
  }, []);

  useEffect(() => {
    refresh();
    loadSettings();
    const id = setInterval(refresh, 2000);
    return () => clearInterval(id);
  }, [refresh, loadSettings]);

  const cancelJob = async (id) => {
    try {
      await api(`/api/jobs/${id}/cancel`, { method: "POST" });
      refresh();
    } catch (e) {
      message.error(e.message);
    }
  };

  const retryJob = async (id) => {
    try {
      await api(`/api/jobs/${id}/retry`, { method: "POST" });
      refresh();
    } catch (e) {
      message.error(e.message);
    }
  };

  const deleteJob = async (id) => {
    try {
      await api(`/api/jobs/${id}`, { method: "DELETE" });
      refresh();
    } catch (e) {
      message.error(e.message);
    }
  };

  const updateYtdlp = async () => {
    try {
      await api("/api/ytdlp/update", { method: "POST" });
      message.info("Обновление запущено — оно дождётся освобождения очереди");
      refresh();
    } catch (e) {
      message.error(e.message);
    }
  };

  const active = jobs.filter((j) => j.status === "running" || j.status === "queued");
  active.sort((a, b) =>
    a.status === b.status ? a.id - b.id : a.status === "running" ? -1 : 1
  );
  const history = jobs
    .filter((j) => !["running", "queued"].includes(j.status))
    .slice(0, 50);

  const renderJob = (job) => html`
    <${JobCard} key=${job.id} job=${job}
                onCancel=${cancelJob} onRetry=${retryJob} onDelete=${deleteJob} />
  `;

  return html`
    <${Layout} style=${{ minHeight: "100vh" }}>
      <${HeaderBar} health=${health} onUpdate=${updateYtdlp} />
      <${Content} style=${{ padding: 24 }}>
        <${Space} direction="vertical" size=${16}
                  style=${{ width: "100%", maxWidth: 860, margin: "0 auto" }}>
          ${!connOk &&
          html`
            <${Alert} type="error" showIcon banner
                      message="Нет связи с сервисом — данные обновятся автоматически" />
          `}
          <${AddJobForm} onAdded=${refresh} />
          <${Card} size="small">
            <${SettingsPanel} settings=${settings} onSaved=${loadSettings} />
          <//>
          ${active.length > 0 &&
          html`
            <${Card} size="small"
                     title=${`Сейчас и в очереди (${active.length})`}>
              ${active.map(renderJob)}
            <//>
          `}
          <${Card} size="small" title="История">
            ${history.length === 0
              ? html`
                  <${Empty} description="пока пусто"
                            image=${Empty.PRESENTED_IMAGE_SIMPLE} />
                `
              : history.map(renderJob)}
          <//>
        <//>
      <//>
      <${AntFooter} style=${{ textAlign: "center" }}>
        <${Text} type="secondary">
          Файлы сохраняются на диск в папки video/ и audio/.
          Сервис рассчитан на локальную сеть.
        <//>
      <//>
    <//>
  `;
}

// ---------------------------------------------------------------- запуск

function Root() {
  return html`
    <${ConfigProvider} theme=${{ algorithm: theme.darkAlgorithm }}>
      <${AntApp}>
        <${Main} />
      <//>
    <//>
  `;
}

ReactDOM.createRoot(document.getElementById("root")).render(html`<${Root} />`);
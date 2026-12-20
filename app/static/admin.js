(() => {
  const $ = (id) => document.getElementById(id);
  const modal = $('modal');

  const ALL_TYPES = ['txt', 'md', 'csv', 'log', 'py', 'json', 'ipynb', 'pdf', 'docx'];
  const DEFAULT_CONSENT = 'Я согласен(на) на запись голоса и обработку загруженных материалов для целей учебной защиты.';
  const DEFAULT_STUDENT_TEXTS = {
    intro_eyebrow: 'Учебная защита',
    intro_title: 'Голосовая защита результатов',
    intro_greeting: 'Здравствуйте, {student}. Вам предстоит защитить результаты работы перед экзаменатором.',
    intro_description: 'Ниже — коротко о том, что произойдёт. Займёт несколько минут.',
    intro_steps: [
      { title: 'Материалы', text: 'Загрузите файлы, которые нужно учесть при проверке: код, отчёт, презентацию или данные.' },
      { title: 'Голосовая защита', text: 'Экзаменатор задаст вопросы. Отвечайте голосом; можно перебивать и уточнять.' },
      { title: 'Проверка', text: 'После завершения ответы и материалы уходят на проверку преподавателю.' },
    ],
    step1_label: 'Знакомство',
    step2_label: 'Материалы',
    step3_label: 'Защита',
    materials_title: 'Материалы сдачи',
    materials_description: 'Загрузите файлы, которые нужно учесть при проверке.',
    materials_upload_title: 'Перетащите файлы сюда',
    materials_upload_text: 'или нажмите, чтобы выбрать',
    voice_eyebrow: 'Онлайн-диалог',
    voice_ready_title: 'Готовы начать защиту?',
    voice_ready_text: 'Микрофон и запись включатся только после нажатия кнопки. Вы сможете поставить запись на паузу, если понадобится передышка.',
    voice_title: 'Голосовая защита',
    voice_mic_hint: 'Говорите обычным голосом. Экзаменатор сам поймёт, когда вы закончили.',
    voice_paused_hint: 'Запись приостановлена. Нажмите «Продолжить запись», когда будете готовы.',
    consent_heading: 'Согласие на обработку',
    consent_label: 'Я ознакомлен(а) и согласен(на) с условиями',
    consent_button: 'Принять и продолжить',
    completion_eyebrow: 'Готово',
    completion_title: 'Защита завершена',
    completion_text: 'Ваши ответы и материалы отправлены на проверку. Спасибо!',
    completion_note: 'Можно закрыть эту страницу.',
  };
  const STATUS_LABELS = {
    draft: 'черновик',
    active: 'активна',
    archived: 'в архиве',
    created: 'создана',
    opened: 'открыта',
    in_progress: 'в процессе',
    completed: 'завершена',
    failed: 'ошибка',
    revoked: 'отозвана',
    expired: 'истекла',
    finalized: 'финализирована',
  };
  const VIEW_META = {
    overview: { title: 'Обзор', subtitle: 'Сводка по защитам, стоимости и последним действиям' },
    pipelines: { title: 'Пайплайны', subtitle: 'Связки моделей и условия проведения защиты' },
    models: { title: 'Модели', subtitle: 'Экзаменатор и проверяющий' },
    links: { title: 'Ссылки', subtitle: 'Индивидуальные ссылки для студентов' },
    sessions: { title: 'Сессии', subtitle: 'Завершённые и текущие защиты' },
  };

  let token = localStorage.getItem('vd_admin_token') || '';
  let currentView = 'overview';
  let modelTab = 'dialog';
  let preferredLinkPipeline = null;

  let dialogModels = [];
  let verifierModels = [];
  let pipelines = [];
  let sessions = [];
  let sessionList = [];
  let auditItems = [];
  let llmProviders = [];
  let metrics = null;
  let costs = null;
  let currentSession = null;

  // ---------- generic helpers ----------
  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }
  function normalizeStudentTexts(raw) {
    const result = {
      ...DEFAULT_STUDENT_TEXTS,
      intro_steps: DEFAULT_STUDENT_TEXTS.intro_steps.map((step) => ({ ...step })),
    };
    if (!raw || typeof raw !== 'object') return result;
    Object.keys(DEFAULT_STUDENT_TEXTS).forEach((key) => {
      if (key === 'intro_steps') {
        if (Array.isArray(raw.intro_steps)) {
          result.intro_steps = raw.intro_steps.slice(0, 12).map((step) => ({
            title: String((step && step.title) || ''),
            text: String((step && step.text) || ''),
          }));
        }
      } else if (raw[key] !== undefined && raw[key] !== null) {
        result[key] = String(raw[key]);
      }
    });
    return result;
  }
  function introStepRow(step = {}) {
    return `<div class="intro-step-row">
      <div class="form-grid">
        <label>Название<input type="text" class="intro-step-title" value="${esc(step.title || '')}" placeholder="Например, «Материалы»"></label>
        <label>Описание<textarea class="intro-step-text" rows="2" placeholder="Что студент делает на этом этапе">${esc(step.text || '')}</textarea></label>
      </div>
      <button type="button" class="ghost small-btn remove-intro-step" title="Удалить этап">✕</button>
    </div>`;
  }
  function statusBadge(raw) {
    const label = STATUS_LABELS[raw] || raw || '—';
    return `<span class="badge ${esc(raw)}">${esc(label)}</span>`;
  }
  function providerBadge(provider) {
    return `<span class="badge">${esc(provider || '—')}</span>`;
  }
  function formatDateTime(value) {
    if (!value) return '—';
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return value;
    return d.toLocaleString('ru-RU', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
  }
  function formatDuration(seconds) {
    const s = Number(seconds || 0);
    if (s < 60) return `${Math.round(s)} с`;
    const min = Math.floor(s / 60);
    if (min < 60) return `${min} мин`;
    return `${Math.floor(min / 60)} ч ${min % 60} мин`;
  }
  function formatRub(value) {
    const n = Number(value || 0);
    return `${n.toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} ₽`;
  }
  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} Б`;
    if (n < 1024 * 1024) return `${Math.round(n / 1024)} КБ`;
    return `${(n / 1024 / 1024).toFixed(1)} МБ`;
  }
  function bytesFromMb(value) {
    return Math.round(Number(value || 0) * 1_000_000);
  }
  function mbFromBytes(value) {
    return Math.round((Number(value || 0) / 1_000_000) * 10) / 10;
  }
  function pipelineById(id) { return pipelines.find((p) => p.id === id); }
  function dialogById(id) { return dialogModels.find((m) => m.id === id); }
  function verifierById(id) { return verifierModels.find((m) => m.id === id); }
  function pipelineName(id) { return (pipelineById(id) || {}).name || id; }
  function dialogName(id) { return (dialogById(id) || {}).name || id; }
  function verifierName(id) { return (verifierById(id) || {}).name || id; }

  function closeModal() {
    if (modal.open) modal.close();
  }
  function openModalHtml(html, { wide = false } = {}) {
    modal.innerHTML = `<div class="modal-card">${html}</div>`;
    modal.classList.toggle('modal-wide', wide);
    if (!modal.open) modal.showModal();
  }
  function modalHeader(title, subtitle = '') {
    return `<div class="modal-head"><div><h2>${esc(title)}</h2>${subtitle ? `<p class="muted small">${esc(subtitle)}</p>` : ''}</div><button type="button" class="modal-close" data-modal-close aria-label="Закрыть">×</button></div>`;
  }
  function setModalError(message) {
    const el = $('modal-error');
    if (!el) return;
    el.textContent = message || '';
    el.classList.toggle('hidden', !message);
  }
  function showError(message) {
    const el = $('error-banner');
    el.textContent = message;
    el.classList.remove('hidden');
  }
  function clearError() {
    const el = $('error-banner');
    el.textContent = '';
    el.classList.add('hidden');
  }
  function showLoginError(message) {
    const el = $('login-error');
    el.textContent = message;
    el.classList.toggle('hidden', !message);
  }

  async function api(path, method = 'GET', body = null) {
    const headers = {};
    if (token) headers.Authorization = `Bearer ${token}`;
    const init = { method, headers };
    if (body !== null) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body);
    }
    const resp = await fetch(path, init);
    let data = null;
    try { data = await resp.json(); } catch (_) {}
    if (resp.status === 401 && token) {
      logout();
      throw new Error('Сессия истекла, войдите снова');
    }
    if (!resp.ok) {
      const msg = (data && data.error && data.error.message) || `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  }

  async function fetchBlob(path) {
    const resp = await fetch(path, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
    if (!resp.ok) {
      let message = `HTTP ${resp.status}`;
      try {
        const data = await resp.json();
        if (data && data.error && data.error.message) message = data.error.message;
      } catch (_) {}
      throw new Error(message);
    }
    return await resp.blob();
  }

  // ---------- auth ----------
  function showLogin() {
    $('login-view').classList.remove('hidden');
    $('app-view').classList.add('hidden');
  }
  function showApp() {
    $('login-view').classList.add('hidden');
    $('app-view').classList.remove('hidden');
  }
  function logout() {
    token = '';
    localStorage.removeItem('vd_admin_token');
    closeModal();
    showLogin();
    showLoginError('');
    $('login-password').value = '';
  }
  async function login(email, password) {
    const data = await api('/api/v1/admin/login', 'POST', { email, password });
    token = data.token;
    localStorage.setItem('vd_admin_token', token);
  }
  async function boot() {
    try {
      const me = await api('/api/v1/admin/me');
      $('admin-email').textContent = me.email || '';
      showApp();
      await loadAll();
    } catch (err) {
      showLogin();
      showLoginError(err.message || 'Не удалось войти');
    }
  }

  // ---------- data ----------
  async function loadAll() {
    clearError();
    $('refresh-btn').disabled = true;
    try {
      const [d, v, p, s, a, m, llm, c] = await Promise.all([
        api('/api/v1/admin/dialog-models?limit=100'),
        api('/api/v1/admin/verifier-models?limit=100'),
        api('/api/v1/admin/pipelines?limit=100'),
        api('/api/v1/admin/sessions?limit=100'),
        api('/api/v1/admin/audit?limit=50'),
        api('/api/v1/admin/metrics'),
        api('/api/v1/admin/llm-providers'),
        api('/api/v1/admin/costs'),
      ]);
      dialogModels = d.items || [];
      verifierModels = v.items || [];
      pipelines = p.items || [];
      sessions = s.items || [];
      auditItems = a.items || [];
      metrics = m || {};
      llmProviders = llm.providers || [];
      costs = c || null;
      fillSessionPipelineFilter();
      if (currentView === 'sessions') {
        await loadSessionsFiltered();
      } else {
        renderCurrentView();
      }
    } catch (err) {
      showError(err.message);
    } finally {
      $('refresh-btn').disabled = false;
    }
  }

  async function goToPipelineSessions(pipelineId) {
    setView('sessions');
    await loadAll();
    const select = $('session-pipeline');
    if (select && Array.from(select.options).some((option) => option.value === String(pipelineId))) {
      select.value = String(pipelineId);
    }
    await loadSessionsFiltered();
  }

  function setView(name) {
    if (!VIEW_META[name]) return;
    currentView = name;
    document.querySelectorAll('.nav-item').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.nav === name);
    });
    document.querySelectorAll('.view').forEach((view) => {
      view.classList.toggle('active', view.id === `view-${name}`);
    });
    $('page-title').textContent = VIEW_META[name].title;
    $('page-subtitle').textContent = VIEW_META[name].subtitle;
    clearError();
  }

  function renderCurrentView() {
    if (currentView === 'overview') renderOverview();
    else if (currentView === 'pipelines') renderPipelines();
    else if (currentView === 'models') renderModels();
    else if (currentView === 'links') renderLinksView();
    else if (currentView === 'sessions') renderSessionList();
  }

  // ---------- overview ----------
  function openAuditModal() {
    const rows = auditItems.length
      ? auditItems.map((item) => `<tr>
          <td class="small">${esc(formatDateTime(item.created_at))}</td>
          <td class="small">${esc(item.actor || '—')}</td>
          <td class="small"><span class="audit-action">${esc(item.action)}</span></td>
          <td class="small">${esc(item.entity)}</td>
          <td class="small">${esc(item.entity_id || '')}</td>
        </tr>`).join('')
      : '<tr><td colspan="5" class="empty-state">Журнал действий пуст.</td></tr>';
    openModalHtml(`${modalHeader('Журнал действий', 'Последние 50 записей аудита')}
      <div class="modal-body">
        <div class="table-wrap"><table><thead><tr><th>Время</th><th>Кто</th><th>Действие</th><th>Объект</th><th>ID</th></tr></thead><tbody>${rows}</tbody></table></div>
      </div>`);
  }

  const SESSION_STATUS_ORDER = ['completed', 'failed', 'in_progress'];
  const LINK_STATUS_ORDER = ['created', 'opened', 'in_progress', 'completed', 'revoked', 'expired'];

  function statusDistributionHtml(statuses, order, total) {
    const entries = order
      .map((status) => ({ status, count: Number((statuses || {})[status] || 0) }))
      .filter((entry) => entry.count > 0);
    if (!entries.length) return '<div class="empty-state">Пока нет данных.</div>';
    const denominator = Math.max(1, Number(total || 0));
    const segments = entries.map((entry) => {
      const width = Math.max(2, Math.round((entry.count / denominator) * 100));
      return `<div class="seg seg-${entry.status.replace('_', '-')}" style="width:${width}%" title="${esc(STATUS_LABELS[entry.status] || entry.status)}: ${entry.count}"></div>`;
    }).join('');
    const legend = entries.map((entry) => {
      const share = Math.round((entry.count / denominator) * 100);
      return `<span class="status-legend-item"><i class="status-dot dot-${entry.status.replace('_', '-')}"></i>${esc(STATUS_LABELS[entry.status] || entry.status)} — ${entry.count} (${share}%)</span>`;
    }).join('');
    return `<div class="segbar">${segments}</div><div class="status-legend">${legend}</div>`;
  }

  function renderOverview() {
    const m = metrics || {};
    const stats = [
      { label: 'Всего сессий', value: m.sessions_total || 0, note: 'за всё время', cls: '' },
      { label: 'Завершено', value: m.sessions_completed || 0, note: 'успешные защиты', cls: 'good' },
      { label: 'Ошибки', value: m.sessions_failed || 0, note: 'провайдер или клиент', cls: (m.sessions_failed || 0) > 0 ? 'bad' : '' },
      { label: 'Длительность', value: formatDuration(m.duration_total_s || 0), note: 'суммарно по сессиям', cls: '' },
      { label: 'Расходы', value: formatRub(m.cost_total || 0), note: 'диалог + проверка, оценка по COST_RATES', cls: '' },
    ];
    $('overview-stats').innerHTML = stats.map((item) => `
      <div class="stat-card ${item.cls}">
        <div class="stat-label">${esc(item.label)}</div>
        <div class="stat-value">${esc(item.value)}</div>
        <div class="stat-note">${esc(item.note)}</div>
      </div>`).join('');

    const activePipelines = (costs && Array.isArray(costs.pipelines) ? costs.pipelines : [])
      .filter((pipeline) => pipeline.status === 'active');
    if (!activePipelines.length) {
      $('overview-active-pipelines').innerHTML = '<div class="empty-state">Активных пайплайнов нет.</div>';
    } else {
      $('overview-active-pipelines').innerHTML = `<div class="active-pipeline-grid">${activePipelines.map((pipeline) => {
        const sessionsCount = Number(pipeline.sessions_count || 0);
        const linksCount = Number(pipeline.links_count || 0);
        return `<article class="active-pipeline-card">
          <div class="active-pipeline-head">
            <div>
              <div class="entity-title">${esc(pipeline.name)}</div>
              <div class="row-wrap" style="margin-top:6px">${statusBadge(pipeline.status)}<span class="badge">сессий: ${sessionsCount}</span><span class="badge">ссылок: ${linksCount}</span></div>
            </div>
            <div class="active-pipeline-actions">
              <button type="button" class="ghost small-btn" data-cost-pipeline="${esc(pipeline.pipeline_id)}">Разбивка по сессиям</button>
              <button type="button" class="secondary small-btn" data-filter-sessions="${esc(pipeline.pipeline_id)}">Сессии →</button>
            </div>
          </div>
          <div class="pipeline-metrics">
            <div><span class="stat-label">Стоимость</span><strong>${esc(formatRub(pipeline.cost_total))}</strong><span class="stat-note">в среднем ${esc(formatRub(pipeline.cost_avg))}</span></div>
            <div><span class="stat-label">Диалог</span><strong>${esc(formatRub(pipeline.dialog_cost_total))}</strong><span class="stat-note">${esc(pipeline.dialog_model_name || '—')}</span></div>
            <div><span class="stat-label">Проверка</span><strong>${esc(formatRub(pipeline.verifier_cost_total))}</strong><span class="stat-note">${esc(pipeline.verifier_model_name || '—')}</span></div>
          </div>
          <div class="pipeline-statuses">
            <div class="status-block">
              <div class="status-head"><strong>Сессии</strong><span class="muted small">создано: ${sessionsCount}</span></div>
              ${statusDistributionHtml(pipeline.session_statuses, SESSION_STATUS_ORDER, sessionsCount)}
            </div>
            <div class="status-block">
              <div class="status-head"><strong>Ссылки</strong><span class="muted small">создано: ${linksCount}</span></div>
              ${statusDistributionHtml(pipeline.link_statuses, LINK_STATUS_ORDER, linksCount)}
            </div>
          </div>
        </article>`;
      }).join('')}</div>`;
    }

    const taskSessions = sessions.filter((s) => (s.assessment && s.assessment.status === 'draft') || (s.status === 'completed' && !s.assessment));
    if (!taskSessions.length) {
      $('overview-tasks').innerHTML = '<div class="empty-state">Задач на проверку нет.</div>';
    } else {
      $('overview-tasks').innerHTML = `<p class="muted small overview-count">Всего задач: ${taskSessions.length}</p>
        <div class="table-wrap"><table><thead><tr><th>Студент</th><th>Пайплайн</th><th>Задача</th></tr></thead><tbody>${taskSessions.slice(0, 6).map((s) => `
        <tr class="clickable" data-open-session="${esc(s.id)}">
          <td><div class="cell-main">${esc(s.student_label || 'Без метки')}</div><div class="cell-sub">${esc(formatDateTime(s.created_at))}</div></td>
          <td>${esc(pipelineName(s.pipeline_id))}</td>
          <td>${s.assessment ? statusBadge(s.assessment.status) : '<span class="badge warn">не проверено</span>'}</td>
        </tr>`).join('')}</tbody></table></div>`;
    }

    const recent = sessions.slice(0, 5);
    if (!recent.length) {
      $('overview-sessions').innerHTML = '<div class="empty-state">Сессий пока нет.</div>';
    } else {
      $('overview-sessions').innerHTML = `<div class="table-wrap"><table><thead><tr><th>Студент</th><th>Пайплайн</th><th>Статус</th></tr></thead><tbody>${recent.map((s) => `
        <tr class="clickable" data-open-session="${esc(s.id)}">
          <td><div class="cell-main">${esc(s.student_label || 'Без метки')}</div><div class="cell-sub">${esc(formatDateTime(s.created_at))} · ${esc(formatRub(s.total_cost != null ? s.total_cost : (s.usage_cost || {}).cost))}</div></td>
          <td>${esc(pipelineName(s.pipeline_id))}</td>
          <td><div class="row-wrap">${statusBadge(s.status)} ${s.assessment ? statusBadge(s.assessment.status) : ''}</div></td>
        </tr>`).join('')}</tbody></table></div>`;
    }
  }

  async function openCostBreakdown(pipelineId) {
    if (!costs) {
      try {
        costs = await api('/api/v1/admin/costs');
      } catch (err) {
        showError(err.message);
        return;
      }
    }
    const group = (costs.pipelines || []).find((p) => String(p.pipeline_id) === String(pipelineId));
    if (!group) {
      showError('Пайплайн не найден.');
      return;
    }
    const rows = (group.items || []).map((item) => `<tr class="clickable" data-open-session="${esc(item.session_id)}">
      <td><div class="cell-main">${esc(item.student_label || 'Без метки')}</div><div class="cell-sub">${esc(formatDateTime(item.created_at))}</div></td>
      <td>${statusBadge(item.status)}</td>
      <td>${esc(formatDuration(item.duration_s))}</td>
      <td><div>${esc(formatRub(item.dialog_cost))}</div><div class="cell-sub">${esc(item.dialog_model_name || group.dialog_model_name || '—')}</div></td>
      <td><div>${esc(formatRub(item.verifier_cost))}</div><div class="cell-sub">${esc(item.verifier_model_name || group.verifier_model_name || '—')}</div></td>
      <td><strong>${esc(formatRub(item.total_cost))}</strong></td>
    </tr>`).join('');
    const modelSummary = `<div class="cost-model-grid">
      <div class="cost-model-card">
        <span class="muted small">Диалоговая модель</span>
        <strong>${esc(group.dialog_model_name || '—')}</strong>
        <span class="cost-value">${esc(formatRub(group.dialog_cost_total))}</span>
      </div>
      <div class="cost-model-card">
        <span class="muted small">Проверяющая модель</span>
        <strong>${esc(group.verifier_model_name || '—')}</strong>
        <span class="cost-value">${esc(formatRub(group.verifier_cost_total))}</span>
      </div>
    </div>`;
    openModalHtml(`${modalHeader(
      `Стоимость пайплайна: ${group.name}`,
      `Итого ${formatRub(group.cost_total)} · ${group.sessions_count} сесс. · в среднем ${formatRub(group.cost_avg)}`,
    )}
      <div class="modal-body">
        ${modelSummary}
        <p class="muted small">Оценка в рублях: отдельно диалоговая и проверяющая модели. Тарифы задаются в COST_RATES.</p>
        ${rows
          ? `<div class="table-wrap"><table><thead><tr><th>Студент</th><th>Статус</th><th>Длительность</th><th>Диалог</th><th>Проверка</th><th>Итого</th></tr></thead><tbody>${rows}</tbody></table></div>`
          : '<div class="empty-state">У этого пайплайна пока нет сессий — стоимость 0 ₽.</div>'}
      </div>`, { wide: true });
  }

  // ---------- pipelines ----------
  function pipelineCard(p) {
    const types = (p.allowed_file_types || []).join(', ');
    const costInfo = ((costs || {}).pipelines || []).find((g) => String(g.pipeline_id) === String(p.id));
    const actions = [];
    if (costInfo) {
      actions.push(`<button type="button" class="ghost small-btn" data-cost-pipeline="${esc(p.id)}">Стоимость</button>`);
    }
    actions.push(`<button type="button" class="secondary small-btn" data-edit-pipeline="${esc(p.id)}">Редактировать</button>`);
    if (p.status === 'active') {
      actions.push(`<button type="button" class="secondary small-btn" data-generate-links="${esc(p.id)}">Создать ссылки</button>`);
      actions.push(`<button type="button" class="secondary small-btn" data-archive-pipeline="${esc(p.id)}">В архив</button>`);
    } else if (p.status === 'draft') {
      actions.push(`<button type="button" class="primary small-btn" data-activate-pipeline="${esc(p.id)}">Активировать</button>`);
    }
    return `<article class="entity-card">
      <div class="entity-head">
        <div>
          <div class="entity-title">${esc(p.name)}</div>
          <div class="entity-meta">${statusBadge(p.status)} &nbsp; Диалог: <strong>${esc(dialogName(p.dialog_model_id))}</strong> · Проверка: <strong>${esc(verifierName(p.verifier_model_id))}</strong></div>
        </div>
        <div class="entity-actions">${actions.join('')}</div>
      </div>
      <p class="entity-desc">${esc(p.consent_text || 'Текст согласия не задан.')}</p>
      <div class="entity-footer">
        <span class="badge">файлы: ${esc(types || '—')}</span>
        <span class="badge">до ${esc(p.max_files)} файлов</span>
        <span class="badge">${esc(mbFromBytes(p.max_file_size_bytes))} на файл</span>
        <span class="badge">${esc(formatDuration(p.default_duration_s))} по умолчанию</span>
        ${costInfo ? `<span class="badge">стоимость: ${esc(formatRub(costInfo.cost_total))}</span>
        <span class="badge" title="Диалоговая модель: ${esc(costInfo.dialog_model_name || '—')}">диалог: ${esc(formatRub(costInfo.dialog_cost_total))}</span>
        <span class="badge" title="Проверяющая модель: ${esc(costInfo.verifier_model_name || '—')}">проверка: ${esc(formatRub(costInfo.verifier_cost_total))}</span>` : ''}
      </div>
    </article>`;
  }
  function renderPipelines() {
    if (!pipelines.length) {
      $('pipeline-list').innerHTML = '<div class="card empty-state">Пока нет пайплайнов. Создайте первый — он свяжет модели и позволит выдавать ссылки.</div>';
      return;
    }
    $('pipeline-list').innerHTML = pipelines.map(pipelineCard).join('');
  }

  function collectStudentTextsFromForm() {
    const text = (id) => $(id).value.trim();
    return {
      intro_eyebrow: text('pipeline-text-intro-eyebrow'),
      intro_title: text('pipeline-text-intro-title'),
      intro_greeting: text('pipeline-text-intro-greeting'),
      intro_description: text('pipeline-text-intro-description'),
      intro_steps: Array.from(document.querySelectorAll('#intro-steps .intro-step-row')).map((row) => ({
        title: row.querySelector('.intro-step-title').value.trim(),
        text: row.querySelector('.intro-step-text').value.trim(),
      })).filter((step) => step.title || step.text),
      step1_label: text('pipeline-text-step1-label'),
      step2_label: text('pipeline-text-step2-label'),
      step3_label: text('pipeline-text-step3-label'),
      consent_heading: text('pipeline-text-consent-heading'),
      consent_label: text('pipeline-text-consent-label'),
      consent_button: text('pipeline-text-consent-button'),
      materials_title: text('pipeline-text-materials-title'),
      materials_description: text('pipeline-text-materials-description'),
      materials_upload_title: text('pipeline-text-upload-title'),
      materials_upload_text: text('pipeline-text-upload-text'),
      voice_eyebrow: text('pipeline-text-voice-eyebrow'),
      voice_title: text('pipeline-text-voice-title'),
      voice_ready_title: text('pipeline-text-voice-ready-title'),
      voice_ready_text: text('pipeline-text-voice-ready-text'),
      voice_mic_hint: text('pipeline-text-voice-mic-hint'),
      voice_paused_hint: text('pipeline-text-voice-paused-hint'),
      completion_eyebrow: text('pipeline-text-completion-eyebrow'),
      completion_title: text('pipeline-text-completion-title'),
      completion_text: text('pipeline-text-completion-text'),
      completion_note: text('pipeline-text-completion-note'),
    };
  }

  function pipelinePayloadFromForm(status) {
    return {
      name: $('pipeline-name').value.trim(),
      dialog_model_id: $('pipeline-dialog').value,
      verifier_model_id: $('pipeline-verifier').value,
      allowed_file_types: Array.from(document.querySelectorAll('.pipeline-type:checked')).map((el) => el.value),
      max_file_size_bytes: bytesFromMb($('pipeline-max-file').value),
      max_total_bytes: bytesFromMb($('pipeline-max-total').value),
      max_files: Number($('pipeline-max-files').value),
      default_duration_s: Number($('pipeline-duration').value),
      consent_text: $('pipeline-consent').value,
      student_texts: collectStudentTextsFromForm(),
      status,
    };
  }

  function openPipelineModal(pipeline = null) {
    const isNew = !pipeline;
    const dialogOptions = dialogModels.map((m) => `<option value="${esc(m.id)}" ${pipeline && pipeline.dialog_model_id === m.id ? 'selected' : ''}>${esc(m.name)} (${esc(m.provider)})</option>`).join('');
    const verifierOptions = verifierModels.map((m) => `<option value="${esc(m.id)}" ${pipeline && pipeline.verifier_model_id === m.id ? 'selected' : ''}>${esc(m.name)} (${esc(m.provider)})</option>`).join('');
    const selectedTypes = new Set((pipeline && pipeline.allowed_file_types) || ALL_TYPES);
    const types = Array.from(new Set([...ALL_TYPES, ...(pipeline ? pipeline.allowed_file_types || [] : [])]));
    const typeChecks = types.map((t) => `<label class="type-check"><input type="checkbox" class="pipeline-type" value="${esc(t)}" ${selectedTypes.has(t) ? 'checked' : ''}>${esc(t)}</label>`).join('');
    const texts = normalizeStudentTexts(pipeline ? pipeline.student_texts : null);
    const introSteps = texts.intro_steps.map((step) => introStepRow(step)).join('');
    const title = isNew ? 'Новый пайплайн' : 'Редактировать пайплайн';
    openModalHtml(`
      ${modalHeader(title, isNew ? 'Свяжите модели и задайте условия защиты' : pipeline.name)}
      <div class="modal-body">
        <form id="pipeline-form">
          <div id="modal-error" class="form-error hidden"></div>
          <label>Название<input type="text" id="pipeline-name" value="${esc(pipeline ? pipeline.name : '')}" placeholder="Например, «Защита курсовых — весна»" required></label>
          <div class="form-grid">
            <label>Диалоговая модель<select id="pipeline-dialog" required>${dialogOptions}</select><span class="hint">Кто будет задавать вопросы студенту.</span></label>
            <label>Проверяющая модель<select id="pipeline-verifier" required>${verifierOptions}</select><span class="hint">Кто подготовит черновик оценки.</span></label>
          </div>
          <label>Допустимые типы файлов<div class="types-grid">${typeChecks}</div></label>
          <div class="form-grid">
            <label>Максимальный размер файла, МБ<input type="number" id="pipeline-max-file" min="0.1" step="0.1" value="${pipeline ? mbFromBytes(pipeline.max_file_size_bytes) : 10}"><span class="hint">Файл больше этого размера не загрузится.</span></label>
            <label>Общий лимит на студента, МБ<input type="number" id="pipeline-max-total" min="0.1" step="0.1" value="${pipeline ? mbFromBytes(pipeline.max_total_bytes) : 50}"><span class="hint">Сумма по всем файлам.</span></label>
            <label>Максимум файлов<input type="number" id="pipeline-max-files" min="1" value="${pipeline ? pipeline.max_files : 20}"></label>
            <label>Длительность по умолчанию, сек<input type="number" id="pipeline-duration" min="1" value="${pipeline ? pipeline.default_duration_s : 900}"></label>
          </div>
          <label>Текст согласия<textarea id="pipeline-consent" rows="4">${esc(pipeline ? pipeline.consent_text : DEFAULT_CONSENT)}</textarea><span class="hint">Студент увидит этот текст на первом экране и должен будет принять его до загрузки файлов.</span></label>
          <div class="student-texts-editor">
            <h3>Тексты для студента</h3>
            <p class="hint">Применяются сразу ко всем ссылкам пайплайна. Пустое поле скрывает соответствующий элемент; в приветствии можно использовать <code>{student}</code>.</p>
            <details class="text-group" open>
              <summary>Этап 1 — знакомство и согласие</summary>
              <div class="form-grid">
                <label>Надзаголовок<input type="text" id="pipeline-text-intro-eyebrow" value="${esc(texts.intro_eyebrow)}"></label>
                <label>Заголовок<input type="text" id="pipeline-text-intro-title" value="${esc(texts.intro_title)}"></label>
              </div>
              <label>Приветствие<textarea id="pipeline-text-intro-greeting" rows="2">${esc(texts.intro_greeting)}</textarea><span class="hint">Подстановка <code>{student}</code> заменяется на метку студента.</span></label>
              <label>Описание<input type="text" id="pipeline-text-intro-description" value="${esc(texts.intro_description)}"></label>
              <div class="intro-steps-head">
                <strong>Карточки этапов</strong>
                <button type="button" id="add-intro-step" class="secondary small-btn">Добавить этап</button>
              </div>
              <div id="intro-steps" class="intro-steps">${introSteps}</div>
              <div class="form-grid">
                <label>Название шага 1<input type="text" id="pipeline-text-step1-label" value="${esc(texts.step1_label)}"></label>
                <label>Название шага 2<input type="text" id="pipeline-text-step2-label" value="${esc(texts.step2_label)}"></label>
                <label>Название шага 3<input type="text" id="pipeline-text-step3-label" value="${esc(texts.step3_label)}"></label>
              </div>
              <div class="form-grid">
                <label>Заголовок согласия<input type="text" id="pipeline-text-consent-heading" value="${esc(texts.consent_heading)}"></label>
                <label>Текст чекбокса<input type="text" id="pipeline-text-consent-label" value="${esc(texts.consent_label)}"></label>
              </div>
              <label>Кнопка согласия<input type="text" id="pipeline-text-consent-button" value="${esc(texts.consent_button)}"></label>
            </details>
            <details class="text-group">
              <summary>Этап 2 — материалы</summary>
              <label>Заголовок<input type="text" id="pipeline-text-materials-title" value="${esc(texts.materials_title)}"></label>
              <label>Описание<input type="text" id="pipeline-text-materials-description" value="${esc(texts.materials_description)}"></label>
              <div class="form-grid">
                <label>Заголовок загрузки<input type="text" id="pipeline-text-upload-title" value="${esc(texts.materials_upload_title)}"></label>
                <label>Подпись загрузки<input type="text" id="pipeline-text-upload-text" value="${esc(texts.materials_upload_text)}"></label>
              </div>
            </details>
            <details class="text-group">
              <summary>Этап 3 — голосовая защита</summary>
              <div class="form-grid">
                <label>Надзаголовок<input type="text" id="pipeline-text-voice-eyebrow" value="${esc(texts.voice_eyebrow)}"></label>
                <label>Заголовок в диалоге<input type="text" id="pipeline-text-voice-title" value="${esc(texts.voice_title)}"></label>
              </div>
              <div class="form-grid">
                <label>Заголовок старта<input type="text" id="pipeline-text-voice-ready-title" value="${esc(texts.voice_ready_title)}"></label>
                <label>Текст старта<textarea id="pipeline-text-voice-ready-text" rows="2">${esc(texts.voice_ready_text)}</textarea></label>
              </div>
              <label>Подсказка в диалоге<textarea id="pipeline-text-voice-mic-hint" rows="2">${esc(texts.voice_mic_hint)}</textarea></label>
              <label>Подсказка на паузе<textarea id="pipeline-text-voice-paused-hint" rows="2">${esc(texts.voice_paused_hint)}</textarea></label>
            </details>
            <details class="text-group">
              <summary>Завершение</summary>
              <div class="form-grid">
                <label>Надзаголовок<input type="text" id="pipeline-text-completion-eyebrow" value="${esc(texts.completion_eyebrow)}"></label>
                <label>Заголовок<input type="text" id="pipeline-text-completion-title" value="${esc(texts.completion_title)}"></label>
              </div>
              <label>Текст<textarea id="pipeline-text-completion-text" rows="2">${esc(texts.completion_text)}</textarea></label>
              <label>Примечание<input type="text" id="pipeline-text-completion-note" value="${esc(texts.completion_note)}"></label>
            </details>
          </div>
          ${isNew ? '<label class="checkbox-line"><input type="checkbox" id="pipeline-activate"> <span>Сделать пайплайн активным сразу</span></label>' : ''}
          <div class="form-actions">
            <button type="button" class="ghost" data-modal-close>Отмена</button>
            <button type="submit" class="primary">${isNew ? 'Создать пайплайн' : 'Сохранить изменения'}</button>
          </div>
        </form>
      </div>`);
    $('add-intro-step').addEventListener('click', () => {
      const container = $('intro-steps');
      if (container.children.length >= 12) return setModalError('Можно добавить не более 12 этапов.');
      container.insertAdjacentHTML('beforeend', introStepRow());
    });
    $('intro-steps').addEventListener('click', (event) => {
      const remove = event.target.closest('.remove-intro-step');
      if (!remove) return;
      const row = remove.closest('.intro-step-row');
      if (row) row.remove();
    });
    $('pipeline-form').addEventListener('submit', async (event) => {
      event.preventDefault();
      setModalError('');
      const status = pipeline ? pipeline.status : ($('pipeline-activate').checked ? 'active' : 'draft');
      const payload = pipelinePayloadFromForm(status);
      if (!payload.name) return setModalError('Укажите название пайплайна.');
      if (!payload.dialog_model_id || !payload.verifier_model_id) return setModalError('Выберите диалоговую и проверяющую модели.');
      if (!payload.allowed_file_types.length) return setModalError('Выберите хотя бы один тип файлов.');
      if (!payload.max_files || payload.max_files < 1) return setModalError('Максимум файлов должен быть больше нуля.');
      if (!payload.default_duration_s || payload.default_duration_s < 1) return setModalError('Длительность должна быть больше нуля.');
      if (payload.max_total_bytes < payload.max_file_size_bytes) return setModalError('Общий лимит должен быть не меньше лимита на файл.');
      try {
        if (pipeline) await api(`/api/v1/admin/pipelines/${pipeline.id}`, 'PUT', payload);
        else await api('/api/v1/admin/pipelines', 'POST', payload);
        closeModal();
        await loadAll();
      } catch (err) { setModalError(err.message); }
    });
  }

  async function setPipelineStatus(id, status) {
    const pipeline = pipelineById(id);
    if (!pipeline) return;
    const payload = pipelinePayloadFromFormForExisting(pipeline, status);
    try {
      await api(`/api/v1/admin/pipelines/${id}`, 'PUT', payload);
      await loadAll();
    } catch (err) { showError(err.message); }
  }
  function pipelinePayloadFromFormForExisting(pipeline, status) {
    return {
      name: pipeline.name,
      dialog_model_id: pipeline.dialog_model_id,
      verifier_model_id: pipeline.verifier_model_id,
      allowed_file_types: pipeline.allowed_file_types,
      max_file_size_bytes: pipeline.max_file_size_bytes,
      max_total_bytes: pipeline.max_total_bytes,
      max_files: pipeline.max_files,
      default_duration_s: pipeline.default_duration_s,
      consent_text: pipeline.consent_text,
      student_texts: normalizeStudentTexts(pipeline.student_texts),
      status,
    };
  }

  // ---------- models ----------
  function renderModels() {
    document.querySelectorAll('[data-model-tab]').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.modelTab === modelTab);
    });
    $('new-model-btn').textContent = modelTab === 'dialog' ? 'Добавить диалоговую' : 'Добавить проверяющую';
    $('models-hint').textContent = modelTab === 'dialog'
      ? 'Диалоговая модель определяет роль, голос и манеру экзаменатора.'
      : 'Проверяющая модель оценивает транскрипт и материалы по критериям.';
    const list = modelTab === 'dialog' ? dialogModels : verifierModels;
    if (!list.length) {
      $('model-list').innerHTML = `<div class="card empty-state">${modelTab === 'dialog' ? 'Диалоговых моделей пока нет.' : 'Проверяющих моделей пока нет.'}</div>`;
      return;
    }
    if (modelTab === 'dialog') {
      $('model-list').innerHTML = dialogModels.map((m) => {
        const td = m.turn_detection || {};
        const vad = `${td.type || 'server_vad'} · пауза ${td.silence_duration_ms ?? '—'} мс · порог ${td.threshold ?? '—'}`;
        return `<article class="entity-card">
          <div class="entity-head">
            <div>
              <div class="entity-title">${esc(m.name)}</div>
              <div class="entity-meta">${providerBadge(m.provider)} &nbsp; голос <strong>${esc(m.voice || '—')}</strong> · язык ${esc(m.language || '—')} · лимит ${esc(m.max_turns)} реплик / ${esc(formatDuration(m.max_duration_s))}</div>
            </div>
            <div class="entity-actions"><button type="button" class="secondary small-btn" data-edit-dialog="${esc(m.id)}">Редактировать</button></div>
          </div>
          <p class="entity-desc">${esc(m.role_prompt || 'Описание роли не задано.')}</p>
          <div class="entity-footer"><span class="badge">${esc(vad)}</span><span class="badge">${(m.question_bank || []).length} вопр.</span></div>
        </article>`;
      }).join('');
    } else {
      $('model-list').innerHTML = verifierModels.map((m) => `<article class="entity-card">
        <div class="entity-head">
          <div>
            <div class="entity-title">${esc(m.name)}</div>
            <div class="entity-meta">${providerBadge(m.provider)} &nbsp; модель <strong>${esc(m.model_id || 'по умолчанию')}</strong> · критериев: ${(m.criteria || []).length}</div>
          </div>
          <div class="entity-actions"><button type="button" class="secondary small-btn" data-edit-verifier="${esc(m.id)}">Редактировать</button></div>
        </div>
        <p class="entity-desc">${esc(m.role_prompt || 'Роль проверяющего не задана.')}</p>
        <div class="entity-footer"><span class="badge">${esc((m.criteria || []).map((c) => c.label || c.id).join(' · '))}</span></div>
      </article>`).join('');
    }
  }

  function questionRow(id, text) {
    return `<div class="question-row" data-question-id="${esc(id)}">
      <input type="text" class="question-text" value="${esc(text)}" placeholder="Текст вопроса">
      <button type="button" class="icon-btn" data-remove-question aria-label="Удалить вопрос">×</button>
    </div>`;
  }

  function openDialogModelModal(model = null) {
    const isNew = !model;
    const td = (model && model.turn_detection) || {};
    const extra = { ...td };
    delete extra.type;
    delete extra.silence_duration_ms;
    delete extra.threshold;
    const questions = (model && model.question_bank && model.question_bank.length)
      ? model.question_bank
      : [{ id: `q_${Date.now()}`, text: '' }];
    const providerOptions = [
      ['yandex_realtime', 'Yandex Realtime'],
      ['qwen_omni_realtime', 'Qwen Omni Realtime'],
    ].map(([value, label]) => `<option value="${value}" ${(model && model.provider === value) ? 'selected' : ''}>${label}</option>`).join('');
    openModalHtml(`
      ${modalHeader(isNew ? 'Новая диалоговая модель' : 'Редактировать диалоговую модель', isNew ? 'Экзаменатор: роль, голос и правила диалога' : model.name)}
      <div class="modal-body">
        <form id="dialog-model-form">
          <div id="modal-error" class="form-error hidden"></div>
          <div class="form-grid">
            <label>Название<input type="text" id="dialog-name" value="${esc(model ? model.name : '')}" placeholder="Например, «Экзаменатор курсовой»" required></label>
            <label>Провайдер<select id="dialog-provider">${providerOptions}</select></label>
          </div>
          <div class="form-grid">
            <label>Голос<input type="text" id="dialog-voice" list="dialog-voice-list" value="${esc(model ? model.voice : 'denis')}" required><datalist id="dialog-voice-list"><option value="denis"><option value="Tina"><option value="Alek"><option value="Katerina"><option value="sofia"><option value="vera"></datalist><span class="hint">Для Yandex-агента сейчас проверен голос <code>denis</code>. Для Qwen доступны Tina, Alek, Katerina и другие.</span></label>
            <label>Язык<input type="text" id="dialog-language" value="${esc(model ? model.language : 'ru-RU')}"></label>
          </div>
          <label>Model ID (необязательно)<input type="text" id="dialog-model-id" value="${esc(model ? model.model_id || '' : '')}" placeholder="Оставьте пустым — провайдер выберет модель из URL/настроек"><span class="hint">Нужен, только если вы хотите явно указать модель провайдера.</span></label>

          <label>Роль и правила общения<textarea id="dialog-role-prompt" rows="5" placeholder="Ты — экзаменатор на защите учебного проекта. Задавай уточняющие вопросы, проверяй понимание, будь вежлив, но требователен.">${esc(model ? model.role_prompt : '')}</textarea><span class="hint">Опишите, кто экзаменатор, как он задаёт вопросы и что считает хорошим ответом.</span></label>

          <label>Банк вопросов<div id="question-rows">${questions.map((q) => questionRow(q.id, q.text)).join('')}</div><button type="button" id="add-question-btn" class="secondary small-btn">+ Добавить вопрос</button><span class="hint">Эти вопросы помогут экзаменатору вести защиту. Он не обязан задавать их дословно.</span></label>

          <label>Наставления по проверке<textarea id="dialog-probing" rows="3" placeholder="Задавай один вопрос за раз. Если ответ неполный — уточняй. Не подсказывай.">${esc(model ? model.probing_instructions : '')}</textarea><span class="hint">Как вести себя, если студент отвечает неполно или уходит в сторону.</span></label>

          <div class="form-grid">
            <label>Ожидание конца речи, мс<input type="number" id="dialog-silence" min="200" step="100" value="${esc(td.silence_duration_ms ?? 1800)}"><span class="hint">Сколько тишины ждать после речи. Если агент перебивает — увеличьте до 1800–2500 мс.</span></label>
            <label>Чувствительность VAD<input type="number" id="dialog-threshold" min="0" max="1" step="0.05" value="${esc(td.threshold ?? 0.5)}"><span class="hint">Порог срабатывания речи. Выше — меньше ложных срабатываний.</span></label>
          </div>
          <label>Режим определения конца реплики<select id="dialog-vad-type"><option value="server_vad" ${td.type === 'server_vad' ? 'selected' : ''}>server_vad — по тишине</option><option value="semantic_vad" ${td.type === 'semantic_vad' ? 'selected' : ''}>semantic_vad — по смыслу (Qwen)</option></select><span class="hint">Для Yandex используйте server_vad. Для Qwen можно выбрать semantic_vad.</span></label>
          <input type="hidden" id="dialog-vad-extra" value="${esc(JSON.stringify(extra))}">

          <div class="form-grid">
            <label>Максимум реплик студента<input type="number" id="dialog-max-turns" min="1" value="${esc(model ? model.max_turns : 20)}"></label>
            <label>Максимальная длительность, сек<input type="number" id="dialog-max-duration" min="1" value="${esc(model ? model.max_duration_s : 900)}"></label>
          </div>
          <label class="checkbox-line"><input type="checkbox" id="dialog-file-access" ${(!model || model.file_access) ? 'checked' : ''}> <span>Передавать экзаменатору текст загруженных файлов</span></label>
          <div class="form-actions">
            <button type="button" class="ghost" data-modal-close>Отмена</button>
            <button type="submit" class="primary">${isNew ? 'Создать модель' : 'Сохранить изменения'}</button>
          </div>
        </form>
      </div>`);

    const providerSelect = $('dialog-provider');
    const vadSelect = $('dialog-vad-type');
    const semanticOption = vadSelect.querySelector('option[value="semantic_vad"]');
    function syncVad() {
      const qwen = providerSelect.value === 'qwen_omni_realtime';
      semanticOption.disabled = !qwen;
      if (!qwen && vadSelect.value === 'semantic_vad') vadSelect.value = 'server_vad';
    }
    providerSelect.addEventListener('change', syncVad);
    syncVad();

    $('question-rows').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-remove-question]');
      if (btn) btn.closest('.question-row').remove();
    });
    $('add-question-btn').addEventListener('click', () => {
      const id = `q_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
      $('question-rows').insertAdjacentHTML('beforeend', questionRow(id, ''));
      const inputs = $('question-rows').querySelectorAll('.question-text');
      inputs[inputs.length - 1].focus();
    });

    $('dialog-model-form').addEventListener('submit', async (event) => {
      event.preventDefault();
      setModalError('');
      const name = $('dialog-name').value.trim();
      const voice = $('dialog-voice').value.trim();
      const role = $('dialog-role-prompt').value;
      if (!name) return setModalError('Укажите название модели.');
      if (!voice) return setModalError('Укажите голос.');
      const questionBank = Array.from(document.querySelectorAll('#question-rows .question-row')).map((row) => ({
        id: row.dataset.questionId || `q_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
        text: (row.querySelector('.question-text').value || '').trim(),
      })).filter((q) => q.text);
      let extraVad = {};
      try { extraVad = JSON.parse($('dialog-vad-extra').value || '{}'); }
      catch (_) { return setModalError('Не удалось прочитать дополнительные настройки VAD.'); }
      const vad = {
        ...extraVad,
        type: $('dialog-vad-type').value,
        silence_duration_ms: Number($('dialog-silence').value),
        threshold: Number($('dialog-threshold').value),
      };
      const payload = {
        name,
        provider: providerSelect.value,
        model_id: $('dialog-model-id').value.trim() || null,
        voice,
        language: $('dialog-language').value.trim() || 'ru-RU',
        role_prompt: role,
        question_bank: questionBank,
        probing_instructions: $('dialog-probing').value,
        turn_detection: vad,
        file_access: $('dialog-file-access').checked,
        max_turns: Number($('dialog-max-turns').value),
        max_duration_s: Number($('dialog-max-duration').value),
      };
      try {
        if (model) await api(`/api/v1/admin/dialog-models/${model.id}`, 'PUT', payload);
        else await api('/api/v1/admin/dialog-models', 'POST', payload);
        closeModal();
        await loadAll();
      } catch (err) { setModalError(err.message); }
    });
  }

  function criterionCard(criterion) {
    const levels = (criterion.levels || []).map((l) => `${l.level} — ${l.description || ''}`).join('\n');
    return `<div class="criterion-card" data-criterion-id="${esc(criterion.id)}">
      <div class="row-between">
        <strong>Критерий</strong>
        <button type="button" class="icon-btn" data-remove-criterion aria-label="Удалить критерий">×</button>
      </div>
      <label>Название<input type="text" class="criterion-label" value="${esc(criterion.label || '')}" placeholder="Например, «Понимание задачи»"></label>
      <label>Уровни<textarea class="criterion-levels" rows="3" placeholder="0 — не раскрыто&#10;1 — частично&#10;2 — полностью">${esc(levels)}</textarea><span class="level-hint">Каждый уровень с новой строки: «0 — описание», «1 — описание».</span></label>
    </div>`;
  }

  function openVerifierModelModal(model = null) {
    const isNew = !model;
    const criteria = (model && model.criteria) || [{ id: `c_${Date.now()}`, label: '', levels: [{ level: 0, description: '' }, { level: 1, description: '' }] }];
    const providerList = llmProviders.map((p) => `<option value="${esc(p)}"></option>`).join('');
    const schema = model && model.output_schema ? JSON.stringify(model.output_schema, null, 2) : '';
    openModalHtml(`
      ${modalHeader(isNew ? 'Новая проверяющая модель' : 'Редактировать проверяющую модель', isNew ? 'Проверяющий: роль и критерии оценки' : model.name)}
      <div class="modal-body">
        <form id="verifier-model-form">
          <div id="modal-error" class="form-error hidden"></div>
          <div class="form-grid">
            <label>Название<input type="text" id="verifier-name" value="${esc(model ? model.name : '')}" placeholder="Например, «Проверяющий DeepSeek»" required></label>
            <label>Провайдер LLM<input type="text" id="verifier-provider" list="llm-provider-list" value="${esc(model ? model.provider : 'deepseek')}" placeholder="deepseek" required><datalist id="llm-provider-list">${providerList}</datalist><span class="hint">Имя провайдера из переменной <code>LLM_PROVIDERS</code> в <code>.env</code>.</span></label>
          </div>
          <label>Model ID (необязательно)<input type="text" id="verifier-model-id" value="${esc(model ? model.model_id || '' : '')}" placeholder="Например, deepseek-chat"><span class="hint">Оставьте пустым — возьмётся модель по умолчанию из настроек провайдера.</span></label>
          <label>Роль и инструкции<textarea id="verifier-role-prompt" rows="4" placeholder="Ты — проверяющий учебной защиты. Оцени ответы студента строго по критериям и верни JSON.">${esc(model ? model.role_prompt : '')}</textarea></label>

          <label>Критерии оценки<div id="criterion-list">${criteria.map(criterionCard).join('')}</div><button type="button" id="add-criterion-btn" class="secondary small-btn">+ Добавить критерий</button><span class="hint">Итоговую оценку всё равно принимает человек; модель готовит только черновик.</span></label>

          <label>Опорные материалы<textarea id="verifier-reference-materials" rows="4" placeholder="Методичка, требования к работе, примеры хороших ответов...">${esc(model ? model.reference_materials : '')}</textarea><span class="hint">Текст, на который проверяющий должен опираться при оценке.</span></label>
          <details>
            <summary class="muted small" style="cursor:pointer;margin-bottom:10px">Дополнительно: output_schema (JSON)</summary>
            <label>output_schema<textarea id="verifier-output-schema" rows="4" placeholder="Необязательно">${esc(schema)}</textarea><span class="hint">Нужно только для продвинутой настройки. Обычно можно оставить пустым.</span></label>
          </details>
          <div class="form-actions">
            <button type="button" class="ghost" data-modal-close>Отмена</button>
            <button type="submit" class="primary">${isNew ? 'Создать модель' : 'Сохранить изменения'}</button>
          </div>
        </form>
      </div>`);

    $('criterion-list').addEventListener('click', (event) => {
      const btn = event.target.closest('[data-remove-criterion]');
      if (btn) btn.closest('.criterion-card').remove();
    });
    $('add-criterion-btn').addEventListener('click', () => {
      const id = `c_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`;
      $('criterion-list').insertAdjacentHTML('beforeend', criterionCard({ id, label: '', levels: [{ level: 0, description: '' }, { level: 1, description: '' }] }));
      const inputs = $('criterion-list').querySelectorAll('.criterion-label');
      inputs[inputs.length - 1].focus();
    });

    $('verifier-model-form').addEventListener('submit', async (event) => {
      event.preventDefault();
      setModalError('');
      const name = $('verifier-name').value.trim();
      const provider = $('verifier-provider').value.trim();
      if (!name) return setModalError('Укажите название модели.');
      if (!provider) return setModalError('Укажите провайдера LLM.');
      const cards = Array.from(document.querySelectorAll('#criterion-list .criterion-card'));
      if (!cards.length) return setModalError('Добавьте хотя бы один критерий.');
      const criteria = [];
      for (const card of cards) {
        const label = (card.querySelector('.criterion-label').value || '').trim();
        if (!label) return setModalError('У каждого критерия должно быть название.');
        const lines = (card.querySelector('.criterion-levels').value || '').split('\n').map((s) => s.trim()).filter(Boolean);
        const levels = [];
        for (const line of lines) {
          const match = line.match(/^(\d+)\s*[—–\-:]\s*(.*)$/);
          if (!match) return setModalError(`Не удалось разобрать уровень «${line}». Формат: «0 — описание».`);
          levels.push({ level: Number(match[1]), description: match[2].trim() });
        }
        if (!levels.length) return setModalError(`У критерия «${label}» добавьте хотя бы один уровень.`);
        criteria.push({
          id: card.dataset.criterionId || `c_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
          label,
          levels,
        });
      }
      let outputSchema = null;
      const schemaText = $('verifier-output-schema').value.trim();
      if (schemaText) {
        try { outputSchema = JSON.parse(schemaText); }
        catch (_) { return setModalError('output_schema: некорректный JSON.'); }
      }
      const payload = {
        name,
        provider,
        model_id: $('verifier-model-id').value.trim() || null,
        role_prompt: $('verifier-role-prompt').value,
        criteria,
        reference_materials: $('verifier-reference-materials').value,
        output_schema: outputSchema,
      };
      try {
        if (model) await api(`/api/v1/admin/verifier-models/${model.id}`, 'PUT', payload);
        else await api('/api/v1/admin/verifier-models', 'POST', payload);
        closeModal();
        await loadAll();
      } catch (err) { setModalError(err.message); }
    });
  }

  // ---------- links ----------
  function renderLinksView() {
    const select = $('link-pipeline');
    const active = pipelines.filter((p) => p.status === 'active');
    const previous = preferredLinkPipeline || select.value;
    select.innerHTML = active.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
    if (active.some((p) => p.id === previous)) select.value = previous;
    preferredLinkPipeline = null;
    $('link-generate-btn').disabled = !active.length;
    if (!active.length) {
      $('link-list-caption').textContent = '';
      $('link-list').innerHTML = '<div class="empty-state">Нет активных пайплайнов. Активируйте пайплайн во вкладке «Пайплайны».</div>';
      return;
    }
    loadLinksForSelected();
  }
  async function loadLinksForSelected() {
    const pipelineId = $('link-pipeline').value;
    if (!pipelineId) return;
    const pipeline = pipelineById(pipelineId);
    $('link-list-caption').textContent = pipeline ? pipeline.name : '';
    try {
      const data = await api(`/api/v1/admin/pipelines/${pipelineId}/links?limit=100`);
      const items = data.items || [];
      if (!items.length) {
        $('link-list').innerHTML = '<div class="empty-state">Ссылок пока нет. Создайте первую слева.</div>';
        return;
      }
      $('link-list').innerHTML = `<div class="table-wrap"><table><thead><tr><th>Студент</th><th>Статус</th><th>Создана</th><th>Истекает</th><th></th></tr></thead><tbody>${items.map((l) => `
        <tr>
          <td><div class="cell-main">${esc(l.student_label || 'Без метки')}</div></td>
          <td>${statusBadge(l.status)}</td>
          <td class="small">${esc(formatDateTime(l.created_at))}</td>
          <td class="small">${esc(l.expires_at ? formatDateTime(l.expires_at) : '—')}</td>
          <td style="text-align:right">${(l.status === 'created' || l.status === 'opened') ? `<button type="button" class="danger small-btn" data-revoke-link="${esc(l.id)}">Отозвать</button>` : ''}</td>
        </tr>`).join('')}</tbody></table></div>`;
    } catch (err) { showError(err.message); }
  }
  async function generateLinks() {
    clearError();
    const pipelineId = $('link-pipeline').value;
    if (!pipelineId) return showError('Нет активного пайплайна.');
    const labels = $('link-labels').value.split('\n').map((s) => s.trim()).filter(Boolean);
    const count = labels.length ? labels.length : Number($('link-count').value);
    if (!count || count < 1 || count > 100) return showError('Количество ссылок должно быть от 1 до 100.');
    const payload = { count };
    if (labels.length) payload.student_labels = labels;
    const expiresValue = $('link-expires').value;
    if (expiresValue) {
      const expires = new Date(expiresValue);
      if (Number.isNaN(expires.getTime())) return showError('Некорректная дата окончания.');
      payload.expires_at = expires.toISOString();
    }
    try {
      const data = await api(`/api/v1/admin/pipelines/${pipelineId}/links`, 'POST', payload);
      const links = data.links || [];
      $('link-generated').innerHTML = links.map((l) => {
        const url = location.origin + l.url;
        return `<div class="link-item">
          <div class="link-item-head"><strong>${esc(l.student_label || 'Без метки')}</strong><button type="button" class="copy-btn" data-copy-url="${esc(url)}">Скопировать</button></div>
          <div class="link-url">${esc(url)}</div>
        </div>`;
      }).join('');
      await loadLinksForSelected();
    } catch (err) { showError(err.message); }
  }

  // ---------- sessions ----------
  function renderSessionList() {
    if (!sessionList.length) {
      $('session-list').innerHTML = '<div class="card empty-state">Сессий по выбранным фильтрам нет.</div>';
      return;
    }
    $('session-list').innerHTML = sessionList.map((s) => {
      const assessment = s.assessment;
      return `<article class="session-card">
        <div class="session-main">
          <div class="session-title">${esc(s.student_label || 'Без метки')}</div>
          <div class="session-meta">
            <span>${esc(pipelineName(s.pipeline_id))}</span>
            <span>${esc(formatDuration(s.duration_s))}</span>
            <span>${esc(formatRub(s.total_cost != null ? s.total_cost : (s.usage_cost || {}).cost))}</span>
            <span>${esc(formatDateTime(s.created_at))}</span>
          </div>
        </div>
        <div class="session-side">
          ${statusBadge(s.status)}
          ${assessment ? statusBadge(assessment.status) : ''}
          <button type="button" class="secondary small-btn" data-open-session="${esc(s.id)}">Открыть</button>
        </div>
      </article>`;
    }).join('');
  }
  function fillSessionPipelineFilter() {
    const select = $('session-pipeline');
    if (!select) return;
    const previous = select.value;
    select.innerHTML = '<option value="">Все пайплайны</option>' + pipelines.map((p) => `<option value="${esc(p.id)}">${esc(p.name)}</option>`).join('');
    if (pipelines.some((p) => p.id === previous)) select.value = previous;
  }
  async function loadSessionsFiltered() {
    const params = new URLSearchParams({ limit: '100' });
    const q = $('session-q').value.trim();
    const status = $('session-status').value;
    const pipelineId = $('session-pipeline').value;
    if (q) params.set('q', q);
    if (status) params.set('status', status);
    if (pipelineId) params.set('pipeline_id', pipelineId);
    try {
      const data = await api(`/api/v1/admin/sessions?${params.toString()}`);
      sessionList = data.items || [];
      renderSessionList();
    } catch (err) { showError(err.message); }
  }

  function sessionModalHtml(card) {
    const assessment = card.assessment;
    const turns = card.turns || [];
    const transcriptHtml = turns.length
      ? turns.map((t) => {
          const isStudent = t.role === 'student';
          const thinking = isStudent && t.thinking_time_s != null
            ? `<span>пауза перед ответом: ${Number(t.thinking_time_s).toFixed(1)} с</span>`
            : '';
          const answerDuration = isStudent
            ? `<span>ответ: ${Math.max(0, Number(t.ts_end || 0) - Number(t.ts_start || 0)).toFixed(1)} с</span>`
            : '';
          const agentAudio = !isStudent && t.audio_duration_s != null
            ? `<span>аудио: ${Number(t.audio_duration_s).toFixed(1)} с</span>`
            : '';
          return `<div class="turn ${t.role} ${t.barge_in ? 'barge-in' : ''}">
            <div class="turn-meta"><span>${esc(t.seq)}. ${isStudent ? 'Студент' : 'Экзаменатор'}</span>${t.barge_in ? '<span class="badge warn">перебито</span>' : ''}${thinking}${answerDuration}${agentAudio}</div>
            <div class="turn-text">${esc(t.text || '')}</div>
            ${t.agent_audio_storage_key ? `<div class="turn-actions"><button type="button" class="secondary small-btn" data-audio-url="/api/v1/admin/turns/${esc(t.id)}/audio">▶ Аудио реплики</button></div>` : ''}
          </div>`;
        }).join('')
      : '<div class="empty-state">В сессии ещё нет реплик.</div>';
    const filesHtml = (card.files || []).length
      ? card.files.map((f) => `<div class="file-line"><span>${esc(f.name)}</span><span class="muted">${esc(f.kind)} · ${esc(formatBytes(f.size_bytes))}</span></div>`).join('')
      : '<div class="empty-state">Файлы не загружались.</div>';

    let assessmentHtml = '';
    if (!assessment) {
      assessmentHtml = `<div class="assessment-card">
        <p class="empty-state">Черновик ещё не готов. Проверка выполняется в фоне.</p>
        <div class="row-wrap">
          <button type="button" id="session-assess-btn" class="secondary small-btn">Запустить проверку</button>
          <button type="button" id="session-refresh-btn" class="ghost small-btn">Обновить</button>
        </div>
        <div id="assessment-note" class="muted small hidden" style="margin-top:8px"></div>
      </div>`;
    } else {
      const configCriteria = {};
      ((assessment.verifier_config || {}).criteria || []).forEach((c) => { configCriteria[c.id] = c; });
      const results = assessment.criteria_results || [];
      const resultHtml = results.map((r) => {
        const cfg = configCriteria[r.id] || {};
        const levelCfg = (cfg.levels || []).find((l) => Number(l.level) === Number(r.level));
        const evidence = Array.isArray(r.evidence) ? r.evidence : [];
        return `<div class="assessment-criterion">
          <div class="row-between">
            <strong>${esc(cfg.label || r.id)}</strong>
            <span class="badge">уровень ${esc(r.level)}${levelCfg && levelCfg.description ? ` · ${esc(levelCfg.description)}` : ''}</span>
          </div>
          <div>${esc(r.justification || '')}</div>
          ${evidence.length ? `<div class="evidence">${evidence.map((e) => `<blockquote>${esc(e.quote || e)}</blockquote>`).join('')}</div>` : ''}
        </div>`;
      }).join('');
      let editorHtml = '';
      if (assessment.status !== 'finalized') {
        const rows = results.map((r) => {
          const cfg = configCriteria[r.id] || {};
          const levels = cfg.levels || [];
          const options = levels.map((lv) => `<option value="${esc(lv.level)}" ${Number(lv.level) === Number(r.level) ? 'selected' : ''}>${esc(lv.level)} — ${esc(lv.description || '')}</option>`).join('');
          return `<div class="editor-row" data-criterion-id="${esc(r.id)}">
            <div class="criterion-name">${esc(cfg.label || r.id)}</div>
            ${levels.length ? `<select class="editor-level">${options}</select>` : `<input class="editor-level" type="number" value="${esc(r.level)}">`}
            <input class="editor-justification" type="text" value="${esc(r.justification || '')}" placeholder="Обоснование оценки">
          </div>`;
        }).join('');
        editorHtml = `<div class="assessment-edit">
          <h3>Редактировать черновик и финализировать</h3>
          <div>&#8203;${rows || '<div class="empty-state">Нет критериев для оценки.</div>'}</div>
          <label>Итог<textarea id="assessment-summary" rows="3">${esc(assessment.summary || '')}</textarea></label>
          <label>Пробелы<textarea id="assessment-gaps" rows="2" placeholder="По одному на строку">${esc((assessment.gaps || []).join('\n'))}</textarea></label>
          <label>Рекомендация<input type="text" id="assessment-followup" value="${esc(assessment.recommended_followup || '')}"></label>
          <div class="row-wrap">
            <button type="button" id="session-finalize-btn" class="primary small-btn">Финализировать</button>
            <button type="button" id="session-assess-btn" class="secondary small-btn">Запустить проверку заново</button>
            <button type="button" id="session-refresh-btn" class="ghost small-btn">Обновить</button>
          </div>
          <div id="assessment-note" class="muted small hidden" style="margin-top:8px"></div>
        </div>`;
      }
      assessmentHtml = `<div class="assessment-card">
        <div class="row-between" style="margin-bottom:10px"><h3 style="margin:0">Оценка</h3>${statusBadge(assessment.status)}</div>
        ${assessment.status === 'finalized' ? `<p class="muted small">Финализировал: ${esc(assessment.finalized_by || '—')} · ${esc(formatDateTime(assessment.finalized_at))}</p>` : ''}
        ${resultHtml || '<div class="empty-state">Критерии не заполнены.</div>'}
        ${assessment.summary ? `<h3>Итог</h3><p>${esc(assessment.summary)}</p>` : ''}
        ${(assessment.gaps || []).length ? `<h3>Пробелы</h3><ul>${assessment.gaps.map((g) => `<li>${esc(g)}</li>`).join('')}</ul>` : ''}
        ${assessment.recommended_followup ? `<h3>Рекомендация</h3><p>${esc(assessment.recommended_followup)}</p>` : ''}
        ${editorHtml}
      </div>`;
    }

    return `${modalHeader(`Сессия: ${card.student_label || 'Без метки'}`, card.id)}
      <div class="modal-body">
        <div id="modal-error" class="form-error hidden"></div>
        <div class="session-overview">
          ${statusBadge(card.status)}
          <span>${esc(pipelineName(card.pipeline_id))}</span>
          <span>${esc(card.provider || '—')}${card.voice ? ` · ${esc(card.voice)}` : ''}</span>
          <span>Длительность: ${esc(formatDuration(card.duration_s))}</span>
          <span>Стоимость: ${esc(formatRub(card.total_cost != null ? card.total_cost : (card.usage_cost || {}).cost))} <span class="muted">(диалог «${esc(card.dialog_model_name || '—')}» — ${esc(formatRub(card.dialog_cost))} + проверка «${esc(card.verifier_model_name || '—')}» — ${esc(formatRub(card.verifier_cost))})</span></span>
          ${(card.pause_count || 0) > 0 ? `<span>Пауз: ${esc(card.pause_count)} · ${esc(formatDuration(card.pause_total_s))}</span>` : ''}
          ${card.error ? `<span>Ошибка: ${esc(card.error)}</span>` : ''}
        </div>
        <div class="row-wrap" style="margin-bottom:10px">
          ${card.has_user_audio ? `<button type="button" class="secondary small-btn" data-audio-url="/api/v1/admin/sessions/${esc(card.id)}/user-audio">▶ Аудио студента</button>` : ''}
        </div>
        <h3>Транскрипт</h3>
        <div class="transcript">${transcriptHtml}</div>
        <audio id="session-audio" controls class="audio-box hidden"></audio>
        <h3>Файлы</h3>
        ${filesHtml}
        <h3>Проверка</h3>
        <div id="assessment-section">${assessmentHtml}</div>
        <div class="form-actions">
          <button type="button" id="session-refresh-footer-btn" class="ghost">Обновить</button>
          <button type="button" id="session-export-btn" class="secondary">Экспорт ZIP</button>
        </div>
      </div>`;
  }

  function attachSessionModalEvents(card) {
    const refresh = () => openSession(card.id);
    ['session-refresh-btn', 'session-refresh-footer-btn'].forEach((id) => {
      const el = $(id);
      if (el) el.addEventListener('click', refresh);
    });
    const exportBtn = $('session-export-btn');
    if (exportBtn) exportBtn.addEventListener('click', () => exportSession(card.id));
    const assessBtn = $('session-assess-btn');
    if (assessBtn) assessBtn.addEventListener('click', () => assessSession(card.id));
    const finalizeBtn = $('session-finalize-btn');
    if (finalizeBtn) finalizeBtn.addEventListener('click', () => finalizeAssessment(card));
    document.querySelectorAll('#modal [data-audio-url]').forEach((btn) => {
      btn.addEventListener('click', () => playSessionAudio(btn.dataset.audioUrl));
    });
  }

  async function openSession(id) {
    try {
      const card = await api(`/api/v1/admin/sessions/${id}`);
      currentSession = card;
      openModalHtml(sessionModalHtml(card), { wide: true });
      attachSessionModalEvents(card);
    } catch (err) {
      showError(err.message);
    }
  }

  async function playSessionAudio(url) {
    try {
      const blob = await fetchBlob(url);
      const audio = $('session-audio');
      if (!audio) return;
      audio.src = URL.createObjectURL(blob);
      audio.classList.remove('hidden');
      await audio.play();
    } catch (err) { setModalError(err.message); }
  }

  async function exportSession(id) {
    try {
      const blob = await fetchBlob(`/api/v1/admin/sessions/${id}/export`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `session-${id}.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) { setModalError(err.message); }
  }

  async function assessSession(id) {
    try {
      await api(`/api/v1/admin/sessions/${id}/assess`, 'POST');
      setModalError('');
      const note = $('assessment-note');
      if (note) {
        note.textContent = 'Проверка запущена. Обновите карточку через несколько секунд.';
        note.classList.remove('hidden');
      }
      setTimeout(async () => {
        if (modal.open) {
          try {
            const card = await api(`/api/v1/admin/sessions/${id}`);
            if (modal.open) {
              currentSession = card;
              const newHtml = sessionModalHtml(card);
              modal.innerHTML = `<div class="modal-card">${newHtml}</div>`;
              attachSessionModalEvents(card);
            }
          } catch (_) {}
        }
      }, 1800);
    } catch (err) { setModalError(err.message); }
  }

  async function finalizeAssessment(card) {
    const assessment = card.assessment;
    if (!assessment) return;
    const original = new Map((assessment.criteria_results || []).map((r) => [r.id, r]));
    const rows = Array.from(document.querySelectorAll('.assessment-editor .editor-row'));
    const criteriaResults = rows.map((row) => {
      const id = row.dataset.criterionId;
      const levelEl = row.querySelector('.editor-level');
      const justification = (row.querySelector('.editor-justification').value || '').trim();
      const prev = original.get(id) || {};
      return {
        id,
        level: Number(levelEl.value),
        justification,
        evidence: prev.evidence || [],
      };
    });
    const summary = ($('assessment-summary') || {}).value || '';
    const gaps = (($('assessment-gaps') || {}).value || '').split('\n').map((s) => s.trim()).filter(Boolean);
    const recommended = ($('assessment-followup') || {}).value || '';
    try {
      await api(`/api/v1/admin/assessments/${assessment.id}/finalize`, 'POST', {
        criteria_results: criteriaResults,
        summary,
        gaps,
        recommended_followup: recommended,
      });
      await openSession(card.id);
      await loadAll();
    } catch (err) { setModalError(err.message); }
  }

  // ---------- events ----------
  $('login-form').addEventListener('submit', async (event) => {
    event.preventDefault();
    showLoginError('');
    try {
      await login($('login-email').value.trim(), $('login-password').value);
      await boot();
    } catch (err) {
      showLoginError(err.message || 'Не удалось войти');
    }
  });
  $('logout-btn').addEventListener('click', logout);
  $('refresh-btn').addEventListener('click', () => loadAll());
  $('open-audit-btn').addEventListener('click', openAuditModal);
  $('new-pipeline-btn').addEventListener('click', () => openPipelineModal());
  $('new-model-btn').addEventListener('click', () => {
    if (modelTab === 'dialog') openDialogModelModal();
    else openVerifierModelModal();
  });
  $('link-generate-btn').addEventListener('click', generateLinks);
  $('link-pipeline').addEventListener('change', () => loadLinksForSelected());
  $('session-search-btn').addEventListener('click', () => loadSessionsFiltered());
  $('session-pipeline').addEventListener('change', () => loadSessionsFiltered());

  modal.addEventListener('click', (event) => {
    if (event.target === modal) closeModal();
  });
  modal.addEventListener('close', () => { modal.innerHTML = ''; });

  document.addEventListener('click', (event) => {
    const nav = event.target.closest('[data-nav]');
    if (nav) {
      setView(nav.dataset.nav);
      loadAll();
      return;
    }
    const go = event.target.closest('[data-go]');
    if (go) {
      setView(go.dataset.go);
      loadAll();
      return;
    }
    const close = event.target.closest('[data-modal-close]');
    if (close) {
      closeModal();
      return;
    }
    const filterSessionsBtn = event.target.closest('[data-filter-sessions]');
    if (filterSessionsBtn) {
      goToPipelineSessions(filterSessionsBtn.dataset.filterSessions);
      return;
    }
    const costPipelineBtn = event.target.closest('[data-cost-pipeline]');
    if (costPipelineBtn) {
      openCostBreakdown(costPipelineBtn.dataset.costPipeline);
      return;
    }
    const openSessionBtn = event.target.closest('[data-open-session]');
    if (openSessionBtn) {
      openSession(openSessionBtn.dataset.openSession);
      return;
    }
    const modelTabBtn = event.target.closest('[data-model-tab]');
    if (modelTabBtn) {
      modelTab = modelTabBtn.dataset.modelTab;
      renderModels();
      return;
    }
    const editDialog = event.target.closest('[data-edit-dialog]');
    if (editDialog) {
      const model = dialogById(editDialog.dataset.editDialog);
      if (model) openDialogModelModal(model);
      return;
    }
    const editVerifier = event.target.closest('[data-edit-verifier]');
    if (editVerifier) {
      const model = verifierById(editVerifier.dataset.editVerifier);
      if (model) openVerifierModelModal(model);
      return;
    }
    const editPipeline = event.target.closest('[data-edit-pipeline]');
    if (editPipeline) {
      const pipeline = pipelineById(editPipeline.dataset.editPipeline);
      if (pipeline) openPipelineModal(pipeline);
      return;
    }
    const activate = event.target.closest('[data-activate-pipeline]');
    if (activate) {
      setPipelineStatus(activate.dataset.activatePipeline, 'active');
      return;
    }
    const archive = event.target.closest('[data-archive-pipeline]');
    if (archive) {
      setPipelineStatus(archive.dataset.archivePipeline, 'archived');
      return;
    }
    const genLinks = event.target.closest('[data-generate-links]');
    if (genLinks) {
      preferredLinkPipeline = genLinks.dataset.generateLinks;
      setView('links');
      loadAll();
      return;
    }
    const revoke = event.target.closest('[data-revoke-link]');
    if (revoke) {
      if (!confirm('Отозвать ссылку? Студент больше не сможет открыть защиту.')) return;
      api(`/api/v1/admin/links/${revoke.dataset.revokeLink}/revoke`, 'POST')
        .then(() => loadLinksForSelected())
        .catch((err) => showError(err.message));
      return;
    }
    const copy = event.target.closest('[data-copy-url]');
    if (copy) {
      const text = copy.dataset.copyUrl;
      const done = () => {
        const old = copy.textContent;
        copy.textContent = 'Скопировано';
        setTimeout(() => { copy.textContent = old; }, 1400);
      };
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(done).catch(() => prompt('Скопируйте ссылку:', text));
      } else {
        prompt('Скопируйте ссылку:', text);
      }
    }
  });

  if (token) boot();
  else showLogin();
})();

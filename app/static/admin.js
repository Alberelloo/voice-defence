(() => {
  const $ = (id) => document.getElementById(id);
  const errorEl = $('error');
  const statusEl = $('status');
  const loginSection = $('login-section');
  const appEl = $('app');

  let token = localStorage.getItem('vd_admin_token') || '';
  let dialogModels = [];
  let verifierModels = [];
  let pipelines = [];
  let currentSession = null;
  let activeTab = 'sessions';

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }
  function showError(message) { errorEl.textContent = message; errorEl.classList.remove('hidden'); }
  function clearError() { errorEl.textContent = ''; errorEl.classList.add('hidden'); }
  function setStatus(text) { statusEl.textContent = text; }

  async function api(path, method = 'GET', body = null) {
    const headers = {};
    if (token) headers['Authorization'] = `Bearer ${token}`;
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
      throw new Error('Сессия истекла, войдите заново');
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

  function logout() {
    token = '';
    localStorage.removeItem('vd_admin_token');
    appEl.classList.add('hidden');
    loginSection.classList.remove('hidden');
    setStatus('Не авторизован');
  }

  async function login() {
    clearError();
    const email = $('login-email').value.trim();
    const password = $('login-password').value;
    try {
      const data = await api('/api/v1/admin/login', 'POST', { email, password });
      token = data.token;
      localStorage.setItem('vd_admin_token', token);
      await showApp();
    } catch (err) { showError(err.message); }
  }

  async function showApp() {
    loginSection.classList.add('hidden');
    appEl.classList.remove('hidden');
    setStatus('Авторизован');
    await loadAll();
  }

  async function loadAll() {
    clearError();
    try {
      await loadDialogModels();
      await loadVerifierModels();
      await loadPipelines();
      await loadLinks();
      await loadSessions();
      await loadMetrics();
      await loadAudit();
    } catch (err) { showError(err.message); }
  }

  function switchTab(name) {
    activeTab = name;
    document.querySelectorAll('.tabs button[data-tab]').forEach((b) => {
      b.classList.toggle('active', b.dataset.tab === name);
    });
    document.querySelectorAll('.section').forEach((s) => {
      s.classList.toggle('active', s.id === `tab-${name}`);
    });
  }

  // ---------- dialog models ----------
  async function loadDialogModels() {
    const data = await api('/api/v1/admin/dialog-models?limit=100');
    dialogModels = data.items || [];
    renderDialogList();
  }
  function renderDialogList() {
    const el = $('dialog-list');
    if (!dialogModels.length) { el.textContent = 'Нет диалоговых моделей'; return; }
    let html = '<table><tr><th>Название</th><th>Провайдер</th><th>Голос</th><th>Версия</th><th></th></tr>';
    for (const m of dialogModels) {
      html += `<tr><td>${esc(m.name)}</td><td>${esc(m.provider)}</td><td>${esc(m.voice)}</td><td>${m.version}</td>` +
        `<td><button class="secondary" data-action="edit-dialog" data-id="${esc(m.id)}">Изменить</button></td></tr>`;
    }
    el.innerHTML = html + '</table>';
  }
  function fillDialogForm(m) {
    $('dialog-id').value = m.id;
    $('dialog-name').value = m.name || '';
    $('dialog-provider').value = m.provider || 'yandex_realtime';
    $('dialog-model-id').value = m.model_id || '';
    $('dialog-voice').value = m.voice || '';
    $('dialog-language').value = m.language || 'ru-RU';
    $('dialog-max-turns').value = m.max_turns || 20;
    $('dialog-max-duration').value = m.max_duration_s || 900;
    $('dialog-role-prompt').value = m.role_prompt || '';
    $('dialog-question-bank').value = JSON.stringify(m.question_bank || [], null, 2);
    $('dialog-probing').value = m.probing_instructions || '';
    $('dialog-turn-detection').value = JSON.stringify(m.turn_detection || {}, null, 2);
    $('dialog-file-access').checked = !!m.file_access;
  }
  function resetDialogForm() {
    $('dialog-id').value = '';
    $('dialog-name').value = '';
    $('dialog-provider').value = 'yandex_realtime';
    $('dialog-model-id').value = '';
    $('dialog-voice').value = '';
    $('dialog-language').value = 'ru-RU';
    $('dialog-max-turns').value = 20;
    $('dialog-max-duration').value = 900;
    $('dialog-role-prompt').value = '';
    $('dialog-question-bank').value = '[]';
    $('dialog-probing').value = '';
    $('dialog-turn-detection').value = '{}';
    $('dialog-file-access').checked = true;
  }
  async function saveDialog() {
    clearError();
    let questionBank, turnDetection;
    try { questionBank = JSON.parse($('dialog-question-bank').value || '[]'); }
    catch (e) { return showError('Банк вопросов: невалидный JSON'); }
    try { turnDetection = JSON.parse($('dialog-turn-detection').value || '{}'); }
    catch (e) { return showError('Turn detection: невалидный JSON'); }
    const payload = {
      name: $('dialog-name').value.trim(),
      provider: $('dialog-provider').value,
      model_id: $('dialog-model-id').value.trim() || null,
      voice: $('dialog-voice').value.trim(),
      language: $('dialog-language').value.trim() || 'ru-RU',
      role_prompt: $('dialog-role-prompt').value,
      question_bank: questionBank,
      probing_instructions: $('dialog-probing').value,
      turn_detection: turnDetection,
      file_access: $('dialog-file-access').checked,
      max_turns: Number($('dialog-max-turns').value),
      max_duration_s: Number($('dialog-max-duration').value)
    };
    const id = $('dialog-id').value;
    try {
      if (id) await api(`/api/v1/admin/dialog-models/${id}`, 'PUT', payload);
      else await api('/api/v1/admin/dialog-models', 'POST', payload);
      resetDialogForm();
      await loadDialogModels();
      await loadPipelines();
    } catch (err) { showError(err.message); }
  }

  // ---------- verifier models ----------
  async function loadVerifierModels() {
    const data = await api('/api/v1/admin/verifier-models?limit=100');
    verifierModels = data.items || [];
    renderVerifierList();
  }
  function renderVerifierList() {
    const el = $('verifier-list');
    if (!verifierModels.length) { el.textContent = 'Нет проверяющих моделей'; return; }
    let html = '<table><tr><th>Название</th><th>Провайдер</th><th>Model</th><th>Версия</th><th></th></tr>';
    for (const m of verifierModels) {
      html += `<tr><td>${esc(m.name)}</td><td>${esc(m.provider)}</td><td>${esc(m.model_id || '')}</td><td>${m.version}</td>` +
        `<td><button class="secondary" data-action="edit-verifier" data-id="${esc(m.id)}">Изменить</button></td></tr>`;
    }
    el.innerHTML = html + '</table>';
  }
  function fillVerifierForm(m) {
    $('verifier-id').value = m.id;
    $('verifier-name').value = m.name || '';
    $('verifier-provider').value = m.provider || '';
    $('verifier-model-id').value = m.model_id || '';
    $('verifier-role-prompt').value = m.role_prompt || '';
    $('verifier-criteria').value = JSON.stringify(m.criteria || [], null, 2);
    $('verifier-reference-materials').value = m.reference_materials || '';
    $('verifier-output-schema').value = m.output_schema ? JSON.stringify(m.output_schema, null, 2) : '';
  }
  function resetVerifierForm() {
    $('verifier-id').value = '';
    $('verifier-name').value = '';
    $('verifier-provider').value = '';
    $('verifier-model-id').value = '';
    $('verifier-role-prompt').value = '';
    $('verifier-criteria').value = '[]';
    $('verifier-reference-materials').value = '';
    $('verifier-output-schema').value = '';
  }
  async function saveVerifier() {
    clearError();
    let criteria, outputSchema = null;
    try { criteria = JSON.parse($('verifier-criteria').value || '[]'); }
    catch (e) { return showError('Критерии: невалидный JSON'); }
    const schemaText = $('verifier-output-schema').value.trim();
    if (schemaText) {
      try { outputSchema = JSON.parse(schemaText); }
      catch (e) { return showError('Output schema: невалидный JSON'); }
    }
    const payload = {
      name: $('verifier-name').value.trim(),
      provider: $('verifier-provider').value.trim(),
      model_id: $('verifier-model-id').value.trim() || null,
      role_prompt: $('verifier-role-prompt').value,
      criteria,
      reference_materials: $('verifier-reference-materials').value,
      output_schema: outputSchema
    };
    const id = $('verifier-id').value;
    try {
      if (id) await api(`/api/v1/admin/verifier-models/${id}`, 'PUT', payload);
      else await api('/api/v1/admin/verifier-models', 'POST', payload);
      resetVerifierForm();
      await loadVerifierModels();
      await loadPipelines();
    } catch (err) { showError(err.message); }
  }

  // ---------- pipelines ----------
  async function loadPipelines() {
    const data = await api('/api/v1/admin/pipelines?limit=100');
    pipelines = data.items || [];
    fillSelect($('pipeline-dialog'), dialogModels, (m) => `${m.name} (${m.provider})`);
    fillSelect($('pipeline-verifier'), verifierModels, (m) => `${m.name} (${m.provider})`);
    renderPipelineList();
  }
  function fillSelect(select, items, labelFn) {
    select.innerHTML = '';
    for (const item of items) {
      const opt = document.createElement('option');
      opt.value = item.id;
      opt.textContent = labelFn(item);
      select.appendChild(opt);
    }
  }
  function renderPipelineList() {
    const el = $('pipeline-list');
    if (!pipelines.length) { el.textContent = 'Нет пайплайнов'; return; }
    let html = '<table><tr><th>Название</th><th>Статус</th><th>Dialog</th><th>Verifier</th><th></th></tr>';
    for (const p of pipelines) {
      html += `<tr><td>${esc(p.name)}</td><td>${esc(p.status)}</td><td>${esc(p.dialog_model_id)}</td><td>${esc(p.verifier_model_id)}</td>` +
        `<td class="row">` +
        `<button class="secondary" data-action="edit-pipeline" data-id="${esc(p.id)}">Изменить</button>` +
        `<button class="secondary" data-action="activate-pipeline" data-id="${esc(p.id)}">Активен</button>` +
        `<button class="secondary" data-action="archive-pipeline" data-id="${esc(p.id)}">В архив</button>` +
        `</td></tr>`;
    }
    el.innerHTML = html + '</table>';
  }
  function pipelinePayloadFromForm() {
    return {
      name: $('pipeline-name').value.trim(),
      dialog_model_id: $('pipeline-dialog').value,
      verifier_model_id: $('pipeline-verifier').value,
      allowed_file_types: $('pipeline-file-types').value.split(',').map((s) => s.trim()).filter(Boolean),
      max_file_size_bytes: Number($('pipeline-max-file').value),
      max_total_bytes: Number($('pipeline-max-total').value),
      max_files: Number($('pipeline-max-files').value),
      default_duration_s: Number($('pipeline-duration').value),
      consent_text: $('pipeline-consent').value,
      status: $('pipeline-status').value
    };
  }
  function fillPipelineForm(p) {
    $('pipeline-id').value = p.id;
    $('pipeline-name').value = p.name || '';
    $('pipeline-dialog').value = p.dialog_model_id || '';
    $('pipeline-verifier').value = p.verifier_model_id || '';
    $('pipeline-status').value = p.status || 'draft';
    $('pipeline-file-types').value = (p.allowed_file_types || []).join(',');
    $('pipeline-max-file').value = p.max_file_size_bytes || 0;
    $('pipeline-max-total').value = p.max_total_bytes || 0;
    $('pipeline-max-files').value = p.max_files || 0;
    $('pipeline-duration').value = p.default_duration_s || 0;
    $('pipeline-consent').value = p.consent_text || '';
  }
  function resetPipelineForm() {
    $('pipeline-id').value = '';
    $('pipeline-name').value = '';
    $('pipeline-file-types').value = 'txt,md,json,csv,py,ipynb,log,pdf,docx';
    $('pipeline-max-file').value = 10000000;
    $('pipeline-max-total').value = 50000000;
    $('pipeline-max-files').value = 20;
    $('pipeline-duration').value = 900;
    $('pipeline-consent').value = '';
    $('pipeline-status').value = 'draft';
  }
  async function savePipeline() {
    clearError();
    const payload = pipelinePayloadFromForm();
    if (!payload.dialog_model_id || !payload.verifier_model_id) {
      return showError('Выберите диалоговую и проверяющую модели');
    }
    const id = $('pipeline-id').value;
    try {
      if (id) await api(`/api/v1/admin/pipelines/${id}`, 'PUT', payload);
      else await api('/api/v1/admin/pipelines', 'POST', payload);
      resetPipelineForm();
      await loadPipelines();
      await loadLinks();
    } catch (err) { showError(err.message); }
  }
  async function changePipelineStatus(id, status) {
    const p = pipelines.find((x) => x.id === id);
    if (!p) return;
    const payload = {
      name: p.name,
      dialog_model_id: p.dialog_model_id,
      verifier_model_id: p.verifier_model_id,
      allowed_file_types: p.allowed_file_types,
      max_file_size_bytes: p.max_file_size_bytes,
      max_total_bytes: p.max_total_bytes,
      max_files: p.max_files,
      default_duration_s: p.default_duration_s,
      consent_text: p.consent_text,
      status
    };
    try {
      await api(`/api/v1/admin/pipelines/${id}`, 'PUT', payload);
      await loadPipelines();
      await loadLinks();
    } catch (err) { showError(err.message); }
  }

  // ---------- links ----------
  async function loadLinks() {
    const select = $('link-pipeline');
    const active = pipelines.filter((p) => p.status === 'active');
    fillSelect(select, active, (p) => p.name);
    if (!active.length) {
      $('link-list').textContent = 'Нет активных пайплайнов';
      return;
    }
    await loadLinksForPipeline(select.value);
  }
  async function loadLinksForPipeline(pipelineId) {
    if (!pipelineId) return;
    const data = await api(`/api/v1/admin/pipelines/${pipelineId}/links?limit=100`);
    const el = $('link-list');
    if (!data.items.length) { el.textContent = 'Ссылок пока нет'; return; }
    let html = '<table><tr><th>Студент</th><th>Статус</th><th>Истекает</th><th></th></tr>';
    for (const l of data.items) {
      const canRevoke = l.status === 'created' || l.status === 'opened';
      html += `<tr><td>${esc(l.student_label)}</td><td>${esc(l.status)}</td><td>${esc(l.expires_at || '')}</td>` +
        `<td>${canRevoke ? `<button class="danger" data-action="revoke-link" data-id="${esc(l.id)}">Отозвать</button>` : ''}</td></tr>`;
    }
    el.innerHTML = html + '</table>';
  }
  async function generateLinks() {
    clearError();
    const pipelineId = $('link-pipeline').value;
    if (!pipelineId) return showError('Нет активного пайплайна');
    const count = Number($('link-count').value);
    const labelsRaw = $('link-labels').value.split(',').map((s) => s.trim()).filter(Boolean);
    const payload = { count };
    if (labelsRaw.length) payload.student_labels = labelsRaw;
    const expires = $('link-expires').value.trim();
    if (expires) payload.expires_at = expires;
    try {
      const data = await api(`/api/v1/admin/pipelines/${pipelineId}/links`, 'POST', payload);
      const el = $('link-generated');
      let html = '<p class="hint">Ссылки содержат токен доступа. Передайте их студентам.</p><ul>';
      for (const l of data.links) {
        const url = location.origin + l.url;
        html += `<li>${esc(l.student_label || '')}: <a href="${esc(url)}" target="_blank" rel="noopener">${esc(url)}</a></li>`;
      }
      el.innerHTML = html + '</ul>';
      await loadLinksForPipeline(pipelineId);
    } catch (err) { showError(err.message); }
  }

  // ---------- sessions ----------
  async function loadSessions() {
    const q = $('session-q').value.trim();
    const params = new URLSearchParams({ limit: '100' });
    if (q) params.set('q', q);
    const data = await api(`/api/v1/admin/sessions?${params.toString()}`);
    const el = $('session-list');
    if (!data.items.length) { el.textContent = 'Нет сессий'; return; }
    let html = '<table><tr><th>Студент</th><th>Статус</th><th>Длительность</th><th>Создана</th><th></th></tr>';
    for (const s of data.items) {
      html += `<tr><td>${esc(s.student_label)}</td><td>${esc(s.status)}</td><td>${Math.round(s.duration_s || 0)} с</td><td>${esc(s.created_at || '')}</td>` +
        `<td><button class="secondary" data-action="open-session" data-id="${esc(s.id)}">Открыть</button></td></tr>`;
    }
    el.innerHTML = html + '</table>';
  }
  async function loadSessionCard(id) {
    currentSession = await api(`/api/v1/admin/sessions/${id}`);
    const s = currentSession;
    $('session-card').classList.remove('hidden');
    $('session-meta').innerHTML =
      `<p><b>Студент:</b> ${esc(s.student_label)} · <b>Статус:</b> ${esc(s.status)} · <b>Провайдер:</b> ${esc(s.provider)} · <b>Голос:</b> ${esc(s.voice)}</p>` +
      `<p><b>Длительность:</b> ${Math.round(s.duration_s || 0)} с · <b>Стоимость:</b> ${esc((s.usage_cost || {}).cost || 0)} · <b>Ошибка:</b> ${esc(s.error || '')}</p>` +
      `<button class="secondary" data-action="play-user-audio" data-id="${esc(s.id)}">Аудио студента</button>`;
    let turnsHtml = '';
    for (const t of s.turns || []) {
      turnsHtml += `<div class="msg ${t.role === 'student' ? 'student' : 'agent'}">` +
        `<b>${t.seq}. ${t.role === 'student' ? 'Студент' : 'Агент'}</b><br>${esc(t.text)}` +
        (t.barge_in ? ' <i>(перебито)</i>' : '') +
        (t.agent_audio_storage_key ? ` <button class="secondary" data-action="play-turn-audio" data-id="${esc(t.id)}">Аудио</button>` : '') +
        `</div>`;
    }
    $('session-turns').innerHTML = turnsHtml || '<p class="hint">Нет реплик</p>';
    let filesHtml = '<ul>';
    for (const f of s.files || []) {
      filesHtml += `<li>${esc(f.name)} — ${esc(f.kind)}, ${f.size_bytes} Б</li>`;
    }
    filesHtml += '</ul>';
    $('session-files').innerHTML = filesHtml;
    const a = s.assessment;
    const assessEl = $('session-assessment');
    if (!a) {
      assessEl.innerHTML = '<p class="hint">Черновика проверки нет.</p>';
    } else {
      const payload = {
        criteria_results: a.criteria_results || [],
        summary: a.summary || '',
        gaps: a.gaps || [],
        recommended_followup: a.recommended_followup || ''
      };
      let assessHtml = `<p><b>Статус:</b> ${esc(a.status)}` +
        (a.finalized_by ? ` · <b>Финализировал:</b> ${esc(a.finalized_by)}` : '') + `</p>` +
        `<pre>${esc(JSON.stringify(a.criteria_results, null, 2))}</pre>`;
      if (a.status !== 'finalized') {
        assessHtml += `<label>Результат (JSON)<textarea id="assessment-payload">${esc(JSON.stringify(payload, null, 2))}</textarea></label>` +
          `<button data-action="finalize-assessment" data-id="${esc(a.id)}">Финализировать</button>`;
      }
      assessEl.innerHTML = assessHtml;
    }
  }
  async function playAudio(url) {
    try {
      const blob = await fetchBlob(url);
      const audio = $('audio-player');
      audio.src = URL.createObjectURL(blob);
      await audio.play();
    } catch (err) { showError(err.message); }
  }
  async function finalizeAssessment(id) {
    const text = $('assessment-payload').value;
    let payload;
    try { payload = JSON.parse(text); }
    catch (e) { return showError('Некорректный JSON проверки'); }
    try {
      await api(`/api/v1/admin/assessments/${id}/finalize`, 'POST', payload);
      await loadSessionCard(currentSession.id);
    } catch (err) { showError(err.message); }
  }
  async function exportSession() {
    if (!currentSession) return;
    try {
      const blob = await fetchBlob(`/api/v1/admin/sessions/${currentSession.id}/export`);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `session-${currentSession.id}.zip`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (err) { showError(err.message); }
  }

  // ---------- metrics / audit ----------
  async function loadMetrics() {
    const data = await api('/api/v1/admin/metrics');
    $('metrics-pre').textContent = JSON.stringify(data, null, 2);
  }
  async function loadAudit() {
    const data = await api('/api/v1/admin/audit?limit=50');
    const el = $('audit-list');
    if (!data.items.length) { el.textContent = 'Журнал пуст'; return; }
    let html = '<table><tr><th>Время</th><th>Кто</th><th>Действие</th><th>Объект</th><th>ID</th></tr>';
    for (const i of data.items) {
      html += `<tr><td>${esc(i.created_at || '')}</td><td>${esc(i.actor)}</td><td>${esc(i.action)}</td><td>${esc(i.entity)}</td><td>${esc(i.entity_id)}</td></tr>`;
    }
    el.innerHTML = html + '</table>';
  }

  // ---------- event wiring ----------
  $('login-btn').addEventListener('click', login);
  $('login-password').addEventListener('keydown', (e) => { if (e.key === 'Enter') login(); });
  $('logout-btn').addEventListener('click', logout);

  document.querySelectorAll('.tabs button[data-tab]').forEach((btn) => {
    btn.addEventListener('click', () => switchTab(btn.dataset.tab));
  });

  $('dialog-save-btn').addEventListener('click', saveDialog);
  $('dialog-reset-btn').addEventListener('click', resetDialogForm);
  $('verifier-save-btn').addEventListener('click', saveVerifier);
  $('verifier-reset-btn').addEventListener('click', resetVerifierForm);
  $('pipeline-save-btn').addEventListener('click', savePipeline);
  $('pipeline-reset-btn').addEventListener('click', resetPipelineForm);
  $('link-generate-btn').addEventListener('click', generateLinks);
  $('link-pipeline').addEventListener('change', () => loadLinksForPipeline($('link-pipeline').value).catch((e) => showError(e.message)));
  $('session-search-btn').addEventListener('click', () => loadSessions().catch((e) => showError(e.message)));
  $('session-assess-btn').addEventListener('click', async () => {
    if (!currentSession) return;
    try {
      await api(`/api/v1/admin/sessions/${currentSession.id}/assess`, 'POST');
      await loadMetrics();
      alert('Проверка поставлена в очередь');
    } catch (err) { showError(err.message); }
  });
  $('session-export-btn').addEventListener('click', exportSession);

  $('dialog-list').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action="edit-dialog"]');
    if (!btn) return;
    const m = dialogModels.find((x) => x.id === btn.dataset.id);
    if (m) fillDialogForm(m);
  });
  $('verifier-list').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action="edit-verifier"]');
    if (!btn) return;
    const m = verifierModels.find((x) => x.id === btn.dataset.id);
    if (m) fillVerifierForm(m);
  });
  $('pipeline-list').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action]');
    if (!btn) return;
    if (btn.dataset.action === 'edit-pipeline') {
      const p = pipelines.find((x) => x.id === btn.dataset.id);
      if (p) fillPipelineForm(p);
    } else if (btn.dataset.action === 'activate-pipeline') {
      changePipelineStatus(btn.dataset.id, 'active');
    } else if (btn.dataset.action === 'archive-pipeline') {
      changePipelineStatus(btn.dataset.id, 'archived');
    }
  });
  $('link-list').addEventListener('click', async (e) => {
    const btn = e.target.closest('[data-action="revoke-link"]');
    if (!btn) return;
    if (!confirm('Отозвать ссылку?')) return;
    try {
      await api(`/api/v1/admin/links/${btn.dataset.id}/revoke`, 'POST');
      await loadLinksForPipeline($('link-pipeline').value);
    } catch (err) { showError(err.message); }
  });
  $('session-list').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action="open-session"]');
    if (!btn) return;
    loadSessionCard(btn.dataset.id).catch((err) => showError(err.message));
  });
  $('session-meta').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action="play-user-audio"]');
    if (btn) playAudio(`/api/v1/admin/sessions/${btn.dataset.id}/user-audio`);
  });
  $('session-turns').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action="play-turn-audio"]');
    if (btn) playAudio(`/api/v1/admin/turns/${btn.dataset.id}/audio`);
  });
  $('session-assessment').addEventListener('click', (e) => {
    const btn = e.target.closest('[data-action="finalize-assessment"]');
    if (btn) finalizeAssessment(btn.dataset.id);
  });

  if (token) showApp();
  else logout();
})();

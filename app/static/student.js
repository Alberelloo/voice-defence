(() => {
  const $ = (id) => document.getElementById(id);
  const token = location.pathname.split('/').filter(Boolean).pop();

  const errorBanner = $('error-banner');
  const loadingView = $('loading-view');
  const fatalView = $('fatal-view');
  const fatalText = $('fatal-text');
  const completedView = $('completed-view');
  const wizardView = $('wizard-view');
  const step1 = $('step-1');
  const step2 = $('step-2');
  const step3 = $('step-3');

  const consentText = $('consent-text');
  const consentCheckbox = $('consent-checkbox');
  const consentBtn = $('consent-btn');
  const fileLimits = $('file-limits');
  const allowedTypes = $('allowed-types');
  const uploadArea = $('upload-area');
  const lockedNote = $('files-locked');
  const dropzone = $('dropzone');
  const fileInput = $('file-input');
  const uploadProgress = $('upload-progress');
  const fileList = $('file-list');
  const toVoiceBtn = $('to-voice-btn');
  const toMaterialsBtn = $('to-materials-btn');
  const startBtn = $('start-btn');
  const callReady = $('call-ready');
  const callLive = $('call-live');
  const readyNote = $('ready-note');
  const resumeHistory = $('resume-history');
  const resumeHistoryList = $('resume-history-list');
  const pauseBtn = $('pause-btn');
  const transcript = $('transcript');
  const statusEl = $('status');
  const micHint = $('mic-hint');
  const finishBtn = $('finish-btn');
  const textInput = $('text-input');
  const sendTextBtn = $('send-text-btn');
  const retryBox = $('retry-box');
  const retryBtn = $('retry-btn');

  let pageData = null;
  let ws = null;
  let audioCtx = null;
  let micStream = null;
  let captureSource = null;
  let captureProcessor = null;
  let captureGain = null;
  let capturing = false;
  let callActive = false;
  let finishing = false;
  let finished = false;
  let discardAgent = false;
  let nextPlayTime = 0;
  let activeSources = [];
  let pendingStudent = null;
  let pendingAgent = null;
  let currentStep = 1;
  let paused = false;
  let pauseBusy = false;
  let studentTexts = null;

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

  function escapeHtml(value) {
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
  function setTextById(id, value) {
    const el = $(id);
    if (!el) return;
    const text = value == null ? '' : String(value);
    el.textContent = text;
    el.classList.toggle('hidden', !text);
  }
  function applyStudentTexts(raw, label) {
    studentTexts = normalizeStudentTexts(raw);
    const t = studentTexts;
    setTextById('intro-eyebrow', t.intro_eyebrow);
    setTextById('intro-title', t.intro_title);
    setTextById('intro-description', t.intro_description);
    setTextById('materials-title', t.materials_title);
    setTextById('materials-description', t.materials_description);
    setTextById('upload-title', t.materials_upload_title);
    setTextById('upload-text', t.materials_upload_text);
    setTextById('voice-ready-eyebrow', t.voice_eyebrow);
    setTextById('voice-live-eyebrow', t.voice_eyebrow);
    setTextById('voice-ready-title', t.voice_ready_title);
    setTextById('voice-ready-text', t.voice_ready_text);
    setTextById('voice-title', t.voice_title);
    setTextById('consent-heading', t.consent_heading);
    setTextById('consent-label', t.consent_label);
    setTextById('completion-eyebrow', t.completion_eyebrow);
    setTextById('completion-title', t.completion_title);
    setTextById('completion-text', t.completion_text);
    setTextById('completion-note', t.completion_note);
    const consentBtnEl = $('consent-btn');
    if (consentBtnEl) consentBtnEl.textContent = t.consent_button || DEFAULT_STUDENT_TEXTS.consent_button;
    const greetingEl = $('intro-greeting');
    if (greetingEl) {
      if (!t.intro_greeting) {
        greetingEl.innerHTML = '';
        greetingEl.classList.add('hidden');
      } else {
        greetingEl.classList.remove('hidden');
        greetingEl.innerHTML = escapeHtml(t.intro_greeting)
          .replace(/\{student\}/g, `<strong>${escapeHtml(label || 'студент')}</strong>`)
          .replace(/\n/g, '<br>');
      }
    }
    [1, 2, 3].forEach((n) => {
      const el = document.querySelector(`[data-step-label="${n}"]`);
      if (!el) return;
      const value = t[`step${n}_label`];
      el.textContent = value || '';
      el.classList.toggle('hidden', !value);
    });
    const stagesEl = $('intro-stages');
    if (stagesEl) {
      const steps = Array.isArray(t.intro_steps) ? t.intro_steps : [];
      stagesEl.classList.toggle('hidden', !steps.length);
      stagesEl.innerHTML = steps.map((step, index) => `<article class="stage-card">
        <span class="stage-num">${String(index + 1).padStart(2, '0')}</span>
        <div><h3></h3><p></p></div>
      </article>`).join('');
      steps.forEach((step, index) => {
        const card = stagesEl.children[index];
        if (!card) return;
        const title = card.querySelector('h3');
        const text = card.querySelector('p');
        if (title) title.textContent = step.title || '';
        if (text) text.textContent = step.text || '';
      });
    }
    document.title = `${t.intro_title || DEFAULT_STUDENT_TEXTS.intro_title} — Voice Defence`;
    setMicHint('normal');
  }
  function setMicHint(kind) {
    const t = studentTexts || DEFAULT_STUDENT_TEXTS;
    const text = kind === 'paused'
      ? t.voice_paused_hint
      : kind === 'unavailable'
        ? 'Микрофон недоступен — можно отвечать текстом.'
        : t.voice_mic_hint;
    micHint.textContent = text || '';
    micHint.classList.toggle('hidden', !text);
  }

  function setStatus(text, tone = '') {
    statusEl.textContent = text;
    statusEl.className = `status-pill ${tone}`.trim();
  }
  function showError(text) {
    errorBanner.textContent = text;
    errorBanner.classList.remove('hidden');
  }
  function clearError() {
    errorBanner.textContent = '';
    errorBanner.classList.add('hidden');
  }

  async function api(path, options = {}) {
    const resp = await fetch(path, options);
    let data = null;
    try { data = await resp.json(); } catch (_) {}
    if (!resp.ok) {
      const msg = (data && data.error && data.error.message) || `HTTP ${resp.status}`;
      throw new Error(msg);
    }
    return data;
  }

  function formatBytes(bytes) {
    const n = Number(bytes || 0);
    if (n < 1024) return `${n} Б`;
    if (n < 1024 * 1024) return `${Math.round(n / 1024)} КБ`;
    return `${(n / 1024 / 1024).toFixed(1)} МБ`;
  }
  function mb(bytes) {
    const n = Number(bytes || 0) / 1_000_000;
    return Number.isInteger(n) ? `${n} МБ` : `${n.toFixed(1)} МБ`;
  }

  function showFatal(text) {
    fatalText.textContent = text;
    loadingView.classList.add('hidden');
    wizardView.classList.add('hidden');
    completedView.classList.add('hidden');
    fatalView.classList.remove('hidden');
  }
  function showCompleted() {
    loadingView.classList.add('hidden');
    wizardView.classList.add('hidden');
    fatalView.classList.add('hidden');
    completedView.classList.remove('hidden');
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  function setStep(step) {
    currentStep = step;
    [step1, step2, step3].forEach((el, index) => {
      el.classList.toggle('hidden', index + 1 !== step);
    });
    document.querySelectorAll('.steps .step').forEach((el) => {
      const n = Number(el.dataset.step);
      el.classList.toggle('active', n === step);
      el.classList.toggle('done', n < step);
    });
    wizardView.classList.remove('hidden');
  }
  function showCallReady(note = '') {
    callLive.classList.add('hidden');
    callReady.classList.remove('hidden');
    readyNote.textContent = note;
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }
  function showCallLive() {
    callReady.classList.add('hidden');
    callLive.classList.remove('hidden');
  }

  function uploadAllowed() {
    return !!(pageData && pageData.consent_accepted && pageData.link &&
      (pageData.link.status === 'created' || pageData.link.status === 'opened'));
  }
  function canStart() {
    return !!(pageData && pageData.consent_accepted && pageData.link &&
      (pageData.link.status === 'opened' || pageData.link.status === 'in_progress') && !finished);
  }
  function updateControls() {
    if (!pageData) return;
    toVoiceBtn.disabled = !pageData.consent_accepted || finished;
    startBtn.disabled = !canStart() || callActive || finished;
    startBtn.textContent = pageData.link && pageData.link.status === 'in_progress'
      ? 'Продолжить голосовую защиту результатов'
      : 'Начать голосовую защиту результатов';
    finishBtn.disabled = !callActive || finishing || finished;
    pauseBtn.disabled = !callActive || finishing || finished || pauseBusy;
    pauseBtn.textContent = paused ? 'Продолжить запись' : 'Пауза записи';
    uploadArea.classList.toggle('hidden', !uploadAllowed());
    lockedNote.classList.toggle('hidden', uploadAllowed());
    if (!uploadAllowed() && pageData.link) {
      lockedNote.textContent = pageData.link.status === 'in_progress'
        ? 'Материалы уже приняты. Можно перейти к голосовой защите.'
        : 'Материалы уже приняты.';
    }
  }

  async function loadPage() {
    clearError();
    try {
      pageData = await api(`/api/v1/student/${token}`);
    } catch (err) {
      showFatal(err.message);
      return;
    }
    loadingView.classList.add('hidden');
    if (pageData.link.status === 'completed') {
      showCompleted();
      return;
    }

    const pipeline = pageData.pipeline || {};
    const label = (pageData.student_label || '').trim() || 'студент';
    applyStudentTexts(pipeline.student_texts || {}, label);
    consentText.textContent = pipeline.consent_text || '';
    allowedTypes.textContent = `Форматы: ${(pipeline.allowed_file_types || []).join(', ')}`;
    fileLimits.textContent =
      `До ${pipeline.max_files || 0} файлов · ${mb(pipeline.max_file_size_bytes)} на файл · ` +
      `${mb(pipeline.max_total_bytes)} всего`;

    if (pageData.consent_accepted) {
      consentCheckbox.checked = true;
      consentCheckbox.disabled = true;
      consentBtn.disabled = true;
      consentBtn.textContent = 'Согласие принято';
    }

    applySessionHistory(pageData.session);
    updateControls();
    if (!pageData.consent_accepted) {
      setStep(1);
      return;
    }
    if (pageData.link.status === 'in_progress') {
      setStep(3);
      showCallReady(resumeReadyNote());
    } else {
      setStep(2);
      await refreshFiles();
    }
  }

  async function refreshFiles() {
    try {
      const data = await api(`/api/v1/student/${token}/files`);
      fileList.innerHTML = '';
      if (!data.items.length) {
        const empty = document.createElement('p');
        empty.className = 'muted';
        empty.textContent = 'Файлы пока не загружены.';
        fileList.appendChild(empty);
        return;
      }
      for (const file of data.items) {
        const row = document.createElement('div');
        row.className = 'file-item';

        const icon = document.createElement('div');
        icon.className = 'file-icon';
        const ext = (file.name.split('.').pop() || '?').slice(0, 4).toUpperCase();
        icon.textContent = ext;

        const info = document.createElement('div');
        info.className = 'file-info';
        const name = document.createElement('div');
        name.className = 'file-name';
        name.textContent = file.name;
        const meta = document.createElement('div');
        meta.className = 'file-meta';
        meta.textContent = `${file.kind} · ${formatBytes(file.size_bytes)}`;
        info.append(name, meta);
        row.append(icon, info);

        if (uploadAllowed()) {
          const del = document.createElement('button');
          del.className = 'file-remove';
          del.type = 'button';
          del.textContent = 'Удалить';
          del.addEventListener('click', async () => {
            if (!confirm('Удалить файл?')) return;
            try {
              await api(`/api/v1/student/${token}/files/${file.id}`, { method: 'DELETE' });
              await refreshFiles();
            } catch (err) { showError(err.message); }
          });
          row.appendChild(del);
        }
        fileList.appendChild(row);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  async function uploadFiles(files) {
    if (!files.length) return;
    if (!uploadAllowed()) {
      showError('Загрузка материалов сейчас недоступна.');
      return;
    }
    clearError();
    let uploaded = 0;
    try {
      for (const file of files) {
        uploadProgress.textContent = `Загрузка ${uploaded + 1} из ${files.length}: ${file.name}`;
        const form = new FormData();
        form.append('file', file);
        await api(`/api/v1/student/${token}/files`, { method: 'POST', body: form });
        uploaded += 1;
      }
      uploadProgress.textContent = uploaded === files.length
        ? 'Файлы загружены.'
        : `Загружено ${uploaded} из ${files.length}.`;
      await refreshFiles();
    } catch (err) {
      uploadProgress.textContent = '';
      showError(err.message);
    } finally {
      fileInput.value = '';
    }
  }

  // ---------- consent ----------
  consentCheckbox.addEventListener('change', () => {
    consentBtn.disabled = !consentCheckbox.checked;
  });
  consentBtn.addEventListener('click', async () => {
    clearError();
    if (!consentCheckbox.checked) return;
    try {
      await api(`/api/v1/student/${token}/consent`, { method: 'POST' });
      pageData.consent_accepted = true;
      consentCheckbox.disabled = true;
      consentBtn.disabled = true;
      consentBtn.textContent = 'Согласие принято';
      setStep(2);
      updateControls();
      await refreshFiles();
    } catch (err) { showError(err.message); }
  });

  // ---------- files ----------
  dropzone.addEventListener('click', () => {
    if (uploadAllowed()) fileInput.click();
  });
  dropzone.addEventListener('keydown', (event) => {
    if ((event.key === 'Enter' || event.key === ' ') && uploadAllowed()) {
      event.preventDefault();
      fileInput.click();
    }
  });
  ['dragenter', 'dragover'].forEach((name) => {
    dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.add('dragging');
    });
  });
  ['dragleave', 'drop'].forEach((name) => {
    dropzone.addEventListener(name, (event) => {
      event.preventDefault();
      dropzone.classList.remove('dragging');
    });
  });
  dropzone.addEventListener('drop', (event) => {
    uploadFiles(Array.from(event.dataTransfer.files || []));
  });
  fileInput.addEventListener('change', () => {
    uploadFiles(Array.from(fileInput.files || []));
  });

  // ---------- audio helpers ----------
  function downsampleBuffer(buffer, inputRate, outputRate) {
    if (inputRate === outputRate) return buffer;
    const ratio = inputRate / outputRate;
    const newLength = Math.round(buffer.length / ratio);
    const result = new Float32Array(newLength);
    let offsetResult = 0;
    let offsetBuffer = 0;
    while (offsetResult < result.length) {
      const nextOffsetBuffer = Math.min(buffer.length, Math.round((offsetResult + 1) * ratio));
      let accum = 0, count = 0;
      for (let i = offsetBuffer; i < nextOffsetBuffer; i++) { accum += buffer[i]; count++; }
      result[offsetResult] = count ? accum / count : 0;
      offsetResult++;
      offsetBuffer = nextOffsetBuffer;
    }
    return result;
  }
  function floatTo16BitPCM(input) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i++) {
      const s = Math.max(-1, Math.min(1, input[i]));
      out[i] = s < 0 ? s * 0x8000 : s * 0x7fff;
    }
    return out;
  }
  function arrayBufferToBase64(buffer) {
    const bytes = new Uint8Array(buffer);
    let binary = '';
    const chunk = 0x8000;
    for (let i = 0; i < bytes.length; i += chunk) {
      binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
    }
    return btoa(binary);
  }
  function base64ToInt16(b64) {
    const binary = atob(b64);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return new Int16Array(bytes.buffer);
  }
  async function ensureAudioCtx() {
    if (!audioCtx) {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      audioCtx = new Ctx();
    }
    if (audioCtx.state === 'suspended') await audioCtx.resume();
    return audioCtx;
  }
  async function prepareMicrophone() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return false;
    }
    try {
      if (!micStream) {
        micStream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
        });
      }
      await ensureAudioCtx();
      return true;
    } catch (err) {
      return false;
    }
  }
  async function startCapture() {
    if (capturing || !micStream) return;
    const ctx = await ensureAudioCtx();
    captureSource = ctx.createMediaStreamSource(micStream);
    captureProcessor = ctx.createScriptProcessor(4096, 1, 1);
    captureGain = ctx.createGain();
    captureGain.gain.value = 0;
    captureSource.connect(captureProcessor);
    captureProcessor.connect(captureGain);
    captureGain.connect(ctx.destination);
    capturing = true;
    captureProcessor.onaudioprocess = (event) => {
      if (!capturing || !ws || ws.readyState !== WebSocket.OPEN) return;
      const input = event.inputBuffer.getChannelData(0);
      const down = downsampleBuffer(input, ctx.sampleRate, 16000);
      const pcm = floatTo16BitPCM(down);
      ws.send(JSON.stringify({ type: 'audio', data: arrayBufferToBase64(pcm.buffer) }));
    };
  }
  function stopCapture() {
    capturing = false;
    if (captureProcessor) {
      captureProcessor.onaudioprocess = null;
      try { captureProcessor.disconnect(); } catch (_) {}
    }
    if (captureSource) { try { captureSource.disconnect(); } catch (_) {} }
    if (captureGain) { try { captureGain.disconnect(); } catch (_) {} }
    if (micStream) {
      micStream.getTracks().forEach((track) => track.stop());
    }
    captureProcessor = null;
    captureSource = null;
    captureGain = null;
    micStream = null;
  }
  function stopPlayback() {
    for (const source of activeSources) {
      try { source.stop(); } catch (_) {}
    }
    activeSources = [];
    nextPlayTime = 0;
  }
  function agentIsPlaying() {
    return activeSources.length > 0 || (audioCtx && nextPlayTime > audioCtx.currentTime + 0.05);
  }
  function bargeInFromUserSpeech() {
    stopPlayback();
    discardAgent = true;
    if (pendingAgent) {
      markInterrupted(pendingAgent);
      pendingAgent = null;
    }
    setStatus('Слушаю вас…');
  }
  function playAgentAudio(msg) {
    if (!audioCtx) return;
    try {
      const int16 = base64ToInt16(msg.data);
      const f32 = new Float32Array(int16.length);
      for (let i = 0; i < int16.length; i++) f32[i] = int16[i] / 32768;
      const sampleRate = msg.sample_rate || 24000;
      const buffer = audioCtx.createBuffer(1, f32.length, sampleRate);
      buffer.copyToChannel(f32, 0);
      const source = audioCtx.createBufferSource();
      source.buffer = buffer;
      source.connect(audioCtx.destination);
      const start = Math.max(audioCtx.currentTime, nextPlayTime);
      source.start(start);
      nextPlayTime = start + buffer.duration;
      activeSources.push(source);
      source.onended = () => { activeSources = activeSources.filter((s) => s !== source); };
    } catch (err) {
      console.warn('Audio playback error', err);
    }
  }

  // ---------- transcript ----------
  function scrollTranscript() {
    transcript.scrollTop = transcript.scrollHeight;
  }
  function createBubble(role) {
    const root = document.createElement('div');
    root.className = `bubble ${role}`;
    const meta = document.createElement('div');
    meta.className = 'bubble-meta';
    meta.textContent = role === 'student' ? 'Вы' : 'Экзаменатор';
    const text = document.createElement('div');
    text.className = 'bubble-text';
    root.append(meta, text);
    transcript.appendChild(root);
    scrollTranscript();
    return { root, meta, textEl: text, text: '' };
  }
  function pendingFor(role) {
    return role === 'student' ? pendingStudent : pendingAgent;
  }
  function setPendingFor(role, value) {
    if (role === 'student') pendingStudent = value;
    else pendingAgent = value;
  }
  function appendPending(role, delta) {
    if (!delta) return;
    let pending = pendingFor(role);
    if (!pending) {
      pending = createBubble(role);
      setPendingFor(role, pending);
    }
    pending.text += delta;
    pending.textEl.textContent = pending.text;
    scrollTranscript();
  }
  function finalizePending(role, fullText) {
    let pending = pendingFor(role);
    if (!pending) {
      pending = createBubble(role);
      setPendingFor(role, pending);
    }
    if (fullText) pending.text = fullText;
    pending.textEl.textContent = pending.text;
    if (!pending.text) {
      pending.root.remove();
    }
    setPendingFor(role, null);
    scrollTranscript();
  }
  function appendComplete(role, text) {
    const bubble = createBubble(role);
    bubble.text = text;
    bubble.textEl.textContent = text;
    scrollTranscript();
  }
  function markInterrupted(bubble) {
    if (!bubble) return;
    bubble.root.classList.add('bubble-interrupted');
    const note = document.createElement('span');
    note.className = 'bubble-note';
    note.textContent = 'прервано';
    bubble.meta.appendChild(note);
  }
  function resetConversation() {
    transcript.innerHTML = '';
    pendingStudent = null;
    pendingAgent = null;
    discardAgent = false;
    nextPlayTime = 0;
  }
  function populateConversation(turns) {
    resetConversation();
    (turns || []).forEach((turn) => {
      const text = String((turn && turn.text) || '');
      if (!text.trim()) return;
      appendComplete(turn.role === 'agent' ? 'agent' : 'student', text);
    });
  }
  function renderResumeHistory(turns) {
    resumeHistoryList.innerHTML = '';
    const items = (turns || []).filter((turn) => String((turn && turn.text) || '').trim());
    items.forEach((turn) => {
      const role = turn.role === 'agent' ? 'agent' : 'student';
      const row = document.createElement('div');
      row.className = `resume-turn ${role}`;
      const roleEl = document.createElement('span');
      roleEl.className = 'role';
      roleEl.textContent = role === 'agent' ? 'Экзаменатор' : 'Вы';
      const textEl = document.createElement('span');
      textEl.textContent = turn.text;
      row.append(roleEl, textEl);
      resumeHistoryList.appendChild(row);
    });
    resumeHistory.classList.toggle('hidden', !items.length);
  }
  function applySessionHistory(session) {
    const turns = session && Array.isArray(session.turns) ? session.turns : [];
    renderResumeHistory(turns);
    if (turns.length) {
      populateConversation(turns);
    } else {
      resetConversation();
    }
  }
  function resumeReadyNote() {
    if (!pageData || !pageData.link || pageData.link.status !== 'in_progress') return '';
    const turns = (pageData.session && pageData.session.turns) || [];
    return turns.length
      ? 'Сессия уже начата. История ниже — можно продолжить с того места, где остановились.'
      : 'У вас есть незавершённая попытка. Нажмите кнопку, чтобы продолжить.';
  }

  // ---------- websocket ----------
  function openSocket() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    ws = new WebSocket(`${proto}://${location.host}/ws/student/${token}/call`);
    callActive = true;
    finishing = false;
    paused = false;
    pauseBusy = false;
    finishBtn.disabled = true;
    pauseBtn.disabled = true;
    retryBox.classList.add('hidden');
    setStatus('Подключение…');
    setMicHint(micStream ? 'normal' : 'unavailable');

    ws.onopen = () => {
      ws.send(JSON.stringify({ type: 'start' }));
    };
    ws.onmessage = (event) => {
      try { handleMessage(JSON.parse(event.data)); } catch (err) { console.error(err); }
    };
    ws.onerror = () => {
      showError('Ошибка соединения. Попробуйте начать защиту ещё раз.');
    };
    ws.onclose = (event) => {
      const wasFinished = finished;
      stopCapture();
      stopPlayback();
      callActive = false;
      finishing = false;
      paused = false;
      pauseBusy = false;
      finishBtn.disabled = true;
      pauseBtn.disabled = true;
      if (wasFinished) return;
      if (event.code === 4401 || event.code === 4409) {
        setStatus('Недоступно', 'error');
        showFatal('Ссылка недоступна или защита уже завершена.');
      } else {
        setStatus('Соединение прервано', 'warn');
        retryBox.classList.remove('hidden');
        updateControls();
      }
    };
  }

  function handleMessage(msg) {
    switch (msg.type) {
      case 'session_created':
        callActive = true;
        finishBtn.disabled = false;
        pauseBtn.disabled = false;
        setStatus('Соединение установлено');
        startCapture();
        break;
      case 'history':
        populateConversation(msg.turns || []);
        if (pageData) {
          pageData.session = pageData.session || { id: msg.session_id || null, turns: [] };
          pageData.session.turns = msg.turns || [];
        }
        break;
      case 'ready':
        if (!paused) setStatus('Можно говорить', 'ok');
        break;
      case 'user_speech_started':
        if (paused) break;
        if (agentIsPlaying() || pendingAgent) bargeInFromUserSpeech();
        else setStatus('Слушаю вас…');
        break;
      case 'user_transcript':
        if (agentIsPlaying() || pendingAgent) bargeInFromUserSpeech();
        if (msg.final) finalizePending('student', msg.text || '');
        else appendPending('student', msg.text || '');
        break;
      case 'agent_text':
        if (discardAgent) break;
        if (msg.final) finalizePending('agent', msg.text || '');
        else appendPending('agent', msg.text || '');
        break;
      case 'agent_audio':
        if (!discardAgent) playAgentAudio(msg);
        break;
      case 'agent_turn_start':
        stopPlayback();
        if (paused) {
          discardAgent = true;
          break;
        }
        discardAgent = false;
        if (pendingAgent) finalizePending('agent', null);
        setStatus('Экзаменатор отвечает…');
        break;
      case 'agent_turn_end':
        if (paused) break;
        if (pendingAgent) finalizePending('agent', null);
        setStatus('Ваша очередь', 'ok');
        break;
      case 'interrupted':
        stopPlayback();
        discardAgent = true;
        if (pendingAgent) {
          markInterrupted(pendingAgent);
          pendingAgent = null;
        }
        if (!paused) setStatus('Слушаю вас…');
        break;
      case 'finished':
        finished = true;
        finishing = false;
        callActive = false;
        paused = false;
        pauseBusy = false;
        stopCapture();
        stopPlayback();
        finishBtn.disabled = true;
        pauseBtn.disabled = true;
        setStatus('Защита завершена', 'ok');
        setTimeout(() => {
          try { if (ws) ws.close(); } catch (_) {}
          showCompleted();
        }, 350);
        break;
      case 'error':
        showError(`${msg.code || 'error'}: ${msg.message || 'Не удалось продолжить диалог'}`);
        setStatus('Ошибка', 'error');
        break;
      default:
        break;
    }
  }

  async function beginDefense() {
    clearError();
    if (!canStart()) {
      showError('Сейчас нельзя начать защиту: проверьте согласие и статус ссылки.');
      return;
    }
    if (callActive || ws) return;
    finished = false;
    finishing = false;
    paused = false;
    pauseBusy = false;
    discardAgent = false;
    const historyTurns = pageData && pageData.session && Array.isArray(pageData.session.turns)
      ? pageData.session.turns
      : [];
    if (historyTurns.length) populateConversation(historyTurns);
    else resetConversation();
    setStep(3);
    showCallLive();
    finishBtn.disabled = true;
    pauseBtn.disabled = true;
    setStatus('Подключение…');
    retryBox.classList.add('hidden');

    const micOk = await prepareMicrophone();
    if (!micOk) {
      showError('Нет доступа к микрофону. Можно отвечать текстом — откройте «Ответить текстом».');
    }
    openSocket();
  }

  startBtn.addEventListener('click', beginDefense);

  toVoiceBtn.addEventListener('click', () => {
    clearError();
    setStep(3);
    showCallReady(resumeReadyNote());
    updateControls();
  });

  toMaterialsBtn.addEventListener('click', () => {
    clearError();
    setStep(2);
    updateControls();
    refreshFiles();
  });

  async function togglePause() {
    if (!ws || ws.readyState !== WebSocket.OPEN || !callActive || finishing || finished || pauseBusy) return;
    pauseBusy = true;
    updateControls();
    try {
      if (!paused) {
        paused = true;
        stopCapture();
        stopPlayback();
        discardAgent = true;
        if (pendingAgent) {
          markInterrupted(pendingAgent);
          pendingAgent = null;
        }
        ws.send(JSON.stringify({ type: 'pause' }));
        setStatus('Запись на паузе', 'warn');
        setMicHint('paused');
      } else {
        paused = false;
        ws.send(JSON.stringify({ type: 'resume' }));
        const micOk = await prepareMicrophone();
        if (!micOk) {
          showError('Нет доступа к микрофону. Можно отвечать текстом.');
        } else {
          await startCapture();
        }
        setMicHint('normal');
        setStatus('Можно говорить', 'ok');
      }
    } finally {
      pauseBusy = false;
      updateControls();
    }
  }

  pauseBtn.addEventListener('click', togglePause);

  finishBtn.addEventListener('click', () => {
    if (!ws || ws.readyState !== WebSocket.OPEN || finishing || finished) return;
    finishing = true;
    finishBtn.disabled = true;
    setStatus('Завершаем…');
    ws.send(JSON.stringify({ type: 'finish' }));
    stopCapture();
    stopPlayback();
  });

  sendTextBtn.addEventListener('click', sendText);
  textInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      sendText();
    }
  });
  function sendText() {
    const text = textInput.value.trim();
    if (!text) return;
    if (paused) {
      showError('Запись на паузе. Нажмите «Продолжить запись», чтобы отвечать.');
      return;
    }
    if (!ws || ws.readyState !== WebSocket.OPEN || finished) {
      showError('Соединение ещё не установлено.');
      return;
    }
    if (pendingStudent) finalizePending('student', null);
    ws.send(JSON.stringify({ type: 'text', text }));
    appendComplete('student', text);
    textInput.value = '';
  }

  retryBtn.addEventListener('click', async () => {
    clearError();
    retryBox.classList.add('hidden');
    if (ws) {
      ws.onclose = null;
      ws.onmessage = null;
      ws.onerror = null;
      try { ws.close(); } catch (_) {}
    }
    ws = null;
    callActive = false;
    finishing = false;
    paused = false;
    pauseBusy = false;
    stopCapture();
    stopPlayback();
    finishBtn.disabled = true;
    pauseBtn.disabled = true;
    await loadPage();
  });

  loadPage();
})();

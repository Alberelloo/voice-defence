(() => {
  const token = location.pathname.split('/').filter(Boolean).pop();
  const statusEl = document.getElementById('status');
  const errorEl = document.getElementById('error');
  const consentTextEl = document.getElementById('consent-text');
  const consentCheckbox = document.getElementById('consent-checkbox');
  const consentBtn = document.getElementById('consent-btn');
  const allowedTypesEl = document.getElementById('allowed-types');
  const fileLimitsEl = document.getElementById('file-limits');
  const fileInput = document.getElementById('file-input');
  const uploadStatusEl = document.getElementById('upload-status');
  const fileListEl = document.getElementById('file-list');
  const startBtn = document.getElementById('start-btn');
  const interruptBtn = document.getElementById('interrupt-btn');
  const finishBtn = document.getElementById('finish-btn');
  const transcriptEl = document.getElementById('transcript');
  const textInput = document.getElementById('text-input');
  const sendTextBtn = document.getElementById('send-text-btn');

  let pageData = null;
  let ws = null;
  let audioCtx = null;
  let micStream = null;
  let captureSource = null;
  let captureProcessor = null;
  let captureGain = null;
  let capturing = false;
  let nextPlayTime = 0;
  let activeSources = [];
  let pendingStudent = null;
  let pendingAgent = null;
  let callActive = false;

  function setStatus(text) { statusEl.textContent = text; }
  function showError(text) { errorEl.textContent = text; errorEl.classList.remove('hidden'); }
  function clearError() { errorEl.textContent = ''; errorEl.classList.add('hidden'); }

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

  function uploadAllowed() {
    return !!(pageData && pageData.consent_accepted &&
      pageData.link && (pageData.link.status === 'created' || pageData.link.status === 'opened'));
  }

  function canStart() {
    return !!(pageData && pageData.consent_accepted && pageData.link &&
      (pageData.link.status === 'opened' || pageData.link.status === 'in_progress'));
  }

  function updateControls() {
    if (!pageData) return;
    startBtn.disabled = callActive || !canStart();
    interruptBtn.disabled = !callActive;
    finishBtn.disabled = !callActive;
    fileInput.disabled = !uploadAllowed();
  }

  async function loadPage() {
    try {
      pageData = await api(`/api/v1/student/${token}`);
    } catch (err) {
      setStatus('Ошибка');
      showError(err.message);
      return;
    }
    consentTextEl.textContent = pageData.pipeline.consent_text || '';
    allowedTypesEl.textContent = (pageData.pipeline.allowed_file_types || []).join(', ');
    fileLimitsEl.textContent = `до ${pageData.pipeline.max_files} файлов, ` +
      `${Math.round((pageData.pipeline.max_file_size_bytes || 0) / 1024 / 1024)} МБ на файл, ` +
      `${Math.round((pageData.pipeline.max_total_bytes || 0) / 1024 / 1024)} МБ всего`;
    if (pageData.consent_accepted) {
      consentCheckbox.checked = true;
      consentCheckbox.disabled = true;
      consentBtn.disabled = true;
      consentBtn.textContent = 'Согласие принято';
    }
    if (pageData.link.status === 'completed') {
      setStatus('Защита завершена');
      appendSystem('Сессия уже завершена.');
    } else if (pageData.link.status === 'in_progress') {
      setStatus('Сессия активна — можно продолжить');
    } else {
      setStatus('Готово к сдаче');
    }
    updateControls();
    await refreshFiles();
  }

  async function refreshFiles() {
    try {
      const data = await api(`/api/v1/student/${token}/files`);
      fileListEl.innerHTML = '';
      for (const file of data.items) {
        const li = document.createElement('li');
        li.className = 'file-item';
        const name = document.createElement('span');
        name.textContent = `${file.name} (${file.kind}, ${file.size_bytes} Б)`;
        li.appendChild(name);
        if (uploadAllowed()) {
          const del = document.createElement('button');
          del.className = 'danger';
          del.textContent = 'Удалить';
          del.addEventListener('click', async () => {
            if (!confirm('Удалить файл?')) return;
            try { await api(`/api/v1/student/${token}/files/${file.id}`, { method: 'DELETE' }); await refreshFiles(); }
            catch (err) { showError(err.message); }
          });
          li.appendChild(del);
        }
        fileListEl.appendChild(li);
      }
    } catch (err) {
      showError(err.message);
    }
  }

  consentBtn.addEventListener('click', async () => {
    if (!consentCheckbox.checked) { showError('Нужно отметить согласие'); return; }
    try {
      await api(`/api/v1/student/${token}/consent`, { method: 'POST' });
      pageData.consent_accepted = true;
      consentCheckbox.disabled = true;
      consentBtn.disabled = true;
      consentBtn.textContent = 'Согласие принято';
      clearError();
      updateControls();
    } catch (err) { showError(err.message); }
  });

  fileInput.addEventListener('change', async () => {
    const files = Array.from(fileInput.files || []);
    if (!files.length) return;
    uploadStatusEl.textContent = 'Загрузка…';
    try {
      for (const file of files) {
        const fd = new FormData();
        fd.append('file', file);
        await api(`/api/v1/student/${token}/files`, { method: 'POST', body: fd });
      }
      uploadStatusEl.textContent = 'Загружено';
      fileInput.value = '';
      await refreshFiles();
    } catch (err) {
      uploadStatusEl.textContent = '';
      showError(err.message);
    }
  });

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

  async function startCapture() {
    if (capturing) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      showError('Микрофон не поддерживается браузером. Используйте текстовый ввод.');
      return;
    }
    try {
      micStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
      });
    } catch (err) {
      showError('Нет доступа к микрофону: ' + err.message + '. Можно отвечать текстом.');
      return;
    }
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
    if (micStream) { micStream.getTracks().forEach(t => t.stop()); }
    captureProcessor = null;
    captureSource = null;
    captureGain = null;
    micStream = null;
  }

  function stopPlayback() {
    for (const src of activeSources) { try { src.stop(); } catch (_) {} }
    activeSources = [];
    nextPlayTime = 0;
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
      source.onended = () => { activeSources = activeSources.filter(s => s !== source); };
    } catch (err) {
      console.warn('Audio playback error', err);
    }
  }

  function appendMessage(role, text) {
    const el = document.createElement('div');
    el.className = `msg ${role}`;
    el.textContent = text;
    transcriptEl.appendChild(el);
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
    return el;
  }

  function appendSystem(text) { appendMessage('system', text); }

  function setPending(role, text) {
    const key = role === 'student' ? 'pendingStudent' : 'pendingAgent';
    let el = role === 'student' ? pendingStudent : pendingAgent;
    if (!el) {
      el = appendMessage(role, text);
      if (role === 'student') pendingStudent = el; else pendingAgent = el;
    } else {
      el.textContent = text;
    }
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  function finalizePending(role, text) {
    let el = role === 'student' ? pendingStudent : pendingAgent;
    if (!el) el = appendMessage(role, text);
    else el.textContent = text;
    if (role === 'student') pendingStudent = null; else pendingAgent = null;
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }

  function handleMessage(msg) {
    switch (msg.type) {
      case 'session_created':
        setStatus('Соединение установлено');
        startCapture();
        break;
      case 'ready':
        setStatus('Можно говорить');
        break;
      case 'user_transcript':
        if (msg.final) finalizePending('student', msg.text || '');
        else setPending('student', msg.text || '');
        break;
      case 'agent_text':
        if (msg.final) finalizePending('agent', msg.text || '');
        else setPending('agent', msg.text || '');
        break;
      case 'agent_audio':
        playAgentAudio(msg);
        break;
      case 'interrupted':
        setStatus('Агент остановлен');
        break;
      case 'error':
        showError(`${msg.code || 'error'}: ${msg.message || ''}`);
        break;
      case 'finished':
        if (pageData && pageData.link) pageData.link.status = 'completed';
        setStatus('Защита завершена');
        stopCapture();
        stopPlayback();
        callActive = false;
        updateControls();
        if (ws) { try { ws.close(); } catch (_) {} }
        break;
      default:
        break;
    }
  }

  async function startCall() {
    clearError();
    if (!pageData.consent_accepted) { showError('Сначала примите согласие'); return; }
    await ensureAudioCtx();
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    ws = new WebSocket(`${proto}://${location.host}/ws/student/${token}/call`);
    callActive = true;
    updateControls();
    ws.onopen = () => {
      setStatus('Подключение…');
      ws.send(JSON.stringify({ type: 'start' }));
    };
    ws.onmessage = (event) => {
      try { handleMessage(JSON.parse(event.data)); } catch (err) { console.error(err); }
    };
    ws.onerror = () => showError('Ошибка WebSocket');
    ws.onclose = (event) => {
      stopCapture();
      stopPlayback();
      if (callActive) {
        callActive = false;
        if (event.code === 4401 || event.code === 4409) {
          showError(`Ссылка недоступна (код ${event.code})`);
        }
        updateControls();
        setStatus(`Соединение закрыто (${event.code})`);
      }
    };
  }

  startBtn.addEventListener('click', startCall);

  interruptBtn.addEventListener('click', () => {
    stopPlayback();
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: 'interrupt' }));
    setStatus('Перебито');
  });

  finishBtn.addEventListener('click', () => {
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify({ type: 'finish' }));
      setStatus('Завершение…');
    }
    stopCapture();
    stopPlayback();
    interruptBtn.disabled = true;
    finishBtn.disabled = true;
  });

  sendTextBtn.addEventListener('click', () => sendText());
  textInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { event.preventDefault(); sendText(); }
  });

  function sendText() {
    const text = textInput.value.trim();
    if (!text) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) { showError('Соединение не установлено'); return; }
    ws.send(JSON.stringify({ type: 'text', text }));
    appendMessage('student', text);
    textInput.value = '';
  }

  loadPage();
})();

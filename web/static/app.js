(function () {
  'use strict';

  const LS_BASE = {
    sessions: 'pulsenet.sessions.v1',
    msgs: 'pulsenet.msgs.v1.',
    current: 'pulsenet.current.v1',
    settings: 'pulsenet.settings.v1',
  };
  // Ключи localStorage получают префикс uid после проверки сессии: чаты разных
  // аккаунтов на одном браузере не смешиваются.
  let LS = { ...LS_BASE };
  const DEFAULTS = {
    compact: false,
    fontSize: 'm',
    autoScroll: true,
    enterSends: true,
    showReasoning: false,
    webSearch: false,
    model: '',
    ttsVoice: '',        // пусто = голос сервера по умолчанию
    ttsFinalOnly: false, // озвучивать только готовый ответ, не по ходу стрима
    // Голосовой режим
    voiceSttSource: 'auto',    // auto | server | browser
    voiceLang: 'ru',          // ru | en
    voiceVadThreshold: 0.02,  // RMS-порог речи
    voicePauseMs: 2000,       // пауза перед отправкой
    voiceAutoSpeak: true,     // озвучивать ответ
    voiceBargeIn: true,       // прерывать ответ голосом
    voiceBargeInMode: 'cut',  // cut — оборвать сразу, finish — досказать фразу, duck — только приглушать
    voiceModel: '',          // отдельная (лёгкая) модель для голосовых ответов
    voiceBrief: true,        // просить у модели краткий ответ для озвучки
    updatedAt: 0,        // для синхронизации с сервером: побеждает более свежая копия
  };
  // Команды: серверные уходят в чат, local — выполняются в интерфейсе.
  const COMMANDS = [
    { name: 'search', arg: 'запрос', hint: 'поиск в интернете и ответ по источникам' },
    { name: 'fetch', arg: 'адрес', hint: 'прочитать страницу и ответить по ней' },
    { name: 'memory', arg: 'запрос', hint: 'найти в памяти факты и фрагменты' },
    { name: 'remember', arg: 'текст', hint: 'сохранить в память' },
    { name: 'chatmem', hint: 'чат → память: документ + факты, без дублей', local: true },
    { name: 'find', arg: 'запрос', hint: 'поиск по памяти в панели: факты, фрагменты, путь мысли', local: true },
    { name: 'graph', hint: 'карта нейронов памяти', local: true },
    { name: 'new', hint: 'новый чат', local: true },
  ];
  const SUGGESTIONS = [
    { title: 'Что ты помнишь?', prompt: 'Что ты знаешь обо мне и моих предпочтениях?' },
    { title: 'Поиск по памяти', prompt: '/find', local: true, hint: 'факты, фрагменты и путь мысли' },
    { title: 'Поиск в интернете', prompt: '/search ', fill: true, hint: 'введите запрос после команды' },
    { title: 'Сохранить в память', prompt: '/remember ', fill: true, hint: 'напишите, что запомнить' },
    { title: 'Чат в память', prompt: '/chatmem', local: true, hint: 'извлечь факты из всего диалога' },
    { title: 'Карта нейронов', prompt: '/graph', local: true, hint: 'как растёт память' },
  ];
  const PALETTE = ['#a6bfe0', '#4cc38a', '#e0a458', '#e5544f', '#c58af9', '#7fd2e8', '#f28db2', '#b5c77a'];
  const ICON_SEND = '<svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M22 2 11 13"/><path d="m22 2-7 20-4-9-9-4Z"/></svg>';
  const ICON_STOP = '<svg viewBox="0 0 24 24" width="16" height="16" fill="currentColor" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
  const ICON_COPY = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  const ICON_REFRESH = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 11a8 8 0 1 0-2.3 6.7"/><path d="M20 5v6h-6"/></svg>';
  const ICON_SPEAK = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 5 6 9H2v6h4l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.5 5.5a9 9 0 0 1 0 13"/></svg>';
  const ICON_MIC = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';

  const $ = (id) => document.getElementById(id);
  const els = {
    app: $('app'), sidebar: $('sidebar'), scrim: $('scrim'), statusDot: $('statusDot'),
    sessionList: $('sessionList'), searchInput: $('searchInput'), newChatBtn: $('newChatBtn'),
    chatTitle: $('chatTitle'), chatSub: $('chatSub'), modelChip: $('modelChip'), modelName: $('modelName'),
    renameBtn: $('renameBtn'), exportBtn: $('exportBtn'), clearBtn: $('clearBtn'), deleteBtn: $('deleteBtn'),
    drawerBtn: $('drawerBtn'), menuBtn: $('menuBtn'), messages: $('messages'), inner: $('inner'),
    scrollBottomBtn: $('scrollBottomBtn'), input: $('input'), sendBtn: $('sendBtn'), counter: $('counter'),
    hint: $('hint'), reasonBtn: $('reasonBtn'), webTool: $('webTool'), composer: $('composer'),
    attachBtn: $('attachBtn'), fileInput: $('fileInput'), attachList: $('attachList'),
    dropOverlay: $('dropOverlay'), composerWrap: document.querySelector('.composer-wrap'),
    voiceBtn: $('voiceBtn'), voiceBtnLabel: $('voiceBtnLabel'),
    voiceModeBtn: $('voiceModeBtn'), voiceState: $('voiceState'),
    sbStat: $('sbStat'), settingsBtn: $('settingsBtn'),
    modelSelect: $('modelSelect'), metrics: $('metrics'), metricSpeed: $('metricSpeed'),
    metricTokens: $('metricTokens'), metricTime: $('metricTime'),
    authUser: $('authUser'), userEmail: $('userEmail'), logoutBtn: $('logoutBtn'),
    cmdPop: $('cmdPop'),
    drawer: $('drawer'), drawerScrim: $('drawerScrim'), drawerClose: $('drawerClose'), drawerSub: $('drawerSub'),
    factsReload: $('factsReload'), factsMeta: $('factsMeta'), factsList: $('factsList'),
    searchForm: $('searchForm'), searchQuery: $('searchQuery'), searchResults: $('searchResults'),
    searchThought: $('searchThought'), searchArchived: $('searchArchived'), searchK: $('searchK'),
    searchSummary: $('searchSummary'),
    ingestText: $('ingestText'), ingestBtn: $('ingestBtn'), ingestOut: $('ingestOut'),
    graphReload: $('graphReload'), graphLive: $('graphLive'), graphStats: $('graphStats'),
    graphPaths: $('graphPaths'), graphTrace: $('graphTrace'), graphNotes: $('graphNotes'),
    graphVoice: $('graphVoice'), graphSpeakBtn: $('graphSpeakBtn'),
    chainStartBtn: $('chainStartBtn'), chainNextBtn: $('chainNextBtn'),
    chainReply: $('chainReply'), chainBar: $('chainBar'),
    chainView: $('chainView'), chainStatus: $('chainStatus'),
    graphRelayout: $('graphRelayout'),
    graphThinkForm: $('graphThinkForm'), graphThinkQuery: $('graphThinkQuery'),
    graphThinkGoal: $('graphThinkGoal'),
    graphStage: $('graphStage'), graphCanvas: $('graphCanvas'), graphEmpty: $('graphEmpty'),
    graphZoomIn: $('graphZoomIn'), graphZoomOut: $('graphZoomOut'), graphZoomReset: $('graphZoomReset'),
    graphFullscreen: $('graphFullscreen'),
    graphLegend: $('graphLegend'), graphGrowth: $('graphGrowth'), graphDetail: $('graphDetail'),
    statusReload: $('statusReload'), consolidateBtn: $('consolidateBtn'), statusGrid: $('statusGrid'),
    errorsBox: $('errorsBox'), sleepOut: $('sleepOut'),
    selfdevReload: $('selfdevReload'), selfdevMeta: $('selfdevMeta'), selfdevStats: $('selfdevStats'),
    selfdevEpisodes: $('selfdevEpisodes'), selfdevSkills: $('selfdevSkills'),
    consensusQuestion: $('consensusQuestion'), consensusBtn: $('consensusBtn'), consensusOut: $('consensusOut'),
    settingsDialog: $('settingsDialog'), setCompact: $('setCompact'), setFontSize: $('setFontSize'),
    setAutoScroll: $('setAutoScroll'), setEnterSends: $('setEnterSends'), setReasoning: $('setReasoning'),
    openVoiceSettings: $('openVoiceSettings'), voiceDialog: $('voiceDialog'),
    voiceSttStatus: $('voiceSttStatus'), voiceSttRefresh: $('voiceSttRefresh'),
    voiceSttSource: $('voiceSttSource'), voiceLang: $('voiceLang'),
    voiceVad: $('voiceVad'), voiceVadValue: $('voiceVadValue'), voicePause: $('voicePause'),
    voiceAutoSpeak: $('voiceAutoSpeak'), voiceBargeIn: $('voiceBargeIn'),
    voiceFinalOnly: $('voiceFinalOnly'),
    voiceBargeInMode: $('voiceBargeInMode'),
    voiceModel: $('voiceModel'), voiceTts: $('voiceTts'), voiceBrief: $('voiceBrief'),
    voiceCancelBtn: $('voiceCancelBtn'), voiceMeter: $('voiceMeter'),
    stageBtn: $('stageBtn'), voiceStage: $('voiceStage'), stageCanvas: $('stageCanvas'),
    stageCore: $('stageCore'), stageState: $('stageState'), stageStateLabel: $('stageStateLabel'),
    stageHeard: $('stageHeard'),
    stageReply: $('stageReply'), stageMicBtn: $('stageMicBtn'), stageMicLabel: $('stageMicLabel'),
    stageMeterFill: $('stageMeterFill'), stageSettingsBtn: $('stageSettingsBtn'),
    stageCloseBtn: $('stageCloseBtn'),
    modelsReload: $('modelsReload'),
    exportAll: $('exportAll'), wipeAll: $('wipeAll'),
    mcpTokenValue: $('mcpTokenValue'), mcpTokenMeta: $('mcpTokenMeta'),
    mcpTokenHint: $('mcpTokenHint'), mcpTokenRotate: $('mcpTokenRotate'), mcpTokenRevoke: $('mcpTokenRevoke'),
    syncStatus: $('syncStatus'), syncNow: $('syncNow'),
    confirmDialog: $('confirmDialog'), confirmTitle: $('confirmTitle'), confirmText: $('confirmText'),
    confirmYes: $('confirmYes'), toast: $('toast'),
    imageDialog: $('imageDialog'), imageDialogImg: $('imageDialogImg'),
    imageDialogTitle: $('imageDialogTitle'), imageClose: $('imageClose'),
    imagePrev: $('imagePrev'), imageNext: $('imageNext'), imageStage: $('imageStage'),
    fileDialog: $('fileDialog'), fileDialogName: $('fileDialogName'), fileDialogSub: $('fileDialogSub'),
    fileDialogBody: $('fileDialogBody'), fileDialogCopy: $('fileDialogCopy'),
    fileDialogDownload: $('fileDialogDownload'), fileDialogClose: $('fileDialogClose'),
  };

  let sessions = [];
  let messages = {};
  let currentId = null;
  let settings = { ...DEFAULTS };
  let busy = false;
  let abortCtl = null;
  let stopRequested = false;
  let statusBusy = false;
  let factsBusy = false;
  let selfdevBusy = false;
  let searchBusy = false;
  let lastSearch = null;        // последний запрос/ответ панели «Поиск»
  let titleBeforeEdit = '';
  let toastTimer = null;
  let paintTimer = null;
  let paintQueued = false;
  // Блоки рассуждений, обновление которых приостановлено, пока пользователь
  // выделяет в них текст (иначе DOM перерисовывается и выделение сбрасывается).
  const frozenReasonings = new Set();
  let lightboxItems = [];
  let lightboxIndex = 0;
  let drawerTab = null;
  let cmdItems = [];
  let cmdIndex = 0;
  // История чатов — только на сервере (/api/chats), поэтому один и тот же чат
  // открывается на телефоне, компьютере и в PWA. В localStorage остаются лишь
  // маленькие метаданные: список сессий, текущий чат и настройки.
  const SYNC = { ready: false, busy: false, applying: false, watching: false,
                 rev: 0, pushTimer: null, events: null, streamTimer: null, watchTimer: null };
  // Метрики ответа: сервер не отдаёт usage, поэтому токены оцениваются по длине текста.
  const METRICS = { active: false, t0: 0, elapsed: 0, chars: 0, timer: null };

  function chatKey(s) { return (s && (s.chatId || s.id)) || 'default'; }

  // ---------- метрики генерации ----------

  function estimatedTokens() {
    return METRICS.chars ? Math.max(1, Math.round(METRICS.chars / 3.6)) : 0;
  }
  function renderMetrics() {
    if (!els.metrics) return;
    const tokens = estimatedTokens();
    const secs = METRICS.active
      ? Math.max(0, (performance.now() - METRICS.t0) / 1000)
      : METRICS.elapsed;
    const speed = secs > 0.05 ? tokens / secs : 0;
    els.metricSpeed.textContent = tokens ? speed.toFixed(1) : '—';
    els.metricTokens.textContent = tokens ? String(tokens) : '—';
    els.metricTime.textContent = secs ? secs.toFixed(1) : '—';
    els.metrics.classList.toggle('live', METRICS.active);
  }
  function startMetrics(seedChars) {
    METRICS.active = true;
    METRICS.t0 = performance.now();
    METRICS.elapsed = 0;
    METRICS.chars = Math.max(0, Number(seedChars) || 0);
    clearInterval(METRICS.timer);
    METRICS.timer = setInterval(renderMetrics, 200);
    renderMetrics();
  }
  function addMetricsText(text) {
    if (METRICS.active) METRICS.chars += String(text || '').length;
  }
  function stopMetrics() {
    if (!METRICS.active) return;
    METRICS.elapsed = (performance.now() - METRICS.t0) / 1000;
    METRICS.active = false;
    clearInterval(METRICS.timer);
    METRICS.timer = null;
    renderMetrics();
  }
  function captureMetrics() {
    const tokens = estimatedTokens();
    const secs = METRICS.elapsed || (METRICS.active
      ? Math.max(0, (performance.now() - METRICS.t0) / 1000) : 0);
    return { tokens, elapsed: Number(secs.toFixed(1)),
             tps: secs > 0.05 ? Number((tokens / secs).toFixed(1)) : 0 };
  }

  // ---------- дедупликация сообщений ----------
  // Сервер пишет время в секундах, браузер — в миллисекундах. Приводим к одному
  // виду и схлопываем копии с тем же id, а также старые копии от сломанного реаттача.

  function normalizeTime(value) {
    const t = Number(value) || 0;
    return t > 0 && t < 1e12 ? t * 1000 : t;
  }
  function mergeImages(a, b) {
    const out = [];
    const seen = new Set();
    for (const img of [...(Array.isArray(a) ? a : []), ...(Array.isArray(b) ? b : [])]) {
      if (!img || typeof img.url !== 'string' || !img.url || seen.has(img.url)) continue;
      seen.add(img.url);
      out.push(img);
    }
    return out;
  }
  function mergeFiles(a, b) {
    const out = [];
    const seen = new Set();
    for (const f of [...(Array.isArray(a) ? a : []), ...(Array.isArray(b) ? b : [])]) {
      if (!f || typeof f.id !== 'string' || !f.id || seen.has(f.id)) continue;
      seen.add(f.id);
      out.push(f);
    }
    return out;
  }
  function mergeStepLists(a, b) {
    const listA = Array.isArray(a) ? a : [];
    const listB = Array.isArray(b) ? b : [];
    if (!listA.length && !listB.length) return null;
    const out = listA.slice();
    for (const s of listB) {
      if (!s || !s.id) continue;
      const i = out.findIndex((x) => x && x.id === s.id);
      if (i < 0) out.push({ ...s });
      else out[i] = { ...out[i], ...s };
    }
    return out;   // трасса безлимитная: сервер хранит все шаги хода
  }
  // Копии одного ответа могут прийти с сервера, из черновика другой вкладки и из
  // localStorage. Трасса и шаги не должны теряться, если «короткая» копия побеждает
  // при склейке по тексту — собираем их из обеих версий.
  function mergeMessageCopies(prev, next, preferNext) {
    const out = { ...(preferNext ? next : prev) };
    const steps = mergeStepLists(prev.steps, next.steps);
    if (steps) out.steps = steps;
    const trace = { ...(prev.trace || {}), ...(next.trace || {}) };
    if (Object.keys(trace).length) out.trace = trace;
    const imgs = mergeImages(prev.images, next.images);
    if (imgs.length) out.images = imgs;
    const files = mergeFiles(prev.files, next.files);
    if (files.length) out.files = files;
    return out;
  }
  function dedupeMessages(list) {
    if (!Array.isArray(list)) return list;
    const seen = new Map(); // ключ → индекс в out, чтобы обновить готовое сообщение картинкой
    const out = [];
    for (const m of list) {
      if (!m || typeof m !== 'object') continue;
      // Пустой ответ-артефакт от старого параллельного стрима: только метка очереди.
      if (m.role === 'assistant' && !m.pending && !m.text && !m.reasoning &&
          !(m.tools || []).length && !(m.steps || []).length && !m.trace &&
          !(m.sources || []).length && !(m.images || []).length &&
          (m.indexPending || (!m.error && !m.note))) continue;
      m.time = normalizeTime(m.time);
      const key = m.id ? 'id:' + m.id
        : 'ct:' + (m.role || '') + '|' + m.time + '|' + String(m.text || '');
      const known = seen.get(key);
      if (known !== undefined) {
        // Тот же id, но сообщение могло позже заполниться текстом/картинкой/трассой.
        const prev = out[known];
        const longer = String(m.text || '').length > String(prev.text || '').length ||
          (!prev.text && m.text);
        out[known] = mergeMessageCopies(prev, m, longer);
        continue;
      }
      // Следствие старого реаттача: один и тот же ответ под разными id, созданными
      // watchRemote() по несколько раз на одно state-changed. Ищем такую копию по
      // всему списку (не только по соседям) — копии могут быть разнесены
      // другими сообщениями.
      if (m.role === 'assistant') {
        const twin = out.find((p) => p.role === 'assistant' &&
          String(p.text || '') === String(m.text || '') &&
          Math.abs(p.time - m.time) < 600000);
        if (twin) {
          const idx = out.indexOf(twin);
          const longer = String(m.text || '').length > String(twin.text || '').length ||
            (!twin.text && m.text);
          out[idx] = mergeMessageCopies(twin, m, longer);
          continue;
        }
      }
      seen.set(key, out.length);
      out.push(m);
    }
    return out;
  }

  // ---------- storage ----------

  function readRaw(key) {
    try { return localStorage.getItem(key); } catch { return null; }
  }
  function writeRaw(key, value) {
    try { localStorage.setItem(key, value); return true; } catch { return false; }
  }
  function readJSON(key, fallback) {
    const raw = readRaw(key);
    if (!raw) return fallback;
    try { return JSON.parse(raw); } catch { return fallback; }
  }
  // История чатов живёт на сервере (/api/chats). Старые браузерные копии
  // сообщений занимали всю квоту localStorage (особенно на телефоне), поэтому
  // удаляем их: сессии, текущий чат и настройки остаются локально, а сообщения
  // подтягиваются с сервера на любом устройстве.
  function purgeLocalMessages() {
    let removed = 0;
    try {
      const keys = [];
      for (let i = 0; i < localStorage.length; i++) {
        const key = localStorage.key(i);
        if (key && key.indexOf(LS_BASE.msgs) >= 0) keys.push(key);
      }
      for (const key of keys) {
        try { localStorage.removeItem(key); removed++; } catch { /* ignore */ }
      }
    } catch { /* localStorage недоступен — чистить нечего */ }
    return removed;
  }
  function writeJSON(key, value) {
    const raw = JSON.stringify(value);
    try { localStorage.setItem(key, raw); return true; }
    catch {
      // Чаще всего квоту занимали копии сообщений. Освобождаем их и пробуем
      // записать метаданные ещё раз: история всё равно уже на сервере.
      if (purgeLocalMessages()) {
        try { localStorage.setItem(key, raw); return true; } catch { /* ignore */ }
      }
      toast('Локальное хранилище заполнено — история чатов хранится на сервере');
      return false;
    }
  }
  function newId() {
    return 'c' + Date.now().toString(36) + Math.random().toString(36).slice(2, 8);
  }
  function newSession(title) {
    const now = Date.now();
    return { id: newId(), chatId: '', title: title || 'Новый чат', created: now, updated: now };
  }
  function saveSessions() {
    writeJSON(LS.sessions, sessions);
    if (currentId) writeRaw(LS.current, currentId);
    schedulePush();
  }
  function saveMessages(id) {
    if (!id || !Array.isArray(messages[id])) return;
    // Сообщения не дублируем в localStorage: они уходят на сервер через
    // schedulePush и оттуда доступны на всех устройствах. Локальная копия
    // с трассами и вложениями быстро выбирала квоту браузера.
    schedulePush();
  }
  function loadState() {
    // Старые копии сообщений больше не нужны: они занимали квоту телефона,
    // а полная история и так лежит на сервере и придёт через syncPull().
    purgeLocalMessages();
    const stored = readJSON(LS.sessions, []);
    sessions = Array.isArray(stored) ? stored.filter((s) => s && s.id) : [];
    for (const s of sessions) {
      if (!s.chatId) s.chatId = s.id;
      if (!s.title) s.title = 'Новый чат';
      if (!s.created) s.created = s.updated || Date.now();
    }
    if (!sessions.length) sessions = [newSession()];
    currentId = readRaw(LS.current);
    if (!sessions.some((s) => s.id === currentId)) currentId = sessions[0].id;
    for (const s of sessions) messages[s.id] = [];   // история придёт из /api/chats
    saveSessions();
  }

  function currentSession() {
    return sessions.find((s) => s.id === currentId) || null;
  }
  function ensureSession() {
    let s = currentSession();
    if (!s) {
      s = newSession();
      sessions.unshift(s);
      messages[s.id] = [];
      currentId = s.id;
      saveSessions();
    }
    if (!messages[s.id]) messages[s.id] = [];
    return s;
  }

  // ---------- helpers ----------

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function fmtTime(ts) {
    try { return new Date(ts || Date.now()).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' }); }
    catch { return ''; }
  }
  function escapeHtml(text) {
    return String(text).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  }
  function isHttpUrl(value) {
    return typeof value === 'string' && /^https?:\/\//i.test(value);
  }
  function parseIso(value) {
    if (!value) return 0;
    // Сервер отдаёт микросекунды; Date понимает миллисекунды.
    const t = Date.parse(String(value).replace(/(\.\d{3})\d+/, '$1'));
    return Number.isNaN(t) ? 0 : t;
  }
  function renderMd(text) {
    if (window.marked && window.DOMPurify) {
      try { return DOMPurify.sanitize(marked.parse(text || '', { breaks: true, gfm: true })); }
      catch { /* fallback ниже */ }
    }
    return escapeHtml(text || '').replace(/\n/g, '<br>');
  }
  function copyText(text) {
    const value = String(text || '');
    if (!value) return;
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(value).then(() => toast('Скопировано')).catch(() => fallbackCopy(value));
    } else {
      fallbackCopy(value);
    }
  }
  function fallbackCopy(value) {
    const ta = document.createElement('textarea');
    ta.value = value;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); toast('Скопировано'); }
    catch { toast('Не удалось скопировать'); }
    ta.remove();
  }
  function toast(text) {
    els.toast.textContent = text;
    // Держим уведомление над композером: его высота меняется от вложений и числа строк.
    const wrap = document.querySelector('.composer-wrap');
    if (wrap) {
      const top = wrap.getBoundingClientRect().top;
      els.toast.style.bottom = Math.max(12, Math.round(window.innerHeight - top + 10)) + 'px';
    }
    els.toast.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.remove('show'), 2600);
  }
  function download(name, text, type) {
    const blob = new Blob([text], { type: type || 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1500);
  }
  function safeName(name) {
    return String(name || 'chat').replace(/[\\/:*?"<>|]+/g, '_').slice(0, 80) || 'chat';
  }
  function ask(title, text, okLabel, danger = true) {
    return new Promise((resolve) => {
      els.confirmTitle.textContent = title;
      els.confirmText.textContent = text;
      els.confirmYes.textContent = okLabel || (danger ? 'Удалить' : 'Продолжить');
      els.confirmYes.classList.toggle('btn-danger', danger);
      els.confirmYes.classList.toggle('btn-primary', !danger);
      const done = () => {
        els.confirmDialog.removeEventListener('close', done);
        resolve(els.confirmDialog.returnValue === 'confirm');
      };
      els.confirmDialog.addEventListener('close', done);
      if (els.confirmDialog.open) els.confirmDialog.close();
      els.confirmDialog.showModal();
    });
  }
  function unauthorized(r) {
    if (r.status !== 401 || location.pathname === '/login') return;
    location.href = '/login';
  }
  async function api(method, path, body, signal) {
    const r = await fetch(path, {
      method,
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: body ? JSON.stringify(body) : undefined,
      signal,
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      unauthorized(r);
      throw new Error(data.error || ('HTTP ' + r.status));
    }
    return data;
  }

  // Сессия проверяется на сервере: без неё страница чата недоступна.
  async function checkAuth() {
    try {
      const r = await fetch('/auth/status', { credentials: 'same-origin', cache: 'no-store' });
      const j = await r.json();
      if (j.required && !j.authenticated) { location.href = '/login'; return false; }
      const prefix = j.uid ? (j.uid + ':') : '';
      LS = Object.fromEntries(Object.entries(LS_BASE).map(([k, v]) => [k, prefix + v]));
      const label = j.email || j.uid;
      if (label && els.userEmail && els.authUser) {
        els.userEmail.textContent = label;
        els.authUser.hidden = false;
      }
      return true;
    } catch (_) { return false; }
  }
  if (els.logoutBtn) {
    els.logoutBtn.addEventListener('click', async () => {
      const ok = await ask('Выйти из аккаунта?',
        'Чаты и память останутся на сервере и будут доступны после повторного входа.',
        'Выйти', false);
      if (!ok) return;
      try { await fetch('/auth/logout', { method: 'POST', credentials: 'same-origin' }); } catch (_) { /* ignore */ }
      location.href = '/login';
    });
  }

  // ---------- синхронизация чатов между устройствами ----------
  // Сервер хранит чаты пользователя; в браузере — только лёгкие метаданные.
  // На другой странице EventSource сообщает об изменениях, а активную генерацию
  // можно подсмотреть через /api/chat/stream с тем же chat_id.

  function setSyncStatus(text, bad) {
    if (!els.syncStatus) return;
    els.syncStatus.textContent = text;
    els.syncStatus.classList.toggle('bad', !!bad);
  }

  function schedulePush() {
    if (!SYNC.ready || SYNC.applying) return;
    clearTimeout(SYNC.pushTimer);
    SYNC.pushTimer = setTimeout(() => { syncPush(); }, 700);
  }

  async function syncPush() {
    if (!SYNC.ready || SYNC.applying || SYNC.busy) return;
    clearTimeout(SYNC.pushTimer);
    try {
      const payload = {
        sessions: sessions.map((s) => ({ ...s, chatId: chatKey(s) })),
        messages: Object.fromEntries(sessions.map((s) => [chatKey(s),
          dedupeMessages((messages[s.id] || []).map((m) => m.pending ? { ...m, draft: true } : { ...m }))])),
      };
      const data = await api('PUT', '/api/chats', payload);
      if (typeof data.rev === 'number') SYNC.rev = data.rev;
      setSyncStatus('сохранено ' + fmtTime(Date.now()));
    } catch (err) {
      setSyncStatus('ошибка сохранения: ' + (err.message || err), true);
    }
  }

  function mergeRemote(data) {
    let changed = false;
    for (const rs of data.sessions || []) {
      if (!rs || !rs.id) continue;
      const i = sessions.findIndex((s) => s.id === rs.id);
      if (i < 0) {
        sessions.push({ ...rs, chatId: chatKey(rs) });
        changed = true;
      } else if ((rs.updated || 0) > (sessions[i].updated || 0)) {
        sessions[i] = { ...sessions[i], title: rs.title, created: rs.created || sessions[i].created,
                        updated: rs.updated, chatId: chatKey(rs) };
        changed = true;
      }
    }
    for (const [cid, list] of Object.entries(data.messages || {})) {
      const sess = sessions.find((s) => chatKey(s) === cid);
      if (!sess) continue;
      let cur = messages[sess.id] || (messages[sess.id] = []);
      const deduped = dedupeMessages(cur);
      if (deduped.length !== cur.length) { changed = true; cur = messages[sess.id] = deduped; }
      for (const rm of list || []) {
        if (!rm || !rm.id) continue;
        rm.time = normalizeTime(rm.time);
        const i = cur.findIndex((m) => m.id === rm.id);
        if (rm.draft) {
          // Черновик другой вкладки: обновляем только уже идущий ответ, не создаём новый.
          if (i >= 0 && cur[i].pending) {
            cur[i].text = rm.text || '';
            cur[i].reasoning = rm.reasoning || '';
            schedulePaint(cur[i], i);
          }
          continue;
        }
        if (i < 0) {
          cur.push({ ...rm });
          changed = true;
        } else if (!rm.pending && (cur[i].pending || (rm.time || 0) >= normalizeTime(cur[i].time || 0))) {
          // Сервер мог прислать ответ без steps/trace — сохранённую трассу не выбрасываем.
          cur[i] = mergeMessageCopies(cur[i], rm, true);
          changed = true;
        }
      }
      // Сервер может вернуть старые копии, сохранённые до исправления реаттача.
      const clean = dedupeMessages(messages[sess.id] || []);
      if (clean.length !== (messages[sess.id] || []).length) {
        messages[sess.id] = clean;
        changed = true;
      }
    }
    if (!changed) return;
    saveSessions();
    for (const s of sessions) saveMessages(s.id);
    if (!sessions.some((s) => s.id === currentId)) currentId = sessions[0] && sessions[0].id;
    renderSessions();
    updateTitle();
    // Синхронизация не должна дёргать прокрутку: следуем за ответом, только если уже внизу.
    renderMessages({ keep: true });
  }

  async function syncPull() {
    if (!SYNC.ready || SYNC.busy) return;
    SYNC.busy = true;
    try {
      const data = await api('GET', '/api/chats' + (SYNC.rev ? '?rev=' + SYNC.rev : ''));
      if (data.unchanged) {
        setSyncStatus('актуально ' + fmtTime(Date.now()));
        return;
      }
      SYNC.rev = Number(data.rev) || 0;
      const serverSessions = Array.isArray(data.sessions) ? data.sessions : [];
      // Новое устройство: текущего чата ещё нет на сервере — открываем самый
      // свежий. На знакомом устройстве оставляем выбранный чат, даже если
      // локального кеша сообщений больше нет.
      const currentKnown = serverSessions.some((s) => s && s.id === currentId);
      SYNC.applying = true;
      try { mergeRemote(data); } finally { SYNC.applying = false; }
      if (!currentKnown && serverSessions.length) {
        const latest = serverSessions.slice().sort((a, b) => (b.updated || 0) - (a.updated || 0))[0];
        const found = sessions.find((s) => s.id === latest.id);
        if (found) {
          currentId = found.id;
          writeRaw(LS.current, currentId);
          renderSessions();
          updateTitle();
          renderMessages({ force: true });
        }
      }
      setSyncStatus('загружено ' + fmtTime(Date.now()));
    } catch (err) {
      setSyncStatus('сервер чатов недоступен', true);
    } finally {
      SYNC.busy = false;
    }
  }

  // Пачка state-changed от сервера не должна порождать параллельные стримы:
  // один таймер на все уведомления, а флаг watching выставляется до первого await.
  function requestWatch() {
    if (SYNC.watchTimer) return;
    SYNC.watchTimer = setTimeout(() => { SYNC.watchTimer = null; watchRemote(); }, 350);
  }

  async function watchRemote() {
    if (busy || SYNC.watching) return;
    SYNC.watching = true;   // синхронно, пока нет await — закрываем гонку replicated-стримов
    const s = currentSession();
    if (!s) { SYNC.watching = false; return; }
    const cid = chatKey(s);
    try {
      const r = await fetch('/api/chat/active?chat_id=' + encodeURIComponent(cid), { credentials: 'same-origin' });
      const j = await r.json();
      if (!j.active || busy) return;
      const list = messages[s.id] || (messages[s.id] = []);
      dedupeMessages(list);
      // Главное исправление дублей: ищем ответ по id активной задачи сервера.
      // Раньше брался «последний в списке» и создавался новый bot с новым id —
      // каждый вызов watchRemote() добавлял ещё одну копию одного и того же ответа.
      let bot = list.find((m) => m && m.id === j.assistant_msg_id);
      let idx = bot ? list.indexOf(bot) : -1;
      if (!bot) {
        bot = list.find((m) => m && m.role === 'assistant' && m.pending);
        if (bot) idx = list.indexOf(bot);
      }
      if (!bot) {
        bot = { id: j.assistant_msg_id || newId(), role: 'assistant', text: '', reasoning: '',
                time: Date.now(), pending: true, tools: [], steps: [], sources: [], images: [] };
        const userIdx = j.user_msg_id ? list.findIndex((m) => m && m.id === j.user_msg_id) : -1;
        if (userIdx >= 0) { list.splice(userIdx + 1, 0, bot); idx = userIdx + 1; }
        else { list.push(bot); idx = list.length - 1; }
      }
      busy = true;
      abortCtl = new AbortController();
      startMetrics(bot.text.length);
      updateComposer();
      renderMessages({ force: true });
      let finished = false;
      await streamChat(null, (ev) => {
        if (typeof ev.token === 'string') { bot.text += ev.token; addMetricsText(ev.token); schedulePaint(bot, idx); }
        if (typeof ev.reasoning === 'string') { bot.reasoning += ev.reasoning; schedulePaint(bot, idx); }
        if (ev.tool) { upsertTool(bot, ev.tool); schedulePaint(bot, idx); }
        if (ev.step) { upsertStep(bot, ev.step); schedulePaint(bot, idx); }
        if (Array.isArray(ev.todo)) { bot.todos = ev.todo; schedulePaint(bot, idx); }
        if (ev.trace) { bot.trace = { ...(bot.trace || {}), ...ev.trace }; schedulePaint(bot, idx); }
        if (Array.isArray(ev.sources)) { addSources(bot, ev.sources); schedulePaint(bot, idx); }
        if (ev.image) { addImage(bot, ev.image); schedulePaint(bot, idx); }
        if (ev.error) bot.error = String(ev.error);
        if (ev.done) {
          const streamedText = bot.text || '';
          if (typeof ev.done.answer === 'string') bot.text = ev.done.answer;   // финал сервера важнее обрывочного стрима
          bot.pending = false;
          bot.gen = captureMetrics();
          bot.indexPending = Number(ev.done.index_pending) || 0;
          if (ev.done.status === 'stopped') bot.note = 'Остановлено';
          else if (bot.note && bot.note.indexOf('Поток прерван') === 0) bot.note = '';
          schedulePaint(bot, idx);                         // авторитетный финал должен заменить черновик
          feedFinalTts(bot, streamedText);
          finished = true;
        }
      }, abortCtl.signal, '/api/chat/stream?chat_id=' + encodeURIComponent(cid), 'GET');
      if (finished) toast('Подключился к ответу, начатому на другом устройстве');
    } catch (_) {
      // Ответ уже закончился — финальный текст придёт через state-changed.
    } finally {
      stopMetrics();
      busy = false;
      abortCtl = null;
      SYNC.watching = false;
      updateComposer();
      saveMessages(s.id);
      syncPull();
    }
  }

  function startStateEvents() {
    if (SYNC.events || typeof EventSource === 'undefined') return;
    try {
      SYNC.events = new EventSource('/api/chats/events', { withCredentials: true });
      SYNC.events.addEventListener('state-changed', () => { syncPull().then(requestWatch); });
    } catch (_) { /* браузер без EventSource — останется периодическая проверка */ }
  }

  // ---------- токен MCP ----------

  async function loadMcpToken() {
    if (!els.mcpTokenValue) return;
    try {
      const j = await api('GET', '/api/mcp/token');
      const shown = j.token || (j.active ? '•••••••• ' + (j.fingerprint || '') : 'нет активного токена');
      els.mcpTokenValue.textContent = shown;
      els.mcpTokenValue.title = j.token || '';
      els.mcpTokenValue.classList.toggle('empty', !j.token);
      els.mcpTokenMeta.textContent = j.owner ? 'владелец (.env)' : (j.active ? 'активен' : 'не выдан');
      if (els.mcpTokenHint) els.mcpTokenHint.textContent = j.hint ||
        'Токен внешнего ИИ под вашим аккаунтом. Новый токен отключает прежние подключения.';
      if (els.mcpTokenRotate) els.mcpTokenRotate.disabled = !j.can_rotate;
      if (els.mcpTokenRevoke) els.mcpTokenRevoke.disabled = !j.can_rotate || !j.active;
    } catch (err) {
      els.mcpTokenMeta.textContent = 'недоступно: ' + (err.message || err);
    }
  }

  async function rotateMcpToken() {
    if (!(await ask('Выпустить новый ключ MCP?',
      'Старый токен перестанет работать: все подключённые внешние ИИ нужно обновить.', 'Выпустить'))) return;
    try {
      const j = await api('POST', '/api/mcp/token', {});
      els.mcpTokenValue.textContent = j.token || '';
      els.mcpTokenValue.title = j.token || '';
      els.mcpTokenValue.classList.toggle('empty', !j.token);
      toast('Новый токен выдан. Скопируйте его сейчас.');
      loadMcpToken();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function revokeMcpToken() {
    if (!(await ask('Отозвать ключ MCP?', 'Все внешние подключения этого аккаунта будут разорваны.', 'Отозвать'))) return;
    try {
      await api('DELETE', '/api/mcp/token');
      toast('Токен отозван');
      loadMcpToken();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  // ---------- settings ----------

  function normalizeVoiceSettings() {
    // Старый дефолт 1100 мс обрывал речь на короткой паузе: один раз поднимаем
    // его до нового значения, если пользователь его явно не переопределил позже.
    if (Number(settings.voicePauseMs) === 1100) settings.voicePauseMs = 2000;
    if (!settings.voiceLang) settings.voiceLang = 'ru';
    if (!settings.voiceSttSource) settings.voiceSttSource = 'auto';
  }
  function loadSettings() {
    settings = { ...DEFAULTS, ...(readJSON(LS.settings, {}) || {}) };
    normalizeVoiceSettings();
  }
  function saveSettings(localOnly) {
    settings.updatedAt = Date.now();
    writeJSON(LS.settings, settings);
    if (!localOnly) scheduleSettingsPush();
  }

  // Настройки живут и в браузере, и на сервере (settings.sqlite по uid). Сервер — источник
  // истины после перезапуска/смены устройства; localStorage даёт мгновенную реакцию и офлайн.
  const SET_SYNC = { timer: null, busy: false, applying: false };
  function scheduleSettingsPush() {
    clearTimeout(SET_SYNC.timer);
    SET_SYNC.timer = setTimeout(pushSettings, 800);
  }
  async function pushSettings() {
    if (SET_SYNC.applying || SET_SYNC.busy) return;
    clearTimeout(SET_SYNC.timer);
    SET_SYNC.busy = true;
    try {
      const data = await api('PUT', '/api/settings', settings);
      if (data && Number(data.updatedAt) > Number(settings.updatedAt || 0)) {
        settings.updatedAt = Number(data.updatedAt);
        writeJSON(LS.settings, settings);
      }
    } catch (e) { /* офлайн: локальная копия уже сохранена */ }
    finally { SET_SYNC.busy = false; }
  }
  async function pullSettings() {
    if (SET_SYNC.applying) return;
    try {
      const data = await api('GET', '/api/settings');
      const remote = data && data.settings;
      if (!remote || !(Number(remote.updatedAt) > Number(settings.updatedAt || 0))) return;
      SET_SYNC.applying = true;
      settings = { ...DEFAULTS, ...remote };
      normalizeVoiceSettings();
      writeJSON(LS.settings, settings);
      applySettings();
      applyVoiceButton();
    } catch (e) { /* сервер недоступен — остаёмся на локальной копии */ }
    finally { SET_SYNC.applying = false; }
  }
  function applySettings() {
    document.body.dataset.fs = settings.fontSize || 'm';
    if (typeof setUIScale === 'function') setUIScale(settings.fontSize || 'm');
    document.body.classList.toggle('compact', !!settings.compact);
    els.reasonBtn.setAttribute('aria-pressed', settings.showReasoning ? 'true' : 'false');
    els.webTool.setAttribute('aria-pressed', settings.webSearch ? 'true' : 'false');
    if (els.modelSelect) els.modelSelect.value = settings.model || '';
    els.setCompact.checked = !!settings.compact;
    els.setFontSize.value = settings.fontSize || 'm';
    els.setAutoScroll.checked = !!settings.autoScroll;
    els.setEnterSends.checked = !!settings.enterSends;
    els.setReasoning.checked = !!settings.showReasoning;
    if (els.voiceSttSource) els.voiceSttSource.value = settings.voiceSttSource || 'auto';
    if (els.voiceLang) els.voiceLang.value = settings.voiceLang || 'ru';
    if (els.voiceVad) els.voiceVad.value = String(settings.voiceVadThreshold ?? 0.02);
    if (els.voiceVadValue) els.voiceVadValue.textContent = Number(settings.voiceVadThreshold ?? 0.02).toFixed(3);
    if (els.voicePause) els.voicePause.value = String(settings.voicePauseMs ?? 2000);
    if (els.voiceAutoSpeak) els.voiceAutoSpeak.checked = settings.voiceAutoSpeak !== false;
    if (els.voiceFinalOnly) els.voiceFinalOnly.checked = !!settings.ttsFinalOnly;
    if (els.voiceBargeIn) els.voiceBargeIn.checked = settings.voiceBargeIn !== false;
    if (els.voiceBargeInMode) els.voiceBargeInMode.value = settings.voiceBargeInMode || 'cut';
    if (els.voiceModel) els.voiceModel.value = settings.voiceModel || '';
    if (els.voiceTts) els.voiceTts.value = settings.ttsVoice || '';
    if (els.voiceBrief) els.voiceBrief.checked = settings.voiceBrief !== false;
    applyVoiceButton();
    els.hint.textContent = (settings.enterSends
      ? 'Enter — отправить · Shift+Enter — новая строка'
      : 'Ctrl+Enter — отправить · Enter — новая строка') + ' · / — команды · Ctrl K — новый чат';
  }

  // ---------- sessions ----------

  function groupLabel(ts) {
    const now = new Date();
    const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    if (ts >= start) return 'Сегодня';
    if (ts >= start - 86400000) return 'Вчера';
    if (ts >= start - 7 * 86400000) return 'На этой неделе';
    return 'Ранее';
  }

  function renderSessions() {
    const q = (els.searchInput.value || '').trim().toLowerCase();
    const items = sessions
      .filter((s) => !q || String(s.title || '').toLowerCase().includes(q))
      .sort((a, b) => (b.updated || b.created) - (a.updated || a.created));
    els.sessionList.innerHTML = '';
    if (!items.length) {
      els.sessionList.appendChild(el('div', 'sb-empty', q ? 'Ничего не найдено' : 'Чатов пока нет'));
      return;
    }
    let lastGroup = '';
    for (const s of items) {
      const g = groupLabel(s.updated || s.created || Date.now());
      if (g !== lastGroup) {
        lastGroup = g;
        els.sessionList.appendChild(el('div', 'sb-group', g));
      }
      const b = el('button', 'sess' + (s.id === currentId ? ' active' : ''));
      b.type = 'button';
      b.appendChild(el('span', 't', s.title || 'Новый чат'));
      if (busy && s.id === currentId) {
        const dot = el('span', 'dot');
        dot.title = 'Идёт ответ';
        b.appendChild(dot);
      }
      b.addEventListener('click', () => selectSession(s.id));
      attachMenu(b, (x, y) => showChatMenu(x, y, s.id));
      b.title = 'Нажмите, чтобы открыть · правый клик или долгое нажатие — действия';
      els.sessionList.appendChild(b);
    }
  }

  function selectSession(id) {
    if (busy) { toast('Сначала остановите текущий ответ'); return; }
    if (!sessions.some((s) => s.id === id)) return;
    currentId = id;
    saveSessions();
    renderSessions();
    updateTitle();
    renderMessages({ force: true });
    closeNav();
    els.input.focus();
  }

  function createChat() {
    if (busy) { toast('Сначала остановите текущий ответ'); return; }
    const cur = currentSession();
    if (cur && (messages[cur.id] || []).length === 0) {
      closeNav();
      els.input.focus();
      return;
    }
    const s = newSession();
    sessions.unshift(s);
    messages[s.id] = [];
    currentId = s.id;
    saveSessions();
    saveMessages(s.id);
    renderSessions();
    updateTitle();
    renderMessages({ force: true });
    closeNav();
    els.input.focus();
  }

  function updateTitle() {
    const s = currentSession();
    const title = s ? (s.title || 'Новый чат') : 'Новый чат';
    if (els.chatTitle.contentEditable !== 'true') els.chatTitle.textContent = title;
    document.title = title + ' · ТРИПЛЕКСИЯ';
    updateActions();
  }
  function updateActions() {
    const s = currentSession();
    const n = s ? (messages[s.id] || []).length : 0;
    els.renameBtn.disabled = !s;
    els.deleteBtn.disabled = !s;
    els.exportBtn.disabled = !s || n === 0;
    els.clearBtn.disabled = !s || n === 0;
  }

  function startRename() {
    const s = currentSession();
    if (!s) return;
    titleBeforeEdit = s.title || 'Новый чат';
    els.chatTitle.contentEditable = 'true';
    els.chatTitle.focus();
    const range = document.createRange();
    range.selectNodeContents(els.chatTitle);
    const sel = window.getSelection();
    sel.removeAllRanges();
    sel.addRange(range);
  }
  function finishRename(save) {
    if (els.chatTitle.contentEditable !== 'true') return;
    els.chatTitle.contentEditable = 'false';
    const s = currentSession();
    if (!s) return;
    let title = save ? String(els.chatTitle.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : titleBeforeEdit;
    if (!title) title = titleBeforeEdit || 'Новый чат';
    s.title = title;
    s.updated = Date.now();
    saveSessions();
    renderSessions();
    updateTitle();
  }

  // ---------- messages ----------

  function isNearBottom() {
    return els.messages.scrollHeight - els.messages.scrollTop - els.messages.clientHeight < 80;
  }
  function scrollEnd() {
    els.messages.scrollTop = els.messages.scrollHeight;
    updateScrollButton();
  }
  function updateScrollButton() {
    els.scrollBottomBtn.hidden = isNearBottom();
  }

  function welcomeNode() {
    const w = el('div', 'welcome');
    w.appendChild(el('div', 'big', '✦'));
    w.appendChild(el('h2', '', 'Чем помочь?'));
    w.appendChild(el('p', '', 'Спросите что угодно. Память подскажет факты, интернет — свежие источники. ' +
      'Команды — по символу / в поле ввода.'));
    const grid = el('div', 'suggest-grid');
    for (const s of SUGGESTIONS) {
      const b = el('button', 'suggest');
      b.type = 'button';
      b.appendChild(el('b', '', s.title));
      b.appendChild(el('span', '', s.hint || s.prompt));
      b.addEventListener('click', () => {
        if (s.local) runLocal(s.prompt.replace('/', ''));
        else if (s.fill) fillInput(s.prompt);
        else send(s.prompt);
      });
      grid.appendChild(b);
    }
    w.appendChild(grid);
    return w;
  }

  function decorate(root) {
    if (window.hljs) {
      root.querySelectorAll('pre code').forEach((code) => {
        if (code.dataset.hl) return;
        try { hljs.highlightElement(code); code.dataset.hl = '1'; } catch { /* ignore */ }
      });
    }
    root.querySelectorAll('pre').forEach((pre) => {
      if (pre.parentElement && pre.parentElement.classList.contains('code-wrap')) return;
      const wrap = el('div', 'code-wrap');
      pre.parentNode.insertBefore(wrap, pre);
      wrap.appendChild(pre);
      const btn = el('button', 'copy-code-btn', 'Копировать');
      btn.type = 'button';
      btn.addEventListener('click', (e) => {
        e.stopPropagation();
        copyText((pre.querySelector('code') || pre).textContent || '');
      });
      wrap.appendChild(btn);
    });
  }

  function safeImageUrl(value) {
    if (typeof value !== 'string') return '';
    const url = value.trim();
    if (/^https?:\/\//i.test(url) || url.startsWith('/images/') || url.startsWith('/api/files?') || /^data:image\//i.test(url)) return url;
    return '';
  }

  function renderLightbox() {
    const item = lightboxItems[lightboxIndex] || {};
    const url = safeImageUrl(item.url);
    if (els.imageDialogImg) {
      els.imageDialogImg.loading = 'eager';
      els.imageDialogImg.src = url;
      els.imageDialogImg.alt = item.prompt || 'Сгенерированное изображение';
    }
    if (els.imageDialogTitle) {
      els.imageDialogTitle.textContent = item.prompt
        ? String(item.prompt).slice(0, 140)
        : 'Изображение' + (lightboxItems.length > 1 ? ' ' + (lightboxIndex + 1) + ' из ' + lightboxItems.length : '');
      els.imageDialogTitle.title = item.prompt || '';
    }
    const many = lightboxItems.length > 1;
    if (els.imagePrev) els.imagePrev.hidden = !many;
    if (els.imageNext) els.imageNext.hidden = !many;
  }

  function openImageLightbox(items, index) {
    lightboxItems = (Array.isArray(items) ? items : [])
      .map((it) => (typeof it === 'string' ? { url: it } : it))
      .filter((it) => it && safeImageUrl(it.url));
    if (!lightboxItems.length || !els.imageDialog) return;
    lightboxIndex = Math.max(0, Math.min(Number(index) || 0, lightboxItems.length - 1));
    renderLightbox();
    if (!els.imageDialog.open) els.imageDialog.showModal();
  }

  function stepImage(delta) {
    if (lightboxItems.length < 2) return;
    lightboxIndex = (lightboxIndex + delta + lightboxItems.length) % lightboxItems.length;
    renderLightbox();
  }

  function fileLang(name) {
    const ext = ((String(name || '').toLowerCase().match(/\.([a-z0-9]+)$/) || [])[1] || '');
    const map = {
      py: 'Python', pyi: 'Python', js: 'JavaScript', mjs: 'JavaScript', cjs: 'JavaScript',
      ts: 'TypeScript', tsx: 'TSX', jsx: 'JSX', json: 'JSON', jsonl: 'JSONL', html: 'HTML',
      htm: 'HTML', css: 'CSS', scss: 'SCSS', xml: 'XML', svg: 'SVG', yaml: 'YAML', yml: 'YAML',
      toml: 'TOML', ini: 'INI', cfg: 'INI', conf: 'Config', md: 'Markdown', markdown: 'Markdown',
      sh: 'Shell', bash: 'Shell', zsh: 'Shell', ps1: 'PowerShell', bat: 'Batch', cmd: 'Batch',
      sql: 'SQL', rs: 'Rust', go: 'Go', java: 'Java', kt: 'Kotlin', c: 'C', h: 'C',
      cc: 'C++', cpp: 'C++', hpp: 'C++', cs: 'C#', rb: 'Ruby', php: 'PHP', swift: 'Swift',
      r: 'R', lua: 'Lua', pl: 'Perl', dart: 'Dart', vue: 'Vue', svelte: 'Svelte',
      proto: 'Proto', tex: 'TeX', txt: 'Text', log: 'Log', csv: 'CSV', tsv: 'TSV',
    };
    return map[ext] || (ext ? ext.toUpperCase() : 'Text');
  }

  function isMarkdownFile(name) {
    return /\.(md|markdown)$/i.test(String(name || ''));
  }

  let filePreviewToken = 0;
  async function openFilePreview(file) {
    if (!file || !file.id || !els.fileDialog) return;
    if (file.kind === 'image') {
      openImageLightbox([{ url: attachUrl(file), prompt: file.name || 'Изображение' }], 0);
      return;
    }
    const token = ++filePreviewToken;
    const name = file.name || 'Файл';
    const lang = fileLang(name);
    els.fileDialogName.textContent = name;
    els.fileDialogName.title = name;
    els.fileDialogSub.textContent = [lang, fmtBytes(file.size)].filter(Boolean).join(' · ');
    els.fileDialogDownload.href = attachUrl(file);
    els.fileDialogDownload.setAttribute('download', name);
    els.fileDialogBody.innerHTML = '<div class="file-view-loading">Загружаю файл…</div>';
    els.fileDialogCopy.disabled = true;
    els.fileDialogCopy.textContent = 'Копировать';
    if (!els.fileDialog.open) els.fileDialog.showModal();

    if (file.kind !== 'text') {
      els.fileDialogBody.innerHTML = '<div class="file-view-error">Этот файл нельзя показать как текст. Его можно скачать по кнопке справа.</div>';
      return;
    }

    try {
      const res = await fetch(attachUrl(file) + '&raw=1', { credentials: 'same-origin' });
      const text = await res.text();
      if (token !== filePreviewToken) return;
      if (!res.ok) {
        unauthorized(res);
        throw new Error(text || ('HTTP ' + res.status));
      }
      const maxChars = 300000;
      const shown = text.length > maxChars ? text.slice(0, maxChars) : text;
      const truncated = text.length > maxChars;
      els.fileDialogCopy.disabled = false;
      els.fileDialogCopy.onclick = async () => {
        try {
          await navigator.clipboard.writeText(text);
          els.fileDialogCopy.textContent = 'Скопировано';
          setTimeout(() => { if (token === filePreviewToken) els.fileDialogCopy.textContent = 'Копировать'; }, 1200);
        } catch (_) {
          toast('Не удалось скопировать');
        }
      };

      if (isMarkdownFile(name)) {
        const wrap = el('div', 'file-preview-markdown markdown-body');
        wrap.innerHTML = renderMd(shown);
        els.fileDialogBody.innerHTML = '';
        els.fileDialogBody.appendChild(wrap);
        if (truncated) {
          els.fileDialogBody.appendChild(el('div', 'file-view-sub', 'Показаны первые ' + maxChars.toLocaleString('ru-RU') + ' символов. Полный файл можно скачать.'));
        }
        return;
      }

      // Код/текст: безопасный pre/code без выполнения разметки.
      const preWrap = el('div', 'file-preview-code-wrap');
      const pre = el('pre', 'file-preview-code');
      const code = document.createElement('code');
      code.textContent = shown;
      pre.appendChild(code);
      preWrap.appendChild(pre);
      els.fileDialogBody.innerHTML = '';
      els.fileDialogBody.appendChild(preWrap);
      if (truncated) {
        els.fileDialogBody.appendChild(el('div', 'file-view-sub', 'Показаны первые ' + maxChars.toLocaleString('ru-RU') + ' символов. Полный файл можно скачать.'));
      }
    } catch (err) {
      if (token !== filePreviewToken) return;
      els.fileDialogBody.innerHTML = '<div class="file-view-error">Не удалось открыть файл: ' + escapeHtml(err.message || err) + '</div>';
    }
  }

  function paintBubble(bubble, m, live) {
    const prevReasoning = bubble.querySelector('details.reasoning');
    const wasOpen = !!(prevReasoning || {}).open;
    const keepFrozen = !!(prevReasoning && frozenReasonings.has(prevReasoning));
    const queuedReasoning = keepFrozen
      ? (prevReasoning.querySelector('.rbody')?.dataset.queued ?? m.reasoning)
      : m.reasoning;
    if (prevReasoning) frozenReasonings.delete(prevReasoning);
    bubble.innerHTML = '';
    delete bubble.dataset.liveSig;
    const isBot = m.role !== 'user';
    if (isBot && m.reasoning && settings.showReasoning) {
      const d = el('details', 'reasoning');
      d.open = wasOpen || (!!m.pending && !m.text);
      if (keepFrozen) {
        frozenReasonings.add(d);
        d.classList.add('frozen');
      }
      const sum = el('summary', '', 'Рассуждения');
      const copy = el('button', 'reasoning-copy', 'Копировать');
      copy.type = 'button';
      copy.title = 'Скопировать рассуждения';
      copy.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        copyText(d.querySelector('.rbody')?.textContent || '');
      });
      sum.appendChild(copy);
      d.appendChild(sum);
      const rbody = el('div', 'rbody', queuedReasoning);
      if (keepFrozen) rbody.dataset.queued = queuedReasoning;
      d.appendChild(rbody);
      bubble.appendChild(d);
    }
    if (isBot) {
      const trace = renderTrace(m);
      if (trace) bubble.appendChild(trace);
    }
    if (m.pending && !m.text) {
      const t = el('div', 'typing');
      t.append(el('span'), el('span'), el('span'));
      bubble.appendChild(t);
    } else if (m.text) {
      const md = el('div', 'markdown-body' + (live && m.pending ? ' streaming' : ''));
      md.innerHTML = renderMd(m.text);
      md.dataset.raw = m.text;
      bubble.appendChild(md);
      if (!live) decorate(md);
    }
    if (isBot && Array.isArray(m.images) && m.images.length) {
      const imgs = m.images.filter((img) => img && safeImageUrl(img.url));
      const gallery = el('div', 'image-attachments');
      imgs.forEach((img, i) => {
        const url = safeImageUrl(img.url);
        const fig = el('figure', 'image-attachment');
        const a = el('a', 'image-link');
        a.href = url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.title = 'Открыть просмотр';
        // Обычный клик — в модальный просмотр; Ctrl/средняя кнопка — как раньше,
        // в новой вкладке.
        a.addEventListener('click', (e) => {
          if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          openImageLightbox(imgs, i);
        });
        const pic = el('img', 'attachment');
        pic.src = url;
        pic.alt = (img.prompt || 'Сгенерированное изображение').slice(0, 160);
        pic.loading = 'lazy';
        a.appendChild(pic);
        fig.appendChild(a);
        if (img.seed !== undefined && img.seed !== null) {
          fig.appendChild(el('figcaption', 'image-meta',
            (img.backend ? img.backend + ' · ' : '') + 'seed ' + img.seed));
        }
        gallery.appendChild(fig);
      });
      if (gallery.childElementCount) bubble.appendChild(gallery);
    }
    if (isBot && Array.isArray(m.sources) && m.sources.length) {
      const box = el('div', 'sources');
      box.appendChild(el('div', 'sources-title', 'Источники'));
      for (const s of m.sources) {
        if (!s || !isHttpUrl(s.url)) continue;
        const a = el('a', 'src', (s.n ? '[' + s.n + '] ' : '') + (s.title || s.url));
        a.href = s.url;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.title = s.url;
        box.appendChild(a);
      }
      if (box.childElementCount > 1) bubble.appendChild(box);
    }
    if (m.error) bubble.appendChild(el('div', 'err-text', 'Ошибка: ' + m.error));
    if (m.note) bubble.appendChild(el('div', 'meta-line', m.note));
    if (m.indexPending) bubble.appendChild(el('div', 'meta-line', 'в очереди индексации: ' + m.indexPending));
  }

  function liveSignature(m) {
    const tools = (m.tools || []).map((t) => (t.status || '') + ':' + (t.label || t.name || '')).join('|');
    return [settings.showReasoning ? 1 : 0, m.pending ? 1 : 0, tools,
      (m.images || []).length, (m.sources || []).length,
      m.error || '', m.note || '', m.indexPending || 0, m.gen ? 1 : 0,
      JSON.stringify(m.todos || []), JSON.stringify(m.trace || null),
      JSON.stringify(m.steps || [])].join('~');
  }

  // Во время стриминга перерисовываем только текст: так выделение и прокрутка
  // рассуждений не сбрасываются на каждой порции токенов.
  function updateLiveBubble(bubble, m) {
    const sig = liveSignature(m);
    if (bubble.dataset.liveSig !== sig) {
      paintBubble(bubble, m, true);
      bubble.dataset.liveSig = sig;
      return;
    }
    const d = bubble.querySelector('details.reasoning');
    if (d && settings.showReasoning) {
      const body = d.querySelector('.rbody');
      const next = m.reasoning || '';
      if (body && body.textContent !== next) {
        const sel = window.getSelection();
        if (sel && sel.toString() && d.contains(sel.anchorNode)) {
          frozenReasonings.add(d);
          d.classList.add('frozen');
        }
        body.dataset.queued = next;
        if (!frozenReasonings.has(d)) {
          body.textContent = next;
          delete body.dataset.queued;
        }
      }
    }
    const md = bubble.querySelector('.markdown-body');
    if (m.text) {
      if (!md) { paintBubble(bubble, m, true); bubble.dataset.liveSig = sig; return; }
      if (md.dataset.raw !== m.text) {
        md.innerHTML = renderMd(m.text);
        md.dataset.raw = m.text;
      }
      md.classList.toggle('streaming', !!m.pending);
    } else if (md) {
      paintBubble(bubble, m, true);
      bubble.dataset.liveSig = sig;
    }
  }

  function flushReasoning(d) {
    const body = d.querySelector('.rbody');
    if (body && body.dataset.queued != null) {
      body.textContent = body.dataset.queued;
      delete body.dataset.queued;
    }
    d.classList.remove('frozen');
    frozenReasonings.delete(d);
  }

  document.addEventListener('selectionchange', () => {
    if (!frozenReasonings.size) return;
    const sel = window.getSelection();
    for (const d of [...frozenReasonings]) {
      if (!d.isConnected) { frozenReasonings.delete(d); continue; }
      if (sel && sel.toString() && d.contains(sel.anchorNode)) continue;
      flushReasoning(d);
    }
  });

  function renderUserFiles(files) {
    const box = el('div', 'user-files');
    const imgs = files.filter((f) => f && f.kind === 'image' && f.id)
      .map((f) => ({ url: attachUrl(f), prompt: f.name || 'Изображение' }));
    for (const f of files) {
      if (!f || !f.id) continue;
      if (f.kind === 'image') {
        const fig = el('figure', 'user-image');
        const a = el('a', 'image-link');
        a.href = attachUrl(f);
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.title = 'Открыть просмотр';
        const pic = el('img', 'attachment');
        pic.src = attachUrl(f);
        pic.alt = (f.name || 'Изображение').slice(0, 160);
        pic.loading = 'lazy';
        a.appendChild(pic);
        a.addEventListener('click', (e) => {
          if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          const idx = imgs.findIndex((x) => x.url === attachUrl(f));
          openImageLightbox(imgs, Math.max(0, idx));
        });
        fig.appendChild(a);
        fig.appendChild(el('figcaption', 'image-meta', f.name || ''));
        box.appendChild(fig);
      } else {
        const a = el('a', 'user-file');
        a.href = attachUrl(f) + '&raw=1';
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        a.title = (f.name || 'Файл') + ' · ' + fmtBytes(f.size);
        a.appendChild(el('span', 'user-file-ext', fileExt(f.name)));
        const col = el('span', 'user-file-col');
        col.appendChild(el('span', 'user-file-name', f.name || 'файл'));
        col.appendChild(el('span', 'user-file-size', fmtBytes(f.size)));
        a.appendChild(col);
        a.addEventListener('click', (e) => {
          if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
          e.preventDefault();
          openFilePreview(f);
        });
        box.appendChild(a);
      }
    }
    return box;
  }

  function buildMessage(m, idx) {
    const isUser = m.role === 'user';
    const root = el('div', 'msg ' + (isUser ? 'user' : 'bot') +
      (m.error ? ' error' : '') + (m.pending ? ' pending' : ''));
    root.dataset.idx = String(idx);
    if (!isUser) root.appendChild(el('div', 'avatar-bot', '✦'));
    const body = el('div', 'msg-body');
    const bubble = el('div', 'bubble');
    if (isUser) {
      const files = Array.isArray(m.files) ? m.files : [];
      if (files.length) bubble.appendChild(renderUserFiles(files));
      if (m.text) bubble.appendChild(el('div', 'user-text', m.text));
    } else {
      paintBubble(bubble, m, false);
    }
    body.appendChild(bubble);

    const foot = el('div', 'msg-foot');
    foot.appendChild(el('span', 'time', fmtTime(m.time)));
    const stats = statsNode(m);
    if (stats) foot.appendChild(stats);
    if (!isUser && m.text && m.pending) {
      foot.appendChild(actButton('Озвучивать по ходу генерации', ICON_SPEAK, (b) => toggleSpeak(m, b)));
    }
    if (m.text && !m.pending) {
      foot.appendChild(actButton('Копировать', ICON_COPY, () => copyText(m.text)));
      if (!isUser) {
        foot.appendChild(actButton('Другой ответ', ICON_REFRESH, () => regenerate(idx)));
        foot.appendChild(actButton('Озвучить ответ', ICON_SPEAK, (b) => toggleSpeak(m, b)));
      }
    }
    body.appendChild(foot);
    root.appendChild(body);
    attachMessageMenu(root, idx);
    return root;
  }

  function renderMessages(opts) {
    opts = opts || {};
    const wasAtBottom = isNearBottom();
    // Перерисовка пересобирает ленту; без сохранения позиции браузер сбрасывает прокрутку в начало.
    const savedTop = els.messages.scrollTop;
    els.inner.innerHTML = '';
    const s = currentSession();
    const list = s ? (messages[s.id] || []) : [];
    if (!list.length) {
      els.inner.appendChild(welcomeNode());
    } else {
      list.forEach((m, i) => els.inner.appendChild(buildMessage(m, i)));
    }
    updateActions();
    // Пустой чат — это приветствие: показываем его с начала. Иначе scrollEnd()
    // прокручивает высокую подсказку вниз и обрезает логотип под топбаром.
    if (!list.length) els.messages.scrollTop = 0;
    else if (opts.force || (wasAtBottom && settings.autoScroll)) scrollEnd();
    else els.messages.scrollTop = savedTop;
    updateScrollButton();
  }

  function updateCounter() {
    const n = (els.input.value || '').length;
    els.counter.textContent = n ? n + ' симв.' : '';
  }
  function autoSize() {
    els.input.style.height = 'auto';
    els.input.style.height = Math.min(els.input.scrollHeight, 200) + 'px';
  }
  function fillInput(text) {
    els.input.value = text;
    autoSize();
    updateCounter();
    updateCmdPop();
    els.input.focus();
  }
  function updateComposer() {
    els.sendBtn.classList.toggle('stop', busy);
    els.sendBtn.title = busy ? 'Остановить' : 'Отправить';
    els.sendBtn.setAttribute('aria-label', busy ? 'Остановить' : 'Отправить');
    els.sendBtn.innerHTML = busy ? ICON_STOP : ICON_SEND;
  }

  // ---------- вложения: изображения, код и текст ----------
  // Файлы сначала уходят на сервер (POST /api/files), в сообщение попадают только
  // их id и метаданные. Так переписка не раздувается base64, а сервер проверяет
  // владельца и тип файла.
  const ATTACH_MAX = 10;
  const ATTACH_MAX_BYTES = 10 * 1024 * 1024;
  let pendingFiles = [];
  let attachSeq = 0;

  function fmtBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) return n + ' Б';
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + ' КБ';
    return (n / (1024 * 1024)).toFixed(1) + ' МБ';
  }
  function fileExt(name) {
    const m = /\.([a-z0-9]{1,6})$/i.exec(String(name || ''));
    return m ? m[1].toUpperCase() : 'FILE';
  }
  function attachUrl(f) {
    return '/api/files?id=' + encodeURIComponent((f && f.id) || '');
  }
  function renderAttachments() {
    if (!els.attachList) return;
    els.attachList.innerHTML = '';
    els.attachList.hidden = !pendingFiles.length;
    for (const f of pendingFiles) {
      const chip = el('div', 'attach-chip' + (f.uploading ? ' uploading' : ''));
      if (f.kind === 'image' && f.id) {
        const pic = el('img', 'attach-thumb');
        pic.src = attachUrl(f);
        pic.alt = '';
        pic.loading = 'lazy';
        chip.appendChild(pic);
      } else {
        chip.appendChild(el('span', 'attach-ext', f.uploading ? '…' : fileExt(f.name)));
      }
      const meta = el('div', 'attach-meta');
      meta.appendChild(el('span', 'attach-name', f.name || 'файл'));
      meta.appendChild(el('span', 'attach-size', f.uploading ? 'загрузка…' : fmtBytes(f.size)));
      chip.appendChild(meta);
      if (f.uploading) {
        chip.appendChild(el('span', 'attach-spin'));
      } else {
        const del = el('button', 'attach-del', '×');
        del.type = 'button';
        del.title = 'Убрать файл';
        del.setAttribute('aria-label', 'Убрать ' + (f.name || 'файл'));
        del.addEventListener('click', (e) => {
          e.stopPropagation();
          pendingFiles = pendingFiles.filter((x) => x !== f);
          renderAttachments();
        });
        chip.appendChild(del);
      }
      if (!f.uploading && f.id) {
        chip.classList.add('clickable');
        chip.tabIndex = 0;
        chip.title = 'Открыть просмотр: ' + (f.name || 'файл');
        chip.addEventListener('click', () => openFilePreview(f));
        chip.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); openFilePreview(f); }
        });
      }
      els.attachList.appendChild(chip);
    }
  }
  async function uploadFiles(fileList) {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    for (const file of files) {
      if (pendingFiles.length >= ATTACH_MAX) {
        toast('Можно прикрепить не больше ' + ATTACH_MAX + ' файлов');
        break;
      }
      if (file.size > ATTACH_MAX_BYTES) {
        toast((file.name || 'Файл') + ': больше 10 МБ');
        continue;
      }
      const tmp = {
        tmp: 't' + (++attachSeq), name: file.name || 'file', size: file.size,
        kind: (file.type || '').startsWith('image/') ? 'image' : 'text', uploading: true,
      };
      pendingFiles.push(tmp);
      renderAttachments();
      try {
        const res = await fetch('/api/files', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'X-Filename': encodeURIComponent(tmp.name) },
          body: file,
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok) {
          unauthorized(res);
          throw new Error(data.error || ('HTTP ' + res.status));
        }
        const saved = data.file || {};
        if (!saved.id) throw new Error('сервер не вернул id файла');
        const i = pendingFiles.indexOf(tmp);
        if (i < 0) {
          // Файл убрали, пока он загружался: подчищаем серверную копию.
          fetch(attachUrl(saved), { method: 'DELETE', credentials: 'same-origin' }).catch(() => {});
        } else if (pendingFiles.some((x) => x.id === saved.id)) {
          pendingFiles.splice(i, 1);
        } else {
          pendingFiles[i] = saved;
        }
      } catch (err) {
        pendingFiles = pendingFiles.filter((x) => x !== tmp);
        toast('Не удалось прикрепить ' + (tmp.name || 'файл') + ': ' + (err.message || err));
      } finally {
        renderAttachments();
      }
    }
  }
  function bindFileDrop() {
    const wrap = els.composerWrap;
    if (!wrap) return;
    let depth = 0;
    const show = (on) => {
      if (els.dropOverlay) els.dropOverlay.hidden = !on;
      if (els.composer) els.composer.classList.toggle('dragover', on);
    };
    const hasFiles = (e) => !!(e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files'));
    wrap.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      depth += 1;
      show(true);
    });
    wrap.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
    });
    wrap.addEventListener('dragleave', () => {
      depth = Math.max(0, depth - 1);
      if (!depth) show(false);
    });
    wrap.addEventListener('drop', (e) => {
      if (!e.dataTransfer) return;
      e.preventDefault();
      depth = 0;
      show(false);
      uploadFiles(e.dataTransfer.files);
    });
  }
  if (els.attachBtn && els.fileInput) {
    els.attachBtn.addEventListener('click', () => els.fileInput.click());
    els.fileInput.addEventListener('change', () => {
      uploadFiles(els.fileInput.files);
      els.fileInput.value = '';
    });
    bindFileDrop();
    els.input.addEventListener('paste', (e) => {
      const files = e.clipboardData && e.clipboardData.files;
      if (files && files.length) {
        e.preventDefault();
        uploadFiles(files);
      }
    });
  }

  function schedulePaint(bot, idx) {
    if (paintQueued) return;
    paintQueued = true;
    clearTimeout(paintTimer);
    paintTimer = setTimeout(() => {
      paintQueued = false;
      const bubble = els.inner.querySelector('.msg[data-idx="' + idx + '"] .bubble');
      if (!bubble) return;
      const atBottom = isNearBottom();
      const savedTop = els.messages.scrollTop;
      updateLiveBubble(bubble, bot);
      feedTts(bot, false);
      if (atBottom && settings.autoScroll) scrollEnd();
      else els.messages.scrollTop = savedTop;
    }, 60);
  }

  // ---------- инструменты и источники в ответе ----------

  // ---------- трасса работы агента: шаги, карточки инструментов, план ----------

  const openTraceCards = new Set();
  const TRACE_BADGE = { web: 'веб', mem: 'память', img: 'картинка', skill: 'навык', note: 'заметка',
                        plan: 'план', code: 'код', server: 'сервер', tool: 'инструмент' };
  const RISK_LABEL = { read: 'чтение', write: 'запись', external: 'внешнее', control: 'служебное' };
  const TRACE_GROUP = {
    web: ['web_search', 'web_fetch'],
    mem: ['memory_search', 'memory_remember', 'triplex_search', 'triplex_think', 'triplex_feedback',
          'triplex_facts', 'triplex_query', 'triplex_graph', 'triplex_ingest', 'triplex_impulses',
          'activity_recent'],
    img: ['image_generate'],
    skill: ['skill_list', 'skill_read', 'skill_write', 'skill_patch'],
    note: ['note_write', 'note_append', 'note_read', 'note_list'],
    plan: ['todo_write'],
    code: ['code_glob', 'code_audit'],
    server: ['whoami', 'pulsenet_guide'],
  };
  const STOP_LABEL = {
    model_done: 'ответ готов', round_limit: 'лимит шагов', call_limit: 'лимит вызовов',
    failures: 'ошибки инструментов', no_progress: 'нет прогресса', cancelled: 'остановлено',
    llm_error: 'модель недоступна/обрыв', bad_calls: 'не удалось разобрать вызовы',
  };
  const STEP_PHASE_LABEL = { start: 'начало', end: 'итоги', final: 'финал', note: 'заметка' };
  const STEP_STATE_LABEL = { running: 'выполняется', done: 'готово', error: 'ошибка', warning: 'внимание' };
  const STEP_CALL_STATUS = { ok: 'готово', done: 'готово', success: 'готово', error: 'ошибка',
                             fail: 'ошибка', running: 'выполняется', warning: 'внимание', skipped: 'пропущено' };
  function traceKind(name) {
    for (const [kind, names] of Object.entries(TRACE_GROUP)) if (names.includes(name)) return kind;
    return 'tool';
  }
  function fmtMs(ms) {
    return ms < 1000 ? ms + ' мс' : (ms / 1000).toFixed(1) + ' с';
  }
  function renderPlan(todos) {
    const done = todos.filter((x) => x.status === 'done').length;
    const box = el('div', 'trace-plan');
    box.append(el('div', 'plan-title', 'План · ' + done + ' из ' + todos.length));
    const ul = el('ul', 'plan-list');
    for (const it of todos) {
      const st = it.status || 'pending';
      const li = el('li', 'plan-item ' + st);
      li.append(el('span', 'plan-mark', st === 'done' ? '●' : (st === 'in_progress' ? '◐' : '○')));
      li.append(el('span', 'plan-text', it.text || ''));
      ul.append(li);
    }
    box.append(ul);
    return box;
  }
  function renderCard(t) {
    const st = t.status || 'running';
    const kind = traceKind(t.name);
    const card = el('details', 'trace-card ' + st);
    if (t.sub) card.classList.add('nested');
    const id = t.id || (t.name + ':' + (t.label || ''));
    card.open = st === 'error' || openTraceCards.has(id);
    card.addEventListener('toggle', () => {
      if (card.open) openTraceCards.add(id); else openTraceCards.delete(id);
    });
    const sum = el('summary', 'card-sum');
    sum.append(el('span', 'card-kind', TRACE_BADGE[kind]));
    sum.append(el('span', 'card-label', t.label || t.name || 'инструмент'));
    if (t.risk && RISK_LABEL[t.risk]) sum.append(el('span', 'card-risk', RISK_LABEL[t.risk]));
    sum.append(el('span', 'card-status', st === 'done' ? '✓' : (st === 'error' ? '✕' : '')));
    if (t.ms) sum.append(el('span', 'card-ms', fmtMs(t.ms)));
    card.append(sum);
    const body = el('div', 'card-body');
    if (t.detail) body.append(el('div', 'card-detail', t.detail));
    if (t.preview) body.append(el('pre', 'card-preview', t.preview));
    if (!t.detail && !t.preview) {
      body.append(el('div', 'card-detail muted', st === 'running' ? 'выполняется…' : 'подробностей нет'));
    }
    card.append(body);
    return card;
  }
  function stepBudgetText(b) {
    if (!b || typeof b !== 'object') return '';
    const parts = [];
    if (b.unlimited || b.max_rounds === 0) parts.push('шаг ' + (b.round || 0) + '/∞');
    else if (b.round || b.max_rounds) parts.push('шаг ' + (b.round || 0) + '/' + (b.max_rounds || '—'));
    if (b.unlimited || b.max_calls === 0) parts.push('вызовов ' + (b.calls || 0) + '/∞');
    else if (b.calls || b.max_calls) parts.push('вызовов ' + (b.calls || 0) + '/' + (b.max_calls || '—'));
    return parts.join(' · ');
  }
  function renderStepCall(c) {
    const st = String(c.status || '');
    const row = el('div', 'step-call ' + st);
    const head = el('div', 'step-call-head');
    head.append(el('span', 'step-call-name', c.name || 'инструмент'));
    if (st) head.append(el('span', 'step-call-status', STEP_CALL_STATUS[st] || st));
    if (c.risk && RISK_LABEL[c.risk]) head.append(el('span', 'step-call-risk', RISK_LABEL[c.risk]));
    if (c.chars !== undefined && c.chars !== null) {
      head.append(el('span', 'step-call-size', c.chars + ' симв.'));
    }
    if (c.truncated) head.append(el('span', 'step-call-truncated', 'обрезано'));
    row.append(head);
    if (c.why) row.append(el('div', 'step-call-why', 'Зачем: ' + String(c.why)));
    if (c.args) row.append(el('pre', 'step-call-args', String(c.args)));
    if (c.error) row.append(el('div', 'step-call-error', String(c.error)));
    return row;
  }
  function renderStepCard(s) {
    const phase = s.phase || 'start';
    const state = s.state || 'running';
    const card = el('details', 'trace-step-card ' + state + ' step-phase-' + phase);
    const id = 'step:' + (s.id || ((s.round || 0) + ':' + phase));
    card.open = state === 'error' || openTraceCards.has(id);
    card.addEventListener('toggle', () => {
      if (card.open) openTraceCards.add(id); else openTraceCards.delete(id);
    });
    const sum = el('summary', 'card-sum');
    sum.append(el('span', 'step-phase', STEP_PHASE_LABEL[phase] || phase));
    sum.append(el('span', 'card-label', s.label || 'Шаг ' + (s.round || '')));
    sum.append(el('span', 'step-state', state === 'done' ? '✓' : (state === 'error' ? '✕' :
      (state === 'warning' ? '!' : ''))));
    if (s.ms) sum.append(el('span', 'card-ms', fmtMs(s.ms)));
    if (state === 'running') sum.title = STEP_STATE_LABEL[state];
    card.append(sum);
    const body = el('div', 'card-body');
    if (s.detail) body.append(el('div', 'card-detail', s.detail));
    else if (state === 'running') body.append(el('div', 'card-detail muted', 'выполняется…'));
    if (s.budget) {
      const budget = stepBudgetText(s.budget);
      if (budget) body.append(el('div', 'step-budget', budget));
    }
    if (phase === 'final') {
      const reason = s.stop ? (STOP_LABEL[s.stop] || s.stop) : (s.detail || 'не указана');
      body.append(el('div', 'step-final-note', 'Причина останова: ' + reason));
    }
    if (Array.isArray(s.calls) && s.calls.length) {
      const calls = el('div', 'step-calls');
      for (const c of s.calls) if (c) calls.append(renderStepCall(c));
      body.append(calls);
    }
    card.append(body);
    return card;
  }
  function renderTrace(m) {
    const tools = Array.isArray(m.tools) ? m.tools : [];
    const todos = Array.isArray(m.todos) ? m.todos : [];
    const stepMsgs = Array.isArray(m.steps) ? m.steps : [];
    if (!tools.length && !todos.length && !stepMsgs.length) return null;
    const trace = m.trace || {};
    const wrap = el('div', 'trace' + (m.pending ? ' live' : ''));
    const totalMs = tools.reduce((a, t) => a + (t.ms || 0), 0);
    const stepCount = Math.max(trace.round || 0,
      ...stepMsgs.map((s) => (s && s.round) || 0), ...tools.map((t) => t.step || 0));
    const head = el('div', 'trace-head');
    head.append(el('span', 'trace-title', 'Ход работы'));
    const meta = [];
    if (stepCount) meta.push('шагов ' + stepCount);
    meta.push('инструментов ' + tools.length);
    if (trace.reads) meta.push('чтений ' + trace.reads);
    if (trace.writes) meta.push('записей ' + trace.writes);
    if (trace.external) meta.push('внешних ' + trace.external);
    if (totalMs) meta.push(fmtMs(totalMs));
    head.append(el('span', 'trace-meta', meta.join(' · ')));
    const budget = stepBudgetText(trace.budget);
    if (budget) head.append(el('span', 'step-budget', budget));
    if (trace.stop) head.append(el('span', 'trace-stop stop-' + trace.stop, STOP_LABEL[trace.stop] || trace.stop));
    else if (m.pending) head.append(el('span', 'trace-stop running', 'выполняется'));
    if (trace.reason) head.append(el('span', 'step-reason', trace.reason));
    wrap.append(head);
    if (todos.length) wrap.append(renderPlan(todos));
    const groups = new Map();
    function groupOf(key) {
      if (!groups.has(key)) groups.set(key, []);
      return groups.get(key);
    }
    // Шаги идут первыми в своём раунде: сначала карточка шага, затем вызовы.
    for (const s of stepMsgs) {
      if (s) groupOf(s.round || 0).push({ step: s });
    }
    for (const t of tools) {
      groupOf(t.step || 0).push({ tool: t });
    }
    if (groups.size) {
      const list = el('ol', 'trace-steps');
      for (const [key, items] of groups) {
        const li = el('li', 'trace-step');
        li.append(el('span', 'step-dot'));
        const body = el('div', 'step-body');
        body.append(el('div', 'step-label', key ? 'Шаг ' + key : (stepMsgs.length ? 'Служебные' : 'Инструменты')));
        const cards = el('div', 'trace-cards');
        for (const item of items) {
          cards.append(item.step ? renderStepCard(item.step) : renderCard(item.tool));
        }
        body.append(cards);
        li.append(body);
        list.append(li);
      }
      wrap.append(list);
    }
    return wrap;
  }

  function upsertTool(bot, t) {
    if (!t || !t.id) return;
    if (!Array.isArray(bot.tools)) bot.tools = [];
    const cur = bot.tools.find((x) => x.id === t.id);
    if (cur) Object.assign(cur, t);
    else bot.tools.push({ ...t });
  }
  function upsertStep(bot, s) {
    if (!s || !s.id) return;
    if (!Array.isArray(bot.steps)) bot.steps = [];
    const cur = bot.steps.find((x) => x && x.id === s.id);
    if (cur) Object.assign(cur, s);
    else bot.steps.push({ ...s });
  }
  function addSources(bot, list) {
    if (!Array.isArray(bot.sources)) bot.sources = [];
    for (const s of list) {
      if (!s || !isHttpUrl(s.url)) continue;
      if (!bot.sources.some((x) => x.url === s.url)) bot.sources.push({ ...s });
    }
  }
  function addImage(bot, img) {
    if (!img || typeof img.url !== 'string' || !img.url) return;
    if (!Array.isArray(bot.images)) bot.images = [];
    if (bot.images.some((x) => x.url === img.url)) return;
    bot.images.push({ ...img });
  }

  async function streamChat(body, onEvent, signal, path, method) {
    const url = path || '/api/chat';
    const verb = method || 'POST';
    const res = await fetch(url, {
      method: verb,
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: verb === 'POST' ? JSON.stringify(body) : undefined,
      signal,
    });
    if (!res.ok) {
      unauthorized(res);
      let msg = 'HTTP ' + res.status;
      try { const data = await res.json(); if (data && data.error) msg = data.error; } catch { /* ignore */ }
      throw new Error(msg);
    }
    if (!res.body) throw new Error('Сервер не отдал поток');
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        let cut;
        while ((cut = buf.indexOf('\n\n')) >= 0) {
          const block = buf.slice(0, cut);
          buf = buf.slice(cut + 2);
          for (const line of block.split('\n')) {
            const t = line.trim();
            if (!t.startsWith('data:')) continue;
            const data = t.slice(5).trim();
            if (!data || data === '[DONE]') continue;
            let ev;
            try { ev = JSON.parse(data); } catch { continue; }
            onEvent(ev);
          }
        }
      }
    } finally {
      if (reader.releaseLock) reader.releaseLock();
    }
  }

  function runLocal(name) {
    if (name === 'graph') openDrawer('graph');
    else if (name === 'new') createChat();
    else if (name === 'chatmem') saveChatMemory(currentId, { command: true });
    else if (name === 'find') openDrawer('search');
  }

  async function send(override, reuse) {
    if (busy) return;
    stopSpeech();
    if (voiceRec) stopVoice();
    const text = String(override !== undefined ? override : els.input.value).trim();
    const readyFiles = pendingFiles.filter((f) => f && f.id && !f.uploading);
    if (pendingFiles.some((f) => f && f.uploading)) {
      toast('Файлы ещё загружаются — подождите секунду');
      return;
    }
    if (!text && !readyFiles.length && !reuse) return;
    const findCmd = /^\/find(?:\s+(.+))?$/i.exec(text);
    if (findCmd) {
      els.input.value = '';
      autoSize();
      updateCounter();
      hideCmdPop();
      openDrawer('search');
      if (findCmd[1]) {
        els.searchQuery.value = findCmd[1].trim();
        runSearch();
      }
      return;
    }
    const local = /^\/(graph|new|chatmem|впамять)\s*$/i.exec(text);
    if (local) {
      els.input.value = '';
      autoSize();
      updateCounter();
      hideCmdPop();
      const name = local[1].toLowerCase() === 'впамять' ? 'chatmem' : local[1].toLowerCase();
      runLocal(name);
      return;
    }
    const s = ensureSession();
    const list = messages[s.id] || (messages[s.id] = []);
    const shownText = text || readyFiles.map((f) => f.name).join(', ');
    if (!list.length && (!s.title || s.title === 'Новый чат')) {
      s.title = shownText.replace(/\s+/g, ' ').slice(0, 48);
    }
    const userFiles = readyFiles.length ? readyFiles.map((f) => ({
      id: f.id, name: f.name, size: f.size, mime: f.mime, kind: f.kind, created: f.created,
    })) : ((reuse && reuse.user && Array.isArray(reuse.user.files)) ? reuse.user.files : []);
    const user = reuse ? reuse.user : {
      id: newId(), role: 'user', text, time: Date.now(),
      ...(userFiles.length ? { files: userFiles } : {}),
    };
    const bot = reuse ? reuse.bot : { id: newId(), role: 'assistant', text: '', reasoning: '', time: Date.now(), pending: true, tools: [], steps: [], sources: [], images: [] };
    if (stage.on) { stage.bot = bot; stageSetHeard(shownText); stageSetReply(''); stageThink(shownText); }
    if (reuse) {
      // Перегенерация переиспользует id: сервер перезапишет прежний ответ,
      // а не сохранит его второй копией.
      bot.text = ''; bot.reasoning = ''; bot.tools = []; bot.steps = []; bot.trace = null; bot.sources = [];
      bot.pending = true; bot.error = null; bot.note = ''; bot.indexPending = 0;
      bot.time = Date.now();
      delete bot.gen;
    } else list.push(user, bot);
    if (list.length > 300) list.splice(0, list.length - 300);
    s.updated = Date.now();
    els.input.value = '';
    pendingFiles = [];
    renderAttachments();
    autoSize();
    updateCounter();
    hideCmdPop();
    saveSessions();
    saveMessages(s.id);
    busy = true;
    stopRequested = false;
    abortCtl = new AbortController();
    startMetrics();
    if (voiceMode.on) voiceSetState('thinking', 'Думаю…');
    // Пока ответ пишется, периодически отправляем черновик — другое устройство
    // увидит текст в потоке даже до финального сообщения от сервера.
    clearInterval(SYNC.streamTimer);
    SYNC.streamTimer = setInterval(() => { if (busy) syncPush(); }, 2000);
    renderSessions();
    updateTitle();
    renderMessages({ force: true });
    updateComposer();

    const botIdx = reuse ? reuse.idx : list.length - 1;
    let finished = false;

    try {
      const body = { message: text, chat_id: chatKey(s), web: !!settings.webSearch,
        user_msg_id: user.id, assistant_msg_id: bot.id };
      if (userFiles.length) body.files = userFiles.map((f) => ({ id: f.id }));
      // Голосовой ход: отдельная модель, отключённый reasoning и краткий ответ для озвучки.
      const voiceTurn = !!(voiceMode.on || stage.on);
      const turnModel = voiceTurn && settings.voiceModel ? settings.voiceModel : settings.model;
      if (turnModel) body.model = turnModel;
      if (voiceTurn) body.voice_mode = true;
      if (voiceTurn && settings.voiceBrief !== false) body.voice = true;
      await streamChat(body, (ev) => {
        if (typeof ev.token === 'string') { if (voiceTurn) voiceTimingMark('llm_first_token'); bot.text += ev.token; addMetricsText(ev.token); schedulePaint(bot, botIdx); if (stage.on && stage.bot === bot) stageSetReply(bot.text); }
        if (typeof ev.reasoning === 'string') { bot.reasoning += ev.reasoning; schedulePaint(bot, botIdx); }
        if (ev.tool) { upsertTool(bot, ev.tool); schedulePaint(bot, botIdx); }
        if (ev.step) { upsertStep(bot, ev.step); schedulePaint(bot, botIdx); }
        if (Array.isArray(ev.todo)) { bot.todos = ev.todo; schedulePaint(bot, botIdx); }
        if (ev.trace) { bot.trace = { ...(bot.trace || {}), ...ev.trace }; schedulePaint(bot, botIdx); }
        if (Array.isArray(ev.sources)) { addSources(bot, ev.sources); schedulePaint(bot, botIdx); }
        if (ev.image) { addImage(bot, ev.image); schedulePaint(bot, botIdx); }
        if (ev.error) { bot.error = String(ev.error); bot.pending = false; }
        if (ev.done) {
          const streamedText = bot.text || '';
          if (typeof ev.done.answer === 'string') bot.text = ev.done.answer;   // финал сервера важнее обрывочного стрима
          bot.pending = false;
          if (voiceTurn) voiceTimingMark('llm_done');
          bot.gen = voiceTurn ? { ...captureMetrics(), voice: voiceTimingSummary() } : captureMetrics();
          bot.indexPending = Number(ev.done.index_pending) || 0;
          if (ev.done.status === 'stopped') bot.note = 'Остановлено';
          else if (bot.note && bot.note.indexOf('Поток прерван') === 0) bot.note = '';
          schedulePaint(bot, botIdx);                      // авторитетный финал должен заменить черновик
          if (stage.on && stage.bot === bot) stageSetReply(bot.text);   // голосовая сцена — тот же исправленный текст
          if (voiceMode.on) {
            if (settings.voiceAutoSpeak !== false) voiceSpeak(bot);     // voiceSpeak сам остановит старое и прочитает итог
            else voiceResume();
          } else {
            feedFinalTts(bot, streamedText);
          }
          finished = true;
        }
      }, abortCtl.signal);
    } catch (err) {
      if (err && err.name === 'AbortError') {
        if (!bot.error) bot.note = stopRequested ? 'Остановлено' : 'Ответ прерван';
      } else {
        // Обрыв соединения не значит обрыв генерации: задача продолжается на сервере,
        // а финальный текст придёт через /api/chats. Не портим им уже показанный ответ.
        bot.note = 'Поток прерван — жду ответ с сервера';
        toast('Связь прервалась, проверяю ответ на сервере…');
      }
    } finally {
      stopMetrics();
      if (!bot.gen) bot.gen = captureMetrics();
      clearTimeout(paintTimer);
      paintQueued = false;
      if (bot.pending) bot.pending = false;
      for (const t of bot.tools || []) {
        if (t.status === 'running') t.status = finished ? 'done' : 'error';
      }
      for (const s of bot.steps || []) {
        if (s.state === 'running') s.state = finished ? 'done' : 'error';
      }
      if (!finished && !bot.error && !bot.note) bot.note = 'Поток завершён';
      if (!bot.text && !bot.error && !bot.note) bot.note = 'Пустой ответ';
      if (bot.error && !bot.text) bot.pending = false;
      s.updated = Date.now();
      busy = false;
      abortCtl = null;
      clearInterval(SYNC.streamTimer);
      SYNC.streamTimer = null;
      saveSessions();
      saveMessages(s.id);
      syncPush();
      updateComposer();
      renderSessions();
      renderMessages();
      refreshStatus();
      els.input.focus();
      // Голосовой режим: сначала follow-up из очереди, затем снова слушать.
      if (voiceMode.on) voiceScheduleResume();
    }
  }

  function stopGeneration() {
    if (!busy) return;
    stopRequested = true;
    if (abortCtl) abortCtl.abort();
    // Важно: останавливаем конкретный чат. Без chat_id сервер выставит глобальный
    // флаг, и после первой же остановки модель перестанет отвечать во всех чатах.
    const s = currentSession();
    const body = s ? JSON.stringify({ chat_id: chatKey(s) }) : '{}';
    fetch('/api/chat/stop', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin', body }).catch(() => {});
    toast('Останавливаю ответ…');
  }

  // ---------- действия с сообщениями: метрики, озвучка, меню ----------

  function statsNode(m) {
    if (!m || m.role === 'user' || !m.text) return null;
    const node = el('span', 'msg-stats');
    const g = m.gen || {};
    const parts = [];
    if (g.elapsed) parts.push(Number(g.elapsed).toFixed(1) + ' с');
    if (g.tokens) parts.push(String(g.tokens) + ' ток');
    if (g.tps) parts.push(Number(g.tps).toFixed(1) + ' tok/s');
    if (g.voice && g.voice.speech_to_first_audio_ms !== null && g.voice.speech_to_first_audio_ms !== undefined) {
      parts.push('до звука ' + Number(g.voice.speech_to_first_audio_ms) + ' мс');
    }
    if (!parts.length) parts.push('~' + Math.max(1, Math.round(String(m.text).length / 3.6)) + ' ток');
    node.textContent = parts.join(' · ');
    node.title = 'Скорость и токены оценены по длине текста (~3.6 символа на токен)';
    return node;
  }

  function speechPlainText(md) {
    return String(md || '')
      .replace(/```[\s\S]*?```/g, ' ')
      .replace(/`([^`]*)`/g, '$1')
      .replace(/!\[[^\]]*\]\([^)]*\)/g, ' ')
      .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
      .replace(/\[(?:\d+|n)\]/gi, ' ')          // номера источников не нужны вслух
      .replace(/https?:\/\/\S+/gi, 'ссылка')   // длинные URL не читаем по буквам
      .replace(/\bfact_id\b\s*[:=]\s*\S+/gi, ' ')
      .replace(/^#{1,6}\s*/gm, '')
      .replace(/^\s*[-*+]\s+/gm, '')             // маркеры списка
      .replace(/[*_~>|]+/g, ' ')
      .replace(/\s+/g, ' ')
      .trim();
  }

  let speakingBtn = null;
  let ttsServer = false;                 // сервер озвучки (Silero) включён И готов
  let ttsError = '';                     // причина, по которой сервер озвучки недоступен
  let ttsToken = 0;                      // номер текущей озвучки: остановка отменяет предыдущую
  let ttsAudio = null;                   // проигрываемый фрагмент
  let ttsQueue = [];                     // фразы, которые ждут озвучки
  let ttsLive = null;                    // { id, pos } — ответ, озвучиваемый по мере генерации
  let ttsDone = true;                    // ответ полностью получен, новых фраз не будет
  let ttsFeeding = 0;                    // сколько фрагментов ещё режутся на фразы на сервере
  let ttsChain = Promise.resolve();      // фрагменты режутся по порядку
  let ttsRunToken = -1;                  // для какой очереди уже запущен проигрыватель
  let ttsVoices = [];                    // список голосов с примерами от сервера
  let ttsDefaultVoice = '';              // голос по умолчанию из .env, если пользователь не выбирал
  let previewAudio = null;               // сейчас играет пример голоса
  let previewToken = 0;
  let ttsOnDone = null;                   // колбэк окончания очереди (голосовой режим)
  let legacySpeaking = false;            // сейчас говорит голос браузера (SpeechSynthesis)
  let ttsSharedAudio = null;             // один элемент на все фразы: iOS разрешает звук только после жеста
  let ttsAudioUnlocked = false;

  let voiceTurnTiming = null;             // speech_end/stt/llm/tts marks для реальной оценки latency

  function voiceTimingStart(speechEndAt) {
    const now = performance.now();
    voiceTurnTiming = {
      speech_end: Number(speechEndAt) || now,
      submitted: null,
      stt_done: null,
      llm_first_token: null,
      llm_done: null,
      tts_first_audio: null,
      tts_done: null,
    };
  }

  function voiceTimingMark(name, once = true) {
    if (!voiceTurnTiming) return;
    if (once && voiceTurnTiming[name] !== null && voiceTurnTiming[name] !== undefined) return;
    voiceTurnTiming[name] = performance.now();
  }

  function voiceTimingDuration(from, to) {
    if (voiceTurnTiming?.[from] == null || voiceTurnTiming?.[to] == null) return null;
    return Math.max(0, Math.round(voiceTurnTiming[to] - voiceTurnTiming[from]));
  }

  function voiceTimingSummary() {
    return {
      speech_to_stt_ms: voiceTimingDuration('speech_end', 'stt_done'),
      stt_to_llm_first_token_ms: voiceTimingDuration('stt_done', 'llm_first_token'),
      llm_first_token_to_done_ms: voiceTimingDuration('llm_first_token', 'llm_done'),
      speech_to_first_audio_ms: voiceTimingDuration('speech_end', 'tts_first_audio'),
      total_ms: voiceTimingDuration('speech_end', 'tts_done') ?? voiceTimingDuration('speech_end', 'llm_done'),
    };
  }

  function ttsBusy() {
    return !!(ttsLive || speakingBtn || legacySpeaking);
  }

  // iOS/Safari не даёт запускать звук, созданный после ответа сервера. Поэтому
  // элемент разблокируется в первом жесте и дальше переиспользуется.
  function silentWavUrl(ms = 40) {
    const rate = 8000;
    const n = Math.max(1, Math.floor(rate * ms / 1000));
    const buf = new ArrayBuffer(44 + n * 2);
    const v = new DataView(buf);
    const w = (off, s) => { for (let i = 0; i < s.length; i++) v.setUint8(off + i, s.charCodeAt(i)); };
    w(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); w(8, 'WAVE'); w(12, 'fmt ');
    v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true);
    v.setUint16(34, 16, true); w(36, 'data'); v.setUint32(40, n * 2, true);
    return URL.createObjectURL(new Blob([buf], { type: 'audio/wav' }));
  }

  function unlockAudio() {
    if (!ttsSharedAudio) ttsSharedAudio = new Audio();
    if (ttsAudioUnlocked) return ttsSharedAudio;
    const url = silentWavUrl();
    ttsSharedAudio.src = url;
    const done = () => { URL.revokeObjectURL(url); ttsAudioUnlocked = true; };
    const p = ttsSharedAudio.play();
    if (p && p.then) p.then(done).catch(() => {});
    else done();
    return ttsSharedAudio;
  }
  document.addEventListener('pointerdown', () => unlockAudio(), { once: true, capture: true });
  async function loadTtsStatus(retry, warm) {
    try {
      const query = [];
      if (retry) query.push('retry=1');
      if (warm) query.push('warm=1');
      const st = await api('GET', '/api/tts/status' + (query.length ? '?' + query.join('&') : ''));
      // ready=false до первого синтеза (модель грузится лениво), поэтому смотрим available
      const available = st && (st.available !== undefined ? st.available : (st.enabled && st.ready));
      ttsServer = !!available;
      ttsError = ttsServer ? '' : ((st && st.error) ||
        (st && st.enabled && !st.model_exists && !st.autodownload ? 'модель не найдена' : ''));
      if (st && Array.isArray(st.voices) && st.voices.length) ttsVoices = st.voices;
      if (st && st.speaker) ttsDefaultVoice = st.speaker;
      // Голос из старых настроек (например, Silero) больше не существует у XTTS — сбрасываем,
      // иначе меню подсвечивает несуществующий пункт, а синтез падает с «неизвестный голос».
      if (settings.ttsVoice && ttsVoices.length &&
          !ttsVoices.some((v) => v.id === settings.ttsVoice)) {
        settings.ttsVoice = '';
        saveSettings();
      }
      if (els.voiceTts) {
        els.voiceTts.innerHTML = '';
        const def = document.createElement('option');
        def.value = '';
        def.textContent = 'по умолчанию';
        def.title = ttsDefaultVoice ? (voiceById(ttsDefaultVoice).label || ttsDefaultVoice) : '';
        els.voiceTts.appendChild(def);
        for (const v of ttsVoices) {
          const opt = document.createElement('option');
          opt.value = v.id;
          opt.textContent = v.label + (v.description ? ' · ' + v.description : '');
          els.voiceTts.appendChild(opt);
        }
        els.voiceTts.value = settings.ttsVoice || '';
      }
      applyVoiceButton();
    } catch (e) {
      ttsServer = false;
      ttsError = '';
    }
    return ttsServer;
  }
  function voiceById(id) {
    return ttsVoices.find((v) => v.id === id) ||
      { id: id || '', label: id || 'Голос', description: '', preview: '' };
  }
  function applyVoiceButton() {
    if (!els.voiceBtn) return;
    const v = voiceById(currentVoice());
    if (els.voiceBtnLabel) els.voiceBtnLabel.textContent = v.label;
    els.voiceBtn.setAttribute('aria-label', 'Голос озвучки: ' + v.label + '. Выбрать или прослушать');
    els.voiceBtn.classList.toggle('on', !!settings.ttsVoice);
  }
  function currentVoice() {
    return settings.ttsVoice || ttsDefaultVoice || (ttsVoices[0] && ttsVoices[0].id) || '';
  }
  function setVoice(id) {
    if (!id || settings.ttsVoice === id) return;
    stopSpeech();                        // сменить голос можно только на новую озвучку
    settings.ttsVoice = id;
    saveSettings();
    applyVoiceButton();
    toast('Голос: ' + voiceById(id).label);
  }
  const ttsSleep = (ms) => new Promise((r) => setTimeout(r, ms));

  function stopSpeech() {
    ttsToken++;
    ttsQueue = [];
    ttsLive = null;
    ttsDone = true;
    ttsOnDone = null;
    legacySpeaking = false;
    voiceMode.duckLevel = 1;
    if (ttsAudio) {
      ttsAudio.volume = 1;
      ttsAudio.pause();
      if (ttsAudio._stop) ttsAudio._stop();
      ttsAudio = null;
    }
    if (previewAudio) { previewToken++; previewAudio.pause(); previewAudio = null; }
    if ('speechSynthesis' in window) window.speechSynthesis.cancel();
    if (speakingBtn) { speakingBtn.classList.remove('on'); speakingBtn = null; }
  }

  // Нажатие «Озвучить»: во время генерации озвучиваем уже готовые фразы и дальше — по мере появления.
  async function toggleSpeak(msg, btn) {
    const wasThis = speakingBtn && speakingBtn === btn;
    unlockAudio();
    stopSpeech();
    if (wasThis) return;
    const text = (msg && msg.text) || '';
    if (!text.trim()) return;
    if (await loadTtsStatus(true)) { startTts(msg, btn); return; }
    if (ttsError) toast('Silero не готов: ' + ttsError + '. Использую голос браузера');
    legacySpeak(text, btn);
  }

  function startTts(msg, btn, onDone) {
    const token = ttsToken;
    ttsQueue = [];
    ttsLive = { id: msg.id, pos: 0 };
    ttsDone = false;
    ttsOnDone = typeof onDone === 'function' ? onDone : null;
    speakingBtn = btn;
    if (btn) btn.classList.add('on');
    feedTts(msg, !msg.pending);
    runTts(token, btn, currentVoice());
  }

  // Не отдаём в TTS кусок, который обрывает markdown-конструкцию: открытый код,
  // ссылка или жирный шрифт читаются как мусор.
  function speechChunkSafe(chunk) {
    if (((chunk.match(/```/g) || []).length) % 2) return false;
    const plain = chunk.replace(/```[\s\S]*?```/g, ' ');
    if (((plain.match(/`/g) || []).length) % 2) return false;
    if ((plain.match(/\[/g) || []).length !== (plain.match(/\]/g) || []).length) return false;
    if (((plain.match(/\*\*/g) || []).length) % 2) return false;
    return true;
  }

  // Последняя граница предложения, после которой текст можно безопасно озвучить.
  function speechCut(text, pos) {
    const re = /[.!?…]+(\s|$)/g;
    const rest = text.slice(pos);
    let cut = -1;
    let m;
    while ((m = re.exec(rest))) {
      const end = pos + m.index + m[0].length;
      if (speechChunkSafe(text.slice(pos, end))) cut = end;
    }
    // Если предложение ещё не закончилось, но уже длинное, режем по запятой:
    // первая фраза начинает звучать раньше, не дожидаясь всей мысли.
    if (cut < 0 && rest.length > 110) {
      const window = rest.slice(0, 170);
      const soft = /[,;:—–]\s/g;
      let best = -1;
      while ((m = soft.exec(window))) {
        if (m.index + m[0].length >= 70) best = m.index + m[0].length;
      }
      if (best > 0 && speechChunkSafe(text.slice(pos, pos + best))) cut = pos + best;
    }
    return cut;
  }

  // Режем новый кусок ответа на фразы и ставим в очередь. Только законченные предложения:
  // хвост без точки ждёт продолжения, а при final — озвучивается целиком.
  function feedTts(msg, final) {
    if (!ttsLive || !msg || ttsLive.id !== msg.id) return;
    // «Только готовый ответ»: во время стрима ничего не читаем, ждём final.
    if (!final && settings.ttsFinalOnly) return;
    const text = msg.text || '';
    let cut = text.length;
    if (!final) {
      cut = speechCut(text, ttsLive.pos);
      if (cut < 0) return;
    }
    const chunk = text.slice(ttsLive.pos, cut);
    ttsLive.pos = cut;
    if (!chunk.trim()) { if (final) ttsDone = true; return; }
    const token = ttsToken;
    ttsFeeding++;
    ttsChain = ttsChain.then(async () => {
      try {
        const r = await api('POST', '/api/tts/segments', { text: chunk });
        if (token === ttsToken && Array.isArray(r.segments)) ttsQueue.push(...r.segments);
      } catch (e) {
        // фрагмент не разрезался: пропускаем, ответ всё равно озвучится дальше
      } finally {
        ttsFeeding--;
        if (final) ttsDone = true;
      }
    });
  }

  // Авторитетный финал может отличаться от уже прочитанного потока.
  // Нельзя отозвать уже прозвучавшие фрагменты, но можно отменить остаток
  // и прочитать исправленный ответ целиком. Если поток совпал — дочитываем хвост.
  function feedFinalTts(msg, previousText) {
    if (!ttsLive || !msg || ttsLive.id !== msg.id) { feedTts(msg, true); return; }
    const corrected = msg.text || '';
    const streamed = previousText || '';
    if (corrected === streamed) { feedTts(msg, true); return; }
    const btn = speakingBtn;
    const onDone = ttsOnDone;
    stopSpeech();
    if (corrected.trim()) startTts(msg, btn, onDone);
    else if (onDone) setTimeout(onDone, 0);
  }

  function fetchTtsSegment(seg, voice) {
    return fetch('/api/tts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ text: speechPlainText(seg), speaker: voice || currentVoice() }),
    }).then(async (r) => {
      if (!r.ok) {
        let msg = '';
        try { msg = (await r.json()).message || ''; } catch (e) { /* не JSON */ }
        throw new Error(msg || ('tts ' + r.status));
      }
      return r.blob();
    }).then((blob) => URL.createObjectURL(blob));
  }

  // Короткий пример голоса из списка. Не трогает очередь основного озвучивания.
  async function previewVoice(id) {
    const token = ++previewToken;
    if (previewAudio) { previewAudio.pause(); previewAudio = null; }
    document.querySelectorAll('.voice-play.playing').forEach((b) => b.classList.remove('playing'));
    if (!(await loadTtsStatus(true))) {
      toast('Silero недоступен' + (ttsError ? ': ' + ttsError : ''));
      return;
    }
    const v = voiceById(id);
    const text = v.preview || 'Привет! Это пример озвучки.';
    try {
      const url = await fetchTtsSegment(text, id);
      if (token !== previewToken) { URL.revokeObjectURL(url); return; }
      const a = new Audio(url);
      previewAudio = a;
      const done = () => {
        if (previewAudio === a) previewAudio = null;
        URL.revokeObjectURL(url);
        document.querySelectorAll('.voice-play.playing').forEach((b) => b.classList.remove('playing'));
      };
      a.onended = done;
      a.onerror = done;
      a.play().catch(done);
    } catch (e) {
      toast('Не удалось прослушать голос: ' + ((e && e.message) || e));
    }
  }

  // Проигрыватель: берёт фразы из очереди, следующую качает, пока играет текущая.
  async function runTts(token, btn, voice) {
    if (ttsRunToken === token) return;
    ttsRunToken = token;
    let prefetched = null;
    let playFailed = false;
    const finish = () => {
      if (token !== ttsToken) return;
      if (btn) btn.classList.remove('on');
      if (speakingBtn === btn) speakingBtn = null;
      if (ttsAudio) ttsAudio.volume = 1;
      ttsLive = null;
      ttsAudio = null;
      ttsRunToken = -1;
      if (voiceMode.on) voiceTimingMark('tts_done');
      const cb = ttsOnDone;
      ttsOnDone = null;
      if (cb) setTimeout(cb, 0);
    };
    for (;;) {
      if (token !== ttsToken) return;
      if (!ttsQueue.length) {
        if (ttsDone && ttsFeeding === 0) break;
        await ttsSleep(120);
        continue;
      }
      const seg = ttsQueue.shift();
      const ready = prefetched && prefetched.seg === seg ? prefetched.p : fetchTtsSegment(seg, voice);
      prefetched = null;
      let url;
      try {
        url = await ready;
      } catch (e) {
        // сервер озвучки не ответил: остаток ответа — голосом браузера
        ttsServer = false;
        const why = (e && e.message) ? ': ' + String(e.message).slice(0, 120) : '';
        toast('Озвучка сервера недоступна' + why + '. Использую голос браузера');
        const rest = [seg, ...ttsQueue].join(' ');
        ttsQueue = [];
        // Колбэк окончания остаётся у legacySpeak: иначе голосовой режим
        // не вернётся к прослушиванию после ответа голосом браузера.
        if (btn) btn.classList.remove('on');
        if (speakingBtn === btn) speakingBtn = null;
        if (ttsAudio) ttsAudio.volume = 1;
        ttsLive = null;
        ttsAudio = null;
        ttsRunToken = -1;
        legacySpeak(rest, btn);
        return;
      }
      if (ttsQueue.length) {
        const nxt = ttsQueue[0];
        prefetched = { seg: nxt, p: fetchTtsSegment(nxt, voice) };
        prefetched.p.catch(() => {});
      }
      await new Promise((resolve) => {
        const a = ttsSharedAudio || new Audio();
        a.onended = null;
        a.onerror = null;
        a._stop = null;
        a.src = url;
        // Если пользователь говорит поверх ответа, следующая фраза не должна
        // внезапно заиграть в полную громкость: сохраняем текущее приглушение.
        a.volume = voiceMode.duckLevel > 0 ? voiceMode.duckLevel : 1;
        ttsAudio = a;
        a.onended = resolve;
        a.onerror = resolve;
        a._stop = resolve;
        a.onplaying = () => { if (voiceMode.on) voiceTimingMark('tts_first_audio'); };
        voiceMode.speechStartedAt = performance.now();
        a.play().catch(() => {
          playFailed = true;
          toast('Звук заблокирован браузером: коснитесь экрана и включите озвучку ещё раз');
          resolve();
        });
      });
      URL.revokeObjectURL(url);
      if (playFailed) { finish(); return; }
    }
    finish();
  }

  let browserVoiceCache = [];
  function refreshBrowserVoices() {
    if (!('speechSynthesis' in window)) return;
    try { browserVoiceCache = window.speechSynthesis.getVoices() || []; } catch (_) { browserVoiceCache = []; }
  }
  if ('speechSynthesis' in window) {
    refreshBrowserVoices();
    window.speechSynthesis.addEventListener?.('voiceschanged', refreshBrowserVoices);
  }

  function pickBrowserVoice(lang) {
    const list = browserVoiceCache.length ? browserVoiceCache : (() => {
      refreshBrowserVoices();
      return browserVoiceCache;
    })();
    if (!list.length) return null;
    const want = String(lang || 'ru').slice(0, 2).toLowerCase();
    const score = (v) => {
      const name = String(v.name || '').toLowerCase();
      const voiceLang = String(v.lang || '').toLowerCase();
      let n = voiceLang.startsWith(want) ? 100 : (voiceLang.startsWith('ru') && want === 'ru' ? 90 : 0);
      if (/\bnatural\b|online \(natural\)|neural/.test(name)) n += 40;
      if (/google|microsoft/.test(name)) n += 12;
      if (/premium|enhanced/.test(name)) n += 18;
      if (v.localService) n += 4;      // локальные голоса не зависят от сети
      return n;
    };
    return list.filter((v) => String(v.lang || '').toLowerCase().startsWith(want))
      .sort((a, b) => score(b) - score(a))[0] || null;
  }

  function legacySpeak(text, btn) {
    const finishLegacy = () => {
      if (voiceMode.on) voiceTimingMark('tts_done');
      const cb = ttsOnDone;
      ttsOnDone = null;
      if (cb) setTimeout(cb, 0);
    };
    if (!('speechSynthesis' in window)) { finishLegacy(); return; }
    const plain = speechPlainText(text);
    if (!plain) { finishLegacy(); return; }
    const lang = settings.voiceLang === 'en' ? 'en' : 'ru';
    const u = new SpeechSynthesisUtterance(plain);
    u.lang = lang === 'en' ? 'en-US' : 'ru-RU';
    const voice = pickBrowserVoice(lang);
    if (voice) u.voice = voice;
    // Чуть быстрее и с ровной высотой: так системный голос звучит живее,
    // а не как по слогам прочитанный текст.
    u.rate = 1.02;
    u.pitch = 1.0;
    u.volume = 1;
    const done = () => {
      legacySpeaking = false;
      if (speakingBtn === btn) { if (btn) btn.classList.remove('on'); speakingBtn = null; }
      if (voiceMode.on) voiceTimingMark('tts_done');
      const cb = ttsOnDone;
      ttsOnDone = null;
      if (cb) setTimeout(cb, 0);
    };
    u.onend = done;
    u.onerror = done;
    u.onstart = () => { if (voiceMode.on) voiceTimingMark('tts_first_audio'); };
    speakingBtn = btn;
    legacySpeaking = true;
    if (btn) btn.classList.add('on');
    try { window.speechSynthesis.speak(u); }
    catch (_) { done(); }
  }

  function actButton(title, icon, onClick) {
    const b = el('button', 'act');
    b.type = 'button';
    b.title = title;
    b.setAttribute('aria-label', title);
    b.innerHTML = icon;
    b.addEventListener('click', (e) => { e.stopPropagation(); onClick(b); });
    return b;
  }

  function regenerate(idx) {
    if (busy) return;
    const s = currentSession();
    if (!s) return;
    const list = messages[s.id] || [];
    const bot = list[idx];
    if (!bot || bot.role === 'user') return;
    let userIdx = idx - 1;
    while (userIdx >= 0 && list[userIdx].role !== 'user') userIdx--;
    if (userIdx < 0) { toast('Нет вопроса для перегенерации'); return; }
    if (list.length - 1 > idx) list.splice(idx + 1);
    stopSpeech();
    toast('Генерирую другой ответ…');
    send(list[userIdx].text, { user: list[userIdx], bot, idx });
  }

  let menuEl = null;
  function closeMenu() {
    if (menuEl) {
      menuEl.remove();
      menuEl = null;
      document.dispatchEvent(new Event('pulsenet:menu-close'));
    }
  }
  function placeMenu(m, x, y) {
    document.body.appendChild(m);
    const r = m.getBoundingClientRect();
    // visualViewport учитывает клавиатуру iOS; window.innerHeight — нет.
    const vv = window.visualViewport;
    const vLeft = vv ? vv.offsetLeft : 0;
    const vTop = vv ? vv.offsetTop : 0;
    const vw = vv ? vv.width : window.innerWidth;
    const vh = vv ? vv.height : window.innerHeight;
    m.style.left = Math.max(vLeft + 8, Math.min(x, vLeft + vw - r.width - 8)) + 'px';
    m.style.top = Math.max(vTop + 8, Math.min(y, vTop + vh - r.height - 8)) + 'px';
    menuEl = m;
  }
  function showMenu(x, y, items) {
    closeMenu();
    const m = el('div', 'ui-menu');
    m.setAttribute('role', 'menu');
    for (const it of items) {
      if (it.sep) { m.appendChild(el('div', 'ui-menu-sep')); continue; }
      const b = el('button', 'ui-menu-item' + (it.danger ? ' danger' : ''), it.label);
      b.type = 'button';
      b.setAttribute('role', 'menuitem');
      b.disabled = !!it.disabled;
      b.addEventListener('click', () => { closeMenu(); if (it.onClick) it.onClick(); });
      m.appendChild(b);
    }
    placeMenu(m, x, y);
  }
  function showVoiceMenu(anchor) {
    closeMenu();
    if (!ttsVoices.length) ttsVoices = [
      { id: 'Claribel Dervla', label: 'Claribel Dervla', description: 'встроенный голос XTTS' },
      { id: 'Daisy Studious', label: 'Daisy Studious', description: 'встроенный голос XTTS' },
      { id: 'Ana Florence', label: 'Ana Florence', description: 'встроенный голос XTTS' },
    ];
    const m = el('div', 'ui-menu voice-menu');
    m.setAttribute('role', 'menu');
    m.appendChild(el('div', 'voice-menu-title', 'Голос озвучки · ▶ — пример'));
    const activeVoice = currentVoice();
    for (const v of ttsVoices) {
      const row = el('div', 'voice-item' + (activeVoice === v.id ? ' selected' : ''));
      row.setAttribute('role', 'menuitem');
      const meta = el('div', 'voice-meta');
      meta.appendChild(el('div', 'voice-name', v.label || v.id));
      if (v.description) meta.appendChild(el('div', 'voice-desc', v.description));
      const play = el('button', 'voice-play', '▶');
      play.type = 'button';
      play.title = 'Прослушать: ' + (v.label || v.id);
      play.setAttribute('aria-label', play.title);
      play.addEventListener('click', (e) => { e.stopPropagation(); previewVoice(v.id); });
      row.appendChild(meta);
      row.appendChild(play);
      row.addEventListener('click', () => { setVoice(v.id); closeMenu(); });
      m.appendChild(row);
    }
    const r = anchor.getBoundingClientRect();
    placeMenu(m, Math.max(8, r.left), r.bottom + 6);
    els.voiceBtn.setAttribute('aria-expanded', 'true');
    const off = () => {
      els.voiceBtn.setAttribute('aria-expanded', 'false');
      document.removeEventListener('pulsenet:menu-close', off);
    };
    document.addEventListener('pulsenet:menu-close', off);
  }
  function showMessageMenu(x, y, idx) {
    const s = currentSession();
    const m = s && (messages[s.id] || [])[idx];
    if (!m) return;
    const isBot = m.role !== 'user';
    const g = m.gen || {};
    const stat = [g.tps ? Number(g.tps).toFixed(1) + ' tok/s' : '',
                  g.tokens ? g.tokens + ' ток' : '',
                  g.elapsed ? Number(g.elapsed).toFixed(1) + ' с' : ''].filter(Boolean).join(' · ') ||
                 '≈' + Math.max(1, Math.round(String(m.text || '').length / 3.6)) + ' ток';
    showMenu(x, y, [
      { label: 'Копировать', disabled: !m.text, onClick: () => copyText(m.text || '') },
      { label: 'Найти в памяти', disabled: !m.text,
        onClick: () => { openDrawer('search'); els.searchQuery.value = shorten(m.text || '', 160); runSearch(); } },
      { label: 'Сохранить сообщение в память', disabled: !m.text || busy,
        onClick: () => saveMessageToMemory(idx) },
      { label: 'Другой ответ', disabled: !isBot || busy, onClick: () => regenerate(idx) },
      { label: speakingBtn && isBot ? 'Остановить озвучивание' : 'Озвучить',
        disabled: (!speakingBtn || !isBot) && (!isBot || !m.text),
        onClick: () => { if (speakingBtn) stopSpeech(); else toggleSpeak(m, null); } },
      { sep: true },
      { label: 'Метрики: ' + stat, disabled: true },
    ]);
  }
  function showBlankMenu(x, y) {
    showMenu(x, y, [
      { label: 'Новый чат', onClick: () => createChat() },
      { label: 'Чат в память', disabled: !currentId || !(messages[currentId] || []).length,
        onClick: () => saveChatMemory(currentId, { command: true }) },
      { sep: true },
      { label: 'Память: поиск', onClick: () => openDrawer('search') },
      { label: 'Память: факты', onClick: () => openDrawer('facts') },
      { label: 'Настройки', onClick: () => { if (els.settingsDialog.showModal) els.settingsDialog.showModal(); } },
    ]);
  }
  function showChatMenu(x, y, id) {
    const s = sessions.find((v) => v.id === id);
    if (!s) return;
    const current = id === currentId;
    const n = (messages[id] || []).length;
    showMenu(x, y, [
      { label: current ? 'Текущий чат' : 'Открыть чат', disabled: current,
        onClick: () => selectSession(id) },
      { label: 'Выгрузить в .md', disabled: !n, onClick: () => exportChat(id) },
      { label: 'В память (факты + дедупликация)', disabled: !n,
        onClick: () => saveChatMemory(id) },
      { sep: true },
      { label: 'Переименовать', disabled: !current, onClick: () => startRename() },
      { label: 'Очистить историю', disabled: !n || busy, onClick: () => clearChat(id) },
      { label: 'Удалить чат', danger: true, disabled: busy, onClick: () => deleteChat(id) },
    ]);
  }

  function showFactMenu(x, y, fid, text) {
    showMenu(x, y, [
      { label: 'Копировать факт', disabled: !text, onClick: () => copyText(String(text || '')) },
      { label: 'Копировать ID', disabled: !fid, onClick: () => copyText(String(fid || '')) },
      { label: 'Найти связанное', disabled: !text,
        onClick: () => { openDrawer('search'); els.searchQuery.value = shorten(text || '', 160); runSearch(); } },
      { sep: true },
      { label: 'Верно', onClick: () => memoryAction('/api/memory/confirm', { fact_id: fid, yes: true }, 'Факт подтверждён') },
      { label: 'Неверно', onClick: () => memoryAction('/api/memory/confirm', { fact_id: fid, yes: false }, 'Уверенность снижена') },
      { label: 'Пересобрать', onClick: () => distillFact(fid) },
      { label: 'Отозвать', danger: true, onClick: async () => {
        if (!(await ask('Отозвать факт?', 'Факт перестанет участвовать в ответах.', 'Отозвать'))) return;
        memoryAction('/api/memory/retract', { fact_id: fid }, 'Факт отозван');
      } },
    ]);
  }

  function nodeFactIds(n) {
    const out = [];
    for (const e of graph.edges) {
      if (e.a !== n && e.b !== n) continue;
      const fid = e.id || e.fact_id;
      if (fid && !out.includes(fid)) out.push(fid);
    }
    return out;
  }

  function selectedFactIds(nodes) {
    const ids = [];
    for (const n of nodes || []) {
      for (const fid of nodeFactIds(n)) if (!ids.includes(fid)) ids.push(fid);
    }
    return ids;
  }

  async function autoRecombineSelected(nodes) {
    const sel = (nodes && nodes.length ? nodes : selectedNodes()).filter(Boolean);
    if (sel.length < 2) { toast('Выберите минимум два нейрона (Ctrl+клик)'); return; }
    const ids = selectedFactIds(sel);
    if (ids.length < 2) { toast('У выбранных нейронов недостаточно фактов для слияния'); return; }
    const label = sel.map((n) => shorten(n.label, 24)).join(', ');
    if (!(await ask('Авто-рекомбинация нейронов?',
      'LLM объединит факты выбранных нейронов (' + sel.length + '): ' + label, 'Объединить'))) return;
    try {
      toast('LLM объединяет нейроны…');
      const out = await api('POST', '/api/memory/recombine', {
        fact_ids: ids, model: settings.model || '', apply: true,
      });
      const p = out.preview || {};
      toast('Нейроны объединены: ' + [p.s, p.r, p.o].filter(Boolean).join(' '));
      clearSelection();
      await refreshMemoryViews();
    } catch (err) {
      toast('Ошибка авто-рекомбинации: ' + (err.message || err));
    }
  }

  function showNodeMenu(x, y, n) {
    if (n && !graph.selectedIds.has(n.id)) setSelectedNodes([n], n);
    const ids = nodeFactIds(n);
    const sel = selectedNodes();
    const multi = sel.length > 1;
    const selIds = selectedFactIds(sel);
    showMenu(x, y, [
      { label: multi ? 'Выбрано: ' + sel.length + ' нейронов' : 'Копировать название', disabled: multi,
        onClick: () => copyText(n.label) },
      { label: n.fixed ? 'Открепить позицию' : 'Закрепить позицию', disabled: multi, onClick: () => {
          n.fixed = !n.fixed; toast(n.fixed ? 'Нейрон закреплён' : 'Позиция свободна'); draw();
        } },
      { sep: true },
      { label: 'Авто-рекомбинация выбранных (LLM)', disabled: sel.length < 2 || selIds.length < 2,
        onClick: () => autoRecombineSelected(sel) },
      { label: 'Снять выделение', disabled: !multi, onClick: clearSelection },
      { sep: true },
      { label: 'Править вручную', disabled: multi || !ids.length, onClick: () => openEditDialog(n, ids) },
      { label: 'Дистилляция LLM', disabled: multi || !ids.length, onClick: () => openDistillDialog(n, ids) },
      { label: 'Поиск дублей LLM', disabled: multi || !ids.length, onClick: () => openDedupeDialog(ids) },
      { label: 'Рекомбинация с нейроном…', disabled: multi || !ids.length, onClick: () => openMergeDialog(n, ids) },
      { sep: true },
      { label: 'Раскладка заново', onClick: relayoutGraph },
      { label: 'Удалить нейрон из памяти', danger: true, disabled: multi || !ids.length, onClick: async () => {
          const ok = await ask('Удалить нейрон?',
            'Все его факты будут отозваны. История изменений останется в журнале.', 'Удалить');
          if (!ok) return;
          await memoryAction('/api/memory/forget', { node_id: n.id }, 'Нейрон удалён из памяти');
          if (graph.selected === n) clearSelection();
        } },
    ]);
  }

  // Универсальное «меню по правой кнопке / долгому нажатию»: работает на сообщениях,
  // чатах, фактах — везде, где есть осмысленные действия над объектом.
  function isMenuExempt(target, root) {
    if (!target || target === root || !target.closest) return false;
    // Кнопка чата в сайдбаре сама является root: клик по её внутреннему <span>
    // не должен считаться кликом по вложенной интерактивной кнопке.
    const hit = target.closest('button, a, input, textarea, select, [contenteditable="true"], [role="menuitem"]');
    return !!hit && hit !== root;
  }
  function attachMenu(root, open, skipSelector) {
    if (!root) return;
    const skipped = (target) => !!skipSelector && !!target.closest && !!target.closest(skipSelector);
    root.addEventListener('contextmenu', (e) => {
      // На iOS long-press в поле ввода порождает contextmenu — отдаём его
      // системе (выделение, вставка, «Искать»), иначе меню перекрывает клавиатуру.
      if (isMenuExempt(e.target, root) || skipped(e.target)) return;
      e.preventDefault();
      open(e.clientX, e.clientY);
    });
    let timer = null, swallow = false;
    const clear = () => { clearTimeout(timer); timer = null; root.classList.remove('menu-press'); };
    root.addEventListener('touchstart', (e) => {
      if (e.touches.length !== 1 || isMenuExempt(e.target, root) || skipped(e.target)) { clear(); return; }
      const t = e.touches[0], x = t.clientX, y = t.clientY;
      clear();
      root.classList.add('menu-press');
      timer = setTimeout(() => {
        timer = null;
        root.classList.remove('menu-press');
        swallow = true;
        setTimeout(() => { swallow = false; }, 600);
        open(x, y);
        if (navigator.vibrate) navigator.vibrate(12);
      }, 500);
    }, { passive: true });
    root.addEventListener('touchmove', clear, { passive: true });
    root.addEventListener('touchend', clear);
    root.addEventListener('touchcancel', clear);
    root.addEventListener('click', (e) => {
      if (!swallow) return;
      swallow = false;
      e.preventDefault();
      e.stopPropagation();
    }, true);
  }
  function attachMessageMenu(root, idx) {
    attachMenu(root, (x, y) => showMessageMenu(x, y, idx));
  }
  document.addEventListener('pointerdown', (e) => {
    if (menuEl && !menuEl.contains(e.target)) closeMenu();
  }, true);
  // Фокус поля = пользователь печатает: любое меню должно исчезнуть, иначе на iOS
  // оно остаётся «под» клавиатурой и мешает вводу.
  document.addEventListener('focusin', (e) => {
    if (e.target && e.target.closest && e.target.closest('input, textarea, select, [contenteditable="true"]')) closeMenu();
  }, true);
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeMenu(); });
  window.addEventListener('scroll', (e) => {
    // Список голосов длинный и прокручивается внутри меню. Такой scroll доходит
    // до window в фазе захвата — закрывать меню из-за него нельзя.
    if (menuEl && e && e.target && menuEl.contains(e.target)) return;
    closeMenu();
  }, true);
  window.addEventListener('resize', closeMenu);
  if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', closeMenu);
    window.visualViewport.addEventListener('scroll', closeMenu);
  }

  // ---------- команды ----------

  function commandMatches(value) {
    if (!value.startsWith('/') || /\s/.test(value)) return [];
    const q = value.slice(1).toLowerCase();
    return COMMANDS.filter((c) => c.name.startsWith(q));
  }
  function hideCmdPop() {
    els.cmdPop.hidden = true;
    cmdItems = [];
    cmdIndex = 0;
  }
  function updateCmdPop() {
    if (busy) { hideCmdPop(); return; }
    cmdItems = commandMatches(els.input.value);
    if (!cmdItems.length) { hideCmdPop(); return; }
    cmdIndex = Math.min(cmdIndex, cmdItems.length - 1);
    els.cmdPop.innerHTML = '';
    cmdItems.forEach((c, i) => {
      const b = el('button', 'cmd-item' + (i === cmdIndex ? ' on' : ''));
      b.type = 'button';
      b.setAttribute('role', 'option');
      b.setAttribute('aria-selected', i === cmdIndex ? 'true' : 'false');
      b.appendChild(el('b', '', '/' + c.name + (c.arg ? ' ' + c.arg : '')));
      b.appendChild(el('span', '', c.hint));
      b.addEventListener('mousedown', (e) => { e.preventDefault(); pickCommand(c); });
      els.cmdPop.appendChild(b);
    });
    els.cmdPop.hidden = false;
  }
  function pickCommand(c) {
    hideCmdPop();
    if (c.local) {
      els.input.value = '';
      autoSize();
      updateCounter();
      runLocal(c.name);
      return;
    }
    fillInput('/' + c.name + ' ');
  }
  function moveCmd(step) {
    if (!cmdItems.length) return;
    cmdIndex = (cmdIndex + step + cmdItems.length) % cmdItems.length;
    updateCmdPop();
  }

  // ---------- модели ----------

  async function loadModels() {
    const select = els.modelSelect;
    if (!select) return;
    const setHint = (text) => { select.title = text; };
    select.innerHTML = '<option value="">загрузка моделей…</option>';
    setHint('загрузка списка…');
    try {
      const data = await api('GET', '/api/models');
      const models = Array.isArray(data.models) ? data.models : [];
      select.innerHTML = '';
      const def = document.createElement('option');
      def.value = '';
      // Полное имя модели не влезает в мобильный select и обрезается посреди слова.
      // Держим короткую подпись; имя по умолчанию остаётся в title/статусе.
      def.textContent = 'по умолчанию';
      def.title = data.default || '';
      select.appendChild(def);
      if (settings.model && !models.includes(settings.model)) models.unshift(settings.model);
      for (const id of models) {
        const opt = document.createElement('option');
        opt.value = id;
        opt.textContent = id;
        select.appendChild(opt);
      }
      if (!models.length && !settings.model) {
        const none = document.createElement('option');
        none.value = '';
        none.textContent = 'моделей нет';
        select.appendChild(none);
      }
      select.value = settings.model || '';
      const vsel = els.voiceModel;
      if (vsel) {
        vsel.innerHTML = '';
        const vdef = document.createElement('option');
        vdef.value = '';
        vdef.textContent = 'как в чате';
        vsel.appendChild(vdef);
        const vmodels = settings.voiceModel && !models.includes(settings.voiceModel)
          ? [settings.voiceModel, ...models] : models;
        for (const id of vmodels) {
          const opt = document.createElement('option');
          opt.value = id;
          opt.textContent = id;
          vsel.appendChild(opt);
        }
        vsel.value = settings.voiceModel || '';
      }
      setHint(models.length
        ? '«По умолчанию» — модель, загруженная в LM Studio сейчас; факты идут той же моделью. Эмбеддинги в список не входят.'
        : 'Моделей нет: загрузите модель в LM Studio или проверьте LLM_BACKEND.');
    } catch (err) {
      select.innerHTML = '<option value="">список недоступен</option>';
      setHint('Список недоступен: ' + (err.message || err));
    }
  }

  // ---------- status ----------

  function renderStatus(s) {
    const m = s.memory || {};
    els.drawerSub.textContent = 'фактов: ' + (m.facts_active ?? 0) + ' · документов: ' + (m.docs ?? 0);
    els.statusGrid.innerHTML = '';
    const items = [
      ['факты', m.facts_active],
      ['документы', m.docs],
      ['фрагменты', m.chunks],
      ['сущности', m.entities],
      ['связи', m.relations],
      ['очередь', s.index_pending],
    ];
    for (const [label, value] of items) {
      const card = el('div', 'stat');
      card.appendChild(el('b', '', value ?? '—'));
      card.appendChild(el('span', '', label));
      els.statusGrid.appendChild(card);
    }
    const wide = el('div', 'stat wide');
    wide.appendChild(el('b', '', (s.model || s.backend || '—')));
    wide.appendChild(el('span', '', 'модель · ' + (s.backend || 'backend')));
    els.statusGrid.appendChild(wide);
    const mem2 = el('div', 'stat wide');
    const online = s.memory_online !== false;
    mem2.appendChild(el('b', '', (s.memory_backend === 'mcp' ? 'общая память (MCP)' : 'локальная память') +
      (online ? '' : ' — недоступна')));
    mem2.appendChild(el('span', '', online ? 'все агенты пишут в одно хранилище' : 'чат работает без памяти, сообщения ждут восстановления'));
    els.statusGrid.appendChild(mem2);
    if (s.loaded_model) {
      const lm = el('div', 'stat wide');
      lm.appendChild(el('b', '', s.loaded_model));
      lm.appendChild(el('span', '', 'загружена в LM Studio сейчас'));
      els.statusGrid.appendChild(lm);
    }
    if (s.fact_model) {
      const fm = el('div', 'stat wide');
      fm.appendChild(el('b', '', s.fact_model));
      fm.appendChild(el('span', '', 'модель записи фактов (та же, что в чате)'));
      els.statusGrid.appendChild(fm);
    }
    if (s.embedder) {
      const e = el('div', 'stat wide');
      e.appendChild(el('b', '', s.embedder.name || m.encoder || '—'));
      const where = s.embedder.location === 'mcp' ? ' · в MCP' : '';
      e.appendChild(el('span', '', 'эмбеддер' + where + (s.embedder.model ? ' · ' + s.embedder.model : '')));
      els.statusGrid.appendChild(e);
    }
    els.errorsBox.innerHTML = '';
    const errors = Array.isArray(s.errors) ? s.errors : [];
    if (!errors.length) {
      els.errorsBox.appendChild(el('div', 'empty', 'нет'));
    } else {
      for (const err of errors.slice(0, 10)) {
        const card = el('div', 'card');
        const line = typeof err === 'string'
          ? err
          : [err.time, err.where].filter(Boolean).join(' · ') + (err.message ? ': ' + err.message : '');
        card.appendChild(el('div', 'fact-text', line || 'неизвестная ошибка'));
        els.errorsBox.appendChild(card);
      }
    }
  }

  async function refreshStatus() {
    if (statusBusy) return;
    statusBusy = true;
    try {
      const s = await api('GET', '/api/status');
      pullSettings();  // подхватить настройки, изменённые на другом устройстве
      const m = s.memory || {};
      els.statusDot.className = 'status ok';
      els.modelChip.classList.remove('bad');
      els.modelName.textContent = s.model || s.backend || 'модель';
      els.modelChip.title = 'Бэкенд: ' + (s.backend || '—') + (s.model ? ' · модель: ' + s.model : '') +
        (s.loaded_model ? ' · загружена в LM Studio: ' + s.loaded_model : '');
      els.chatSub.textContent = (s.backend || 'backend') + (s.model ? ' · ' + s.model : '') +
        ' · фактов: ' + (m.facts_active ?? 0);
      els.sbStat.textContent = (m.facts_active ?? 0) + ' фактов · ' + (m.docs ?? 0) + ' документов' +
        ' · очередь ' + (s.index_pending ?? 0);
      renderStatus(s);
    } catch {
      els.statusDot.className = 'status bad';
      els.modelChip.classList.add('bad');
      els.chatSub.textContent = 'сервер недоступен';
    } finally {
      statusBusy = false;
    }
  }

  // ---------- карта нейронов ----------
  // Узлы — сущности памяти, связи — действующие факты. Раскладка — силовая (Фрюхтерман–Рейнгольд),
  // позиции сохраняются между обновлениями, новые узлы (созданные в этой сессии) подсвечиваются.

  const graph = {
    nodes: [], edges: [], byId: {}, W: 0, H: 0, dpr: 1, temp: 0, frames: 0, raf: 0,
    hover: null, selected: null, selectedIds: new Set(), busy: false, typeColors: {}, relColors: {}, pulses: [],
    anim: [], nodeDrag: null, pointers: new Map(), pinch: null,
    thought: null, thoughtId: null, paths: [], pathIndex: 0,
    pathIds: new Set(), pathNodeIds: new Set(),
    altIds: new Set(), altNodeIds: new Set(), openIds: new Set(),
    conflictIds: new Set(), conflictNodeIds: new Set(),
    view: { scale: 1, ox: 0, oy: 0 }, drag: null, press: null, fullscreen: false,
    sessionStart: Date.now(),
  };
  const LAYOUT_FRAMES = 420;
  const LONG_PRESS_MS = 450;
  // Цвета состояний мысли: жёлтый — выбранный путь, голубой — альтернативы,
  // зелёный пунктир — открытые звенья, красный — конфликт функционального отношения.
  const PATH_COLOR = '#ffd36e';
  const ALT_COLOR = '#7fd8ff';
  const GHOST_COLOR = '#9fe0b8';
  const CONFLICT_COLOR = '#ff6b6b';

  function typeColor(type) {
    const key = type || 'без типа';
    if (!graph.typeColors[key]) {
      graph.typeColors[key] = PALETTE[Object.keys(graph.typeColors).length % PALETTE.length];
    }
    return graph.typeColors[key];
  }
  // Цвет связи по отношению — как в MCPIISys: по цвету видно, какие именно
  // синапсы связывают выбранный нейрон с соседями.
  function relColor(label) {
    const key = String(label || 'связь');
    if (!graph.relColors[key]) {
      graph.relColors[key] = PALETTE[(Object.keys(graph.relColors).length + 3) % PALETTE.length];
    }
    return graph.relColors[key];
  }
  function shorten(text, n) {
    const s = String(text || '');
    return s.length > n ? s.slice(0, n - 1) + '…' : s;
  }
  function graphVisible() {
    return drawerTab === 'graph' && els.drawer.classList.contains('open');
  }

  function resizeGraph() {
    const c = els.graphCanvas;
    const box = els.graphStage;
    if (!box) return;
    const w = box.clientWidth || 300;
    const h = box.clientHeight || 340;
    graph.dpr = window.devicePixelRatio || 1;
    graph.W = w;
    graph.H = h;
    c.width = Math.round(w * graph.dpr);
    c.height = Math.round(h * graph.dpr);
    c.style.width = w + 'px';
    c.style.height = h + 'px';
    kick();
  }

  function spawnPulse(edge, delay) {
    if (!edge) return;
    const start = performance.now() + (delay || 0);
    graph.pulses.push({ edge, t0: start, until: start + 900 });
    if (graph.pulses.length > 24) graph.pulses.shift();
  }

  function edgeKey(e) {
    return e.source + '->' + e.target + ':' + (e.label || '');
  }

  function nodeRadius(degree) {
    return 6 + Math.min(12, Math.sqrt(Math.max(1, degree || 1)) * 2.8);
  }

  // Phase4+: мысль — не одна цепочка. Старый payload с path=[id,...] тоже поддерживается.
  function normalizeThoughtPaths(thought) {
    if (!thought) return [];
    const raw = Array.isArray(thought.paths) ? thought.paths : [];
    const paths = raw.filter((p) => p && Array.isArray(p.ids) && p.ids.length)
      .map((p) => ({
        ids: p.ids.filter(Boolean),
        score: Number(p.score) || 0,
        activation: Number(p.activation) || 0,
        reason: p.reason || 'path',
      }));
    if (paths.length) return paths;
    const ids = (Array.isArray(thought.path) ? thought.path : [])
      .map((x) => (typeof x === 'string' ? x : x && x.fact_id)).filter(Boolean);
    return ids.length ? [{ ids, score: 0, activation: 0, reason: 'primary' }] : [];
  }

  function applyGraphThought(data, edges) {
    const thought = data.thought || null;
    graph.thought = thought;
    if (!thought || !thought.thought_id) {
      graph.thoughtId = null;
      graph.pathIndex = 0;
    } else if (thought.thought_id !== graph.thoughtId) {
      graph.thoughtId = thought.thought_id;   // новая мысль — начинаем с основного пути
      graph.pathIndex = 0;
    }
    graph.paths = normalizeThoughtPaths(thought);
    if (graph.pathIndex >= graph.paths.length) graph.pathIndex = 0;

    const byFact = new Map();
    for (const e of edges) byFact.set(e.id || e.fact_id, e);
    const selected = graph.paths[graph.pathIndex] || { ids: [] };
    graph.pathIds = new Set(selected.ids);
    graph.pathNodeIds = new Set();
    for (const fid of selected.ids) {
      const e = byFact.get(fid);
      if (e) { graph.pathNodeIds.add(e.a.id); graph.pathNodeIds.add(e.b.id); }
    }

    graph.altIds = new Set();
    graph.altNodeIds = new Set();
    graph.paths.forEach((p, i) => {
      if (i === graph.pathIndex) return;
      for (const fid of p.ids) {
        if (graph.pathIds.has(fid)) continue;
        graph.altIds.add(fid);
        const e = byFact.get(fid);
        if (e) { graph.altNodeIds.add(e.a.id); graph.altNodeIds.add(e.b.id); }
      }
    });

    graph.openIds = new Set((thought && thought.open_fact_ids) || []);
    graph.conflictIds = new Set();
    graph.conflictNodeIds = new Set();
    for (const c of ((thought && thought.conflicts) || [])) {
      for (const fid of (c.fact_ids || [])) {
        graph.conflictIds.add(fid);
        const e = byFact.get(fid);
        if (e) { graph.conflictNodeIds.add(e.a.id); graph.conflictNodeIds.add(e.b.id); }
      }
    }
  }

  function selectGraphPath(index) {
    if (!graph.paths.length) return;
    graph.pathIndex = Math.max(0, Math.min(graph.paths.length - 1, index));
    applyGraphThought({ thought: graph.thought }, graph.edges);
    renderGraphPaths();
    renderGraphTrace();
    renderGraphNotes();
    kick();
  }

  function buildGraph(data) {
    const prev = graph.byId;
    const prevEdges = new Set(graph.edges.map(edgeKey));
    const W = graph.W || 600;
    const H = graph.H || 420;
    const rawNodes = data.nodes || [];
    const rawEdges = data.edges || [];

    // Предварительно считаем степень по входящим ребрам, чтобы новые узлы
    // появлялись рядом с соседями, а не случайной "пылью" по углам.
    const deg = {};
    for (const e of rawEdges) {
      deg[e.source] = (deg[e.source] || 0) + 1;
      deg[e.target] = (deg[e.target] || 0) + 1;
    }

    const nodes = rawNodes.map((n, i) => {
      const old = prev[n.id];
      const created = parseIso(n.created);
      const degree = n.degree || deg[n.id] || 0;
      let x = old ? old.x : NaN;
      let y = old ? old.y : NaN;
      if (!old) {
        // Ищем уже размещённого соседа для естественного появления.
        const nb = rawEdges.find((e) => (e.source === n.id && prev[e.target]) || (e.target === n.id && prev[e.source]));
        if (nb) {
          const ref = prev[nb.source === n.id ? nb.target : nb.source];
          const ang = (i / Math.max(1, rawNodes.length)) * Math.PI * 2;
          x = ref.x + Math.cos(ang) * 56;
          y = ref.y + Math.sin(ang) * 56;
        } else {
          const ang = (i / Math.max(1, rawNodes.length)) * Math.PI * 2;
          const rad = Math.min(W, H) * 0.22 + (i % 5) * 18;
          x = W / 2 + Math.cos(ang) * rad;
          y = H / 2 + Math.sin(ang) * rad;
        }
      }
      return {
        id: n.id, label: n.label || n.id, type: n.type || null, degree,
        created, isNew: created >= graph.sessionStart, linked: !!n.linked,
        r: nodeRadius(degree),
        x, y,
        vx: old && Number.isFinite(old.vx) ? old.vx * 0.35 : 0,
        vy: old && Number.isFinite(old.vy) ? old.vy * 0.35 : 0,
        dx: 0, dy: 0, color: typeColor(n.type), fixed: old ? !!old.fixed : false,
      };
    });

    const byId = {};
    for (const n of nodes) byId[n.id] = n;
    const edges = [];
    for (const e of rawEdges) {
      const a = byId[e.source];
      const b = byId[e.target];
      if (a && b) edges.push({ ...e, a, b, created: parseIso(e.recorded_at), color: relColor(e.label) });
    }

    const changed = nodes.length !== Object.keys(prev).length || nodes.some((n) => !prev[n.id]) ||
      edges.length !== graph.edges.length;
    const hasNew = nodes.some((n) => !prev[n.id]);
    graph.nodes = nodes;
    graph.edges = edges;
    graph.byId = byId;
    applyGraphThought(data, edges);
    if (changed) {
      graph.temp = hasNew ? Math.max(graph.temp, 1.2) : Math.max(graph.temp, 0.45);
      graph.frames = Math.min(graph.frames, LAYOUT_FRAMES - 120);
    }

    if (changed && graphVisible()) {
      let n = 0;
      for (const e of edges) {
        if (!prevEdges.has(edgeKey(e))) spawnPulse(e, n++ * 90);
      }
    }
    renderGraphMeta(data, nodes, edges);
    const kept = [...graph.selectedIds].filter((id) => byId[id]);
    graph.selectedIds = new Set(kept);
    const sel = graph.selected && byId[graph.selected.id];
    syncSelection(sel || null);
    selectNode(graph.selected, { silent: true });
    kick();
  }

  // Переключатель путей Phase4+: первый путь — legacy path, остальные — альтернативы.
  function renderGraphPaths() {
    const box = els.graphPaths;
    if (!box) return;
    box.textContent = '';
    if (graph.paths.length < 2) { box.hidden = true; return; }
    box.hidden = false;
    box.appendChild(el('span', 'trace-title', 'Пути мысли:'));
    graph.paths.forEach((p, i) => {
      const reason = p.reason === 'primary' ? 'основной путь'
        : p.reason === 'top_end' ? 'другой финал'
        : p.reason === 'alternate_parent' ? 'обход через другое звено' : p.reason;
      const chip = el('button', 'path-chip' + (i === graph.pathIndex ? ' on' : ''),
        '#' + (i + 1) + ' ' + reason + ' · ' + p.score.toFixed(3));
      chip.type = 'button';
      chip.title = p.ids.join(' → ') + ' · активация ' + p.activation;
      chip.setAttribute('aria-pressed', i === graph.pathIndex ? 'true' : 'false');
      chip.addEventListener('click', () => selectGraphPath(i));
      box.appendChild(chip);
    });
  }

  // Цепочка выбранного пути; старый fallback на сильные импульсы сохранён.
  function renderGraphTrace() {
    const box = els.graphTrace;
    if (!box) return;
    box.textContent = '';
    const byFact = new Map();
    for (const e of graph.edges) byFact.set(e.id || e.fact_id, e);

    const selected = graph.paths[graph.pathIndex];
    const chain = [];
    if (selected) {
      for (const fid of selected.ids) {
        const e = byFact.get(fid);
        if (e && !chain.includes(e)) chain.push(e);
      }
    }
    if (!chain.length) {
      chain.push(...graph.edges.filter((e) => (e.activation || 0) > 0)
        .sort((a, b) => (b.activation || 0) - (a.activation || 0)).slice(0, 6));
    }
    if (!chain.length) { box.hidden = true; return; }

    box.hidden = false;
    box.appendChild(el('span', 'trace-title', selected && selected.ids.length
      ? 'Цепочка мысли #' + (graph.pathIndex + 1) + ':' : 'Сильные импульсы:'));
    chain.forEach((e, i) => {
      const chip = el('span', 'trace-chip');
      chip.appendChild(el('span', 'trace-idx', String(i + 1)));
      chip.appendChild(el('span', 'trace-text',
        e.a.label + ' —' + (e.label || 'связь') + '→ ' + e.b.label));
      chip.appendChild(el('span', 'trace-val', Number(e.activation || 0).toFixed(3)));
      box.appendChild(chip);
    });
  }

  function renderGraphNotes() {
    const box = els.graphNotes;
    if (!box) return;
    box.textContent = '';
    const thought = graph.thought || {};
    const questions = Array.isArray(thought.open_questions) ? thought.open_questions : [];
    const conflicts = Array.isArray(thought.conflicts) ? thought.conflicts : [];
    if (!questions.length && !conflicts.length) { box.hidden = true; return; }
    box.hidden = false;
    const byFact = new Map();
    for (const e of graph.edges) byFact.set(e.id || e.fact_id, e);
    for (const q of questions) {
      const chip = el('span', 'note-chip question', '? ' + shorten(q, 64));
      chip.title = String(q);
      box.appendChild(chip);
    }
    for (const c of conflicts) {
      const targets = (c.fact_ids || []).map((fid) => {
        const e = byFact.get(fid);
        return e ? e.b.label : fid;
      });
      const chip = el('span', 'note-chip conflict',
        '⚠ ' + shorten(String(c.s || ''), 24) + ' —' + (c.r || 'связь') + '→ ' +
        shorten(targets.join(' / '), 48));
      chip.title = (c.fact_ids || []).join(' · ');
      box.appendChild(chip);
    }
  }

  function renderGraphMeta(data, nodes, edges) {
    const totals = data.totals || {};
    const fresh = nodes.filter((n) => n.isNew).length;
    const active = edges.filter((e) => (e.activation || 0) > 0).length;
    const thought = data.thought || null;
    const pathLen = (thought && thought.path_length) || 0;
    const subgoals = (thought && thought.subgoals) || [];
    els.graphStats.textContent = 'Карта — нейронов: ' + nodes.length + ' · связей: ' + edges.length +
      ' · всего фактов: ' + (totals.facts ?? 0) + ' · новых за сессию: ' + fresh +
      (active ? ' · под током: ' + active : '') +
      (pathLen ? ' · путь мысли: ' + pathLen + '/' + graph.paths.length : '') +
      (thought && thought.goal ? ' · цель: ' + shorten(thought.goal, 52) : '') +
      (subgoals.length ? ' · подцели: ' + subgoals.map((s) => shorten(s, 28)).join(' | ') : '') +
      (data.truncated ? ' · показаны свежие связи' : '');
    renderGraphPaths();
    renderGraphTrace();
    renderGraphNotes();
    els.graphEmpty.hidden = nodes.length > 0;

    els.graphLegend.innerHTML = '';
    const present = [...new Set(nodes.map((n) => n.type || 'без типа'))];
    for (const key of present) {
      const item = el('span', 'legend-item');
      const dot = el('i', 'legend-dot');
      dot.style.background = typeColor(key);
      item.appendChild(dot);
      item.appendChild(document.createTextNode(key));
      els.graphLegend.appendChild(item);
    }

    els.graphGrowth.innerHTML = '';
    const growth = (data.growth || []).slice(-30);
    if (!growth.length) {
      els.graphGrowth.appendChild(el('div', 'empty', 'пока пусто'));
      return;
    }
    const max = Math.max(1, ...growth.map((g) => g.facts));
    for (const g of growth) {
      const bar = el('div', 'bar');
      bar.style.height = Math.max(6, Math.round((g.facts / max) * 100)) + '%';
      bar.title = g.day + ': ' + g.facts + ' фактов';
      els.graphGrowth.appendChild(bar);
    }
  }

  function kick() {
    if (!graph.raf) graph.raf = requestAnimationFrame(frame);
  }

  function animateTo(node, x, y, dur) {
    if (!node) return;
    graph.anim = graph.anim.filter((a) => a.node !== node);
    graph.anim.push({ node, fx: node.x, fy: node.y, tx: x, ty: y,
                      t0: performance.now(), dur: dur || 620 });
    kick();
  }

  function stepAnims(now) {
    if (!graph.anim.length) return;
    graph.anim = graph.anim.filter((a) => {
      const p = Math.max(0, Math.min(1, (now - a.t0) / a.dur));
      const e = 1 - Math.pow(1 - p, 3);
      a.node.x = a.fx + (a.tx - a.fx) * e;
      a.node.y = a.fy + (a.ty - a.fy) * e;
      if (p >= 1) { a.node.vx = 0; a.node.vy = 0; }
      return p < 1;
    });
  }

  function relayoutGraph() {
    const W = graph.W || 600;
    const H = graph.H || 420;
    const nodes = graph.nodes;
    if (!nodes.length) return;
    const cx = W / 2;
    const cy = H / 2;
    const radius = Math.max(60, Math.min(W, H) * 0.32);
    nodes.forEach((n, i) => {
      n.fixed = false;
      n.vx = 0;
      n.vy = 0;
      const ang = (i / nodes.length) * Math.PI * 2 - Math.PI / 2;
      const jitter = (i % 3 - 1) * 10;
      animateTo(n, cx + Math.cos(ang) * (radius + jitter), cy + Math.sin(ang) * (radius + jitter), 700);
    });
    graph.temp = 1.6;
    graph.frames = 0;
    toast('Раскладка нейронов обновлена');
  }

  function frame() {
    graph.raf = 0;
    const now = performance.now();
    stepAnims(now);
    const hasMotion = layoutStep();
    draw();
    const active = hasMotion || graph.anim.length || graph.pulses.length ||
      graph.nodeDrag || graph.drag || graph.pinch ||
      ((graph.selected || graph.hover) && graphVisible());
    if (active) kick();
  }

  function layoutStep() {
    const { nodes, edges, W, H } = graph;
    const n = nodes.length;
    if (!n) return false;
    if (n === 1) {
      const only = nodes[0];
      if (!only.fixed && !graph.anim.some((a) => a.node === only)) {
        only.x += (W / 2 - only.x) * 0.08;
        only.y += (H / 2 - only.y) * 0.08;
        only.vx *= 0.7; only.vy *= 0.7;
      }
      return Math.abs(W / 2 - only.x) + Math.abs(H / 2 - only.y) > 0.5;
    }

    const area = Math.max(1, W * H);
    const k = Math.sqrt(area / n) * 0.95;
    const repel = k * k * 1.25;
    const centerX = W / 2;
    const centerY = H / 2;
    const temp = Math.max(0, graph.temp || 0);
    let motion = 0;

    for (const a of nodes) { a.fx = 0; a.fy = 0; }

    // Отталкивание: O(n^2), но граф памяти обычно небольшой.
    for (let i = 0; i < n; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < n; j++) {
        const b = nodes[j];
        let dx = a.x - b.x;
        let dy = a.y - b.y;
        let d2 = dx * dx + dy * dy;
        if (d2 < 0.01) { dx = (i + 1) * 0.01; dy = (j + 1) * 0.01; d2 = dx * dx + dy * dy; }
        const d = Math.sqrt(d2);
        const minDist = a.r + b.r + 22;
        let f = repel / d2;
        if (d < minDist) f += (minDist - d) / d * 2.2;
        const nx = (dx / d) * f;
        const ny = (dy / d) * f;
        a.fx += nx; a.fy += ny;
        b.fx -= nx; b.fy -= ny;
      }
    }

    // Пружины по фактам: более уверенные/сильные связи тянут ближе.
    for (const e of edges) {
      const a = e.a;
      const b = e.b;
      let dx = b.x - a.x;
      let dy = b.y - a.y;
      let d = Math.sqrt(dx * dx + dy * dy) || 0.01;
      const conf = Math.max(0.25, Math.min(1, e.confidence || 0.6));
      const target = Math.max(a.r + b.r + 26, k * (1.35 - conf * 0.45));
      const strength = (0.015 + conf * 0.02) * (1 + temp * 0.25);
      const f = (d - target) * strength;
      const nx = (dx / d) * f;
      const ny = (dy / d) * f;
      a.fx += nx; a.fy += ny;
      b.fx -= nx; b.fy -= ny;
    }

    for (const a of nodes) {
      if (a.fixed || graph.nodeDrag && graph.nodeDrag.node === a) {
        a.vx = 0; a.vy = 0;
        continue;
      }
      // Мягкое притяжение к центру, чтобы граф не расползался бесконечно, но без жёстких границ.
      a.fx += (centerX - a.x) * (0.0022 + temp * 0.0008);
      a.fy += (centerY - a.y) * (0.0022 + temp * 0.0008);

      a.vx = (a.vx + a.fx) * 0.86;
      a.vy = (a.vy + a.fy) * 0.86;
      const speed = Math.sqrt(a.vx * a.vx + a.vy * a.vy);
      const maxSpeed = 2.2 + temp * 3.2;
      if (speed > maxSpeed) {
        a.vx = (a.vx / speed) * maxSpeed;
        a.vy = (a.vy / speed) * maxSpeed;
      }
      if (speed < 0.015 && temp < 0.08) { a.vx = 0; a.vy = 0; }
      a.x += a.vx;
      a.y += a.vy;
      motion += Math.abs(a.vx) + Math.abs(a.vy);
    }

    if (graph.frames < LAYOUT_FRAMES) graph.frames++;
    graph.temp = temp > 0.02 ? temp * 0.985 : 0;
    return motion > 0.08 || temp > 0.03;
  }

  function isNeighbor(n, hi) {
    return graph.edges.some((e) => (e.a === hi && e.b === n) || (e.b === hi && e.a === n));
  }

  function withAlpha(hex, alpha) {
    let h = String(hex || '#a6bfe0').replace('#', '');
    if (h.length === 3) h = h.split('').map((x) => x + x).join('');
    const v = parseInt(h, 16) || 0xa6bfe0;
    return 'rgba(' + ((v >> 16) & 255) + ',' + ((v >> 8) & 255) + ',' + (v & 255) + ',' + alpha + ')';
  }

  function drawEdgeLabel(ctx, e, inv, accent) {
    const text = shorten(e.label || 'связь', 24);
    const mx = (e.a.x + e.b.x) / 2;
    const my = (e.a.y + e.b.y) / 2;
    ctx.font = Math.round(10.5 * inv) + 'px system-ui, -apple-system, Segoe UI, sans-serif';
    const padX = 5 * inv;
    const h = 16 * inv;
    const w = ctx.measureText(text).width + padX * 2;
    const r = 5 * inv;
    const x = mx - w / 2;
    const y = my - h / 2;
    ctx.fillStyle = 'rgba(10, 13, 19, 0.82)';
    ctx.strokeStyle = withAlpha(accent || e.color || '#a6bfe0', 0.55);
    ctx.lineWidth = 1 * inv;
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x, y, w, h, r);
    else {
      ctx.moveTo(x + r, y);
      ctx.arcTo(x + w, y, x + w, y + h, r);
      ctx.arcTo(x + w, y + h, x, y + h, r);
      ctx.arcTo(x, y + h, x, y, r);
      ctx.arcTo(x, y, x + w, y, r);
    }
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = withAlpha('#eceef1', 0.92);
    ctx.textBaseline = 'middle';
    ctx.fillText(text, x + padX, my + 0.5 * inv);
  }

  function edgeCurve(e) {
    const dx = e.b.x - e.a.x;
    const dy = e.b.y - e.a.y;
    const d = Math.sqrt(dx * dx + dy * dy) || 1;
    const bend = Math.min(28, d * 0.08);
    const nx = -dy / d;
    const ny = dx / d;
    // Deterministic bend direction so edges don't jitter between frames.
    const sign = ((e.source || '').length + (e.target || '').length + (e.label || '').length) % 2 ? 1 : -1;
    return { cx: (e.a.x + e.b.x) / 2 + nx * bend * sign, cy: (e.a.y + e.b.y) / 2 + ny * bend * sign };
  }

  function drawNeuronShape(ctx, n, inv, opts) {
    const { dim, lifted, related, phase } = opts;
    const r = n.r;
    // Outer glow / membrane.
    ctx.globalAlpha = dim ? 0.16 : 1;
    const glow = ctx.createRadialGradient(n.x, n.y, r * 0.2, n.x, n.y, r * 4.6);
    glow.addColorStop(0, withAlpha(n.color, lifted ? 0.28 : 0.16));
    glow.addColorStop(1, withAlpha(n.color, 0));
    ctx.fillStyle = glow;
    ctx.beginPath();
    ctx.arc(n.x, n.y, r * 4.6, 0, Math.PI * 2);
    ctx.fill();

    // Dendrite-like processes.
    const seed = (n.id || n.label || '').split('').reduce((a, ch) => a + ch.charCodeAt(0), 0);
    const count = 5 + (seed % 4);
    ctx.save();
    ctx.lineCap = 'round';
    for (let i = 0; i < count; i++) {
      const ang = (i / count) * Math.PI * 2 + (seed % 17) * 0.13;
      const len = r * (1.8 + ((seed >> i) % 5) * 0.35) + (lifted ? 3 : 0);
      const wob = Math.sin(phase * Math.PI * 2 + i + seed) * r * 0.18;
      const x1 = n.x + Math.cos(ang) * r * 0.85;
      const y1 = n.y + Math.sin(ang) * r * 0.85;
      const x2 = n.x + Math.cos(ang + 0.18) * (r + len * 0.55) + Math.cos(ang + Math.PI / 2) * wob;
      const y2 = n.y + Math.sin(ang + 0.18) * (r + len * 0.55) + Math.sin(ang + Math.PI / 2) * wob;
      const x3 = n.x + Math.cos(ang) * (r + len);
      const y3 = n.y + Math.sin(ang) * (r + len);
      ctx.strokeStyle = withAlpha(n.color, dim ? 0.08 : (related ? 0.42 : 0.22));
      ctx.lineWidth = (1.3 - i * 0.05) * inv;
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.quadraticCurveTo(x2, y2, x3, y3);
      ctx.stroke();
      // synaptic tip
      ctx.fillStyle = withAlpha(n.color, dim ? 0.08 : 0.28);
      ctx.beginPath();
      ctx.arc(x3, y3, 1.2 * inv, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();

    // Soma body.
    const body = ctx.createRadialGradient(n.x - r * 0.35, n.y - r * 0.4, r * 0.15, n.x, n.y, r * 1.3);
    body.addColorStop(0, withAlpha('#ffffff', 0.92));
    body.addColorStop(0.18, withAlpha(n.color, 1));
    body.addColorStop(0.65, withAlpha(n.color, 0.95));
    body.addColorStop(1, withAlpha(n.color, 0.38));
    ctx.fillStyle = body;
    ctx.beginPath();
    ctx.arc(n.x, n.y, r, 0, Math.PI * 2);
    ctx.fill();

    // Membrane ring.
    ctx.strokeStyle = withAlpha('#ffffff', lifted ? 0.75 : 0.26);
    ctx.lineWidth = (lifted ? 1.2 : 0.8) * inv;
    ctx.stroke();

    // Nucleus.
    ctx.fillStyle = withAlpha('#fff', dim ? 0.08 : 0.16);
    ctx.beginPath();
    ctx.arc(n.x - r * 0.12, n.y - r * 0.12, r * 0.38, 0, Math.PI * 2);
    ctx.fill();

    if (related) {
      for (let ring = 0; ring < 2; ring++) {
        const p = (phase + ring * 0.5) % 1;
        ctx.beginPath();
        ctx.arc(n.x, n.y, r + 4 + p * 14, 0, Math.PI * 2);
        ctx.strokeStyle = withAlpha(n.color, (1 - p) * 0.35);
        ctx.lineWidth = 1.3 * inv;
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
  }

  function draw() {
    const c = els.graphCanvas;
    const ctx = c.getContext ? c.getContext('2d') : null;
    if (!ctx) return;
    const { dpr, view } = graph;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, c.width, c.height);
    ctx.setTransform(dpr * view.scale, 0, 0, dpr * view.scale, dpr * view.ox, dpr * view.oy);
    const hi = graph.hover || graph.selected;
    const selIds = graph.selectedIds || new Set();
    const now = performance.now();
    const phase = (now % 1600) / 1600;
    const inv = 1 / view.scale;

    // Тонкая сетка помогает читать масштаб и движение.
    const grid = 80;
    const topLeftX = -view.ox / view.scale;
    const topLeftY = -view.oy / view.scale;
    const visW = c.width / (dpr * view.scale);
    const visH = c.height / (dpr * view.scale);
    const startX = Math.floor(topLeftX / grid) * grid;
    const startY = Math.floor(topLeftY / grid) * grid;
    ctx.strokeStyle = 'rgba(255,255,255,0.025)';
    ctx.lineWidth = 1 * inv;
    ctx.beginPath();
    for (let x = startX; x < topLeftX + visW + grid; x += grid) { ctx.moveTo(x, topLeftY); ctx.lineTo(x, topLeftY + visH); }
    for (let y = startY; y < topLeftY + visH + grid; y += grid) { ctx.moveTo(topLeftX, y); ctx.lineTo(topLeftX + visW, y); }
    ctx.stroke();

    const focusedEdges = [];
    const activeLabelEdges = [];
    const pathMode = graph.pathIds.size > 0;
    const altMode = graph.altIds.size > 0;
    const ghostMode = graph.openIds.size > 0;
    const conflictMode = graph.conflictIds.size > 0;
    for (const e of graph.edges) {
      const fid = e.id || e.fact_id;
      const focus = hi && (e.a === hi || e.b === hi);
      const onPath = pathMode && graph.pathIds.has(fid);
      const isConflict = conflictMode && graph.conflictIds.has(fid) && !onPath;
      const isAlt = altMode && graph.altIds.has(fid) && !onPath && !isConflict;
      const isGhost = ghostMode && graph.openIds.has(fid) && !onPath && !isAlt && !isConflict;
      const active = (e.activation || 0) > 0;
      const inactive = pathMode && !onPath && !isAlt && !isGhost && !isConflict && !focus && !hi && !active;
      const pulse = graph.pulses.find((p) => p.edge === e);
      const conf = Math.max(0, Math.min(1, e.weight ?? e.confidence ?? 0.55));
      const imp = Math.max(0, Math.min(1, e.activation || 0));
      if (focus) focusedEdges.push(e);
      if (active && !onPath && !inactive) activeLabelEdges.push(e);
      const c1 = edgeCurve(e);
      ctx.filter = inactive ? 'blur(1.4px)' : 'none';
      if (isConflict) {
        ctx.strokeStyle = withAlpha(CONFLICT_COLOR, 0.95);
        ctx.lineWidth = 2.8 * inv;
      } else if (onPath) {
        ctx.strokeStyle = withAlpha(PATH_COLOR, 1);
        ctx.lineWidth = 3.4 * inv;
      } else if (isAlt) {
        ctx.strokeStyle = withAlpha(ALT_COLOR, 0.8);
        ctx.lineWidth = 2.2 * inv;
      } else if (isGhost) {
        ctx.strokeStyle = withAlpha(GHOST_COLOR, 0.45);
        ctx.lineWidth = 1.4 * inv;
      } else {
        ctx.strokeStyle = focus ? withAlpha(e.color || '#eceef1', 0.9)
          : inactive ? withAlpha(e.color || '#9aa3b2', 0.035)
          : active ? withAlpha(e.color || '#a6bfe0', 0.4 + 0.5 * imp)
          : withAlpha(e.color || '#9aa3b2', 0.1 + 0.2 * conf);
        ctx.lineWidth = (focus ? 2.4 : active ? 1.6 + 1.2 * imp
          : inactive ? 0.5 : (0.7 + conf * 0.7)) * inv;
      }
      if (onPath || isConflict) {
        ctx.save();
        ctx.strokeStyle = withAlpha(onPath ? PATH_COLOR : CONFLICT_COLOR, 0.2);
        ctx.lineWidth = (onPath ? 10 : 8) * inv;
        ctx.beginPath();
        ctx.moveTo(e.a.x, e.a.y);
        ctx.quadraticCurveTo(c1.cx, c1.cy, e.b.x, e.b.y);
        ctx.stroke();
        ctx.restore();
      }
      if (focus || onPath || active || pulse || isAlt || isGhost) {
        ctx.setLineDash(isAlt ? [3 * inv, 5 * inv]
          : isGhost ? [2 * inv, 6 * inv] : [7 * inv, 8 * inv]);
        ctx.lineDashOffset = -(now / (onPath ? 26 : 40)) * inv;
      } else {
        ctx.setLineDash([]);
      }
      ctx.beginPath();
      ctx.moveTo(e.a.x, e.a.y);
      ctx.quadraticCurveTo(c1.cx, c1.cy, e.b.x, e.b.y);
      ctx.stroke();

      // Направление: стрелка у целевого узла. Без неё связь читается как «просто линия».
      if ((active || focus || onPath || isAlt || isConflict) && !inactive) {
        const len = Math.hypot(e.b.x - e.a.x, e.b.y - e.a.y) || 1;
        const back = Math.min((e.b.r || 12) + 7 * inv, len * 0.32);
        const t = Math.max(0.55, 1 - back / len);
        const mt = 1 - t;
        const px = mt * mt * e.a.x + 2 * mt * t * c1.cx + t * t * e.b.x;
        const py = mt * mt * e.a.y + 2 * mt * t * c1.cy + t * t * e.b.y;
        const dx = 2 * mt * (c1.cx - e.a.x) + 2 * t * (e.b.x - c1.cx);
        const dy = 2 * mt * (c1.cy - e.a.y) + 2 * t * (e.b.y - c1.cy);
        const ang = Math.atan2(dy, dx);
        const s = (onPath ? 9 : 6.5) * inv;
        ctx.save();
        ctx.translate(px, py);
        ctx.rotate(ang);
        ctx.fillStyle = isConflict ? withAlpha(CONFLICT_COLOR, 1)
          : onPath ? withAlpha(PATH_COLOR, 1)
          : isAlt ? withAlpha(ALT_COLOR, 0.9)
          : focus ? withAlpha(e.color || '#eceef1', 0.95)
          : withAlpha(e.color || '#a6bfe0', 0.75 + 0.25 * imp);
        ctx.beginPath();
        ctx.moveTo(0, 0);
        ctx.lineTo(-s, s * 0.5);
        ctx.lineTo(-s * 0.65, 0);
        ctx.lineTo(-s, -s * 0.5);
        ctx.closePath();
        ctx.fill();
        ctx.restore();
      }
      e._curve = c1;
    }
    ctx.filter = 'none';
    ctx.setLineDash([]);

    // Подписи отношений: при наведении + у активных рёбер + у пути и конфликтов.
    const labeled = new Set();
    if (hi) {
      for (const e of focusedEdges.slice(0, 18)) {
        drawEdgeLabel(ctx, e, inv);
        labeled.add(e);
      }
    }
    activeLabelEdges.sort((a, b) => (b.activation || 0) - (a.activation || 0));
    for (const e of activeLabelEdges.slice(0, 10)) {
      if (labeled.has(e)) continue;
      drawEdgeLabel(ctx, e, inv);
      labeled.add(e);
    }
    if (pathMode) {
      for (const e of graph.edges) {
        const fid = e.id || e.fact_id;
        if (graph.pathIds.has(fid) && !labeled.has(e)) {
          drawEdgeLabel(ctx, e, inv, PATH_COLOR);
          labeled.add(e);
        }
      }
      for (const e of graph.edges) {
        const fid = e.id || e.fact_id;
        if (graph.conflictIds.has(fid) && !graph.pathIds.has(fid) && !labeled.has(e)) {
          drawEdgeLabel(ctx, e, inv, CONFLICT_COLOR);
          labeled.add(e);
        }
      }
    }

    graph.pulses = graph.pulses.filter((p) => p.until > now);
    for (const p of graph.pulses) {
      const t = Math.max(0, Math.min(1, (now - p.t0) / (p.until - p.t0)));
      const c1 = p.edge._curve || edgeCurve(p.edge);
      const mt = 1 - t;
      const x = mt * mt * p.edge.a.x + 2 * mt * t * c1.cx + t * t * p.edge.b.x;
      const y = mt * mt * p.edge.a.y + 2 * mt * t * c1.cy + t * t * p.edge.b.y;
      const color = p.edge.color || '#eceef1';
      ctx.beginPath();
      ctx.arc(x, y, 3.2 * inv, 0, Math.PI * 2);
      ctx.fillStyle = withAlpha(color, 1 - t * 0.4);
      ctx.fill();
      ctx.beginPath();
      ctx.arc(x, y, 8 * inv, 0, Math.PI * 2);
      ctx.fillStyle = withAlpha(color, (1 - t) * 0.22);
      ctx.fill();
    }

    for (const n of graph.nodes) {
      const onPath = pathMode && graph.pathNodeIds.has(n.id);
      const altNode = graph.altNodeIds.has(n.id);
      const conflictNode = graph.conflictNodeIds.has(n.id);
      const notable = altNode || conflictNode;
      const activeNode = (n.activation || 0) > 0;
      const related = hi && (n === hi || isNeighbor(n, hi) || selIds.has(n.id));
      const dim = (hi && !related && !activeNode && !notable) ||
        (pathMode && !onPath && !hi && !activeNode && !notable);
      const lifted = onPath || notable || activeNode || n === graph.hover || selIds.has(n.id) ||
        (graph.nodeDrag && graph.nodeDrag.node === n);
      drawNeuronShape(ctx, n, inv, { dim, lifted, related: related || onPath || notable || activeNode, phase });

      if (onPath) {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 8 * inv, 0, Math.PI * 2);
        ctx.strokeStyle = withAlpha(PATH_COLOR, 0.95);
        ctx.lineWidth = 2.2 * inv;
        ctx.stroke();
      } else if (conflictNode) {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 7 * inv, 0, Math.PI * 2);
        ctx.strokeStyle = withAlpha(CONFLICT_COLOR, 0.9);
        ctx.lineWidth = 2 * inv;
        ctx.stroke();
      } else if (altNode) {
        ctx.save();
        ctx.setLineDash([2 * inv, 4 * inv]);
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 5 * inv, 0, Math.PI * 2);
        ctx.strokeStyle = withAlpha(ALT_COLOR, 0.65);
        ctx.lineWidth = 1.4 * inv;
        ctx.stroke();
        ctx.restore();
      } else if (activeNode) {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 4.5 * inv, 0, Math.PI * 2);
        ctx.strokeStyle = withAlpha(n.color || '#a6bfe0', 0.6);
        ctx.lineWidth = 1.4 * inv;
        ctx.stroke();
      }
      if (n.isNew) {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 3.5, 0, Math.PI * 2);
        ctx.strokeStyle = '#4cc38a';
        ctx.lineWidth = 1.5 * inv;
        ctx.stroke();
      }
      if (n.fixed) {
        ctx.beginPath();
        ctx.arc(n.x + n.r * 0.75, n.y - n.r * 0.75, 2.4 * inv, 0, Math.PI * 2);
        ctx.fillStyle = '#c3d7f7';
        ctx.fill();
      }
      if (selIds.has(n.id)) {
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 6.5, 0, Math.PI * 2);
        ctx.strokeStyle = n === graph.selected ? '#eceef1' : 'rgba(236,238,241,0.65)';
        ctx.lineWidth = (n === graph.selected ? 1.8 : 1.2) * inv;
        ctx.stroke();
      }
      if (graph.press && graph.press.node === n && !graph.press.longFired) {
        const p = Math.min(1, (now - graph.press.t0) / LONG_PRESS_MS);
        ctx.beginPath();
        ctx.arc(n.x, n.y, n.r + 10, -Math.PI / 2, -Math.PI / 2 + p * Math.PI * 2);
        ctx.strokeStyle = '#eceef1';
        ctx.lineWidth = 2 * inv;
        ctx.stroke();
      }
    }

    // Подписи: показываем выбранный/hover + самые связанные, но избегаем наложений.
    const labels = [];
    const candidates = [...graph.nodes].sort((a, b) => b.degree - a.degree).slice(0, 18);
    for (const n of selectedNodes()) if (!candidates.includes(n)) candidates.unshift(n);
    if (pathMode) {
      for (const n of graph.nodes) {
        if ((graph.pathNodeIds.has(n.id) || graph.conflictNodeIds.has(n.id)) && !candidates.includes(n)) {
          candidates.unshift(n);
        }
      }
    }
    const hot = graph.nodes.filter((n) => (n.activation || 0) > 0)
      .sort((a, b) => (b.activation || 0) - (a.activation || 0)).slice(0, 8);
    for (const n of hot) if (!candidates.includes(n)) candidates.unshift(n);
    if (hi && !candidates.includes(hi)) candidates.unshift(hi);
    ctx.font = Math.round(12 * inv) + 'px system-ui, -apple-system, Segoe UI, sans-serif';
    ctx.textBaseline = 'middle';
    for (const n of candidates) {
      const pathNode = pathMode && graph.pathNodeIds.has(n.id);
      const conflictNode = graph.conflictNodeIds.has(n.id);
      const altNode = graph.altNodeIds.has(n.id);
      const activeNode = (n.activation || 0) > 0;
      const notable = pathNode || conflictNode || altNode;
      const text = shorten(n.label, 28);
      const x = n.x + n.r + 7 * inv;
      const y = n.y;
      const w = ctx.measureText(text).width;
      const h = 14 * inv;
      const box = { x, y: y - h / 2, w, h };
      const hit = labels.some((b) => box.x < b.x + b.w + 6 * inv && box.x + box.w + 6 * inv > b.x && box.y < b.y + b.h + 4 * inv && box.y + box.h + 4 * inv > b.y);
      if (hit && n !== hi && !selIds.has(n.id) && !notable && !activeNode) continue;
      labels.push(box);
      const dim = (hi && !(n === hi || isNeighbor(n, hi) || selIds.has(n.id) || notable || activeNode)) ||
        (pathMode && !notable && !hi && !activeNode);
      ctx.fillStyle = dim ? 'rgba(236,238,241,0.18)'
        : pathNode ? PATH_COLOR
        : conflictNode ? CONFLICT_COLOR
        : altNode ? ALT_COLOR
        : activeNode ? '#dce9ff' : 'rgba(236,238,241,0.95)';
      ctx.fillText(text, x, y);
    }
  }

  function nodeAt(x, y) {
    let best = null;
    let bestD = Infinity;
    const slack = 6 / graph.view.scale;
    for (const n of graph.nodes) {
      const d = Math.hypot(n.x - x, n.y - y);
      if (d <= n.r + slack && d < bestD) { best = n; bestD = d; }
    }
    return best;
  }
  function canvasPoint(ev) {
    const r = els.graphCanvas.getBoundingClientRect();
    const v = graph.view;
    return { x: (ev.clientX - r.left - v.ox) / v.scale,
             y: (ev.clientY - r.top - v.oy) / v.scale };
  }
  function screenPoint(ev) {
    const r = els.graphCanvas.getBoundingClientRect();
    return { x: ev.clientX - r.left, y: ev.clientY - r.top };
  }
  function nodeScreenPoint(n) {
    const r = els.graphCanvas.getBoundingClientRect();
    const v = graph.view;
    return { x: r.left + v.ox + n.x * v.scale, y: r.top + v.oy + n.y * v.scale };
  }
  function zoomAt(sx, sy, factor) {
    const v = graph.view;
    const scale = Math.max(0.35, Math.min(4, v.scale * factor));
    if (scale === v.scale) return;
    const wx = (sx - v.ox) / v.scale;
    const wy = (sy - v.oy) / v.scale;
    v.scale = scale;
    v.ox = sx - wx * scale;
    v.oy = sy - wy * scale;
    kick();
  }
  function resetView() {
    graph.view = { scale: 1, ox: 0, oy: 0 };
    kick();
  }

  function selectedNodes() {
    return graph.nodes.filter((n) => graph.selectedIds.has(n.id));
  }

  function syncSelection(primary) {
    const ids = graph.selectedIds;
    if (primary && ids.has(primary.id)) graph.selected = primary;
    else if (graph.selected && ids.has(graph.selected.id)) { /* keep */ }
    else graph.selected = selectedNodes()[0] || null;
  }

  function toggleNodeSelection(n) {
    if (!n) return;
    if (graph.selectedIds.has(n.id)) graph.selectedIds.delete(n.id);
    else graph.selectedIds.add(n.id);
    syncSelection(n);
    selectNode(graph.selected, { silent: true });
  }

  function setSelectedNodes(nodes, primary) {
    graph.selectedIds = new Set(nodes.filter(Boolean).map((n) => n.id));
    syncSelection(primary || nodes[0] || null);
    selectNode(graph.selected, { silent: true });
  }

  function clearSelection() {
    graph.selectedIds.clear();
    graph.selected = null;
    selectNode(null, { silent: true });
  }

  function renderSelectionDetail(nodes) {
    const box = els.graphDetail;
    box.innerHTML = '';
    if (!nodes.length) {
      box.appendChild(el('div', 'empty', 'Нажмите на узел на карте. Ctrl+клик — выбрать несколько.'));
      return;
    }
    if (nodes.length === 1) {
      const n = nodes[0];
      const head = el('div', 'card');
      head.appendChild(el('div', 'fact-text', n.label));
      const meta = [n.type, 'связей: ' + n.degree];
      if (n.created) meta.push('с ' + new Date(n.created).toLocaleDateString('ru-RU'));
      if (n.isNew) meta.push('новый в этой сессии');
      if (!n.linked) meta.push('без сущности');
      head.appendChild(el('div', 'fact-meta', meta.filter(Boolean).join(' · ')));
      box.appendChild(head);
      const related = graph.edges.filter((e) => e.a === n || e.b === n).slice(0, 30);
      for (const e of related) {
        const card = el('div', 'card');
        card.appendChild(el('div', 'fact-text', e.a.label + ' — ' + e.label + ' → ' + e.b.label));
        const when = e.created ? ' · ' + new Date(e.created).toLocaleString('ru-RU') : '';
        const impulse = (e.activation || 0) > 0 ? ' · импульс ' + e.activation : '';
        card.appendChild(el('div', 'fact-meta', 'уверенность ' + e.confidence +
          ' · вес ' + (e.weight ?? e.confidence) + impulse + when));
        const factId = e.id || e.fact_id;
        factActions(factId, card);
        attachMenu(card, (x, y) => showFactMenu(x, y, factId, e.a.label + ' — ' + e.label + ' → ' + e.b.label));
        box.appendChild(card);
      }
      return;
    }

    const head = el('div', 'card');
    head.appendChild(el('div', 'fact-text', 'Выбрано нейронов: ' + nodes.length));
    head.appendChild(el('div', 'fact-meta', nodes.map((n) => shorten(n.label, 28)).join(' · ')));
    const row = el('div', 'card-row');
    const mergeBtn = el('button', 'btn-primary', 'Авто-рекомбинация LLM');
    mergeBtn.type = 'button';
    mergeBtn.addEventListener('click', () => autoRecombineSelected(nodes));
    const clearBtn = el('button', 'btn-ghost', 'Снять выделение');
    clearBtn.type = 'button';
    clearBtn.addEventListener('click', clearSelection);
    row.append(mergeBtn, clearBtn);
    head.appendChild(row);
    box.appendChild(head);

    for (const n of nodes.slice(0, 12)) {
      const card = el('div', 'card');
      card.appendChild(el('div', 'fact-text', n.label));
      card.appendChild(el('div', 'fact-meta', [n.type, 'связей: ' + n.degree].filter(Boolean).join(' · ')));
      box.appendChild(card);
    }
  }

  function selectNode(n, opts) {
    const silent = opts && opts.silent;
    if (!silent) {
      if (n) graph.selectedIds = new Set([n.id]);
      else graph.selectedIds.clear();
    }
    graph.selected = n || null;
    draw();
    renderSelectionDetail(selectedNodes());
  }

  function factActions(fid, card) {
    if (!fid) return;
    const row = el('div', 'card-row');
    const yes = el('button', 'btn-ghost', 'Верно');
    yes.type = 'button';
    yes.addEventListener('click', () => memoryAction('/api/memory/confirm', { fact_id: fid, yes: true }, 'Факт подтверждён'));
    const no = el('button', 'btn-ghost', 'Неверно');
    no.type = 'button';
    no.addEventListener('click', () => memoryAction('/api/memory/confirm', { fact_id: fid, yes: false }, 'Уверенность снижена'));
    const distill = el('button', 'btn-ghost', 'Пересобрать');
    distill.type = 'button';
    distill.title = 'Темпоральная дистилляция: LLM обновит факт по свежим данным';
    distill.addEventListener('click', () => distillFact(fid));
    const rm = el('button', 'btn-danger', 'Отозвать');
    rm.type = 'button';
    rm.addEventListener('click', async () => {
      if (!(await ask('Отозвать факт?', 'Факт перестанет участвовать в ответах.', 'Отозвать'))) return;
      memoryAction('/api/memory/retract', { fact_id: fid }, 'Факт отозван');
    });
    row.append(yes, no, distill, rm);
    card.appendChild(row);
  }

  async function loadGraph() {
    if (graph.busy) return;
    graph.busy = true;
    resizeGraph();
    try {
      const data = await api('GET', '/api/memory/graph?limit=200');
      buildGraph(data);
    } catch (err) {
      els.graphStats.textContent = 'Ошибка: ' + (err.message || err);
    } finally {
      graph.busy = false;
    }
  }

  async function runGraphThink() {
    const query = (els.graphThinkQuery.value || '').trim();
    const goal = (els.graphThinkGoal.value || '').trim();
    if (!query) {
      els.graphStats.textContent = 'Введите вопрос для импульса';
      return;
    }
    const btn = els.graphThinkForm.querySelector('button[type="submit"]');
    if (btn) btn.disabled = true;
    els.graphStats.textContent = 'Пускаю импульс…';
    try {
      await api('POST', '/api/memory/think', {
        query, goal, k: 8, steps: 3,
      });
      await loadGraph();   // граф сам покажет «путь мысли» и подсветит активные рёбра
    } catch (err) {
      els.graphStats.textContent = 'Ошибка импульса: ' + (err.message || err);
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // Видимый прогресс ожидания LLM: пользователь видит, что сервер думает, а не висит.
  function waitProgress(node, base) {
    if (!node) return () => {};
    const t0 = Date.now();
    node.textContent = base + ' · 0 с';
    const timer = setInterval(() => {
      node.textContent = base + ' · ' + Math.round((Date.now() - t0) / 1000) + ' с';
    }, 1000);
    return () => clearInterval(timer);
  }

  // Голос графа: сервер собирает мысль и проверяет каждую цитату; здесь только показ и TTS.
  let graphVoiceToken = 0;
  let graphVoiceAudio = null;
  let graphVoiceUrl = '';
  function stopGraphAudio() {
    if (graphVoiceAudio) {
      graphVoiceAudio.pause();
      graphVoiceAudio.onended = null;
      graphVoiceAudio.onerror = null;
    }
    graphVoiceAudio = null;
    if (graphVoiceUrl) URL.revokeObjectURL(graphVoiceUrl);
    graphVoiceUrl = '';
  }
  async function runGraphSpeak() {
    const query = (els.graphThinkQuery.value || '').trim();
    const goal = (els.graphThinkGoal.value || '').trim();
    if (!query) {
      els.graphStats.textContent = 'Введите вопрос для озвучивания';
      return;
    }
    const token = ++graphVoiceToken;
    stopGraphAudio();
    const btn = els.graphSpeakBtn;
    if (btn) btn.disabled = true;
    const stopProgress = waitProgress(els.graphStats, 'Граф думает над ответом (LLM)');
    if (els.graphVoice) { els.graphVoice.hidden = true; els.graphVoice.textContent = ''; }
    let spoken = '';
    try {
      const r = await api('POST', '/api/memory/speak', { query, goal });
      if (token !== graphVoiceToken) return;
      if (r.status === 'insufficient' || !r.text) {
        els.graphStats.textContent = 'Голос графа: недостаточно данных — ' + (r.reason || 'нет фактов с источником');
        return;
      }
      spoken = r.text;
      const tone = r.tone && r.tone.style ? ' · тон: ' + r.tone.style : '';
      els.graphStats.textContent = `Голос графа: ${r.status || 'template'} · `
        + `${(r.fact_ids || []).length} проверенных ссылок`
        + (r.readiness && r.readiness.conflicted ? ' · есть противоречие' : '') + tone;
      if (els.graphVoice) {
        els.graphVoice.textContent = r.text;
        els.graphVoice.hidden = false;
      }
      const voice = currentVoice();
      const segments = Array.isArray(r.segments) ? r.segments : [];
      for (const seg of segments) {
        if (token !== graphVoiceToken) return;
        const url = await fetchTtsSegment(seg, voice);
        if (token !== graphVoiceToken) { URL.revokeObjectURL(url); return; }
        graphVoiceUrl = url;
        await new Promise((resolve) => {
          const audio = new Audio(url);
          graphVoiceAudio = audio;
          const done = () => {
            if (graphVoiceAudio === audio) graphVoiceAudio = null;
            if (graphVoiceUrl === url) { URL.revokeObjectURL(url); graphVoiceUrl = ''; }
            resolve();
          };
          audio.onended = done;
          audio.onerror = done;
          audio.play().catch(done);
        });
      }
    } catch (err) {
      if (token === graphVoiceToken) {
        const why = (err && err.message) ? ': ' + String(err.message).slice(0, 120) : '';
        els.graphStats.textContent = 'Озвучка сервера недоступна' + why + '. Использую голос браузера';
        if (spoken) legacySpeak(spoken, btn);
      }
    } finally {
      stopProgress();
      if (token === graphVoiceToken && btn) btn.disabled = false;
    }
  }

  // Цепочка мысли: шаг за шагом, с уточняющими вопросами и TTS каждого шага.
  let chainToken = 0;
  function renderChain(out) {
    const steps = Array.isArray(out.steps) ? out.steps : [];
    if (els.chainView) {
      els.chainView.hidden = !steps.length;
      els.chainView.innerHTML = steps.map((s) => '<div class="chain-step"><b>' + Number(s.no || 0)
        + '.</b> ' + escapeHtml(s.text || '') + '</div>').join('');
      els.chainView.scrollTop = els.chainView.scrollHeight;
    }
    const awaiting = out.status === 'awaiting';
    if (els.chainBar) els.chainBar.hidden = !(awaiting || out.status === 'open');
    if (els.chainReply) {
      els.chainReply.placeholder = awaiting
        ? (out.question || 'Ответ на уточнение графа…')
        : 'Ответ для следующего шага (необязательно)…';
      if (awaiting) els.chainReply.focus();
    }
    if (els.chainStatus) {
      els.chainStatus.hidden = false;
      const tone = out.tone && out.tone.style ? ' · тон: ' + out.tone.style : '';
      const status = awaiting ? 'граф ждёт уточнения: ' + (out.question || '')
        : out.status === 'done' ? 'цепочка завершена'
          : out.status === 'stuck' ? 'цепочка обрывается: нет новых звеньев'
            : 'сделан шаг ' + steps.length + ' — можно продолжить';
      els.chainStatus.textContent = 'Цепочка: ' + status
        + (out.fact_ids && out.fact_ids.length ? ' · ссылок: ' + out.fact_ids.length : '') + tone;
    }
  }

  async function speakChainStep(out, btn) {
    const text = out.speech || '';
    if (!text) return;
    try {
      const url = await fetchTtsSegment(text, currentVoice());
      await new Promise((resolve) => {
        const a = new Audio(url);
        const done = () => { URL.revokeObjectURL(url); resolve(); };
        a.onended = done;
        a.onerror = done;
        a.play().catch(done);
      });
    } catch (e) {
      legacySpeak(text, btn);
    }
  }

  async function runChain(action) {
    const btn = action === 'start' ? els.chainStartBtn : els.chainNextBtn;
    if (btn) btn.disabled = true;
    const token = ++chainToken;
    const reply = (els.chainReply && els.chainReply.value || '').trim();
    const body = action === 'start'
      ? { action: 'start', query: (els.graphThinkQuery.value || '').trim(),
          goal: (els.graphThinkGoal.value || '').trim() }
      : { action: 'next', reply };
    // Поле очищается сразу после отправки, чтобы не отправить тот же ответ дважды.
    if (els.chainReply) els.chainReply.value = '';
    const stopProgress = waitProgress(els.chainStatus, 'Жду ответ LLM для шага цепочки');
    try {
      const out = await api('POST', '/api/memory/chain', body);
      if (token !== chainToken) return;
      renderChain(out);
      await speakChainStep(out, btn);
    } catch (err) {
      if (token === chainToken) {
        if (action === 'next' && els.chainReply) els.chainReply.value = reply;  // вернуть при ошибке
        if (els.chainStatus) {
          els.chainStatus.textContent = 'Цепочка недоступна: ' + ((err && err.message) || err);
        }
      }
    } finally {
      stopProgress();
      if (token === chainToken && btn) btn.disabled = false;
    }
  }

  // ---------- memory drawer ----------

  function selectTab(name) {
    drawerTab = name;
    document.querySelectorAll('.tab').forEach((t) => {
      const on = t.dataset.tab === name;
      t.classList.toggle('on', on);
      t.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    document.querySelectorAll('.pane').forEach((p) => p.classList.toggle('on', p.id === 'pane-' + name));
    if (name === 'facts') loadFacts();
    if (name === 'selfdev') loadSelfdev();
    if (name === 'status') refreshStatus();
    if (name === 'graph') requestAnimationFrame(loadGraph);
    if (name === 'search') {
      setTimeout(() => els.searchQuery.focus(), 30);
      if (!lastSearch && !(els.searchQuery.value || '').trim()) {
        els.searchResults.innerHTML = '';
        els.searchSummary.hidden = true;
        els.searchResults.appendChild(el('div', 'empty',
          'Найдите факты, фрагменты и путь мысли. Кнопки под фактом меняют его уверенность.'));
      }
    }
  }
  function openDrawer(tab) {
    closeNav();
    els.drawer.classList.add('open');
    els.drawerScrim.classList.add('open');
    els.drawer.setAttribute('aria-hidden', 'false');
    els.drawerBtn.setAttribute('aria-expanded', 'true');
    selectTab(tab || 'facts');
  }
  function closeDrawer() {
    setFullscreen(false);
    els.drawer.classList.remove('open');
    els.drawerScrim.classList.remove('open');
    els.drawer.setAttribute('aria-hidden', 'true');
    els.drawerBtn.setAttribute('aria-expanded', 'false');
    drawerTab = null;
  }

  async function loadFacts() {
    if (factsBusy) return;
    factsBusy = true;
    els.factsMeta.textContent = 'загрузка…';
    els.factsList.innerHTML = '';
    try {
      const data = await api('GET', '/api/memory/facts?limit=100');
      const facts = Array.isArray(data.facts) ? data.facts : [];
      els.factsMeta.textContent = 'фактов: ' + facts.length;
      if (!facts.length) {
        els.factsList.appendChild(el('div', 'empty', 'Пока пусто. Факты появятся после сообщений или добавления текста.'));
        return;
      }
      for (const f of facts) {
        const card = el('div', 'card');
        card.appendChild(el('div', 'fact-text', f.text || ''));
        const src = f.source && f.source.doc_id ? ' · ' + f.source.doc_id : '';
        card.appendChild(el('div', 'fact-meta', 'уверенность ' + f.confidence + ' · обращений ' + f.access_count + src));
        factActions(f.fact_id, card);
        attachMenu(card, (x, y) => showFactMenu(x, y, f.fact_id, f.text));
        els.factsList.appendChild(card);
      }
    } catch (err) {
      els.factsMeta.textContent = '';
      els.factsList.appendChild(el('div', 'empty', 'Ошибка: ' + (err.message || err)));
    } finally {
      factsBusy = false;
    }
  }

  async function memoryAction(path, body, okText) {
    try {
      await api('POST', path, body);
      toast(okText);
      await loadFacts();
      if (graphVisible()) await loadGraph();
      if (drawerTab === 'search' && lastSearch) runSearch();   // уверенность/видимость изменились
      refreshStatus();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  // ---------- развитие: эпизоды, навыки (S), консилиум (M3) ----------

  const OUTCOME_LABEL = {
    accepted: 'принято', partial: 'частично', rejected: 'отклонено',
    error: 'ошибка', unknown: 'без оценки',
  };

  function selfdevNum(value, digits = 2) {
    return (value === null || value === undefined || Number.isNaN(Number(value)))
      ? '—' : Number(value).toFixed(digits);
  }

  function selfdevStat(label, value, title) {
    const card = el('div', 'stat');
    card.appendChild(el('b', '', String(value)));
    card.appendChild(el('span', '', label));
    if (title) card.title = title;
    return card;
  }

  async function loadSelfdev() {
    if (selfdevBusy) return;
    selfdevBusy = true;
    els.selfdevMeta.textContent = 'загрузка…';
    try {
      const data = await api('GET', '/api/selfdev/summary');
      renderSelfdev(data);
      els.selfdevMeta.textContent = 'обновлено ' + fmtTime(Date.now());
    } catch (err) {
      els.selfdevMeta.textContent = '';
      els.selfdevEpisodes.innerHTML = '';
      els.selfdevEpisodes.appendChild(el('div', 'empty', 'Ошибка: ' + (err.message || err)));
    } finally {
      selfdevBusy = false;
    }
  }

  function renderSelfdev(data) {
    const episodes = data.episodes || {};
    const skills = data.skills || {};
    els.selfdevStats.innerHTML = '';
    els.selfdevStats.append(
      selfdevStat('эпизодов', episodes.episodes ?? 0),
      selfdevStat('внешних сигналов', episodes.external_signals ?? 0),
      selfdevStat('самоподкрепление', selfdevNum(episodes.self_reinforcement_ratio, 2),
        'Доля собственных сигналов модели. Выше 0.5 — цикл опирается на самооценку, продвижение стоит остановить.'),
      selfdevStat('Brier', episodes.brier === null || episodes.brier === undefined
        ? '—' : selfdevNum(episodes.brier, 3),
        'Калибровка прогнозов: меньше — лучше. 0.25 — уровень «всегда 0.5».'),
    );
    renderEpisodes(data.recent || []);
    renderSkills(skills);
  }

  function renderEpisodes(list) {
    els.selfdevEpisodes.innerHTML = '';
    const items = list.slice(-10).reverse();
    if (!items.length) {
      els.selfdevEpisodes.appendChild(el('div', 'empty',
        'Эпизодов пока нет. Они появятся после первых ответов чата.'));
      return;
    }
    for (const ep of items) {
      const card = el('div', 'card');
      card.appendChild(el('div', 'fact-text', shorten(ep.task || '(без текста)', 180)));
      const meta = [ep.ts, OUTCOME_LABEL[ep.outcome] || ep.outcome, 'ошибок ' + (ep.failures || 0)];
      if (Array.isArray(ep.skills_used) && ep.skills_used.length) {
        meta.push('навыки: ' + ep.skills_used.join(', '));
      }
      card.appendChild(el('div', 'fact-meta', meta.filter(Boolean).join(' · ')));
      const signals = (ep.signals || []).map((s) => {
        const v = Number(s.valence) || 0;
        return (s.source || '?') + (v > 0 ? '+' : '') + v;
      });
      if (signals.length) card.appendChild(el('div', 'fact-meta', 'сигналы: ' + signals.join(', ')));
      card.appendChild(el('div', 'fact-meta', 'id: ' + (ep.episode_id || '—')));

      const row = el('div', 'card-row');
      const ok = el('button', 'btn-ghost', 'Принято');
      ok.type = 'button';
      ok.title = 'Внешний сигнал: ход принёс пользу';
      ok.addEventListener('click', () => selfdevSignal({ episode_id: ep.episode_id, ok: true }, 'Ход подтверждён'));
      const no = el('button', 'btn-ghost', 'Не принято');
      no.type = 'button';
      no.title = 'Внешний сигнал: результат неверный или бесполезный';
      no.addEventListener('click', () => selfdevSignal({ episode_id: ep.episode_id, ok: false }, 'Ход отклонён'));
      row.append(ok, no);
      card.appendChild(row);
      els.selfdevEpisodes.appendChild(card);
    }
  }

  function gateChip(label, gate) {
    const ok = !!(gate && gate.ok);
    const chip = el('span', 'gate ' + (ok ? 'ok' : 'bad'), label);
    chip.title = ok ? 'ворота пройдены' : 'ворота не пройдены';
    return chip;
  }

  function renderSkills(skills) {
    els.selfdevSkills.innerHTML = '';
    const active = Array.isArray(skills.active) ? skills.active : [];
    const candidates = Array.isArray(skills.candidates) ? skills.candidates : [];
    if (!active.length && !candidates.length) {
      els.selfdevSkills.appendChild(el('div', 'empty',
        'Навыков пока нет. Кандидаты появляются из повторяющихся удачных ходов памяти.'));
      return;
    }
    for (const s of active) {
      const card = el('div', 'card');
      card.appendChild(el('div', 'fact-text', s.name));
      card.appendChild(el('div', 'fact-meta',
        'active · версия ' + (s.version ?? 0) + ' · применений ' + (s.uses ?? 0) +
        ' · успех ' + Math.round((Number(s.success_rate) || 0) * 100) + '%' +
        (s.eval === null || s.eval === undefined ? '' : ' · eval ' + s.eval) +
        (s.lessons ? ' · уроков ' + s.lessons : '')));
      if (s.pending_revision && s.pending) {
        card.appendChild(el('div', 'fact-meta',
          'пересмотр с ' + (s.pending.created || '—') +
          (s.pending.reason ? ' · ' + s.pending.reason : '') +
          ' · уроков видел ' + (s.pending.lessons_seen ?? 0)));
      }
      const row = el('div', 'card-row');
      const down = el('button', 'btn-danger', 'Понизить');
      down.type = 'button';
      down.addEventListener('click', () => demoteSkill(s.name));
      const good = el('button', 'btn-ghost', 'Сработало');
      good.type = 'button';
      good.title = 'Внешний сигнал: навык применился успешно';
      good.addEventListener('click', () => selfdevSkillSignal(s.name, true));
      const bad = el('button', 'btn-ghost', 'Не сработало');
      bad.type = 'button';
      bad.title = 'Внешний сигнал: навык не помог или сломал';
      bad.addEventListener('click', () => selfdevSkillSignal(s.name, false));
      row.append(good, bad, down);
      if (s.pending_revision) {
        const accept = el('button', 'btn-primary', 'Принять пересмотр');
        accept.type = 'button';
        accept.addEventListener('click', () => promoteRevision(s.name));
        const drop = el('button', 'btn-ghost', 'Отклонить пересмотр');
        drop.type = 'button';
        drop.addEventListener('click', () => discardRevision(s.name));
        row.append(accept, drop);
      }
      const back = el('button', 'btn-ghost', 'Откатить версию');
      back.type = 'button';
      back.title = 'Вернуть предыдущую версию навыка из истории';
      back.addEventListener('click', () => rollbackSkill(s.name));
      row.append(back);
      card.appendChild(row);
      els.selfdevSkills.appendChild(card);
    }
    for (const c of candidates) {
      const gates = c.gates || {};
      const allOk = Object.values(gates).every((g) => g && g.ok);
      const card = el('div', 'card');
      card.appendChild(el('div', 'fact-text', c.name));
      card.appendChild(el('div', 'fact-meta',
        'candidate · применений ' + (c.runs ?? 0) +
        ' · успех ' + Math.round((Number(c.success_rate) || 0) * 100) + '%'));
      const chips = el('div', 'selfdev-gates');
      if (gates.runs) chips.appendChild(gateChip('применений ' + gates.runs.value + '/' + gates.runs.need, gates.runs));
      if (gates.strong_success) chips.appendChild(gateChip('сильных ' + gates.strong_success.value + '/' + gates.strong_success.need, gates.strong_success));
      if (gates.success_rate) chips.appendChild(gateChip('успех ' + Math.round((Number(gates.success_rate.value) || 0) * 100) + '%/' + Math.round((Number(gates.success_rate.need) || 0) * 100) + '%', gates.success_rate));
      if (gates.fail_streak) chips.appendChild(gateChip('провалов подряд ' + gates.fail_streak.value, gates.fail_streak));
      card.appendChild(chips);
      const row = el('div', 'card-row');
      const up = el('button', 'btn-primary', 'Продвинуть');
      up.type = 'button';
      up.disabled = !allOk;
      up.title = allOk ? 'Все ворота пройдены — включить навык' : 'Сначала пройдите все ворота';
      up.addEventListener('click', () => promoteSkill(c.name));
      const good = el('button', 'btn-ghost', 'Сработало');
      good.type = 'button';
      good.title = 'Внешний сигнал: навык применился успешно';
      good.addEventListener('click', () => selfdevSkillSignal(c.name, true));
      const bad = el('button', 'btn-ghost', 'Не сработало');
      bad.type = 'button';
      bad.title = 'Внешний сигнал: навык не помог или сломал';
      bad.addEventListener('click', () => selfdevSkillSignal(c.name, false));
      row.append(good, bad, up);
      card.appendChild(row);
      els.selfdevSkills.appendChild(card);
    }
  }

  async function selfdevSkillSignal(name, ok) {
    try {
      const out = await api('POST', '/api/selfdev/signal', { skill: name, ok, source: 'user' });
      if (out.skill && out.skill.status === 'ignored_self_signal') toast('Модель не может подтверждать свой навык');
      else toast(ok ? 'Записано: сработало' : 'Записано: не сработало');
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function selfdevSignal(body, okText) {
    try {
      const out = await api('POST', '/api/selfdev/signal', body);
      if (out.skill && out.skill.status === 'ignored_self_signal') {
        toast('Модель не может подтверждать свой навык');
      } else {
        toast(okText);
      }
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function promoteSkill(name) {
    try {
      const out = await api('POST', '/api/selfdev/promote', { skill: name });
      if (out.status === 'promoted') toast('Навык включён: ' + name);
      else if (out.status === 'blocked') toast('Ворота не пройдены: ' + ((out.failed || []).join(', ') || out.reason || '—'));
      else toast('Статус: ' + (out.status || '—'));
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function demoteSkill(name) {
    const ok = await ask('Понизить навык?',
      '«' + name + '» перестанет попадать в каталог и в ответы. Файл останется для аудита.',
      'Понизить');
    if (!ok) return;
    try {
      await api('POST', '/api/selfdev/demote', { skill: name, reason: 'понижен вручную из интерфейса' });
      toast('Навык понижен: ' + name);
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function rollbackSkill(name) {
    const ok = await ask('Откатить навык?',
      '«' + name + '» вернётся к предыдущей версии из истории. Текущая версия тоже сохранится.',
      'Откатить');
    if (!ok) return;
    try {
      const out = await api('POST', '/api/selfdev/rollback', { skill: name, version: -1 });
      toast('Навык откатан: ' + name + ' → ' + (out.version || '—'));
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function promoteRevision(name) {
    try {
      const out = await api('POST', '/api/selfdev/revision/promote', { skill: name });
      if (out.status === 'promoted_revision') toast('Пересмотр принят: ' + name);
      else if (out.status === 'waiting') toast('Пересмотр ещё не прошёл ворота: ' + ((out.failed || []).join(', ') || '—'));
      else toast('Статус: ' + (out.status || '—'));
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function discardRevision(name) {
    try {
      await api('POST', '/api/selfdev/revision/discard', { skill: name });
      toast('Пересмотр отклонён: ' + name);
      await loadSelfdev();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function runConsensus() {
    const question = (els.consensusQuestion.value || '').trim();
    if (!question) {
      toast('Введите вопрос для консилиума');
      els.consensusQuestion.focus();
      return;
    }
    els.consensusBtn.disabled = true;
    els.consensusOut.innerHTML = '';
    els.consensusOut.appendChild(el('div', 'empty', 'Три потока думают… это может занять время.'));
    try {
      const data = await api('POST', '/api/consensus', { question });
      renderConsensus(data);
    } catch (err) {
      els.consensusOut.innerHTML = '';
      els.consensusOut.appendChild(el('div', 'empty', 'Ошибка: ' + (err.message || err)));
    } finally {
      els.consensusBtn.disabled = false;
    }
  }

  function renderConsensus(d) {
    els.consensusOut.innerHTML = '';
    const head = el('div', 'card');
    head.appendChild(el('div', 'fact-meta',
      'уверенность ' + selfdevNum(d.confidence) +
      ' · согласие ' + selfdevNum(d.agreement) +
      ' · разнообразие ' + selfdevNum(d.diversity) +
      ' · потоков ' + selfdevNum(d.effective_streams, 1) +
      ' · выбрал ' + (d.selected_by || '—')));
    if (Array.isArray(d.warnings) && d.warnings.length) {
      head.appendChild(el('div', 'fact-meta', 'Ограничения: ' + d.warnings.join('; ')));
    }
    const row = el('div', 'card-row');
    const insert = el('button', 'btn-ghost', 'Вставить в чат');
    insert.type = 'button';
    insert.title = 'Вставить вывод как черновик в поле ввода';
    insert.addEventListener('click', () => {
      els.input.value = String(d.chosen || '');
      els.input.focus();
      toast('Черновик вставлен в поле ввода');
    });
    row.appendChild(insert);
    head.appendChild(row);
    els.consensusOut.appendChild(head);

    const roles = { advocate: 'Адвокат', critic: 'Критик', arbiter: 'Арбитр' };
    for (const sample of d.samples || []) {
      const card = el('div', 'card');
      card.appendChild(el('div', 'fact-meta', roles[sample.role] || sample.role || 'поток'));
      card.appendChild(el('div', 'fact-text consensus-text', sample.text || ''));
      els.consensusOut.appendChild(card);
    }
  }

  async function distillFact(fid) {
    try {
      toast('Пересобираем факт по актуальным данным…');
      const out = await api('POST', '/api/memory/distill', { fact_id: fid, model: settings.model || '' });
      const label = out.verdict === 'update' ? 'Факт пересобран'
        : out.verdict === 'retract' ? 'Факт отозван моделью' : 'Факт подтверждён моделью';
      toast(label + (out.reason ? ': ' + shorten(out.reason, 80) : ''));
      await loadFacts();
      if (graphVisible()) await loadGraph();
      if (drawerTab === 'search' && lastSearch) runSearch();
      refreshStatus();
    } catch (err) {
      toast('Ошибка дистилляции: ' + (err.message || err));
    }
  }

  // ---------- управление нейронами: правка, дедупликация, слияние ----------

  async function refreshMemoryViews() {
    await loadFacts();
    if (graphVisible()) await loadGraph();
    refreshStatus();
  }

  function openNeuronDialog(title, subtitle) {
    const d = el('dialog', 'dialog dialog-sm neuron-dialog');
    const body = el('div', 'dialog-body');
    const head = el('header');
    head.appendChild(el('h2', '', title));
    const x = el('button', 'icon-btn', '×');
    x.type = 'button'; x.title = 'Закрыть';
    x.addEventListener('click', () => d.close());
    head.appendChild(x);
    body.appendChild(head);
    const content = el('div', 'neuron-form');
    if (subtitle) content.appendChild(el('p', 'lead', subtitle));
    body.appendChild(content);
    const foot = el('footer');
    body.appendChild(foot);
    d.appendChild(body);
    d.addEventListener('close', () => d.remove());
    document.body.appendChild(d);
    d.showModal();
    return { d, content, foot };
  }

  function formField(label, value, opts) {
    opts = opts || {};
    const wrap = el('label', 'form-field');
    wrap.appendChild(el('span', '', label));
    let input;
    if (opts.options) {
      input = el('select');
      for (const o of opts.options) {
        const op = el('option', '', o.label);
        op.value = o.value;
        input.appendChild(op);
      }
      if (value) input.value = value;
    } else {
      input = el('input');
      input.type = opts.type || 'text';
      input.value = value === undefined || value === null ? '' : String(value);
      if (opts.step) input.step = opts.step;
      if (opts.min !== undefined) input.min = opts.min;
      if (opts.max !== undefined) input.max = opts.max;
      if (opts.placeholder) input.placeholder = opts.placeholder;
    }
    wrap.appendChild(input);
    return { wrap, input };
  }

  async function openEditDialog(n, ids) {
    const { d, content, foot } = openNeuronDialog('Ручная правка нейрона', shorten(n.label, 70));
    let facts = [];
    try {
      const out = await api('GET', '/api/memory/facts?limit=500');
      facts = (out.facts || []).filter((f) => ids.includes(f.fact_id));
    } catch (err) {
      toast('Не удалось загрузить факты: ' + (err.message || err));
    }
    if (!d.isConnected) return;
    if (!facts.length) {
      content.appendChild(el('div', 'empty', 'Активных фактов у нейрона нет — нечего править.'));
      return;
    }
    const first = facts[0];
    const pick = formField('Факт', first.fact_id,
      { options: facts.map((f) => ({ value: f.fact_id, label: shorten(f.text || f.fact_id, 72) })) });
    const s = formField('Субъект', first.s);
    const r = formField('Отношение', first.r);
    const o = formField('Объект', first.o);
    const conf = formField('Уверенность', first.confidence,
      { type: 'number', step: '0.05', min: 0, max: 1 });
    const reason = formField('Причина правки', '', { placeholder: 'необязательно' });
    content.append(pick.wrap, s.wrap, r.wrap, o.wrap, conf.wrap, reason.wrap);
    pick.input.addEventListener('change', () => {
      const f = facts.find((x) => x.fact_id === pick.input.value);
      if (!f) return;
      s.input.value = f.s || '';
      r.input.value = f.r || '';
      o.input.value = f.o || '';
      conf.input.value = f.confidence;
    });
    const cancel = el('button', 'btn-ghost', 'Отмена');
    cancel.type = 'button'; cancel.addEventListener('click', () => d.close());
    const save = el('button', 'btn-primary', 'Сохранить');
    save.type = 'button';
    save.addEventListener('click', async () => {
      save.disabled = true;
      try {
        await api('POST', '/api/memory/edit', {
          fact_id: pick.input.value, s: s.input.value, r: r.input.value, o: o.input.value,
          confidence: conf.input.value, reason: reason.input.value, model: settings.model || '',
        });
        toast('Факт нейрона обновлён');
        d.close();
        await refreshMemoryViews();
      } catch (err) {
        toast('Ошибка правки: ' + (err.message || err));
        save.disabled = false;
      }
    });
    foot.append(cancel, save);
  }

  function openDistillDialog(n, ids) {
    const { d, content, foot } = openNeuronDialog('Дистилляция нейрона',
      'LLM проверит факты по актуальным данным и пересоберёт устаревшие.');
    const rows = graph.edges.filter((e) => e.a === n || e.b === n);
    for (const e of rows) {
      const b = el('button', 'btn-ghost neuron-fact-btn',
        e.a.label + ' — ' + e.label + ' → ' + e.b.label);
      b.type = 'button';
      b.addEventListener('click', async () => {
        b.disabled = true;
        await distillFact(e.id || e.fact_id);
        d.close();
      });
      content.appendChild(b);
    }
    const all = el('button', 'btn-primary', 'Пересобрать все (' + rows.length + ')');
    all.type = 'button';
    all.addEventListener('click', async () => {
      all.disabled = true;
      for (const e of rows) await distillFact(e.id || e.fact_id);
      d.close();
      await refreshMemoryViews();
    });
    const cancel = el('button', 'btn-ghost', 'Отмена');
    cancel.type = 'button'; cancel.addEventListener('click', () => d.close());
    foot.append(cancel, all);
  }

  async function openDedupeDialog(ids) {
    const { d, content, foot } = openNeuronDialog('Дедупликация LLM',
      ids.length ? 'Сканируем ' + ids.length + ' фактов нейрона…' : 'Сканируем всю память…');
    content.appendChild(el('div', 'muted', 'Модель ищет смысловые повторы, а не только совпадение слов.'));
    try {
      const out = await api('POST', '/api/memory/dedupe', {
        fact_ids: ids, model: settings.model || '', limit: 200,
      });
      if (!d.isConnected) return;
      content.innerHTML = '';
      const groups = out.groups || [];
      if (!groups.length) {
        content.appendChild(el('div', 'empty', 'Смысловых дублей не найдено.'));
        return;
      }
      const checks = [];
      for (const g of groups) {
        const card = el('div', 'card');
        const label = el('label', 'check');
        const cb = el('input');
        cb.type = 'checkbox'; cb.checked = true;
        label.append(cb, document.createTextNode(' ' + shorten(g.canonical || g.reason || 'Объединить группу', 80)));
        card.appendChild(label);
        card.appendChild(el('div', 'fact-meta', (g.ids || []).join(' · ')));
        if (g.reason) card.appendChild(el('div', 'fact-meta', g.reason));
        content.appendChild(card);
        checks.push({ cb, g });
      }
      const apply = el('button', 'btn-primary', 'Объединить выбранные');
      apply.type = 'button';
      apply.addEventListener('click', async () => {
        apply.disabled = true;
        let done = 0;
        for (const { cb, g } of checks) {
          if (!cb.checked) continue;
          try {
            await api('POST', '/api/memory/recombine', {
              fact_ids: g.ids, model: settings.model || '', apply: true,
            });
            done++;
          } catch (err) {
            toast('Ошибка слияния: ' + (err.message || err));
          }
        }
        d.close();
        toast('Объединено групп: ' + done);
        await refreshMemoryViews();
      });
      foot.appendChild(apply);
    } catch (err) {
      d.close();
      toast('Ошибка поиска дублей: ' + (err.message || err));
    }
  }

  async function openMergeDialog(n, ids) {
    const others = graph.nodes.filter((x) => x !== n);
    if (!others.length) { toast('Нет другого нейрона для слияния'); return; }
    const { d, content, foot } = openNeuronDialog('Рекомбинация нейронов',
      'Источник: ' + shorten(n.label, 70));
    const pick = formField('Объединить с', others[0].id,
      { options: others.map((o) => ({ value: o.id, label: shorten(o.label, 72) })) });
    content.appendChild(pick.wrap);
    const preview = el('div', 'merge-preview fact-meta',
      'Нажмите «Предъединить», чтобы LLM предложил общую триаду.');
    content.appendChild(preview);
    let mergedIds = [];
    const recalc = () => {
      const t = graph.byId[pick.input.value];
      mergedIds = [...new Set(ids.concat(t ? nodeFactIds(t) : []))];
      preview.textContent = 'Фактов в объединении: ' + mergedIds.length + '. Нажмите «Предъединить».';
    };
    recalc();
    pick.input.addEventListener('change', recalc);
    const cancel = el('button', 'btn-ghost', 'Отмена');
    cancel.type = 'button'; cancel.addEventListener('click', () => d.close());
    const pre = el('button', 'btn-ghost', 'Предъединить LLM');
    pre.type = 'button';
    pre.addEventListener('click', async () => {
      pre.disabled = true;
      preview.textContent = 'LLM объединяет факты…';
      try {
        const out = await api('POST', '/api/memory/recombine', {
          fact_ids: mergedIds, model: settings.model || '', apply: false,
        });
        const p = out.preview || {};
        preview.textContent = [p.s, '—', p.r, '→', p.o].join(' ') +
          ' · уверенность ' + p.confidence + (p.reason ? '\n' + p.reason : '');
        apply.disabled = false;
      } catch (err) {
        preview.textContent = 'Ошибка: ' + (err.message || err);
      } finally {
        pre.disabled = false;
      }
    });
    const apply = el('button', 'btn-primary', 'Применить');
    apply.type = 'button'; apply.disabled = true;
    apply.addEventListener('click', async () => {
      apply.disabled = true;
      try {
        await api('POST', '/api/memory/recombine', {
          fact_ids: mergedIds, model: settings.model || '', apply: true,
        });
        toast('Нейроны объединены');
        d.close();
        await refreshMemoryViews();
      } catch (err) {
        toast('Ошибка слияния: ' + (err.message || err));
        apply.disabled = false;
      }
    });
    foot.append(cancel, pre, apply);
  }

  // ---------- панель «Поиск»: факты с действиями и путь мысли ----------

  function escapeRe(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function appendHighlighted(container, text, query) {
    const raw = String(text || '');
    const tokens = [...new Set(String(query || '').toLowerCase()
      .split(/[^\p{L}\p{N}]+/u)
      .filter((t) => t.length > 2))].slice(0, 12);
    if (!tokens.length) { container.textContent = raw; return; }
    const re = new RegExp('(' + tokens.map(escapeRe).join('|') + ')', 'giu');
    let last = 0;
    let m;
    while ((m = re.exec(raw)) !== null) {
      if (!m[0]) { re.lastIndex += 1; continue; }
      if (m.index > last) container.append(document.createTextNode(raw.slice(last, m.index)));
      container.append(el('mark', 'hl', m[0]));
      last = m.index + m[0].length;
    }
    if (last < raw.length) container.append(document.createTextNode(raw.slice(last)));
  }

  function fmtConf(c) {
    const n = Number(c);
    return Number.isFinite(n) ? String(Math.round(n * 100) / 100) : '—';
  }

  function confidenceClass(c) {
    const n = Number(c);
    if (!Number.isFinite(n)) return '';
    if (n < 0.4) return ' low';
    if (n >= 0.8) return ' high';
    return '';
  }

  function searchFactCard(f, query) {
    const card = el('div', 'card search-card');
    const head = el('div', 'search-card-head');
    if (f.score !== undefined && f.score !== null) head.append(el('span', 'score', 'score ' + f.score));
    if (f.confidence !== undefined && f.confidence !== null) {
      head.append(el('span', 'conf-badge' + confidenceClass(f.confidence),
        'уверенность ' + fmtConf(f.confidence)));
    }
    if (head.childNodes.length) card.append(head);
    const text = el('div', 'fact-text');
    appendHighlighted(text, f.text, query);
    card.append(text);
    const meta = [];
    if (f.fact_id) meta.push(f.fact_id);
    if (f.relation) meta.push(f.relation);
    if (f.source && f.source.doc_id) meta.push('источник ' + f.source.doc_id);
    if (meta.length) card.append(el('div', 'fact-meta', meta.join(' · ')));
    factActions(f.fact_id, card);
    attachMenu(card, (x, y) => showFactMenu(x, y, f.fact_id, f.text));
    return card;
  }

  function thoughtStepCard(step, idx) {
    const card = el('div', 'thought-step');
    const act = Math.max(0, Math.min(1, Number(step.activation) || 0));
    card.append(el('span', 'thought-idx', String(idx + 1)));
    const body = el('div', 'thought-body');
    const text = el('div', 'fact-text');
    appendHighlighted(text, step.text || step.fact_id || '', '');
    body.append(text);
    const meta = [];
    if (step.relation) meta.push(step.relation);
    meta.push('активация ' + act.toFixed(2));
    if (step.confidence !== undefined && step.confidence !== null) {
      meta.push('уверенность ' + fmtConf(step.confidence));
    }
    if (step.source && step.source.doc_id) meta.push(step.source.doc_id);
    body.append(el('div', 'fact-meta', meta.join(' · ')));
    const bar = el('div', 'thought-bar');
    const fill = el('i', 'thought-fill');
    fill.style.width = Math.round(act * 100) + '%';
    bar.append(fill);
    body.append(bar);
    card.append(body);
    if (step.fact_id) {
      const more = el('button', 'icon-btn thought-more', '⋯');
      more.type = 'button';
      more.title = 'Действия с фактом';
      more.setAttribute('aria-label', more.title);
      more.addEventListener('click', (e) => {
        e.stopPropagation();
        showFactMenu(e.clientX, e.clientY, step.fact_id, step.text || '');
      });
      card.append(more);
      attachMenu(card, (x, y) => showFactMenu(x, y, step.fact_id, step.text || ''));
    }
    return card;
  }

  function renderThought(t) {
    if (!t || typeof t !== 'object') return null;
    const path = Array.isArray(t.path) ? t.path : [];
    const alts = Array.isArray(t.alternatives) ? t.alternatives : [];
    const questions = Array.isArray(t.open_questions) ? t.open_questions : [];
    const conflicts = Array.isArray(t.conflicts) ? t.conflicts : [];
    if (!path.length && !alts.length && !questions.length && !conflicts.length) return null;
    const box = el('div', 'search-thought');
    const head = el('div', 'search-thought-head');
    head.append(el('span', 'card-kind', 'мысль'));
    const title = t.goal ? 'к цели «' + t.goal + '»'
      : (t.query ? 'по запросу «' + t.query + '»' : 'путь активации');
    head.append(el('span', 'card-label', title));
    if (t.path_length || path.length) head.append(el('span', 'muted', 'звеньев ' + (t.path_length || path.length)));
    if (t.thought_id) head.append(el('span', 'muted', t.thought_id));
    box.append(head);
    if (path.length) {
      const list = el('div', 'thought-path');
      path.slice(0, 12).forEach((s, i) => list.append(thoughtStepCard(s, i)));
      box.append(list);
    }
    if (alts.length) {
      const row = el('div', 'thought-alt');
      row.append(el('span', 'muted', 'ещё пути:'));
      for (const a of alts.slice(0, 5)) {
        const ids = Array.isArray(a.ids) ? a.ids.length : 0;
        row.append(el('span', 'note-chip', ids + ' зв. · ' + fmtConf(a.score)));
      }
      box.append(row);
    }
    if (questions.length) {
      const row = el('div', 'thought-alt');
      row.append(el('span', 'muted', 'вопросы:'));
      for (const q of questions) row.append(el('span', 'note-chip question', String(q)));
      box.append(row);
    }
    if (conflicts.length) {
      const row = el('div', 'thought-alt');
      row.append(el('span', 'muted', 'конфликты:'));
      for (const c of conflicts) {
        const label = typeof c === 'string' ? c : (c && (c.text || c.label)) || JSON.stringify(c);
        row.append(el('span', 'note-chip conflict', String(label)));
      }
      box.append(row);
    }
    return box;
  }

  function renderSearch(r, opts) {
    opts = opts || {};
    const query = opts.query || '';
    els.searchResults.innerHTML = '';
    els.searchSummary.hidden = false;
    els.searchSummary.innerHTML = '';
    const facts = Array.isArray(r.facts) ? r.facts : [];
    const chunks = Array.isArray(r.chunks) ? r.chunks : [];
    const status = r.status === 'rag_fallback' ? 'только фрагменты (RAG)'
      : (r.status === 'ok' ? 'готово' : (r.status || '—'));
    const bits = ['факты ' + facts.length, 'фрагменты ' + chunks.length];
    const thoughtPath = r.thought && Array.isArray(r.thought.path) ? r.thought.path : [];
    if (thoughtPath.length) bits.push('путь ' + (r.thought.path_length || thoughtPath.length));
    if (opts.ms) bits.push(fmtMs(opts.ms));
    els.searchSummary.append(el('span', 'search-status', status), el('span', 'muted', bits.join(' · ')));

    const thoughtBox = renderThought(r.thought);
    if (thoughtBox) els.searchResults.append(thoughtBox);

    if (!facts.length && !chunks.length) {
      const empty = el('div', 'empty', 'Ничего не найдено');
      empty.append(el('div', 'muted',
        'Попробуйте другую формулировку, включите «путь мысли» или «отозванные».'));
      els.searchResults.append(empty);
      return;
    }
    for (const f of facts) els.searchResults.append(searchFactCard(f, query));
    for (const c of chunks) {
      const card = el('div', 'card chunk-card');
      if (c.chunk_id) card.append(el('div', 'fact-meta', 'фрагмент ' + c.chunk_id));
      const body = el('div', 'chunk');
      appendHighlighted(body, c.text, query);
      card.append(body);
      attachMenu(card, (x, y) => showMenu(x, y, [
        { label: 'Копировать фрагмент', disabled: !c.text, onClick: () => copyText(c.text || '') },
        { label: 'Искать по фрагменту', disabled: !c.text,
          onClick: () => { els.searchQuery.value = shorten(c.text || '', 160); runSearch(); } },
      ]));
      els.searchResults.append(card);
    }
  }

  async function runSearch(e) {
    if (e && e.preventDefault) e.preventDefault();
    const query = (els.searchQuery.value || '').trim();
    if (!query || searchBusy) return;
    searchBusy = true;
    const btn = els.searchForm.querySelector('button[type="submit"]');
    if (btn) btn.disabled = true;
    els.searchResults.innerHTML = '';
    els.searchResults.appendChild(el('div', 'empty', 'Ищу…'));
    els.searchSummary.hidden = true;
    const t0 = performance.now();
    try {
      const body = {
        query,
        k: Number(els.searchK.value || 8),
        activate: !!els.searchThought.checked,
        include_archived: !!els.searchArchived.checked,
        remember_thought: false,       // поиск в панели не должен подменять мысль агента
      };
      const r = await api('POST', '/api/memory/search', body);
      lastSearch = { query, result: r };
      renderSearch(r, { query, ms: performance.now() - t0 });
    } catch (err) {
      els.searchResults.innerHTML = '';
      els.searchResults.appendChild(el('div', 'empty', 'Ошибка: ' + (err.message || err)));
    } finally {
      searchBusy = false;
      if (btn) btn.disabled = false;
    }
  }

  async function runIngest() {
    const text = (els.ingestText.value || '').trim();
    if (!text) return;
    els.ingestBtn.disabled = true;
    els.ingestOut.textContent = 'сохраняю…';
    try {
      const body = { text, role: 'user' };
      if (settings.model) body.model = settings.model;   // факты извлекаются моделью чата
      const r = await api('POST', '/api/memory/ingest', body);
      const ok = (r.facts || []).filter((f) => f.status === 'ok').length;
      const labels = {
        ok: 'готово',
        no_extractor: 'документ сохранён, извлечение выключено',
        extraction_failed: 'документ сохранён, экстракция не удалась',
      };
      els.ingestOut.textContent = (labels[r.status] || r.status) + ' · фактов: ' + ok;
      els.ingestText.value = '';
      toast('Текст сохранён в память');
      refreshStatus();
      loadFacts();
    } catch (err) {
      els.ingestOut.textContent = 'Ошибка: ' + (err.message || err);
    } finally {
      els.ingestBtn.disabled = false;
    }
  }

  async function consolidate() {
    els.consolidateBtn.disabled = true;
    els.sleepOut.hidden = false;
    els.sleepOut.textContent = 'Считаю…';
    try {
      const r = await api('POST', '/api/memory/consolidate');
      els.sleepOut.textContent = JSON.stringify(r, null, 2);
    } catch (err) {
      els.sleepOut.textContent = 'Ошибка: ' + (err.message || err);
    } finally {
      els.consolidateBtn.disabled = false;
    }
  }

  // ---------- nav ----------

  function openNav() {
    closeDrawer();
    els.app.classList.add('nav-open');
    els.scrim.classList.add('open');
    els.menuBtn.setAttribute('aria-expanded', 'true');
  }
  function closeNav() {
    els.app.classList.remove('nav-open');
    els.scrim.classList.remove('open');
    els.menuBtn.setAttribute('aria-expanded', 'false');
  }

  // ---------- export / delete ----------

  function chatDocument(id) {
    const s = sessions.find((v) => v.id === id);
    const list = id ? (messages[id] || []) : [];
    if (!s || !list.length) return '';
    const lines = ['# ' + (s.title || 'Чат'), ''];
    for (const m of list) {
      lines.push(m.role === 'user' ? '## Вы' : '## Ассистент');
      if (m.reasoning && settings.showReasoning) lines.push('', '> ' + m.reasoning.replace(/\n/g, '\n> '));
      lines.push('', m.text || (m.error ? 'Ошибка: ' + m.error : (m.note || '')));
      if (m.role !== 'user' && Array.isArray(m.sources) && m.sources.length) {
        lines.push('', 'Источники:');
        for (const src of m.sources) {
          if (isHttpUrl(src.url)) lines.push('- ' + (src.n ? '[' + src.n + '] ' : '') + (src.title || '') + ' — ' + src.url);
        }
      }
      lines.push('');
    }
    return lines.join('\n');
  }

  function exportChat(id) {
    const s = sessions.find((v) => v.id === id);
    const doc = chatDocument(id);
    if (!s || !doc) return;
    download(safeName(s.title) + '.md', doc, 'text/markdown;charset=utf-8');
  }
  function exportCurrent() { if (currentId) exportChat(currentId); }

  // Один чат = один документ в памяти. Повтор той же history не создаёт дубли:
  // сервер выводит recorded_at из времени последнего сообщения, а doc_id хеширует текст.
  async function saveMessageToMemory(idx) {
    const s = currentSession();
    const m = s && (messages[s.id] || [])[idx];
    const text = String((m && m.text) || '').trim();
    if (!text) return;
    try {
      toast('Сохраняю в память…');
      const body = { text, role: m.role === 'user' ? 'user' : 'assistant',
                     session_id: chatKey(s) };
      if (settings.model) body.model = settings.model;
      const out = await api('POST', '/api/memory/ingest', body);
      const ok = (out.facts || []).filter((f) => f && f.status === 'ok').length;
      toast('В память: фактов ' + ok +
            (out.status && out.status !== 'ok' ? ' · ' + out.status : ''));
      if (!factsBusy) loadFacts();
      if (drawerTab === 'search' && lastSearch) runSearch();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function saveChatMemory(id, opts) {
    const s = sessions.find((v) => v.id === id);
    if (!s) { toast('Чат не найден'); return; }
    const list = messages[id] || [];
    if (!list.length) { toast('В чате нет сообщений'); return; }
    try {
      const body = { chat_id: chatKey(s), messages: list };
      if (settings.model) body.model = settings.model;
      const out = await api('POST', '/api/chat/save-memory', body);
      const facts = Array.isArray(out.facts) ? out.facts : [];
      const ok = facts.filter((f) => f && f.status === 'ok').length;
      const conflicts = facts.filter((f) => f && f.status === 'conflict').length;
      toast('В память: ' + (out.messages || list.length) + ' сообщений · ' + ok + ' фактов' +
            (conflicts ? ' · ' + conflicts + ' конфликт(ов)' : ''));
      if (!factsBusy) loadFacts();
      if (opts && opts.command && drawerTab === 'facts') loadFacts();
    } catch (err) {
      toast('Ошибка: ' + (err.message || err));
    }
  }

  async function clearChat(id) {
    if (busy) { toast('Сначала остановите ответ'); return; }
    const s = sessions.find((v) => v.id === id);
    if (!s) return;
    if (!(await ask('Очистить историю?', 'Сообщения исчезнут из интерфейса, а контекст модели начнётся заново.', 'Очистить'))) return;
    const oldChatId = chatKey(s);
    messages[id] = [];
    s.chatId = newId();
    s.updated = Date.now();
    try { await api('DELETE', '/api/chats?chat_id=' + encodeURIComponent(oldChatId)); } catch (_) { /* ignore */ }
    saveMessages(id);
    saveSessions();
    renderSessions();
    updateTitle();
    if (id === currentId) renderMessages({ force: true });
    toast('История очищена');
  }
  function clearCurrent() { if (currentId) return clearChat(currentId); }

  async function deleteChat(id) {
    if (busy) { toast('Сначала остановите ответ'); return; }
    const s = sessions.find((v) => v.id === id);
    if (!s) return;
    const wasCurrent = id === currentId;
    if (!(await ask('Удалить чат?', '«' + (s.title || 'Новый чат') + '» будет удалён вместе с сообщениями на всех устройствах.', 'Удалить'))) return;
    try { await api('DELETE', '/api/chats?chat_id=' + encodeURIComponent(chatKey(s))); } catch (_) { /* ignore */ }
    try { localStorage.removeItem(LS.msgs + id); } catch { /* ignore */ }
    delete messages[id];
    sessions = sessions.filter((x) => x.id !== id);
    if (!sessions.length) {
      const fresh = newSession();
      sessions = [fresh];
      messages[fresh.id] = [];
      currentId = fresh.id;
    } else if (wasCurrent) {
      currentId = sessions[0].id;
    }
    saveSessions();
    renderSessions();
    updateTitle();
    if (wasCurrent || !messages[currentId]) renderMessages({ force: true });
    toast('Чат удалён');
  }
  function deleteCurrent() { if (currentId) return deleteChat(currentId); }

  function exportAll() {
    const data = { exported: new Date().toISOString(), sessions, messages };
    download('triplex-chats-' + new Date().toISOString().slice(0, 10) + '.json', JSON.stringify(data, null, 2), 'application/json;charset=utf-8');
  }

  async function wipeAll() {
    if (busy) { toast('Сначала остановите ответ'); return; }
    if (!(await ask('Удалить все чаты?', 'Все чаты и сообщения вашего аккаунта будут удалены на всех устройствах. Настройки останутся.', 'Удалить всё'))) return;
    try { await api('DELETE', '/api/chats'); } catch (_) { /* ignore */ }
    for (const s of sessions) {
      try { localStorage.removeItem(LS.msgs + s.id); } catch { /* ignore */ }
    }
    try { localStorage.removeItem(LS.sessions); localStorage.removeItem(LS.current); } catch { /* ignore */ }
    const fresh = newSession();
    sessions = [fresh];
    messages = { [fresh.id]: [] };
    currentId = fresh.id;
    saveSessions();
    renderSessions();
    updateTitle();
    renderMessages({ force: true });
    els.settingsDialog.close();
    toast('Все чаты удалены');
  }

  // ---------- events ----------

  // Контекстное меню на «пустой» области чата. Композер намеренно НЕ тронут:
  // на iOS его поле должно получать системное меню выделения/вставки без помех.
  attachMenu(els.messages, (x, y) => showBlankMenu(x, y), '.msg');

  els.newChatBtn.addEventListener('click', createChat);
  els.menuBtn.addEventListener('click', openNav);
  els.scrim.addEventListener('click', closeNav);
  els.searchInput.addEventListener('input', renderSessions);
  els.searchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { els.searchInput.value = ''; renderSessions(); els.searchInput.blur(); }
  });

  els.renameBtn.addEventListener('click', startRename);
  els.chatTitle.addEventListener('click', () => { if (currentSession()) startRename(); });
  attachMenu(els.chatTitle, (x, y) => { if (currentId) showChatMenu(x, y, currentId); });
  els.chatTitle.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); finishRename(true); els.chatTitle.blur(); }
    if (e.key === 'Escape') { e.preventDefault(); finishRename(false); els.chatTitle.blur(); }
  });
  els.chatTitle.addEventListener('blur', () => finishRename(true));

  els.exportBtn.addEventListener('click', exportCurrent);
  els.clearBtn.addEventListener('click', clearCurrent);
  els.deleteBtn.addEventListener('click', deleteCurrent);
  els.modelChip.addEventListener('click', () => openDrawer('status'));
  els.drawerBtn.addEventListener('click', () => openDrawer('facts'));
  els.drawerClose.addEventListener('click', closeDrawer);
  els.drawerScrim.addEventListener('click', closeDrawer);

  document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => selectTab(t.dataset.tab)));
  els.factsReload.addEventListener('click', loadFacts);
  els.searchForm.addEventListener('submit', runSearch);
  for (const node of [els.searchThought, els.searchArchived, els.searchK]) {
    if (node) node.addEventListener('change', () => { if (lastSearch && drawerTab === 'search') runSearch(); });
  }
  els.ingestBtn.addEventListener('click', runIngest);
  els.ingestText.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); runIngest(); }
  });
  els.statusReload.addEventListener('click', refreshStatus);
  els.consolidateBtn.addEventListener('click', consolidate);

  els.selfdevReload.addEventListener('click', loadSelfdev);
  els.consensusBtn.addEventListener('click', runConsensus);
  els.consensusQuestion.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') { e.preventDefault(); runConsensus(); }
  });

  els.graphReload.addEventListener('click', loadGraph);
  if (els.graphThinkForm) {
    els.graphThinkForm.addEventListener('submit', (e) => {
      e.preventDefault();
      runGraphThink();
    });
  }
  if (els.graphSpeakBtn) els.graphSpeakBtn.addEventListener('click', runGraphSpeak);
  if (els.chainStartBtn) els.chainStartBtn.addEventListener('click', () => runChain('start'));
  if (els.chainNextBtn) els.chainNextBtn.addEventListener('click', () => runChain('next'));
  if (els.chainReply) els.chainReply.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); runChain('next'); }
  });
  if (els.graphRelayout) els.graphRelayout.addEventListener('click', relayoutGraph);
  els.graphZoomIn.addEventListener('click', () => zoomAt(graph.W / 2, graph.H / 2, 1.2));
  els.graphZoomOut.addEventListener('click', () => zoomAt(graph.W / 2, graph.H / 2, 1 / 1.2));
  els.graphZoomReset.addEventListener('click', resetView);
  function setFullscreen(on) {
    if (on === graph.fullscreen) return;
    graph.fullscreen = on;
    if (on) {
      graph.stageHome = { parent: els.graphStage.parentNode, next: els.graphStage.nextSibling };
      document.body.appendChild(els.graphStage);   // вне drawer: backdrop-filter ломает position:fixed
    } else if (graph.stageHome) {
      const { parent, next } = graph.stageHome;
      if (next && next.parentNode === parent) parent.insertBefore(els.graphStage, next);
      else parent.appendChild(els.graphStage);
      graph.stageHome = null;
    }
    els.graphStage.classList.toggle('fullscreen', on);
    els.graphFullscreen.textContent = on ? '↙' : '⛶';
    els.graphFullscreen.title = on ? 'Выйти из полноэкранного режима' : 'На весь экран';
    resizeGraph();
  }
  els.graphFullscreen.addEventListener('click', () => setFullscreen(!graph.fullscreen));
  document.addEventListener('keydown', (ev) => {
    if (ev.key === 'Escape' && graph.fullscreen) {
      ev.preventDefault();
      ev.stopImmediatePropagation();   // не закрываем панель вместе с полноэкранным режимом
      setFullscreen(false);
    }
  });

  function pointerScreen(ev) {
    const r = els.graphCanvas.getBoundingClientRect();
    return { x: ev.clientX - r.left, y: ev.clientY - r.top };
  }
  function clearPress() {
    if (graph.press && graph.press.timer) clearTimeout(graph.press.timer);
    graph.press = null;
  }
  function beginPinch() {
    const pts = [...graph.pointers.values()];
    if (pts.length < 2) return;
    const [a, b] = pts;
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    graph.pinch = {
      dist: Math.hypot(dx, dy) || 1,
      mid: { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 },
      view: { ...graph.view },
    };
    clearPress();
    graph.nodeDrag = null;
    graph.drag = null;
  }

  els.graphCanvas.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 && ev.pointerType !== 'touch') return;
    if (ev.button !== 0) return;
    ev.preventDefault();
    els.graphCanvas.setPointerCapture(ev.pointerId);
    const s = pointerScreen(ev);
    graph.pointers.set(ev.pointerId, s);
    if (graph.pointers.size >= 2) {
      beginPinch();
      return;
    }
    const p = canvasPoint(ev);
    const node = nodeAt(p.x, p.y);
    if (node) {
      clearPress();
      graph.press = { pointerId: ev.pointerId, node, sx: s.x, sy: s.y, t0: performance.now(), moved: false, longFired: false, multi: ev.ctrlKey || ev.metaKey };
      graph.press.timer = setTimeout(() => {
        if (!graph.press || graph.press.moved || graph.press.pointerId !== ev.pointerId) return;
        graph.press.longFired = true;
        if (!graph.selectedIds.has(graph.press.node.id)) setSelectedNodes([graph.press.node], graph.press.node);
        const at = nodeScreenPoint(graph.press.node);
        showNodeMenu(at.x, at.y, graph.press.node);
      }, LONG_PRESS_MS);
      els.graphCanvas.style.cursor = 'grabbing';
    } else {
      clearPress();
      if (!ev.shiftKey) clearSelection();
      graph.drag = { pointerId: ev.pointerId, sx: s.x, sy: s.y, ox: graph.view.ox, oy: graph.view.oy };
      els.graphCanvas.style.cursor = 'grabbing';
    }
  });

  els.graphCanvas.addEventListener('pointermove', (ev) => {
    if (!graph.pointers.has(ev.pointerId)) {
      const p = canvasPoint(ev);
      const n = nodeAt(p.x, p.y);
      if (n !== graph.hover) { graph.hover = n; draw(); }
      els.graphCanvas.style.cursor = n ? 'grab' : 'default';
      return;
    }
    const s = pointerScreen(ev);
    graph.pointers.set(ev.pointerId, s);

    if (graph.pinch && graph.pointers.size >= 2) {
      const pts = [...graph.pointers.values()];
      const [a, b] = pts;
      const dist = Math.hypot(b.x - a.x, b.y - a.y) || 1;
      const mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
      const base = graph.pinch.view;
      const factor = dist / graph.pinch.dist;
      const scale = Math.max(0.35, Math.min(4, base.scale * factor));
      const wx = (graph.pinch.mid.x - base.ox) / base.scale;
      const wy = (graph.pinch.mid.y - base.oy) / base.scale;
      graph.view.scale = scale;
      graph.view.ox = mid.x - wx * scale;
      graph.view.oy = mid.y - wy * scale;
      kick();
      return;
    }

    if (graph.drag && graph.drag.pointerId === ev.pointerId) {
      graph.view.ox = graph.drag.ox + (s.x - graph.drag.sx);
      graph.view.oy = graph.drag.oy + (s.y - graph.drag.sy);
      kick();
      return;
    }

    const p = canvasPoint(ev);
    if (graph.nodeDrag && graph.nodeDrag.pointerId === ev.pointerId) {
      const d = graph.nodeDrag;
      d.node.x = p.x - d.offX;
      d.node.y = p.y - d.offY;
      d.node.vx = 0; d.node.vy = 0;
      d.node.fixed = true;
      kick();
      return;
    }

    const n = nodeAt(p.x, p.y);
    if (graph.press && graph.press.pointerId === ev.pointerId && !graph.press.moved &&
        Math.hypot(s.x - graph.press.sx, s.y - graph.press.sy) > 6) {
      graph.press.moved = true;
      clearTimeout(graph.press.timer);
      if (graph.press.multi) {
        if (!graph.selectedIds.has(graph.press.node.id)) toggleNodeSelection(graph.press.node);
      } else if (!graph.selectedIds.has(graph.press.node.id)) {
        setSelectedNodes([graph.press.node], graph.press.node);
      }
      graph.nodeDrag = { pointerId: ev.pointerId, node: graph.press.node, offX: p.x - graph.press.node.x, offY: p.y - graph.press.node.y };
      els.graphCanvas.style.cursor = 'grabbing';
    }
    if (n !== graph.hover) {
      graph.hover = n;
      if (!graph.nodeDrag && !graph.drag) els.graphCanvas.style.cursor = n ? 'grab' : 'default';
      draw();
    }
  });

  function endPointer(ev) {
    const id = ev && ev.pointerId;
    if (id != null) graph.pointers.delete(id);
    if (graph.pinch) {
      if (graph.pointers.size < 2) {
        graph.pinch = null;
        const rem = [...graph.pointers.entries()][0];
        if (rem) {
          const [pid, s] = rem;
          graph.drag = { pointerId: pid, sx: s.x, sy: s.y, ox: graph.view.ox, oy: graph.view.oy };
        }
      }
    }
    if (graph.press && (id == null || graph.press.pointerId === id)) {
      const press = graph.press;
      clearPress();
      if (!press.moved && !press.longFired) {
        if (press.multi) toggleNodeSelection(press.node);
        else selectNode(graph.selected === press.node && graph.selectedIds.size === 1 ? null : press.node);
      }
    }
    if (graph.nodeDrag && (id == null || graph.nodeDrag.pointerId === id)) {
      graph.nodeDrag.node.vx = 0;
      graph.nodeDrag.node.vy = 0;
      graph.nodeDrag = null;
      graph.temp = Math.max(graph.temp, 0.12);
    }
    if (graph.drag && (id == null || graph.drag.pointerId === id)) {
      graph.drag = null;
    }
    if (!graph.pointers.size) {
      clearPress();
      graph.nodeDrag = null;
      graph.drag = null;
      graph.pinch = null;
    }
    els.graphCanvas.style.cursor = graph.hover ? 'grab' : 'default';
    draw();
    kick();
  }

  els.graphCanvas.addEventListener('pointerup', endPointer);
  els.graphCanvas.addEventListener('pointercancel', endPointer);
  els.graphCanvas.addEventListener('pointerleave', (ev) => {
    if (graph.pointers.has(ev.pointerId)) return;
    if (!graph.nodeDrag && !graph.drag && !graph.pinch) { graph.hover = null; draw(); }
  });
  els.graphCanvas.addEventListener('contextmenu', (ev) => {
    ev.preventDefault();
    const p = canvasPoint(ev);
    const n = nodeAt(p.x, p.y);
    if (n) {
      if (!graph.selectedIds.has(n.id)) setSelectedNodes([n], n);
      showNodeMenu(ev.clientX, ev.clientY, n);
    } else {
      showBlankMenu(ev.clientX, ev.clientY);
    }
  });
  els.graphCanvas.addEventListener('wheel', (ev) => {
    ev.preventDefault();
    const s = screenPoint(ev);
    const factor = Math.pow(1.0015, -ev.deltaY);
    zoomAt(s.x, s.y, Math.max(0.8, Math.min(1.25, factor)));
  }, { passive: false });
  window.addEventListener('resize', () => { if (graphVisible()) resizeGraph(); });
  // Факты появляются фоном (очередь индексации) — карта обновляется сама, пока открыта.
  setInterval(() => {
    if (graphVisible() && els.graphLive.checked && !busy) loadGraph();
  }, 4000);

  // ---------- голосовой ввод: долгое нажатие на кнопку отправки ----------
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  let voiceRec = null, voiceTimer = null, voiceStarted = false, suppressSend = false;

  function voiceCleanup() {
    clearTimeout(voiceTimer);
    voiceTimer = null;
    if (els.composer) els.composer.classList.remove('recording');
    els.sendBtn.classList.remove('recording');
    els.input.placeholder = 'Напишите сообщение…';
    updateComposer();
  }
  function stopVoice() {
    if (voiceRec) {
      const r = voiceRec;
      voiceRec = null;
      r.onresult = null;
      r.onerror = null;
      try { r.stop(); } catch (_) { /* уже остановлено */ }
    }
    voiceCleanup();
    els.input.focus();
  }
  function startVoice() {
    if (!SpeechRec || busy || voiceRec) return;
    const base = els.input.value ? els.input.value.replace(/\s*$/, ' ') : '';
    let finalText = '';
    voiceRec = new SpeechRec();
    voiceRec.lang = 'ru-RU';
    voiceRec.continuous = true;
    voiceRec.interimResults = true;
    voiceRec.onresult = (ev) => {
      let interim = '';
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const r = ev.results[i];
        if (r.isFinal) finalText += r[0].transcript;
        else interim += r[0].transcript;
      }
      els.input.value = base + finalText + interim;
      autoSize();
      updateCounter();
    };
    voiceRec.onerror = (ev) => {
      if (ev.error === 'aborted' || ev.error === 'no-speech') return;
      const old = els.input.placeholder;
      els.input.placeholder = 'Микрофон недоступен (' + ev.error + ')';
      setTimeout(() => { if (!voiceRec) els.input.placeholder = old; }, 2500);
    };
    voiceRec.onend = () => { voiceRec = null; voiceCleanup(); };
    els.sendBtn.classList.add('recording');
    if (els.composer) els.composer.classList.add('recording');
    els.input.placeholder = 'Говорите…';
    els.sendBtn.innerHTML = ICON_MIC;
    try { voiceRec.start(); } catch (_) { voiceRec = null; voiceCleanup(); }
  }

  els.sendBtn.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    if (!SpeechRec || busy || voiceRec) return;
    voiceStarted = false;
    clearTimeout(voiceTimer);
    voiceTimer = setTimeout(() => {
      voiceTimer = null;
      voiceStarted = true;
      suppressSend = true;
      startVoice();
      if (navigator.vibrate) navigator.vibrate(15);
    }, 450);
  });
  for (const type of ['pointerup', 'pointercancel', 'pointerleave']) {
    els.sendBtn.addEventListener(type, () => {
      clearTimeout(voiceTimer);
      voiceTimer = null;
      if (voiceStarted) { voiceStarted = false; stopVoice(); }
    });
  }
  els.sendBtn.addEventListener('click', (e) => {
    if (suppressSend) { suppressSend = false; e.preventDefault(); e.stopPropagation(); return; }
    if (busy) stopGeneration(); else send();
  });

  // ---------- голосовой режим: слушаю → думаю → говорю ----------
  // Серверный STT (MediaRecorder + VAD) используется, если /api/stt/status доступен;
  // иначе остаётся браузерное распознавание. Озвучка ответа идёт через общий TTS-очередь.
  const voiceMode = { on: false, state: 'idle', media: null, recorder: null, chunks: [],
    vad: null, vadCtx: null, raf: 0, lastVoice: 0, rec: null,
    finalText: '', interimText: '', sttServer: false, uploading: false,
    countdown: null, sendTimer: null, noiseFloor: 0,
    level: 0, loudFrames: 0, cooldownUntil: 0, bargeSince: 0, speechStartedAt: 0,
    duckHoldUntil: 0, duckLevel: 1, analyserOnly: false, micStarting: null,
    restartDelay: 250, decodeCtx: null, vadBuf: null, vadLevelAt: 0, pending: false,
    turnId: 0, pendingTurns: [], sttAbort: null, speechEndedAt: 0,
    uploadingTurn: -1 };
  let wakeLock = null;

  async function keepAwake() {
    // iOS не поддерживает Wake Lock: там экран не удержать, это просто no-op.
    if (wakeLock || !('wakeLock' in navigator)) return;
    try { wakeLock = await navigator.wakeLock.request('screen'); }
    catch (_) { wakeLock = null; }
  }

  function releaseWake() {
    if (wakeLock) { wakeLock.release().catch(() => {}); wakeLock = null; }
  }

  function voiceSetState(state, label) {
    voiceMode.state = state;
    if (els.voiceState) {
      els.voiceState.hidden = !voiceMode.on;
      els.voiceState.dataset.state = state;
      els.voiceState.textContent = label || '';
    }
    if (els.voiceMeter) els.voiceMeter.hidden = !voiceMode.on;
    if (els.voiceModeBtn) {
      els.voiceModeBtn.classList.toggle('on', voiceMode.on);
      els.voiceModeBtn.setAttribute('aria-pressed', voiceMode.on ? 'true' : 'false');
    }
  }

  // Отсчёт перед отправкой: пользователь видит, сколько осталось, и может отменить.
  function voiceStartCountdown(wait, getText) {
    voiceCancelCountdown();
    if (!voiceMode.speechEndedAt) voiceMode.speechEndedAt = performance.now();   // browser fallback approximation
    const until = Date.now() + wait;
    const paint = () => {
      const left = Math.max(0, until - Date.now());
      voiceSetState('pending', 'Отправлю через ' + (left / 1000).toFixed(1) + ' с…');
    };
    paint();
    if (els.voiceCancelBtn) els.voiceCancelBtn.hidden = false;
    voiceMode.countdown = setInterval(paint, 200);
    voiceMode.sendTimer = setTimeout(() => {
      const text = String(getText() || '').trim();
      voiceCancelCountdown();
      if (text) voiceSend(text);
      else voiceSetState('listening', 'Слушаю…');
    }, wait);
  }

  function voiceCancelCountdown() {
    clearInterval(voiceMode.countdown);
    clearTimeout(voiceMode.sendTimer);
    voiceMode.countdown = null;
    voiceMode.sendTimer = null;
    if (els.voiceCancelBtn) els.voiceCancelBtn.hidden = true;
  }

  function voiceStop() {
    voiceMode.on = false;
    voiceMode.turnId += 1;                // поздние STT/TTS результаты предыдущего turn отбрасываются
    voiceMode.pendingTurns = [];
    voiceMode.uploading = false;
    voiceMode.uploadingTurn = -1;
    releaseWake();
    voiceCancelCountdown();
    if (voiceMode.sttAbort) {
      try { voiceMode.sttAbort.abort(); } catch (_) { /* уже отменено */ }
      voiceMode.sttAbort = null;
    }
    if (els.voiceMeter) els.voiceMeter.firstElementChild.style.width = '0%';
    if (voiceMode.rec) {
      const r = voiceMode.rec;
      voiceMode.rec = null;
      r.onresult = null; r.onend = null; r.onerror = null;
      try { r.stop(); } catch (_) { /* уже остановлено */ }
    }
    if (voiceMode.raf) cancelAnimationFrame(voiceMode.raf);
    voiceMode.raf = 0;
    if (voiceMode.recorder) {
      const recorder = voiceMode.recorder;
      voiceMode.recorder = null;
      recorder.ondataavailable = null;
      recorder.onstop = null;              // stop() не должен запускать voiceUpload после выключения
      if (recorder.state !== 'inactive') {
        try { recorder.stop(); } catch (_) { /* уже остановлен */ }
      }
    }
    if (voiceMode.media) {
      voiceMode.media.getTracks().forEach((t) => t.stop());
      voiceMode.media = null;
    }
    if (voiceMode.vadCtx) { voiceMode.vadCtx.close().catch(() => {}); voiceMode.vadCtx = null; }
    voiceMode.vad = null;
    voiceMode.vadBuf = null;
    voiceMode.micStarting = null;
    voiceMode.chunks = [];
    voiceMode.finalText = '';
    voiceMode.interimText = '';
    voiceMode.level = 0;
    voiceMode.loudFrames = 0;
    voiceMode.cooldownUntil = 0;
    voiceMode.bargeSince = 0;
    voiceMode.speechEndedAt = 0;
    voiceMode.analyserOnly = false;
    voiceMode.restartDelay = 250;
    voiceDuck(1);
    els.input.value = '';
    autoSize();
    updateCounter();
    els.input.placeholder = 'Напишите сообщение…';
    els.composer.classList.remove('recording');
    stopSpeech();
    voiceSetState('idle', '');
  }

  async function voiceToggle() {
    if (voiceMode.on) { voiceStop(); return; }
    if (voiceMode.pending) return;
    voiceMode.pending = true;
    try {
      const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
      const source = settings.voiceSttSource || 'auto';
      let sttServer = false;
      try {
        // warm=1: сервер начнёт грузить модель STT, пока браузер просит микрофон.
        const st = await api('GET', '/api/stt/status' + (source === 'browser' ? '' : '?warm=1'));
        sttServer = !!(st && st.available);
      } catch (_) { sttServer = false; }
      if (source === 'server' && !sttServer) {
        toast('Серверный STT не установлен: pip install -r requirements-stt.txt');
        return;
      }
      const useServer = sttServer && source !== 'browser';
      if (!useServer && !Speech) {
        toast('Голосовой режим недоступен: нет серверного STT и браузерного распознавания');
        return;
      }
      voiceMode.on = true;
      voiceMode.turnId += 1;
      voiceMode.pendingTurns = [];
      voiceMode.sttServer = useServer;
      voiceMode.analyserOnly = !useServer;
      voiceMode.finalText = '';
      voiceMode.interimText = '';
      unlockAudio();                         // жест пользователя: разрешаем звук заранее
      loadTtsStatus(false, true);            // прогреваем TTS, пока идёт калибровка микрофона
      keepAwake();
      els.composer.classList.add('recording');
      voiceSetState('listening', 'Слушаю…');
      els.input.placeholder = 'Говорите…';
      if (useServer) voiceStartServer();
      else {
        voiceStartBrowser();
        if (stage.on) voiceMicStart(true);
      }
    } finally {
      voiceMode.pending = false;
    }
  }

  function voiceResume() {
    if (!voiceMode.on || ttsBusy()) return;
    if (voiceMode.sttServer) voiceStartServer();
    else voiceStartBrowser();
  }

  // ----- браузерное распознавание (fallback) -----

  function voiceStartBrowser() {
    const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
    if (!Speech || voiceMode.rec || !voiceMode.on) return;
    const rec = new Speech();
    rec.lang = settings.voiceLang === 'en' ? 'en-US' : 'ru-RU';
    rec.continuous = true;
    rec.interimResults = true;
    rec.onresult = (ev) => {
      voiceMode.restartDelay = 250;
      let interim = '';
      for (let i = ev.resultIndex; i < ev.results.length; i++) {
        const r = ev.results[i];
        if (r.isFinal) voiceMode.finalText += r[0].transcript;
        else interim += r[0].transcript;
      }
      voiceMode.interimText = interim;
      voiceSetState('recording', 'Записываю…');
      els.input.value = (voiceMode.finalText + interim).trim();
      voiceHeard();
      // Адаптивная пауза: interim значит «фраза ещё не решена» — ждём с запасом;
      // финальный результат с точкой/вопросом можно отправлять быстрее.
      const base = Math.max(800, Number(settings.voicePauseMs) || 2000);
      const tail = (voiceMode.finalText + interim).trim();
      const last = ev.results[ev.results.length - 1];
      const ended = !!(last && last.isFinal) && /[.!?…]$/.test(tail);
      const wait = ended ? Math.max(900, Math.round(base * 0.6))
        : Math.round(base * (last && last.isFinal ? 1 : 1.4));
      voiceStartCountdown(wait, () => {
        const text = (voiceMode.finalText + voiceMode.interimText).trim();
        voiceMode.finalText = '';
        voiceMode.interimText = '';
        els.input.value = '';
        return text;
      });
    };
    rec.onerror = (ev) => {
      if (ev.error === 'not-allowed' || ev.error === 'service-not-allowed') {
        toast('Нет доступа к микрофону');
        voiceStop();
      } else if (ev.error === 'audio-capture') {
        toast('Микрофон недоступен');
        voiceStop();
      }
    };
    rec.onend = () => {
      if (voiceMode.rec === rec) voiceMode.rec = null;
      // Браузерное распознавание завершается само после паузы. Перезапускаем
      // с нарастающей паузой, чтобы ошибка сети не превратилась в busy-loop.
      if (voiceMode.on && !busy) {
        const delay = Math.max(250, voiceMode.restartDelay || 250);
        voiceMode.restartDelay = Math.min(3000, Math.round(delay * 1.6));
        setTimeout(() => { if (voiceMode.on && !voiceMode.rec) voiceResume(); }, delay);
      }
    };
    voiceMode.rec = rec;
    try { rec.start(); } catch (_) { voiceMode.rec = null; }
  }

  function voiceSend(text) {
    if (!voiceMode.on) return;
    const value = String(text || '').trim();
    if (!value) { voiceSetState('listening', 'Слушаю…'); return; }
    voiceMode.finalText = '';
    voiceMode.interimText = '';
    if (voiceMode.rec) {
      const r = voiceMode.rec;
      voiceMode.rec = null;
      r.onend = null;
      try { r.stop(); } catch (_) { /* уже остановлено */ }
    }
    els.input.value = '';
    autoSize();
    updateCounter();
    if (busy) {                               // follow-up не отменяется и не перезаписывается молча
      const pending = voiceMode.pendingTurns;
      if (pending.length >= 3) {
        voiceSetState('thinking', 'Очередь заполнена · максимум 3');
        return;
      }
      if (pending[pending.length - 1] !== value) pending.push(value);
      if (els.voiceCancelBtn) els.voiceCancelBtn.hidden = false;
      voiceSetState('thinking', `В очереди: ${pending.length}`);
      return;
    }
    // `speech_end` server STT берётся из recorder; browser fallback приблизительно.
    voiceTimingStart(voiceMode.speechEndedAt || undefined);
    voiceMode.speechEndedAt = 0;
    voiceTimingMark('stt_done');
    voiceTimingMark('submitted');
    send(value);
  }

  function flushVoicePending() {
    if (!voiceMode.on || busy || ttsBusy()) return false;
    const pending = voiceMode.pendingTurns;
    if (!pending.length) return false;
    const next = pending.shift();
    voiceSetState('listening', 'Слушаю…');
    voiceSend(next);                         // полный путь: новый timing + send
    return true;
  }

  function voiceScheduleResume() {
    if (!voiceMode.on) return;
    setTimeout(() => {
      if (!voiceMode.on || busy || ttsBusy()) return;
      if (!flushVoicePending()) voiceResume();
    }, 500);
  }

  // ----- серверный STT: MediaRecorder + VAD -----

  // Микрофон и анализатор уровня общие для обоих путей распознавания:
  // серверному STT нужен MediaRecorder, браузерному — только живой уровень
  // для сцены и индикатора (silent=true не показывает ошибку и не выключает режим).
  function voiceMicStart(silent) {
    if (voiceMode.vad) return Promise.resolve(true);
    if (voiceMode.micStarting) return voiceMode.micStarting;
    const p = (async () => {
      try {
        voiceMode.media = await navigator.mediaDevices.getUserMedia({
          audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
      } catch (_) {
        if (!silent) {
          toast('Нет доступа к микрофону');
          voiceStop();
        }
        return false;
      }
      // Режим успели выключить, пока браузер спрашивал разрешение.
      if (!voiceMode.on) {
        voiceMode.media.getTracks().forEach((t) => t.stop());
        voiceMode.media = null;
        return false;
      }
      try {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        const ctx = new Ctx();
        voiceMode.vadCtx = ctx;
        const src = ctx.createMediaStreamSource(voiceMode.media);
        const an = ctx.createAnalyser();
        an.fftSize = 1024;
        an.smoothingTimeConstant = 0.6;
        src.connect(an);
        voiceMode.vad = an;
        voiceMode.vadBuf = new Uint8Array(an.fftSize);
        if (voiceMode.on) voiceSetState('listening', 'Калибрую микрофон…');
        await voiceCalibrate(an);              // порог VAD подстраивается под фон комнаты
        if (!voiceMode.on) return false;
        // В браузерном распознавании анализатор нужен только для уровня сцены,
        // но цикл всё равно запускаем: он же обновляет индикатор и перебивание.
        if (!voiceMode.raf) voiceVadLoop();
        return true;
      } catch (_) {
        if (voiceMode.media) {
          voiceMode.media.getTracks().forEach((t) => t.stop());
          voiceMode.media = null;
        }
        if (!silent) {
          toast('Не удалось включить микрофон');
          voiceStop();
        }
        return false;
      }
    })();
    voiceMode.micStarting = p;
    p.finally(() => {
      if (voiceMode.micStarting === p) voiceMode.micStarting = null;
    }).catch(() => { /* ошибка уже обработана выше */ });
    return p;
  }

  async function voiceStartServer() {
    if (!voiceMode.on || voiceMode.recorder) return;
    voiceMode.analyserOnly = false;
    if (!(await voiceMicStart(false)) || !voiceMode.on) return;
    voiceMode.chunks = [];
    voiceSetState('listening', 'Слушаю…');
    const preferred = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'];
    let mime = '';
    try {
      mime = preferred.find((m) => window.MediaRecorder && MediaRecorder.isTypeSupported &&
        MediaRecorder.isTypeSupported(m)) || '';
    } catch (_) { mime = ''; }
    const rec = mime
      ? new MediaRecorder(voiceMode.media, { mimeType: mime, audioBitsPerSecond: 48000 })
      : new MediaRecorder(voiceMode.media);
    rec.ondataavailable = (e) => { if (e.data && e.data.size) voiceMode.chunks.push(e.data); };
    rec.onstop = () => { voiceUpload().finally(() => { if (voiceMode.on) setTimeout(voiceArm, 300); }); };
    voiceMode.recorder = rec;
    voiceMode.lastVoice = 0;
    if (!voiceMode.raf) voiceVadLoop();
    voiceSetState('listening', 'Слушаю…');
  }

  function voiceArm() {
    if (voiceMode.on && voiceMode.recorder) voiceSetState('listening', 'Слушаю…');
  }

  async function voiceCalibrate(an) {
    // 0,7 с тишины в начале: медиана RMS становится оценкой шума комнаты.
    // Ограничение по времени спасает, если вкладка ушла в фон и rAF замер.
    const buf = new Uint8Array(an.fftSize);
    const levels = [];
    const end = performance.now() + 700;
    await new Promise((resolve) => {
      let done = false;
      const finish = () => { if (!done) { done = true; resolve(); } };
      const timer = setTimeout(finish, 1100);
      const tick = () => {
        if (done) return;
        an.getByteTimeDomainData(buf);
        let sum = 0;
        for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
        levels.push(Math.sqrt(sum / buf.length));
        if (performance.now() < end) requestAnimationFrame(tick);
        else { clearTimeout(timer); finish(); }
      };
      tick();
    });
    levels.sort((a, b) => a - b);
    voiceMode.noiseFloor = levels[Math.floor(levels.length / 2)] || 0;
  }

  // Приглушение озвучки: пока пользователь говорит поверх ответа, своя речь
  // играет тише — её слышно, но микрофон не глушит разговор.
  function voiceDuck(volume) {
    const v = Math.max(0, Math.min(1, Number(volume)));
    voiceMode.duckLevel = v;
    if (!ttsAudio) return;
    if (Math.abs((ttsAudio.volume ?? 1) - v) < 0.01) return;
    ttsAudio.volume = v;
  }

  function voiceVadLoop() {
    if (!voiceMode.on || !voiceMode.vad) return;
    if (!voiceMode.vadBuf || voiceMode.vadBuf.length !== voiceMode.vad.fftSize) {
      voiceMode.vadBuf = new Uint8Array(voiceMode.vad.fftSize);
    }
    const buf = voiceMode.vadBuf;
    voiceMode.vad.getByteTimeDomainData(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) { const v = (buf[i] - 128) / 128; sum += v * v; }
    const rms = Math.sqrt(sum / buf.length);
    voiceMode.level = rms;
    const now = performance.now();
    // Индикатор в композере не нужно обновлять чаще 20 раз в секунду:
    // каждый setProperty — пересчёт стилей, а на глаз разницы нет.
    if (els.voiceMeter && now - voiceMode.vadLevelAt > 50) {
      voiceMode.vadLevelAt = now;
      els.voiceMeter.firstElementChild.style.width = Math.min(100, Math.round(rms * 500)) + '%';
    }
    const rec = voiceMode.recorder;
    const configured = Number(settings.voiceVadThreshold) || 0.02;
    // Калибровка не опускает ручной порог, но поднимает его над шумом комнаты.
    const base = Math.max(configured, Math.min(0.15, voiceMode.noiseFloor * 2.5));
    const speaking = ttsBusy();
    // Пока говорим сами, микрофон нужен только для перебивания: порог выше,
    // иначе собственный голос из динамиков обрывает ответ.
    const threshold = speaking ? base * 1.9 + 0.012 : base;
    const pauseMs = Math.max(600, Math.min(5000, Number(settings.voicePauseMs) || 2000));
    const loud = rms > threshold;
    voiceMode.loudFrames = loud ? voiceMode.loudFrames + 1 : 0;
    if (loud) {
      if (speaking) {
        // Эхо озвучки ловится микрофоном как «голос». Поэтому: сначала
        // приглушаем, и обрываем ответ только если речь остаётся громкой
        // заметное время уже на тихой озвучке.
        const since = now - (voiceMode.speechStartedAt || 0);
        if (since > 500) {
          voiceDuck(0.15);
          voiceMode.duckHoldUntil = now + 800;   // не «качать» громкость каждый кадр
          if (!voiceMode.bargeSince) voiceMode.bargeSince = now;
          const mode = settings.voiceBargeInMode || 'cut';
          if (mode !== 'duck' && now - voiceMode.bargeSince > 1500 &&
              now >= voiceMode.cooldownUntil) voiceHeard();
        }
      } else {
        voiceMode.bargeSince = 0;
        voiceMode.lastVoice = now;
        if (rec && rec.state === 'inactive' && !voiceMode.uploading &&
            now >= voiceMode.cooldownUntil) {
          try {
            rec.start();
            voiceMode.speechEndedAt = 0;
            voiceSetState('recording', 'Записываю…');
          } catch (_) { /* уже стартовал */ }
        }
      }
    } else {
      if (speaking) {
        voiceMode.bargeSince = 0;
        if (now > (voiceMode.duckHoldUntil || 0)) voiceDuck(1);
      }
      if (rec && rec.state === 'recording' && voiceMode.lastVoice &&
                 now - voiceMode.lastVoice > pauseMs) {
        voiceMode.lastVoice = 0;
        voiceMode.speechEndedAt = performance.now();
        try { rec.stop(); } catch (_) { /* уже остановлен */ }
      }
    }
    voiceMode.raf = requestAnimationFrame(voiceVadLoop);
  }

  async function voiceUpload() {
    if (!voiceMode.on || voiceMode.uploading) return;
    // Timing starts in voiceSend, after STT; server STT preserves actual speech_end timestamp.
    const turn = voiceMode.turnId || 0;
    const chunks = voiceMode.chunks;
    voiceMode.chunks = [];
    const mime = (voiceMode.recorder && voiceMode.recorder.mimeType) || 'audio/webm';
    const blob = new Blob(chunks, { type: mime });
    if (blob.size < 2000) {
      if (voiceMode.on && turn === voiceMode.turnId) voiceSetState('listening', 'Слушаю…');
      return;
    }
    voiceMode.uploading = true;
    voiceMode.uploadingTurn = turn;
    voiceSetState('transcribing', 'Распознаю…');
    const controller = new AbortController();
    voiceMode.sttAbort = controller;
    try {
      const wav = await blobToWav16k(blob);
      if (!voiceMode.on || turn !== voiceMode.turnId) return;
      const out = await api('POST', '/api/stt', {
        audio: abToBase64(wav), lang: settings.voiceLang || 'ru',
      }, controller.signal);
      if (!voiceMode.on || turn !== voiceMode.turnId) return;   // отключение/новый turn побеждает поздний STT
      const text = String((out && out.text) || '').trim();
      if (!text) { voiceSetState('listening', 'Слушаю…'); return; }
      els.input.value = text;
      // Короткое окно на отмену: распознавание могло ошибиться.
      voiceStartCountdown(600, () => { els.input.value = ''; return text; });
    } catch (err) {
      if (!voiceMode.on || turn !== voiceMode.turnId || (err && err.name === 'AbortError')) return;
      toast('Не удалось распознать: ' + ((err && err.message) || err));
      voiceSetState('listening', 'Слушаю…');
    } finally {
      if (voiceMode.sttAbort === controller) voiceMode.sttAbort = null;
      if (voiceMode.uploadingTurn === turn) {
        voiceMode.uploading = false;
        voiceMode.uploadingTurn = -1;
      }
    }
  }

  async function blobToWav16k(blob) {
    const buf = await blob.arrayBuffer();
    const Ctx = window.AudioContext || window.webkitAudioContext;
    // Один контекст на сессию: создание AudioContext на каждую фразу —
    // дорого и упирается в лимит браузера (в Chrome их не больше шести).
    if (!voiceMode.decodeCtx) voiceMode.decodeCtx = new Ctx();
    const ctx = voiceMode.decodeCtx;
    const audio = await ctx.decodeAudioData(buf.slice(0));
    let data = audio.getChannelData(0);
    if (audio.numberOfChannels > 1) {
      // Stereo/multichannel → mono без потери левого/правого канала.
      const mono = new Float32Array(audio.length);
      const channels = audio.numberOfChannels;
      for (let ch = 0; ch < channels; ch++) {
        const src = audio.getChannelData(ch);
        for (let i = 0; i < src.length; i++) mono[i] += src[i] / channels;
      }
      data = mono;
    }
    // Обрезаем тишину по краям: VAD захватывает паузу до 2–3 секунд, а whisper
    // тратит на неё время. Небольшой запас сохраняет начало и конец фразы.
    let peak = 0;
    for (let i = 0; i < data.length; i += 8) peak = Math.max(peak, Math.abs(data[i]));
    if (peak > 0.006) {
      const thr = Math.max(0.004, peak * 0.04);
      const rate = audio.sampleRate;
      let start = 0;
      let end = data.length;
      while (start < end && Math.abs(data[start]) < thr) start++;
      while (end > start && Math.abs(data[end - 1]) < thr) end--;
      start = Math.max(0, start - Math.round(rate * 0.08));
      end = Math.min(data.length, end + Math.round(rate * 0.12));
      if (end - start > rate * 0.15) data = data.subarray(start, end);
    }
    const target = 16000;
    const ratio = audio.sampleRate / target;
    const len = Math.max(1, Math.floor(data.length / ratio));
    const pcm = new Int16Array(len);
    for (let i = 0; i < len; i++) {
      const v = Math.max(-1, Math.min(1, data[Math.floor(i * ratio)] || 0));
      pcm[i] = v < 0 ? v * 0x8000 : v * 0x7fff;
    }
    const out = new ArrayBuffer(44 + pcm.length * 2);
    const view = new DataView(out);
    const str = (off, s) => { for (let i = 0; i < s.length; i++) view.setUint8(off + i, s.charCodeAt(i)); };
    str(0, 'RIFF'); view.setUint32(4, 36 + pcm.length * 2, true); str(8, 'WAVE');
    str(12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
    view.setUint16(22, 1, true); view.setUint32(24, target, true);
    view.setUint32(28, target * 2, true); view.setUint16(32, 2, true);
    view.setUint16(34, 16, true); str(36, 'data'); view.setUint32(40, pcm.length * 2, true);
    new Int16Array(out, 44).set(pcm);
    return out;
  }

  function abToBase64(buf) {
    const bytes = new Uint8Array(buf);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 0x8000) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    }
    return btoa(bin);
  }

  // ----- общее: прерывание и возврат к слушанию -----

  function voiceHeard() {
    if (settings.voiceBargeIn === false) return;
    if (ttsBusy()) voiceBargeIn();
  }

  function voiceBargeIn() {
    voiceDuck(1);
    voiceMode.loudFrames = 0;
    voiceMode.bargeSince = 0;
    // Не записывать хвост собственной озвучки сразу после её остановки.
    voiceMode.cooldownUntil = performance.now() + 450;
    if ((settings.voiceBargeInMode || 'cut') === 'finish' && ttsBusy()) {
      // Досказать текущую фразу: новые фразы и генерацию закрываем,
      // но уже играющее аудио не обрываем.
      ttsQueue = [];
      ttsDone = true;
    } else {
      stopSpeech();
    }
    if (busy) stopGeneration();
    voiceSetState('listening', 'Слушаю…');
  }

  function voiceSpeak(bot) {
    if (!voiceMode.on || !bot || !bot.text || !bot.text.trim()) return;
    stopSpeech();
    voiceSetState('speaking', 'Говорю…');
    startTts(bot, null, () => {
      if (!voiceMode.on) return;
      if (bot.gen) bot.gen.voice = voiceTimingSummary();
      renderMessages();
      if (!flushVoicePending()) {
        voiceSetState('listening', 'Слушаю…');
        voiceResume();
      }
    });
  }

  if (els.voiceModeBtn) els.voiceModeBtn.addEventListener('click', voiceToggle);
  if (els.voiceCancelBtn) els.voiceCancelBtn.addEventListener('click', () => {
    voiceCancelCountdown();
    voiceMode.pendingTurns = [];       // также убирает follow-up, ожидающие завершения хода
    voiceSetState('listening', 'Слушаю…');
  });
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible' && voiceMode.on) keepAwake();
  });

  // ---------- голосовая сцена: живой граф памяти + голосовой диалог ----------
  // Отдельный полноэкранный режим: фоном анимируется граф сущностей из памяти,
  // в центре ядро, снизу распознанное и ответ. Диалог идёт через обычный чат
  // (те же инструменты и память), но управляется голосом.
  const stage = {
    on: false, raf: 0, ctx: null, W: 0, H: 0, dpr: 1, frame: 0,
    nodes: [], edges: [], byId: {}, edgeById: new Map(), pulses: [],
    lastLoad: 0, loadTimer: 0, loading: false, raw: null,
    bot: null, heard: '', label: '', level: 0, energy: 0,
    wave: null,             // реальная мысль из памяти: шаги активации и путь
    activeEdge: new Map(),   // fact_id → интенсивность 0..1 на этом кадре
    rings: [], sonar: [], lastSonar: 0, thinkToken: 0, resizeTimer: 0,
    // живость сцены: история громкости, частицы глубины, мягкий акцент
    levels: [], levelHead: 0, particles: [], sprites: new Map(),
    hue: 212, cx: 0, cy: 0, coreR: 0, quality: 1, lastFrame: 0, avgFrame: 0,
    lastCssLevel: -1, lastCssEnergy: -1, lastMeter: -1, mode: '',
    reduceMotion: false, lastCaption: '', captionTick: 0,
  };

  function stageNum(v, fallback) {
    const n = Number(v);
    return Number.isFinite(n) ? n : fallback;
  }

  function stageClamp(v, lo, hi) {
    return Math.max(lo, Math.min(hi, v));
  }

  function stageSetState(label, cls) {
    if (els.stageStateLabel) els.stageStateLabel.textContent = label;
    if (els.stageState) els.stageState.dataset.state = cls || '';
    if (els.stageCore) els.stageCore.dataset.state = cls || '';
    if (els.voiceStage) els.voiceStage.dataset.state = cls || '';
  }

  function stageSetReply(text) {
    if (els.stageReply) els.stageReply.textContent = String(text || '');
  }

  function stageSetHeard(text) {
    stage.heard = String(text || '');
    if (els.stageHeard) els.stageHeard.textContent = stage.heard;
  }

  function stageHue(key) {
    let h = 0;
    const s = String(key || '');
    for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
    return 178 + (Math.abs(h) % 122);   // сине-голубой…фиолетовый диапазон
  }

  function stageCenter() {
    // Центр сцены — реальный центр ядра: CSS-позиция ядра меняется на мобильных,
    // а кольца и волна должны оставаться вокруг него, а не вокруг догадки.
    const core = els.stageCore;
    if (core) {
      const r = core.getBoundingClientRect();
      if (r.width > 20 && r.height > 20) {
        return { cx: r.left + r.width / 2, cy: r.top + r.height / 2, r: r.width / 2 };
      }
    }
    return { cx: stage.W / 2, cy: stage.H * 0.45, r: Math.min(stage.W, stage.H) * 0.12 };
  }

  function stageSeedParticles() {
    const count = stage.reduceMotion ? 18 : (stage.W < 700 ? 34 : 64);
    stage.particles = Array.from({ length: count }, () => ({
      x: Math.random(), y: Math.random(),
      z: 0.25 + Math.random() * 0.75,         // глубина: скорость и яркость
      phase: Math.random() * Math.PI * 2,
      drift: 0.00002 + Math.random() * 0.00006,
    }));
  }

  function stageResize() {
    const c = els.stageCanvas;
    if (!c) return;
    // DPR выше 2 не даёт видимой разницы, но заметно нагружает canvas.
    stage.dpr = Math.min(2, window.devicePixelRatio || 1);
    stage.W = Math.max(320, window.innerWidth || 0);
    stage.H = Math.max(320, window.innerHeight || 0);
    c.width = Math.round(stage.W * stage.dpr);
    c.height = Math.round(stage.H * stage.dpr);
    c.style.width = stage.W + 'px';
    c.style.height = stage.H + 'px';
    stage.ctx = c.getContext('2d');
    if (stage.ctx) stage.ctx.setTransform(stage.dpr, 0, 0, stage.dpr, 0, 0);
    const center = stageCenter();
    stage.cx = center.cx;
    stage.cy = center.cy;
    stage.coreR = center.r;
    if (!stage.particles.length) stageSeedParticles();
    if (stage.raw) stageBuild(stage.raw);   // кольца и радиусы пересчитываются под новый размер
  }

  function stageBuild(data) {
    const prev = stage.byId || {};
    const W = stage.W || window.innerWidth || 900;
    const H = stage.H || window.innerHeight || 700;
    const cx = stage.cx || W / 2;
    const cy = stage.cy || H * 0.45;
    const coreR = stage.coreR || Math.min(W, H) * 0.12;

    // Данные с сервера проверяются по одному полю: битый узел не должен ломать сцену.
    const rawNodes = [];
    const seenNode = new Set();
    for (const n of (Array.isArray(data && data.nodes) ? data.nodes : [])) {
      if (!n || typeof n.id !== 'string' || !n.id || seenNode.has(n.id)) continue;
      seenNode.add(n.id);
      rawNodes.push(n);
      if (rawNodes.length >= 140) break;
    }
    const ids = new Set(rawNodes.map((n) => n.id));
    const rawEdges = [];
    const seenEdge = new Set();
    for (const e of (Array.isArray(data && data.edges) ? data.edges : [])) {
      if (!e || !ids.has(e.source) || !ids.has(e.target) || e.source === e.target) continue;
      const id = String(e.id || e.fact_id || (e.source + '->' + e.target + ':' + (e.label || '')));
      if (seenEdge.has(id)) continue;
      seenEdge.add(id);
      rawEdges.push({ ...e, id });
      if (rawEdges.length >= 220) break;
    }

    const deg = {};
    for (const e of rawEdges) {
      deg[e.source] = (deg[e.source] || 0) + 1;
      deg[e.target] = (deg[e.target] || 0) + 1;
    }

    // Круговой «мозг»: сильные нейроны ближе к ядру, остальные расходятся кольцами.
    const ranked = [...rawNodes].sort((a, b) =>
      stageNum(b.degree, deg[b.id] || 0) - stageNum(a.degree, deg[a.id] || 0));
    const rank = new Map(ranked.map((n, i) => [n.id, i]));
    // Радиус ограничен ближайшим краем: на телефоне кольца не уходят за экран.
    const minR = Math.max(coreR + 34, Math.min(W, H) * 0.20);
    const edgeR = Math.max(coreR + 50, Math.min(W, H) * 0.44);
    const maxR = Math.max(minR + 20, Math.min(edgeR,
      Math.min(cx, W - cx, cy - 16, H - cy - 16)));
    stage.rings = [minR, minR + (maxR - minR) * 0.5, maxR];
    const golden = Math.PI * (3 - Math.sqrt(5));
    const nodes = rawNodes.map((n) => {
      const old = prev[n.id];
      const i = rank.get(n.id) || 0;
      const frac = i / Math.max(1, rawNodes.length - 1);
      const targetR = minR + (maxR - minR) * Math.sqrt(frac);
      const ring = targetR < minR + (maxR - minR) * 0.25 ? 0
        : targetR < minR + (maxR - minR) * 0.75 ? 1 : 2;
      const degree = Math.max(1, stageNum(n.degree, deg[n.id] || 1));
      const hue = stageHue(n.type || n.id);
      return {
        id: n.id, type: n.type || '', degree, hue,
        phase: old && Number.isFinite(old.phase) ? old.phase : Math.random() * Math.PI * 2,
        r: 1.6 + Math.min(4.4, Math.sqrt(degree) * 1.2),
        angle: old && Number.isFinite(old.angle) ? old.angle : golden * i,
        orbitR: old && Number.isFinite(old.orbitR) ? old.orbitR : targetR,
        targetR, ring,
        speed: (ring % 2 ? 1 : -1) * (0.00005 + ring * 0.00002),
        x: old && Number.isFinite(old.x) ? old.x : cx,
        y: old && Number.isFinite(old.y) ? old.y : cy,
        age: old ? 1 : 0,
        energy: 0,
        activation: stageClamp(stageNum(n.activation, 0), 0, 1),
        // Цвета считаем один раз: в кадре меняется только прозрачность.
        fillBase: 'hsla(' + hue + ', 58%, 66%, 1)',
        fillHot: 'hsla(' + hue + ', 88%, 80%, 1)',
        strokeHot: 'hsla(' + hue + ', 88%, 78%, 1)',
      };
    });
    const byId = {};
    for (const n of nodes) byId[n.id] = n;
    const edges = [];
    const edgeById = new Map();
    for (const e of rawEdges) {
      const a = byId[e.source], b = byId[e.target];
      if (!a || !b) continue;
      const hue = (a.hue + b.hue) / 2;
      const edge = {
        id: e.id, a, b, label: e.label || '', hue,
        weight: stageClamp(stageNum(e.weight, 0), 0, 1),
        confidence: stageClamp(stageNum(e.confidence, 0), 0, 1),
        activation: stageClamp(stageNum(e.activation, 0), 0, 1),
        strokeBase: 'hsla(' + hue.toFixed(0) + ', 50%, 64%, 1)',
        strokeHot: 'hsla(' + hue.toFixed(0) + ', 82%, 76%, 1)',
      };
      edges.push(edge);
      edgeById.set(edge.id, edge);
    }
    stage.nodes = nodes;
    stage.edges = edges;
    stage.byId = byId;
    stage.edgeById = edgeById;
    stage.pulses = [];   // старые импульсы ссылались на прежние узлы
  }

  // Реальная мысль из памяти: шаги активации и итоговый путь для анимации.
  async function stageThink(query) {
    const text = String(query || '').trim();
    if (!text || !stage.on) return;
    const token = ++stage.thinkToken;   // ответ на старый вопрос не перебивает новый
    try {
      const data = await api('POST', '/api/memory/search',
        { query: text, k: 8, activate: true, remember_thought: false });
      if (!stage.on || token !== stage.thinkToken) return;
      const th = data && data.thought;
      if (th) stageWave(th);
    } catch (_) { /* память недоступна: граф живёт дыханием и сонаром */ }
  }

  function stageWave(thought) {
    if (!thought || typeof thought !== 'object') return;
    const steps = [];
    for (const s of (Array.isArray(thought.steps) ? thought.steps : [])) {
      const top = (Array.isArray(s && s.top) ? s.top : [])
        .filter((x) => x && typeof x.fact_id === 'string' && x.fact_id);
      if (!top.length) continue;
      const max = top.reduce((m, x) => Math.max(m, stageNum(x.activation, 0)), 0) || 1;
      steps.push({ top, max });
    }
    const firstPath = Array.isArray(thought.paths) ? thought.paths[0] : null;
    const rawPath = (firstPath && Array.isArray(firstPath.ids)) ? firstPath.ids
      : (Array.isArray(thought.path)
        ? thought.path.map((x) => (typeof x === 'string' ? x : x && x.fact_id)) : []);
    const path = [];
    const seen = new Set();
    for (const id of rawPath) {
      if (typeof id === 'string' && id && !seen.has(id)) { seen.add(id); path.push(id); }
    }
    if (!steps.length && !path.length) return;
    stage.wave = { steps, path, t0: performance.now(), stepMs: 900 };
  }

  function stageEdgeCtrl(e, cx, cy) {
    const mx = (e.a.x + e.b.x) / 2, my = (e.a.y + e.b.y) / 2;
    return { x: mx + (cx - mx) * 0.22, y: my + (cy - my) * 0.22 };
  }

  async function stageLoadGraph(force) {
    const now = performance.now();
    if (stage.loading) return;                       // один запрос за раз
    if (!force && now - stage.lastLoad < 8000) return;
    stage.lastLoad = now;
    stage.loading = true;
    try {
      const data = await api('GET', '/api/memory/graph?limit=180');
      if (!stage.on || !data || typeof data !== 'object') return;
      stage.raw = data;
      stageBuild(data);
    } catch (_) { /* граф недоступен: сцена продолжает работать */ }
    finally { stage.loading = false; }
  }

  function stageSprite(hue) {
    // Спрайт свечения кэшируется по оттенку: пульс рисуется drawImage,
    // а не новым radialGradient на каждом кадре.
    const bucket = Math.round(hue / 12) * 12;
    const key = ((bucket % 360) + 360) % 360;
    let sprite = stage.sprites.get(key);
    if (sprite) return sprite;
    sprite = document.createElement('canvas');
    sprite.width = 32;
    sprite.height = 32;
    const g = sprite.getContext('2d');
    const grad = g.createRadialGradient(16, 16, 0, 16, 16, 16);
    grad.addColorStop(0, 'hsla(' + key + ', 95%, 90%, 1)');
    grad.addColorStop(0.45, 'hsla(' + key + ', 92%, 78%, 0.55)');
    grad.addColorStop(1, 'hsla(' + key + ', 90%, 70%, 0)');
    g.fillStyle = grad;
    g.fillRect(0, 0, 32, 32);
    stage.sprites.set(key, sprite);
    return sprite;
  }

  function stageAccent(alpha, light) {
    return 'hsla(' + stage.hue.toFixed(0) + ', 84%, ' + (light || 74) + '%, ' +
      stageClamp(alpha, 0, 1).toFixed(3) + ')';
  }

  function stageStep() {
    if (!stage.on) return;
    const ctx = stage.ctx;
    if (!ctx || !stage.W || !stage.H) { stage.raf = requestAnimationFrame(stageStep); return; }
    const { W, H, dpr, nodes, edges } = stage;
    const now = performance.now();
    // Адаптивное качество: если кадры тяжёлые, убираем частицы и свечение,
    // но не трогаем саму сцену. Это важнее, чем стабильные 60 fps на слабом GPU.
    const dt = stage.lastFrame ? Math.min(80, now - stage.lastFrame) : 16.7;
    stage.lastFrame = now;
    stage.frame++;
    const avg = stage.avgFrame ? stage.avgFrame * 0.9 + dt * 0.1 : dt;
    stage.avgFrame = avg;
    if (avg > 26) stage.quality = Math.max(0.55, stage.quality - 0.02);
    else if (avg < 18) stage.quality = Math.min(1, stage.quality + 0.01);

    const speaking = ttsBusy();
    const thinking = busy && !speaking;
    const listening = voiceMode.on && !speaking && !thinking;
    const mode = listening ? 'listening' : thinking ? 'thinking' : speaking ? 'speaking' : 'idle';
    stage.mode = mode;
    const targetHue = mode === 'listening' ? 196 : mode === 'thinking' ? 266
      : mode === 'speaking' ? 28 : 215;
    const dh = ((targetHue - stage.hue + 540) % 360) - 180;
    stage.hue = (stage.hue + dh * 0.06 + 360) % 360;

    const cx = stage.cx || W / 2;
    const cy = stage.cy || H * 0.45;
    const coreR = Math.max(28, stage.coreR || Math.min(W, H) * 0.12);

    // --- уровень микрофона и энергия сцены ---
    // В браузерном STT уровня нет, поэтому сцена опирается на состояние разговора.
    const micLevel = stageClamp((voiceMode.level || 0) * 6, 0, 1);
    // Быстрая атака, мягкий спад: волна реагирует на голос, но не дёргается.
    stage.level += (micLevel - stage.level) * (micLevel > stage.level ? 0.35 : 0.08);
    const baseEnergy = listening ? 0.30 : thinking ? 0.45 : speaking ? 0.60 : 0.14;
    const breath = 0.035 * (0.5 + 0.5 * Math.sin(now * 0.0009));
    const targetEnergy = Math.max(baseEnergy + breath, stage.level * 1.15);
    stage.energy += (targetEnergy - stage.energy) * 0.075;

    // история уровня для кольцевой волны вокруг ядра
    if (!stage.levels.length) stage.levels = new Array(96).fill(0);
    stage.levels[stage.levelHead] = stage.level;
    stage.levelHead = (stage.levelHead + 1) % stage.levels.length;

    // --- сонар: одно кольцо расходится от ядра и подсвечивает нейроны на пути ---
    const sonarEvery = speaking ? 1500 : thinking ? 1900 : listening ? 2600 : 4200;
    if (now - stage.lastSonar > sonarEvery) {
      stage.lastSonar = now;
      stage.sonar.push({ t0: now, strength: 0.45 + stage.energy * 0.55 });
      if (stage.sonar.length > 4) stage.sonar.shift();
    }
    stage.sonar = stage.sonar.filter((s) => now - s.t0 < 5200);
    const maxR = (stage.rings && stage.rings[stage.rings.length - 1]) || Math.min(W, H) * 0.44;
    const sonar = stage.sonar.map((s) => {
      const t = (now - s.t0) / 5200;
      return { r: t * maxR * 1.25, a: (1 - t) * (1 - t) * s.strength };
    });

    // --- реальная мысль из памяти: шаги активации → интенсивность связей ---
    stage.activeEdge.clear();
    let waveOn = false;
    if (stage.wave) {
      const w = stage.wave;
      const elapsed = now - w.t0;
      const stepIdx = Math.floor(elapsed / w.stepMs);
      if (stepIdx < w.steps.length) {
        const st = w.steps[stepIdx];
        for (const item of st.top) {
          const v = stageClamp(stageNum(item.activation, 0) / st.max, 0, 1);
          stage.activeEdge.set(item.fact_id, Math.max(stage.activeEdge.get(item.fact_id) || 0, v));
        }
        waveOn = true;
      } else if (w.path.length) {
        const pathIdx = Math.floor((elapsed - w.steps.length * w.stepMs) / 600);
        w.path.forEach((fid, i) => { if (i <= pathIdx) stage.activeEdge.set(fid, 1); });
        waveOn = pathIdx < w.path.length;
        if (pathIdx >= w.path.length &&
            elapsed > w.steps.length * w.stepMs + w.path.length * 600 + 1800) stage.wave = null;
      } else if (elapsed > w.steps.length * w.stepMs + 2000) {
        stage.wave = null;
      }
    }

    // --- орбиты: медленное движение, радиус плавно следует за данными ---
    const motion = stage.reduceMotion ? 0.25 : 1;
    const speedUp = motion * (1 + stage.energy * 0.8 + (waveOn ? 0.5 : 0));
    for (const n of nodes) {
      n.angle += n.speed * speedUp;
      n.orbitR += (n.targetR - n.orbitR) * 0.035;
      n.age = Math.min(1, n.age + 0.025);
      let boost = 0;
      for (const s of sonar) {
        const d = Math.abs(n.orbitR - s.r);
        if (d < 46) boost = Math.max(boost, s.a * (1 - d / 46));
      }
      n.energy = boost;
      const wob = Math.sin(stage.frame * 0.012 + n.phase) * motion * (1 + stage.energy * 1.6);
      n.x = cx + Math.cos(n.angle) * (n.orbitR + wob);
      n.y = cy + Math.sin(n.angle) * (n.orbitR + wob);
    }

    // активация узлов: максимум реально активных связей, приходящихся на нейрон
    const nodeAct = new Map();
    for (const [fid, v] of stage.activeEdge) {
      const e = stage.edgeById.get(fid);
      if (!e) continue;
      nodeAct.set(e.a.id, Math.max(nodeAct.get(e.a.id) || 0, v));
      nodeAct.set(e.b.id, Math.max(nodeAct.get(e.b.id) || 0, v));
    }

    // чистая перерисовка: без накопленного следа и лишнего шума
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, W, H);
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    // --- частицы глубины: медленный дрейф, ярче при голосе ---
    if (stage.quality > 0.55) {
      ctx.save();
      ctx.fillStyle = '#d7e6ff';
      for (const p of stage.particles) {
        const t = stage.reduceMotion ? p.phase : now * p.drift;
        const x = (p.x * W + Math.sin(t + p.phase) * 26 * p.z + W) % W;
        const y = (p.y * H + Math.cos(t * 0.8 + p.phase) * 20 * p.z + H) % H;
        const twinkle = stage.reduceMotion ? 0.7 : 0.5 + 0.5 * Math.sin(now * 0.0012 + p.phase);
        ctx.globalAlpha = (0.03 + 0.11 * p.z * twinkle) * (0.45 + stage.energy);
        ctx.beginPath();
        ctx.arc(x, y, 0.6 + p.z * 1.3, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    }

    // кольца-ориентиры и расходящийся сонар
    ctx.save();
    ctx.lineWidth = 1;
    ctx.strokeStyle = stageAccent(0.05, 72);
    ctx.setLineDash([2, 14]);
    ctx.lineDashOffset = -stage.frame * 0.12;
    for (const r of stage.rings || []) {
      ctx.beginPath(); ctx.arc(cx, cy, r, 0, Math.PI * 2); ctx.stroke();
    }
    ctx.setLineDash([]);
    for (const s of sonar) {
      if (s.a <= 0.01) continue;
      if (stage.quality > 0.6) {
        const band = Math.max(6, maxR * 0.02);
        const g = ctx.createRadialGradient(cx, cy, Math.max(0, s.r - band),
          cx, cy, s.r + band);
        g.addColorStop(0, stageAccent(0, 74));
        g.addColorStop(0.5, stageAccent(s.a * 0.26, 76));
        g.addColorStop(1, stageAccent(0, 74));
        ctx.strokeStyle = g;
        ctx.lineWidth = band * 1.4;
      } else {
        ctx.strokeStyle = stageAccent(s.a * 0.16, 74);
        ctx.lineWidth = 1;
      }
      ctx.beginPath(); ctx.arc(cx, cy, s.r, 0, Math.PI * 2); ctx.stroke();
    }
    ctx.restore();

    // --- аура ядра и кольцевая волна голоса ---
    ctx.save();
    ctx.globalCompositeOperation = 'lighter';
    const haloR = Math.max(coreR * 1.6, (stage.rings[0] || coreR * 3) * 1.08);
    const halo = ctx.createRadialGradient(cx, cy, coreR * 0.35, cx, cy, haloR);
    halo.addColorStop(0, stageAccent(0.16 + stage.energy * 0.22, 76));
    halo.addColorStop(0.55, stageAccent(0.06 + stage.energy * 0.10, 70));
    halo.addColorStop(1, stageAccent(0, 68));
    ctx.fillStyle = halo;
    ctx.beginPath(); ctx.arc(cx, cy, haloR, 0, Math.PI * 2); ctx.fill();

    // Волна повторяет историю громкости: замкнутая «дорожка» вокруг шара.
    // Во время речи добавляем мягкую пульсацию, чтобы волна жила и в наушниках,
    // когда микрофон не слышит собственные динамики.
    const waveR = coreR * 1.12;
    const speechPulse = speaking
      ? 0.06 + 0.10 * Math.abs(Math.sin(now * 0.012)) * (0.65 + 0.35 * Math.sin(now * 0.005))
      : 0;
    const waveAmp = coreR * (0.30 + stage.energy * 0.22 + speechPulse);
    const levels = stage.levels;
    const head = stage.levelHead;
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(now * 0.00012 * motion);
    ctx.beginPath();
    for (let i = 0; i < levels.length; i++) {
      const v = levels[(head + i) % levels.length] || 0;
      const a = (i / levels.length) * Math.PI * 2;
      const ripple = Math.sin(now * 0.002 + i * 0.55) * motion * (0.6 + stage.energy * 1.8);
      const r = waveR + v * waveAmp + ripple;
      const x = Math.cos(a) * r;
      const y = Math.sin(a) * r;
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.closePath();
    ctx.strokeStyle = stageAccent(0.32 + stage.level * 0.5, 78);
    ctx.lineWidth = 1.1 + stage.level * 1.8;
    ctx.shadowColor = stageAccent(0.65, 74);
    ctx.shadowBlur = (10 + stage.level * 22) * stage.quality;
    ctx.stroke();
    ctx.restore();
    ctx.restore();

    // связи: тихие по весу, яркие только там, где идёт мысль или сонар
    const hotEdges = [];
    for (const e of edges) {
      const w = Math.min(1, e.weight * (0.35 + 0.65 * e.confidence));
      const waveAct = stage.activeEdge.get(e.id) || 0;
      const sonarAct = (e.a.energy + e.b.energy) * 0.5;
      const ambientAct = e.activation * (0.35 + stage.energy * 0.45);
      const act = Math.max(waveAct, ambientAct, sonarAct * 0.7);
      if (act > 0.2) hotEdges.push({ e, act });
      const ctrl = stageEdgeCtrl(e, cx, cy);
      const hot = act > 0.05;
      ctx.strokeStyle = hot ? e.strokeHot : e.strokeBase;
      ctx.globalAlpha = 0.02 + w * 0.06 + act * 0.5;
      ctx.lineWidth = 0.35 + w * 0.7 + act * 1.8;
      if (act > 0.15) {
        ctx.setLineDash([3, 7]);
        ctx.lineDashOffset = -stage.frame * (0.6 + act * 1.6);
      } else {
        ctx.setLineDash([]);
      }
      ctx.beginPath();
      ctx.moveTo(e.a.x, e.a.y);
      ctx.quadraticCurveTo(ctrl.x, ctrl.y, e.b.x, e.b.y);
      ctx.stroke();
      // мягкое свечение поверх самой горячей связи: глубина без лишних точек
      if (act > 0.35 && stage.quality > 0.6) {
        ctx.setLineDash([]);
        ctx.globalAlpha = act * 0.14;
        ctx.lineWidth = 3 + act * 4;
        ctx.beginPath();
        ctx.moveTo(e.a.x, e.a.y);
        ctx.quadraticCurveTo(ctrl.x, ctrl.y, e.b.x, e.b.y);
        ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
    ctx.setLineDash([]);

    // импульсы: только по реально активным связям, редкие и короткие
    if (hotEdges.length && stage.frame % 18 === 0 && stage.pulses.length < 10) {
      const pick = hotEdges[(Math.random() * hotEdges.length) | 0];
      stage.pulses.push({ e: pick.e, t0: now, dur: 1100 + Math.random() * 500,
        strength: Math.min(1, 0.45 + pick.act) });
    }
    stage.pulses = stage.pulses.filter((p) => now - p.t0 < p.dur);
    if (stage.pulses.length) {
      ctx.save();
      ctx.globalCompositeOperation = 'lighter';
      for (const p of stage.pulses) {
        const t = (now - p.t0) / p.dur;
        const k = t * t * (3 - 2 * t);
        const ctrl = stageEdgeCtrl(p.e, cx, cy);
        const mt = 1 - k;
        const x = mt * mt * p.e.a.x + 2 * mt * k * ctrl.x + k * k * p.e.b.x;
        const y = mt * mt * p.e.a.y + 2 * mt * k * ctrl.y + k * k * p.e.b.y;
        const size = 14 + p.strength * 10;
        ctx.globalAlpha = 0.35 + 0.5 * p.strength;
        ctx.drawImage(stageSprite(p.e.hue), x - size / 2, y - size / 2, size, size);
      }
      ctx.restore();
    }

    // «мышление»: три медленных дуги вокруг ядра, без текста и суеты
    if (mode === 'thinking' && stage.quality > 0.55) {
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(now * 0.0004 * motion);
      for (let arm = 0; arm < 3; arm++) {
        const r = waveR + 12 + arm * 9;
        const start = arm * 2.1;
        ctx.strokeStyle = stageAccent(0.10 + arm * 0.03, 80);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.arc(0, 0, r, start, start + 1.15);
        ctx.stroke();
      }
      ctx.restore();
    }

    // нейроны: мягкое свечение без подписей и лишних обводок
    for (const n of nodes) {
      const act = Math.max(nodeAct.get(n.id) || 0, n.activation * (0.3 + stage.energy * 0.4), n.energy * 0.8);
      const glow = 0.5 + 0.5 * Math.sin(stage.frame * 0.03 + n.phase);
      const alpha = Math.min(1, (0.26 + 0.18 * glow) * n.age + act * 0.6);
      const rr = (n.r + glow * 0.5) * (1 + act * 0.5 + stage.energy * 0.08);
      if (act > 0.35 && stage.quality > 0.55) {
        const size = rr * 6;
        ctx.globalAlpha = Math.min(0.55, act * 0.45) * n.age;
        ctx.drawImage(stageSprite(n.hue), n.x - size / 2, n.y - size / 2, size, size);
      }
      ctx.globalAlpha = alpha;
      ctx.fillStyle = act > 0.25 ? n.fillHot : n.fillBase;
      ctx.beginPath(); ctx.arc(n.x, n.y, rr, 0, Math.PI * 2); ctx.fill();
      if (act > 0.3) {
        ctx.globalAlpha = 1;
        ctx.strokeStyle = n.strokeHot;
        ctx.globalAlpha = 0.12 + act * 0.35;
        ctx.lineWidth = 0.8;
        ctx.beginPath(); ctx.arc(n.x, n.y, n.r + 4 + act * 4, 0, Math.PI * 2); ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;

    // ядро дышит вместе со сценой, полоса показывает уровень микрофона.
    // DOM обновляем реже кадра: setProperty каждый кадр — лишний пересчёт стилей.
    if (els.voiceStage && stage.frame % 3 === 0) {
      const lv = Math.round(stage.level * 100) / 100;
      const en = Math.round(stage.energy * 100) / 100;
      if (lv !== stage.lastCssLevel) {
        els.voiceStage.style.setProperty('--level', lv.toFixed(2));
        stage.lastCssLevel = lv;
      }
      if (en !== stage.lastCssEnergy) {
        els.voiceStage.style.setProperty('--energy', en.toFixed(2));
        stage.lastCssEnergy = en;
      }
    }
    if (els.stageMeterFill && stage.frame % 3 === 0) {
      const meter = Math.round(stage.level * 100);
      if (meter !== stage.lastMeter) {
        els.stageMeterFill.style.width = meter + '%';
        stage.lastMeter = meter;
      }
    }

    if (stage.frame % 6 === 0) {
      const heard = els.input ? els.input.value.trim() : '';
      if (heard !== stage.heard) stageSetHeard(heard);
    }
    const base = listening ? 'слушаю' : thinking ? 'думаю' : speaking ? 'говорю'
      : voiceMode.on ? 'пауза' : 'голосовой контур';
    if (base !== stage.label) {
      stage.label = base;
      stageSetState(base, mode === 'idle' ? '' : mode);
    }
    if (els.stageMicBtn && stage.frame % 30 === 0) {
      const on = voiceMode.on ? 'true' : 'false';
      if (els.stageMicBtn.getAttribute('aria-pressed') !== on) {
        els.stageMicBtn.setAttribute('aria-pressed', on);
        const micTitle = voiceMode.on ? 'Остановить разговор' : 'Начать разговор';
        els.stageMicBtn.setAttribute('aria-label', micTitle);
        els.stageMicBtn.title = micTitle;
        if (els.stageMicLabel) els.stageMicLabel.textContent = micTitle;
      }
    }

    stage.raf = requestAnimationFrame(stageStep);
  }

  function openStage() {
    if (stage.on || !els.voiceStage) return;
    stage.on = true;
    stage.lastLoad = 0;
    stage.lastSonar = 0;
    stage.lastFrame = 0;
    stage.frame = 0;
    stage.quality = 1;
    stage.avgFrame = 0;
    stage.levels = [];
    stage.levelHead = 0;
    stage.mode = '';
    stage.lastCssLevel = -1;
    stage.lastCssEnergy = -1;
    stage.lastMeter = -1;
    stage.reduceMotion = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    els.voiceStage.hidden = false;
    document.body.classList.add('stage-open');
    stageResize();
    stageSeedParticles();
    stageLoadGraph(true);
    clearInterval(stage.loadTimer);
    stage.loadTimer = setInterval(() => {
      if (document.visibilityState === 'visible') stageLoadGraph(true);
    }, 12000);
    stage.raf = requestAnimationFrame(stageStep);
    const s = currentSession();
    const list = s ? (messages[s.id] || []) : [];
    const lastBot = [...list].reverse().find((m) => m.role === 'assistant' && m.text);
    stageSetReply(lastBot ? lastBot.text : '');
    if (!voiceMode.on) voiceToggle();
    else {
      loadTtsStatus(false, true);          // сцена уже открыта — прогреваем TTS
      if (!voiceMode.sttServer) voiceMicStart(true);
    }
  }

  function closeStage() {
    if (!stage.on) return;
    stage.on = false;
    stage.wave = null;
    stage.thinkToken++;
    stage.activeEdge.clear();
    stage.pulses = [];
    stage.sonar = [];
    stage.levels = [];
    stage.levelHead = 0;
    stage.particles = [];
    stage.level = 0;
    stage.energy = 0;
    stage.lastFrame = 0;
    stage.label = '';
    if (els.voiceStage) els.voiceStage.hidden = true;
    document.body.classList.remove('stage-open');
    cancelAnimationFrame(stage.raf);
    stage.raf = 0;
    clearInterval(stage.loadTimer);
    stage.loadTimer = 0;
    if (voiceMode.on) voiceStop();
  }

  if (els.stageBtn) els.stageBtn.addEventListener('click', openStage);
  if (els.stageCloseBtn) els.stageCloseBtn.addEventListener('click', closeStage);
  if (els.stageMicBtn) els.stageMicBtn.addEventListener('click', () => voiceToggle());
  if (els.stageSettingsBtn) els.stageSettingsBtn.addEventListener('click', () => {
    voiceLoadSttStatus();
    els.voiceDialog.showModal();
  });
  window.addEventListener('resize', () => {
    if (!stage.on) return;
    clearTimeout(stage.resizeTimer);
    stage.resizeTimer = setTimeout(() => { if (stage.on) stageResize(); }, 140);
  });
  document.addEventListener('visibilitychange', () => {
    if (!stage.on) return;
    if (document.visibilityState === 'hidden') {
      cancelAnimationFrame(stage.raf);
      stage.raf = 0;
    } else if (!stage.raf) {
      stage.lastFrame = 0;              // не считаем огромный dt после паузы
      stage.raf = requestAnimationFrame(stageStep);
    }
  });
  if (window.matchMedia) {
    const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)');
    const onMotion = () => {
      stage.reduceMotion = !!motionQuery.matches;
      if (stage.on) stageSeedParticles();
    };
    if (motionQuery.addEventListener) motionQuery.addEventListener('change', onMotion);
    else if (motionQuery.addListener) motionQuery.addListener(onMotion);
  }
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && stage.on && !(els.voiceDialog && els.voiceDialog.open)) closeStage();
  });

  els.input.addEventListener('input', () => {
    autoSize();
    updateCounter();
    cmdIndex = 0;
    updateCmdPop();
  });
  els.input.addEventListener('blur', () => setTimeout(hideCmdPop, 120));
  els.input.addEventListener('keydown', (e) => {
    if (!els.cmdPop.hidden && cmdItems.length) {
      if (e.key === 'ArrowDown') { e.preventDefault(); moveCmd(1); return; }
      if (e.key === 'ArrowUp') { e.preventDefault(); moveCmd(-1); return; }
      if (e.key === 'Escape') { e.preventDefault(); hideCmdPop(); return; }
      if (e.key === 'Tab' || (e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey)) {
        e.preventDefault();
        pickCommand(cmdItems[cmdIndex]);
        return;
      }
    }
    if (e.key !== 'Enter') return;
    const force = e.ctrlKey || e.metaKey;
    if (force || (settings.enterSends && !e.shiftKey)) {
      e.preventDefault();
      if (!busy) send();
    }
  });
  els.reasonBtn.addEventListener('click', () => {
    settings.showReasoning = !settings.showReasoning;
    saveSettings();
    applySettings();
    renderMessages();
  });
  els.webTool.addEventListener('click', () => {
    settings.webSearch = !settings.webSearch;
    saveSettings();
    applySettings();
    toast(settings.webSearch ? 'Интернет включён: модель может искать и читать страницы' : 'Интернет выключен');
  });
  if (els.voiceBtn) {
    els.voiceBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (menuEl && menuEl.classList.contains('voice-menu')) closeMenu();
      else showVoiceMenu(els.voiceBtn);
    });
  }
  els.scrollBottomBtn.addEventListener('click', scrollEnd);
  els.messages.addEventListener('scroll', updateScrollButton, { passive: true });

  els.settingsBtn.addEventListener('click', () => {
    applySettings();
    els.settingsDialog.showModal();
  });
  els.modelSelect.addEventListener('change', () => {
    settings.model = els.modelSelect.value;
    saveSettings();
    toast(settings.model ? 'Модель: ' + settings.model : 'Модель по умолчанию');
  });
  els.modelsReload.addEventListener('click', loadModels);
  els.setCompact.addEventListener('change', () => { settings.compact = els.setCompact.checked; saveSettings(); applySettings(); });
  els.setFontSize.addEventListener('change', () => { settings.fontSize = els.setFontSize.value; saveSettings(); applySettings(); });
  els.setAutoScroll.addEventListener('change', () => { settings.autoScroll = els.setAutoScroll.checked; saveSettings(); });
  els.setEnterSends.addEventListener('change', () => { settings.enterSends = els.setEnterSends.checked; saveSettings(); applySettings(); });
  els.setReasoning.addEventListener('change', () => {
    settings.showReasoning = els.setReasoning.checked;
    saveSettings();
    applySettings();
    renderMessages();
  });

  // ---------- настройки голосового режима ----------
  async function voiceLoadSttStatus() {
    if (!els.voiceSttStatus) return;
    els.voiceSttStatus.textContent = 'проверяю…';
    try {
      const st = await api('GET', '/api/stt/status?retry=1');
      const avail = !!(st && st.available);
      els.voiceSttStatus.dataset.ok = avail ? '1' : '0';
      els.voiceSttStatus.textContent = avail
        ? (st.engine || 'готов') + (st.model ? ' · ' + st.model : '')
        : 'не установлен';
    } catch (err) {
      els.voiceSttStatus.dataset.ok = '0';
      els.voiceSttStatus.textContent = 'ошибка';
      els.voiceSttStatus.title = String((err && err.message) || err);
    }
  }
  if (els.openVoiceSettings) {
    els.openVoiceSettings.addEventListener('click', () => {
      voiceLoadSttStatus();
      els.voiceDialog.showModal();
    });
  }
  if (els.voiceSttRefresh) els.voiceSttRefresh.addEventListener('click', voiceLoadSttStatus);
  if (els.voiceSttSource) els.voiceSttSource.addEventListener('change', () => {
    settings.voiceSttSource = els.voiceSttSource.value; saveSettings();
  });
  if (els.voiceLang) els.voiceLang.addEventListener('change', () => {
    settings.voiceLang = els.voiceLang.value; saveSettings();
  });
  if (els.voiceVad) els.voiceVad.addEventListener('input', () => {
    settings.voiceVadThreshold = Number(els.voiceVad.value);
    els.voiceVadValue.textContent = Number(els.voiceVad.value).toFixed(3);
    saveSettings();
  });
  if (els.voicePause) els.voicePause.addEventListener('change', () => {
    settings.voicePauseMs = Math.max(500, Math.min(5000, Number(els.voicePause.value) || 2000));
    els.voicePause.value = String(settings.voicePauseMs);
    saveSettings();
  });
  if (els.voiceAutoSpeak) els.voiceAutoSpeak.addEventListener('change', () => {
    settings.voiceAutoSpeak = els.voiceAutoSpeak.checked; saveSettings();
  });
  if (els.voiceFinalOnly) els.voiceFinalOnly.addEventListener('change', () => {
    settings.ttsFinalOnly = els.voiceFinalOnly.checked; saveSettings();
  });
  if (els.voiceBargeIn) els.voiceBargeIn.addEventListener('change', () => {
    settings.voiceBargeIn = els.voiceBargeIn.checked; saveSettings();
  });
  if (els.voiceBargeInMode) els.voiceBargeInMode.addEventListener('change', () => {
    settings.voiceBargeInMode = els.voiceBargeInMode.value; saveSettings();
  });
  if (els.voiceModel) els.voiceModel.addEventListener('change', () => {
    settings.voiceModel = els.voiceModel.value; saveSettings();
  });
  if (els.voiceTts) els.voiceTts.addEventListener('change', () => {
    settings.ttsVoice = els.voiceTts.value; saveSettings(); applyVoiceButton();
  });
  if (els.voiceBrief) els.voiceBrief.addEventListener('change', () => {
    settings.voiceBrief = els.voiceBrief.checked; saveSettings();
  });
  els.exportAll.addEventListener('click', exportAll);
  els.wipeAll.addEventListener('click', wipeAll);

  document.addEventListener('keydown', (e) => {
    if ((e.ctrlKey || e.metaKey) && String(e.key).toLowerCase() === 'k') {
      e.preventDefault();
      createChat();
      return;
    }
    const tag = (e.target && e.target.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || (e.target && e.target.isContentEditable);
    // «/» в поле чата — это начало команды, а не переход к поиску по чатам.
    if (e.key === '/' && !typing) {
      e.preventDefault();
      if (window.innerWidth <= 860) {
        openNav();
        requestAnimationFrame(() => els.searchInput.focus());
      } else {
        els.searchInput.focus();
      }
      return;
    }
    if (e.key === 'Escape') {
      if (els.imageDialog && els.imageDialog.open) return; // диалог закроется сам
      if (els.app.classList.contains('nav-open')) closeNav();
      else if (els.drawer.classList.contains('open')) closeDrawer();
    }
  });

  // Кнопки синхронизации и MCP-токена в настройках.
  if (els.syncNow) els.syncNow.addEventListener('click', () => { syncPull().then(requestWatch); });
  if (els.mcpTokenRotate) els.mcpTokenRotate.addEventListener('click', rotateMcpToken);
  if (els.mcpTokenRevoke) els.mcpTokenRevoke.addEventListener('click', revokeMcpToken);
  if (els.settingsBtn) els.settingsBtn.addEventListener('click', loadMcpToken);

  // ---------- просмотр изображений ----------
  if (els.imageDialog) {
    if (els.imageClose) els.imageClose.addEventListener('click', () => els.imageDialog.close());
    if (els.imagePrev) els.imagePrev.addEventListener('click', () => stepImage(-1));
    if (els.imageNext) els.imageNext.addEventListener('click', () => stepImage(1));
    if (els.imageStage) {
      els.imageStage.addEventListener('click', (e) => {
        if (e.target === els.imageStage) els.imageDialog.close();
      });
    }
    // Клик по фону самого dialog (за пределами белой области) тоже закрывает.
    els.imageDialog.addEventListener('click', (e) => {
      if (e.target === els.imageDialog) els.imageDialog.close();
    });
    els.imageDialog.addEventListener('keydown', (e) => {
      if (e.key === 'ArrowLeft') { e.preventDefault(); stepImage(-1); }
      if (e.key === 'ArrowRight') { e.preventDefault(); stepImage(1); }
    });
    let touchX = 0, touchY = 0;
    els.imageDialog.addEventListener('touchstart', (e) => {
      if (e.touches.length !== 1) return;
      touchX = e.touches[0].clientX;
      touchY = e.touches[0].clientY;
    }, { passive: true });
    els.imageDialog.addEventListener('touchend', (e) => {
      if (!e.changedTouches.length) return;
      const dx = e.changedTouches[0].clientX - touchX;
      const dy = e.changedTouches[0].clientY - touchY;
      if (dy > 90 && Math.abs(dy) > Math.abs(dx) * 1.4) els.imageDialog.close();
      else if (Math.abs(dx) > 70 && Math.abs(dx) > Math.abs(dy) * 1.4) stepImage(dx < 0 ? 1 : -1);
    }, { passive: true });
  }

  // ---------- просмотр файлов ----------
  if (els.fileDialog) {
    if (els.fileDialogClose) els.fileDialogClose.addEventListener('click', () => els.fileDialog.close());
    els.fileDialog.addEventListener('click', (e) => {
      if (e.target === els.fileDialog) els.fileDialog.close();
    });
  }

  // ---------- start ----------

  (async function start() {
  // Старый интерфейс регистрировал /sw.js: снимаем регистрацию и чистим кэш.
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.getRegistrations()
      .then((regs) => Promise.all(regs.map((reg) => reg.unregister())))
      .catch(() => {});
  }
  if (window.caches) {
    caches.keys()
      .then((keys) => Promise.all(keys.map((key) => caches.delete(key))))
      .catch(() => {});
  }

  // PWA standalone: отделяем от обычной вкладки браузера (стиль и жесты).
  if (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches || navigator.standalone) {
    document.body.classList.add('standalone');
  }
  await checkAuth();   // дождёмся uid: от него зависят ключи localStorage и email в сайдбаре
  loadSettings();
  loadState();
  SYNC.ready = true;   // только теперь локальные изменения уходят на сервер
  applySettings();
  pullSettings();      // серверная копия настроек (если свежее локальной)
  updateComposer();
  updateCounter();
  renderMetrics();
  loadModels();
  renderSessions();
  updateTitle();
  renderMessages({ force: true });
  loadTtsStatus();
  refreshStatus();
  setInterval(refreshStatus, 10000);
  // Подтягиваем чаты с сервера и подписываемся на изменения других устройств.
  await syncPull();
  startStateEvents();
  await watchRemote();
  setInterval(() => { syncPull().then(requestWatch); }, 20000);
  els.input.focus();
  })();
})();

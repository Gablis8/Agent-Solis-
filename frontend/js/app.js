(function () {
  "use strict";

  var SCREENS = {
    setup: document.getElementById("screen-setup"),
    workspace: document.getElementById("screen-workspace"),
    main: document.getElementById("screen-main"),
  };

  var bridge = null;
  var setupState = "FIRST_RUN";
  var currentFolder = "";
  var terminals = {};
  var fitAddons = {};
  var FA = (window.FitAddon && window.FitAddon.FitAddon) || window.FitAddon || null;

  var apiKeyInput = document.getElementById("api-key-input");
  var saveBtn = document.getElementById("save-continue-btn");
  var setupMsg = document.getElementById("setup-msg");
  var selectFolderBtn = document.getElementById("select-folder-btn");
  var folderStatus = document.getElementById("folder-status");
  var folderPath = document.getElementById("folder-path");
  var enterAppBtn = document.getElementById("enter-app-btn");

  var chatInput = document.getElementById("chat-input");
  var chatSendBtn = document.getElementById("chat-send");
  var chatMessages = document.getElementById("chat-messages");

  var termPasteBtn = document.getElementById("term-paste-btn");
  var termPasteRow = document.getElementById("term-paste-row");
  var termPasteInput = document.getElementById("term-paste-input");
  var termPasteSend = document.getElementById("term-paste-send");
  var termPasteCancel = document.getElementById("term-paste-cancel");

  // ---------- Ust bar: API / proje klasoru ----------

  var topbarFolder = document.getElementById("topbar-folder");
  var topbarApiBtn = document.getElementById("topbar-api-btn");
  var topbarFolderBtn = document.getElementById("topbar-folder-btn");

  var apiModal = document.getElementById("api-modal");
  var apiModalClose = document.getElementById("api-modal-close");
  var apiModalSave = document.getElementById("api-modal-save");
  var apiModalMsg = document.getElementById("api-modal-msg");
  var geminiKeyInputs = Array.prototype.slice.call(
    document.querySelectorAll(".gemini-key-input")
  );
  // Evil Mode: Groq (GPT-OSS-120B) anahtari — API modalindeki alan.
  var groqKeyInput = document.getElementById("groq-key-input");

  // Evil Mode: kontrol paneli (Faz 5).
  var topbarEvilBtn = document.getElementById("topbar-evil-btn");
  var evilModal = document.getElementById("evil-modal");

  // İmaj Analizi (Faz 3): sağ-alt ANALİZ ET butonu.
  var analyzeBtn = document.getElementById("analyze-btn");
  var evilModalClose = document.getElementById("evil-modal-close");
  var evilStatusChip = document.getElementById("evil-status-chip");
  var evilActiveIdea = document.getElementById("evil-active-idea");
  var evilStartBtn = document.getElementById("evil-start-btn");
  var evilPauseBtn = document.getElementById("evil-pause-btn");
  var evilStopBtn = document.getElementById("evil-stop-btn");
  var evilIdeaList = document.getElementById("evil-idea-list");
  var evilIdeaCount = document.getElementById("evil-idea-count");
  var evilResumeList = document.getElementById("evil-resume-list");
  var evilLog = document.getElementById("evil-log");
  var evilGroqKey = document.getElementById("evil-groq-key");
  var evilGroqModel = document.getElementById("evil-groq-model");
  var evilRoot = document.getElementById("evil-root");
  var evilDailyLimit = document.getElementById("evil-daily-limit");
  var evilAutoLaunch = document.getElementById("evil-auto-launch");
  var evilSettingsSave = document.getElementById("evil-settings-save");
  var evilMsg = document.getElementById("evil-msg");
  var evilOpenRootBtn = document.getElementById("evil-open-root-btn");

  // ---------- "Hat\u0131rlad\u0131klar\u0131m" haf\u0131za paneli (MEMORY FAZ 3) ----------

  var topbarMemoryBtn = document.getElementById("topbar-memory-btn");
  var memoryModal = document.getElementById("memory-modal");
  var memoryModalClose = document.getElementById("memory-modal-close");
  var memoryStatsEl = document.getElementById("memory-stats");
  var memorySearchInput = document.getElementById("memory-search-input");
  var memorySearchBtn = document.getElementById("memory-search-btn");
  var memorySearchClear = document.getElementById("memory-search-clear");
  var memorySemanticToggle = document.getElementById("memory-semantic-toggle");
  var memoryPrefList = document.getElementById("memory-pref-list");
  var memoryPrefInput = document.getElementById("memory-pref-input");
  var memoryPrefAdd = document.getElementById("memory-pref-add");
  var memoryCount = document.getElementById("memory-count");
  var memoryList = document.getElementById("memory-list");
  var memoryMsgEl = document.getElementById("memory-msg");
  var memoryExportBtn = document.getElementById("memory-export-btn");
  var memoryImportBtn = document.getElementById("memory-import-btn");
  var memoryMaintenanceBtn = document.getElementById("memory-maintenance-btn");
  var memoryForgetAllBtn = document.getElementById("memory-forget-all-btn");

  var MEMORY_KIND_LABELS = {
    intent: "\u0130lk istek",
    request: "\u0130stek",
    reply: "Yan\u0131t",
    step_result: "Ad\u0131m sonucu",
    fact: "Not / Ger\u00e7ek",
    decision: "Karar",
    summary: "\u00d6zet",
    preference: "Tercih",
  };

  var memoryState = {
    query: "",
    memories: [],
    stats: {},
    preferences: [],
    semantic: false,
  };
  var forgetAllArmed = false;
  var forgetAllTimer = null;
  var memoryKeepMsg = false;

  var bracketedPaste = {};
  var lastPaste = {};

  var FOLDER_STATE = {
    pending: "Not configured yet",
    ready: "Configured",
  };

  function showScreen(name) {
    Object.keys(SCREENS).forEach(function (key) {
      SCREENS[key].hidden = key !== name;
    });
  }

  function setMessage(text, kind) {
    if (!text) {
      setupMsg.hidden = true;
      setupMsg.textContent = "";
      return;
    }
    setupMsg.textContent = text;
    setupMsg.className = kind === "error" ? "form-error" : "form-success";
    setupMsg.hidden = false;
  }

  function setLoading(isLoading) {
    saveBtn.disabled = isLoading;
    apiKeyInput.disabled = isLoading;
    saveBtn.textContent = isLoading ? "Connecting..." : "Save & Continue";
  }

  // ---------- Setup: API key ----------

  function handleSaveContinue() {
    var apiKey = apiKeyInput.value.trim();
    setMessage("", "");

    if (!apiKey) {
      setMessage("API key cannot be empty.", "error");
      apiKeyInput.focus();
      return;
    }

    if (apiKey.length < 20) {
      setMessage("This does not look like a valid API key.", "error");
      apiKeyInput.focus();
      return;
    }

    setLoading(true);
    bridge.saveApiKey(apiKey);
  }

  function onApiKeyResult(success, message) {
    setLoading(false);
    if (success) {
      setMessage(message, "success");
      setTimeout(function () {
        showScreen("workspace");
        loadWorkspaceStatus();
      }, 350);
    } else {
      setMessage(message, "error");
    }
  }

  // ---------- Setup: Project Folder ----------

  function setFolderUI(folder, name) {
    if (folder) {
      currentFolder = folder;
      folderStatus.textContent = FOLDER_STATE.ready;
      folderStatus.className = "status-chip status-ready";
      folderPath.textContent = name ? name + "  \u2022  " + folder : folder;
      folderPath.title = folder;
      enterAppBtn.disabled = false;
      setTopbarFolder(folder, name);
    } else {
      currentFolder = "";
      folderStatus.textContent = FOLDER_STATE.pending;
      folderStatus.className = "status-chip status-pending";
      folderPath.textContent = "No folder selected.";
      enterAppBtn.disabled = true;
    }
  }

  function setTopbarFolder(folder, name) {
    if (!topbarFolder) {
      return;
    }
    if (folder) {
      topbarFolder.textContent = folder;
      topbarFolder.title = folder;
    } else {
      topbarFolder.textContent = "";
      topbarFolder.title = "";
    }
  }

  function loadWorkspaceStatus() {
    bridge.getWorkspaceStatus(function (statusJson) {
      var data = {};
      try {
        data = JSON.parse(statusJson);
      } catch (e) {
        data = {};
      }
      if (data.configured && data.folder) {
        var name = data.folder.split(/[\\/]/).filter(Boolean).pop() || data.folder;
        setFolderUI(data.folder, name);
      } else {
        setFolderUI("", "");
      }
    });
  }

  function selectFolder() {
    selectFolderBtn.disabled = true;
    bridge.selectProjectFolder(function (resJson) {
      selectFolderBtn.disabled = false;
      var data = {};
      try {
        data = JSON.parse(resJson);
      } catch (e) {
        data = {};
      }
      if (data.success) {
        setFolderUI(data.folder, data.name);
      } else if (!data.cancelled) {
        setMessage("Could not save the selected folder: " + data.error, "error");
      }
    });
  }

  function continueToApp() {
    if (!currentFolder) {
      return;
    }
    showScreen("main");
    hidePasteRow();
    resetReviewPanel();
    initTerminalsIfNeeded();
  }

  // ---------- Ust bar: API anahtarlari modali ----------

  function setApiModalMsg(text, kind) {
    if (!apiModalMsg) {
      return;
    }
    if (!text) {
      apiModalMsg.hidden = true;
      apiModalMsg.textContent = "";
      apiModalMsg.className = "modal-msg";
      return;
    }
    apiModalMsg.textContent = text;
    apiModalMsg.className =
      "modal-msg " + (kind === "error" ? "modal-error" : "modal-success");
    apiModalMsg.hidden = false;
  }

  function prefillApiKeys() {
    if (!bridge) {
      return;
    }
    bridge.getApiKeys(function (json) {
      var data = {};
      try {
        data = JSON.parse(json);
      } catch (e) {
        data = {};
      }
      // Tek API gecisi: yalnizca ilk kayitli Gemini anahtari gosterilir.
      var keys = data.gemini || [];
      geminiKeyInputs.forEach(function (input, i) {
        input.value = keys[i] || "";
      });
      // Evil Mode: Groq anahtari (bos = tanimsiz; bosaltip kaydetmek temizler).
      if (groqKeyInput) {
        groqKeyInput.value = data.groq || "";
      }
    });
  }

  function openApiModal() {
    if (!apiModal) {
      return;
    }
    setApiModalMsg("", "");
    prefillApiKeys();
    apiModal.hidden = false;
    var first = geminiKeyInputs[0];
    if (first) {
      first.focus();
    }
  }

  function closeApiModal() {
    if (!apiModal) {
      return;
    }
    apiModal.hidden = true;
    setApiModalMsg("", "");
  }

  // ---------- Ust bar: "Hat\u0131rlad\u0131klar\u0131m" haf\u0131za paneli ----------

  function setMemoryMsg(text, kind) {
    if (!memoryMsgEl) {
      return;
    }
    if (!text) {
      memoryMsgEl.hidden = true;
      memoryMsgEl.textContent = "";
      memoryMsgEl.className = "modal-msg";
      return;
    }
    memoryMsgEl.textContent = text;
    memoryMsgEl.className =
      "modal-msg " + (kind === "error" ? "modal-error" : "modal-success");
    memoryMsgEl.hidden = false;
  }

  function formatBytes(n) {
    n = Number(n) || 0;
    if (n < 1024) {
      return n + " B";
    }
    if (n < 1024 * 1024) {
      return (n / 1024).toFixed(1) + " KB";
    }
    return (n / (1024 * 1024)).toFixed(1) + " MB";
  }

  function memoryMetaText(m) {
    var parts = [];
    if (m.created_at) {
      parts.push(String(m.created_at));
    }
    if (m.importance !== undefined && m.importance !== null) {
      parts.push("önem " + m.importance);
    }
    if (m.use_count !== undefined && m.use_count !== null && Number(m.use_count) > 0) {
      parts.push("kullanım " + m.use_count);
    }
    if (m.step_no) {
      parts.push("adım " + m.step_no);
    }
    return parts.join(" \u00b7 ");
  }

  function buildMemoryItem(record, opts) {
    opts = opts || {};
    var pinned = Number(record.pinned) === 1;
    var item = document.createElement("div");
    item.className = "memory-item" + (pinned ? " memory-item-pinned" : "");

    var head = document.createElement("div");
    head.className = "memory-item-head";

    var k = record.kind || "";
    var kind = document.createElement("span");
    kind.className = "memory-kind memory-kind-" + k;
    kind.textContent = MEMORY_KIND_LABELS[k] || k || "an\u0131";
    head.appendChild(kind);

    var meta = document.createElement("span");
    meta.className = "memory-meta";
    meta.textContent = memoryMetaText(record);
    head.appendChild(meta);

    var spacer = document.createElement("span");
    spacer.className = "memory-spacer";
    head.appendChild(spacer);

    if (pinned) {
      var lock = document.createElement("span");
      lock.className = "memory-lock";
      lock.textContent = "\ud83d\udd12";
      lock.title = "\u0130lk istek / pinli not \u2014 asla silinmez";
      head.appendChild(lock);
    }

    var del = document.createElement("button");
    del.type = "button";
    del.className = "memory-del";
    del.textContent = "\u2715";
    del.title = pinned ? "Kilitli \u2014 silinemez" : "Bu an\u0131y\u0131 unut";
    del.disabled = pinned || !record.id;
    del.addEventListener("click", function () {
      if (record.id && bridge) {
        bridge.forgetMemory(String(record.id));
      }
    });
    head.appendChild(del);

    item.appendChild(head);

    var content = document.createElement("div");
    content.className = "memory-content";
    content.textContent = record.content || "";
    item.appendChild(content);
    return item;
  }

  function renderMemoryStats() {
    if (!memoryStatsEl) {
      return;
    }
    memoryStatsEl.innerHTML = "";
    var s = memoryState.stats || {};
    if (!s.enabled) {
      var off = document.createElement("span");
      off.className = "memory-stat";
      off.textContent = "Haf\u0131za bu oturumda etkin de\u011fil.";
      memoryStatsEl.appendChild(off);
      return;
    }
    var inner = s.stats || {};
    var addStat = function (label, value) {
      var el = document.createElement("span");
      el.className = "memory-stat";
      var a = document.createElement("span");
      a.textContent = label;
      var b = document.createElement("span");
      b.className = "memory-stat-value";
      b.textContent = String(value);
      el.appendChild(a);
      el.appendChild(b);
      memoryStatsEl.appendChild(el);
    };
    addStat("An\u0131", inner.memories || 0);
    addStat("\u0130lk istek", inner.intents || 0);
    addStat("Ad\u0131m", inner.steps || 0);
    addStat("Vekt\u00f6rl\u00fc", inner.embedded || 0);
    addStat("Tercih", inner.preferences || 0);
    if (s.db_bytes) {
      addStat("DB", formatBytes(s.db_bytes));
    }
    var pathEl = document.createElement("div");
    pathEl.className = "memory-stat-path";
    pathEl.textContent = (s.project || "") + (s.project_path ? "  \u2022  " + s.project_path : "");
    pathEl.title = pathEl.textContent;
    memoryStatsEl.appendChild(pathEl);
  }

  function renderPreferences() {
    if (!memoryPrefList) {
      return;
    }
    memoryPrefList.innerHTML = "";
    var prefs = memoryState.preferences || [];
    if (!prefs.length) {
      var empty = document.createElement("div");
      empty.className = "memory-empty";
      empty.textContent = "Hen\u00fcz tercih yok. Kodlama tarz\u0131n\u0131 buraya ekle.";
      memoryPrefList.appendChild(empty);
      return;
    }
    prefs.forEach(function (p) {
      var item = document.createElement("div");
      item.className = "memory-item";
      var head = document.createElement("div");
      head.className = "memory-item-head";
      var kind = document.createElement("span");
      kind.className = "memory-kind memory-kind-preference";
      kind.textContent = "Tercih";
      head.appendChild(kind);
      var meta = document.createElement("span");
      meta.className = "memory-meta";
      meta.textContent = p.created_at || "";
      head.appendChild(meta);
      var spacer = document.createElement("span");
      spacer.className = "memory-spacer";
      head.appendChild(spacer);
      var del = document.createElement("button");
      del.type = "button";
      del.className = "memory-del";
      del.textContent = "\u2715";
      del.title = "Tercihi sil";
      del.addEventListener("click", function () {
        if (p.id && bridge) {
          bridge.forgetPreference(String(p.id));
        }
      });
      head.appendChild(del);
      item.appendChild(head);
      var content = document.createElement("div");
      content.className = "memory-content";
      content.textContent = p.content || "";
      item.appendChild(content);
      memoryPrefList.appendChild(item);
    });
  }

  function renderMemoryList() {
    if (!memoryList) {
      return;
    }
    memoryList.innerHTML = "";
    var items = memoryState.memories || [];
    if (!items.length) {
      var empty = document.createElement("div");
      empty.className = "memory-empty";
      empty.textContent = memoryState.query
        ? "E\u015fle\u015fen an\u0131 bulunamad\u0131."
        : "Hen\u00fcz an\u0131 yok.";
      memoryList.appendChild(empty);
      return;
    }
    items.forEach(function (m) {
      memoryList.appendChild(buildMemoryItem(m));
    });
  }

  function updateMemorySearchUi() {
    var active = !!memoryState.query;
    if (memorySearchClear) {
      memorySearchClear.hidden = !active;
    }
    if (memoryCount) {
      var n = (memoryState.memories || []).length;
      memoryCount.textContent = active
        ? n + " sonu\u00e7 \u00b7 '" + memoryState.query + "'"
        : n + " kay\u0131t";
    }
  }

  function refreshMemories(keepMsg) {
    if (!bridge) {
      return;
    }
    memoryKeepMsg = !!keepMsg;
    if (memoryState.query) {
      bridge.searchMemories(memoryState.query);
    } else {
      bridge.getMemories(JSON.stringify({ limit: 200 }));
    }
  }

  function onMemoryData(json) {
    var data = {};
    try {
      data = JSON.parse(json);
    } catch (e) {
      data = {};
    }
    var op = data.op;

    if (op === "export") {
      if (!data.data) {
        setMemoryMsg("D\u0131\u015fa aktar\u0131lacak veri yok.", "error");
        return;
      }
      if (bridge && bridge.saveMemoryFile) {
        bridge.saveMemoryFile(JSON.stringify(data.data, null, 2));
      }
      return;
    }

    if (op === "search") {
      memoryState.query = data.query || "";
      memoryState.memories = data.memories || [];
      renderMemoryList();
      updateMemorySearchUi();
      if (!memoryKeepMsg) {
        setMemoryMsg(
          memoryState.memories.length + " sonu\u00e7 bulundu.",
          memoryState.memories.length ? "success" : "error"
        );
      }
      memoryKeepMsg = false;
      return;
    }

    memoryKeepMsg = false;
    memoryState.query = "";
    memoryState.memories = data.memories || [];
    memoryState.preferences = data.preferences || [];
    memoryState.stats = data.stats || {};
    memoryState.semantic = data.semantic !== false;
    if (memorySemanticToggle) {
      memorySemanticToggle.checked = !!memoryState.semantic;
    }
    renderMemoryStats();
    renderPreferences();
    renderMemoryList();
    updateMemorySearchUi();
  }

  function onMemoryActionResult(success, message) {
    setMemoryMsg(
      message || (success ? "Tamamland\u0131." : "\u0130\u015flem ba\u015far\u0131s\u0131z."),
      success ? "success" : "error"
    );
    if (success) {
      refreshMemories(true);
    }
  }

  function memorySearch() {
    var q = memorySearchInput ? (memorySearchInput.value || "").trim() : "";
    if (!q) {
      memoryClearSearch();
      return;
    }
    if (bridge) {
      bridge.searchMemories(q);
    }
  }

  function memoryClearSearch() {
    if (memorySearchInput) {
      memorySearchInput.value = "";
    }
    memoryState.query = "";
    refreshMemories();
  }

  function memoryAddPreference() {
    var text = memoryPrefInput ? (memoryPrefInput.value || "").trim() : "";
    if (!text) {
      setMemoryMsg("Tercih metni bo\u015f.", "error");
      return;
    }
    if (bridge) {
      bridge.addPreference(text);
    }
    if (memoryPrefInput) {
      memoryPrefInput.value = "";
    }
  }

  function memoryToggleSemantic() {
    if (bridge && memorySemanticToggle) {
      bridge.setMemorySemantic(!!memorySemanticToggle.checked);
    }
  }

  function memoryExport() {
    if (bridge) {
      bridge.exportMemory();
    }
  }

  function memoryImport() {
    if (bridge && bridge.loadMemoryFile) {
      bridge.loadMemoryFile();
    }
  }

  function memoryMaintenance() {
    if (bridge) {
      bridge.runMemoryMaintenance();
    }
  }

  function resetForgetAll() {
    forgetAllArmed = false;
    if (forgetAllTimer) {
      clearTimeout(forgetAllTimer);
      forgetAllTimer = null;
    }
    if (memoryForgetAllBtn) {
      memoryForgetAllBtn.textContent = "T\u00fcm\u00fcn\u00fc sil";
    }
  }

  function memoryForgetAll() {
    if (!bridge || !memoryForgetAllBtn) {
      return;
    }
    if (!forgetAllArmed) {
      forgetAllArmed = true;
      memoryForgetAllBtn.textContent = "Emin misin? T\u0131kla";
      forgetAllTimer = setTimeout(resetForgetAll, 4000);
      return;
    }
    resetForgetAll();
    bridge.forgetAllMemories();
  }

  function openMemoryModal() {
    if (!memoryModal) {
      return;
    }
    setMemoryMsg("", "");
    resetForgetAll();
    memoryState = { query: "", memories: [], stats: {}, preferences: [], semantic: false };
    if (memorySearchInput) {
      memorySearchInput.value = "";
    }
    if (memoryPrefInput) {
      memoryPrefInput.value = "";
    }
    memoryModal.hidden = false;
    refreshMemories();
    if (memorySearchInput) {
      memorySearchInput.focus();
    }
  }

  function closeMemoryModal() {
    if (!memoryModal) {
      return;
    }
    memoryModal.hidden = true;
    setMemoryMsg("", "");
    resetForgetAll();
  }

  function saveApiKeys() {
    if (!bridge) {
      return;
    }
    // Tek API gecisi: modalda tek Gemini anahtari girilir.
    var key = geminiKeyInputs[0] ? (geminiKeyInputs[0].value || "").trim() : "";
    // Evil Mode: Groq anahtari (bos birakilirsa temizlenir).
    var groqKey = groqKeyInput ? (groqKeyInput.value || "").trim() : "";

    if (!key) {
      setApiModalMsg("Bir Gemini API anahtar\u0131 girin.", "error");
      return;
    }

    apiModalSave.disabled = true;
    apiModalSave.textContent = "Kaydediliyor...";
    setApiModalMsg("", "");
    bridge.saveGeminiKeys(JSON.stringify({ gemini: key, groq: groqKey }));
  }

  function onGeminiKeyResult(success, message) {
    if (apiModalSave) {
      apiModalSave.disabled = false;
      apiModalSave.textContent = "KAYDET";
    }
    if (success) {
      setApiModalMsg(message || "Kaydedildi.", "success");
      setTimeout(function () {
        closeApiModal();
      }, 700);
    } else {
      setApiModalMsg(message || "Anahtarlar kaydedilemedi.", "error");
    }
  }

  // ---------- Evil Mode kontrol paneli (Faz 5) ----------

  var evilStopArmed = false;
  var evilStopTimer = null;

  function setEvilMsg(text, kind) {
    if (!evilMsg) {
      return;
    }
    if (!text) {
      evilMsg.hidden = true;
      evilMsg.textContent = "";
      evilMsg.className = "modal-msg";
      return;
    }
    evilMsg.textContent = text;
    evilMsg.className =
      "modal-msg " + (kind === "error" ? "modal-error" : "modal-success");
    evilMsg.hidden = false;
  }

  function appendEvilLog(text) {
    if (!evilLog) {
      return;
    }
    var row = document.createElement("div");
    row.className = "review-trace-item";
    row.textContent = "[" + new Date().toLocaleTimeString() + "] " + text;
    evilLog.appendChild(row);
    evilLog.scrollTop = evilLog.scrollHeight;
    while (evilLog.childNodes.length > 200) {
      evilLog.removeChild(evilLog.firstChild);
    }
  }

  function evilDurumClass(durum) {
    if (durum === "tamamlandi") {
      return "review-status-success";
    }
    if (durum === "hatali" || durum === "kota_bekliyor") {
      return "review-status-error";
    }
    return "review-status-pending";
  }

  // FIX-5: kisa yol gostergesi + KLASÖRÜ AÇ dugmesi.
  function evilKisaYol(yol) {
    var t = String(yol || "").replace(/[\\/]+$/, "");
    if (!t) {
      return "?";
    }
    return t.split(/[\\/]/).slice(-2).join("/");
  }

  function evilKlasorDugme(yol) {
    var btn = document.createElement("button");
    btn.className = "btn btn-secondary modal-mini-btn";
    btn.type = "button";
    btn.textContent = "KLAS\u00d6R\u00dc A\u00c7";
    btn.title = yol || "";
    btn.addEventListener("click", function () {
      evilOpenFolder(yol);
    });
    return btn;
  }

  function evilOpenFolder(yol) {
    if (!bridge || !bridge.evilOpenFolder || !yol) {
      return;
    }
    bridge.evilOpenFolder(yol);
  }

  function renderEvilStatus(data) {
    if (!data || !evilStatusChip) {
      return;
    }
    var durum = data.durum || "kapali";
    evilStatusChip.textContent = durum;
    evilStatusChip.className = "status-chip " + evilDurumClass(durum);
    var fikir = data.aktif_fikir;
    if (evilActiveIdea) {
      evilActiveIdea.textContent = fikir
        ? "Aktif: " + (fikir.slug || "?") + " — " + (fikir.asama || "-") +
          (fikir.klasor ? "  [" + fikir.klasor + "]" : "")
        : "Aktif fikir yok";
    }
    // FIX-3: geliştirmesi yarım kalmış projeler + GELİŞTİRMEYE DEVAM ET.
    if (evilResumeList) {
      evilResumeList.innerHTML = "";
      var yarim = data.yarim_projeler || [];
      if (!yarim.length) {
        var bos = document.createElement("div");
        bos.className = "evil-idea-row";
        bos.textContent = "(geliştirmesi yarım kalan proje yok)";
        evilResumeList.appendChild(bos);
      } else {
        yarim.forEach(function (k) {
          var satir = document.createElement("div");
          satir.className = "evil-idea-row";
          var rozet = document.createElement("span");
          rozet.className = "evil-idea-badge run";
          rozet.textContent = k.parca || "?";
          var ad = document.createElement("span");
          ad.textContent = k.slug || "?";
          var btn = document.createElement("button");
          btn.className = "btn btn-secondary modal-mini-btn";
          btn.type = "button";
          btn.textContent = "GEL\u0130\u015eT\u0130RMEYE DEVAM ET";
          btn.addEventListener("click", function () {
            if (!bridge || !bridge.evilResumeDevelopment) {
              return;
            }
            btn.disabled = true;
            appendEvilLog("Geliştirmeye devam: " + (k.slug || "?"));
            bridge.evilResumeDevelopment(JSON.stringify({ folder: k.klasor }));
          });
          satir.appendChild(rozet);
          satir.appendChild(ad);
          satir.appendChild(btn);
          if (k.klasor) {
            satir.appendChild(evilKlasorDugme(k.klasor));
          }
          evilResumeList.appendChild(satir);
        });
      }
    }
    if (evilIdeaList) {
      evilIdeaList.innerHTML = "";
      var hepsi = data.fikirler || [];
      hepsi.slice(-20).reverse().forEach(function (k) {
        var row = document.createElement("div");
        row.className = "evil-idea-row";
        var badge = document.createElement("span");
        var sonuc = k.sonuc || "-";
        badge.className =
          "evil-idea-badge " +
          (sonuc === "uretildi" || sonuc === "tamamlandi"
            ? "ok"
            : sonuc === "basarisiz" || sonuc === "reddedildi"
              ? "err"
              : "run");
        badge.textContent = sonuc;
        var ad = document.createElement("span");
        ad.textContent =
          evilKisaYol(k.klasor || k.slug || "?") +
          " — " +
          String(k.tarih || "").replace("T", " ").slice(0, 16);
        row.appendChild(badge);
        row.appendChild(ad);
        if (k.klasor) {
          row.appendChild(evilKlasorDugme(k.klasor));
        }
        evilIdeaList.appendChild(row);
      });
      if (evilIdeaCount) {
        evilIdeaCount.textContent = hepsi.length + " kayıt";
      }
    }
  }

  function resetEvilStop() {
    evilStopArmed = false;
    if (evilStopTimer) {
      clearTimeout(evilStopTimer);
      evilStopTimer = null;
    }
    if (evilStopBtn) {
      evilStopBtn.textContent = "EV\u0130L MODU DURDUR";
    }
  }

  function openEvilModal() {
    if (!evilModal) {
      return;
    }
    setEvilMsg("", "");
    evilModal.hidden = false;
    if (!bridge || !bridge.evilStatus) {
      return;
    }
    bridge.evilStatus(function (json) {
      var data = {};
      try {
        data = JSON.parse(json);
      } catch (e) {
        data = {};
      }
      renderEvilStatus(data);
      var ayar = data.ayarlar || {};
      if (evilGroqKey) {
        evilGroqKey.value = ayar.groq_key || "";
      }
      if (evilGroqModel) {
        evilGroqModel.value = ayar.groq_model || "";
      }
      if (evilRoot) {
        evilRoot.value = ayar.root || "";
      }
      if (evilDailyLimit) {
        evilDailyLimit.value = ayar.daily_limit || 3;
      }
      if (evilAutoLaunch) {
        evilAutoLaunch.checked = ayar.auto_launch !== false;
      }
    });
  }

  function closeEvilModal() {
    if (!evilModal) {
      return;
    }
    evilModal.hidden = true;
    setEvilMsg("", "");
    resetEvilStop();
  }

  function evilStart() {
    if (!bridge || !bridge.evilStart) {
      return;
    }
    if (evilStartBtn) {
      evilStartBtn.disabled = true;
      evilStartBtn.textContent = "\u00c7ALI\u015eIYOR...";
    }
    setEvilMsg("", "");
    // FIX-2: gelistirme suruyorsa sunucu tarafi engeller; force acik onay icin.
    bridge.evilStart(JSON.stringify({ force: false }));
  }

  function evilPause() {
    if (bridge && bridge.evilPause) {
      bridge.evilPause();
    }
  }

  function evilStop() {
    if (!bridge || !bridge.evilStop || !evilStopBtn) {
      return;
    }
    if (!evilStopArmed) {
      evilStopArmed = true;
      evilStopBtn.textContent = "Emin misin? T\u0131kla";
      evilStopTimer = setTimeout(resetEvilStop, 4000);
      return;
    }
    resetEvilStop();
    bridge.evilStop();
  }

  function evilSaveSettings() {
    if (!bridge || !bridge.evilSaveSettings) {
      return;
    }
    var payload = {
      groq_key: evilGroqKey ? (evilGroqKey.value || "").trim() : "",
      groq_model: evilGroqModel ? (evilGroqModel.value || "").trim() : "",
      root: evilRoot ? (evilRoot.value || "").trim() : "",
      daily_limit: evilDailyLimit ? parseInt(evilDailyLimit.value || "0", 10) : 0,
      auto_launch: evilAutoLaunch ? !!evilAutoLaunch.checked : true,
    };
    if (evilSettingsSave) {
      evilSettingsSave.disabled = true;
    }
    setEvilMsg("", "");
    bridge.evilSaveSettings(JSON.stringify(payload));
  }

  function onEvilSettingsResult(success, message) {
    if (evilSettingsSave) {
      evilSettingsSave.disabled = false;
    }
    setEvilMsg(
      message || (success ? "Kaydedildi." : "Kaydedilemedi."),
      success ? "success" : "error"
    );
  }

  function onEvilStatusChanged(json) {
    var data = {};
    try {
      data = JSON.parse(json);
    } catch (e) {
      data = {};
    }
    renderEvilStatus(data);
  }

  function onEvilLog(text) {
    appendEvilLog(text);
  }

  function onEvilCycleResult(success, message) {
    if (evilStartBtn) {
      evilStartBtn.disabled = false;
      evilStartBtn.textContent = "BA\u015eLAT";
    }
    setEvilMsg(message || "", success ? "success" : "error");
  }

  function onEvilLaunchResult(success, message) {
    if (message) {
      appendEvilLog(message);
    }
  }

  function onEvilFolderResult(success, message) {
    appendEvilLog(message || (success ? "Klas\u00f6r a\u00e7\u0131ld\u0131." : "Klas\u00f6r a\u00e7\u0131lamad\u0131."));
  }

  // ---------- Ust bar: proje klasoru degistir (YENI PROJE) ----------

  function switchProjectFolder() {
    if (!bridge || !topbarFolderBtn) {
      return;
    }
    topbarFolderBtn.disabled = true;
    bridge.switchProjectFolder(function (resJson) {
      topbarFolderBtn.disabled = false;
      var data = {};
      try {
        data = JSON.parse(resJson);
      } catch (e) {
        data = {};
      }
      if (!data || data.cancelled) {
        return;
      }
      if (!data.success) {
        appendMessage("ai", "Proje klas\u00f6r\u00fc de\u011fi\u015ftirilemedi: " + (data.error || "bilinmeyen hata"), true);
        return;
      }

      // Yeni proje: sohbet gecmisi ve panel temizlenir, terminal yenilenir.
      currentFolder = data.folder;
      setTopbarFolder(data.folder, data.name);
      if (chatMessages) {
        chatMessages.innerHTML = "";
      }
      resetReviewPanel();
      closeMemoryModal();
      appendTrace("Yeni proje klas\u00f6r\u00fc: " + data.folder, "ok");
      if (data.term_error) {
        appendMessage("ai", data.term_error, true);
      }
      var term = terminals[1];
      if (term && term.clear) {
        try {
          term.clear();
        } catch (e) {
          /* ignore */
        }
      }
      appendMessage(
        "ai",
        "Yeni proje klas\u00f6r\u00fc se\u00e7ildi: " + data.folder +
          "\nOpenCode terminali ve git i\u015flemleri art\u0131k bu klas\u00f6rde \u00e7al\u0131\u015f\u0131yor."
      );
    });
  }

  // ---------- Terminal paste support ----------

  function normalizePasteText(text) {
    return String(text || "")
      .replace(/\r\n/g, "\n")
      .replace(/\r/g, "\n")
      .replace(/\n/g, "\r");
  }

  function readClipboardText() {
    if (navigator.clipboard && navigator.clipboard.readText) {
      return navigator.clipboard
        .readText()
        .then(function (t) {
          return t || "";
        })
        .catch(function () {
          return Promise.reject(new Error("clipboard-unavailable"));
        });
    }
    return Promise.reject(new Error("clipboard-unavailable"));
  }

  function deliverPaste(id, text) {
    text = normalizePasteText(text);
    if (!text) {
      return;
    }
    var now = Date.now();
    var prev = lastPaste[id];
    if (prev && now - prev.time < 400 && prev.text === text) {
      return;
    }
    lastPaste[id] = { time: now, text: text };
    if (bracketedPaste[id]) {
      text = "\x1b[200~" + text + "\x1b[201~";
    }
    try {
      bridge.writeTerminal(id, text);
    } catch (e) {
      /* ignore */
    }
  }

  function hidePasteRow() {
    if (termPasteRow) {
      termPasteRow.hidden = true;
    }
  }

  function showPasteRow() {
    if (!termPasteRow) {
      return;
    }
    termPasteRow.hidden = false;
    if (termPasteInput) {
      termPasteInput.value = "";
    }
    try {
      if (termPasteInput) {
        termPasteInput.focus();
        document.execCommand("paste");
      }
    } catch (e) {
      /* ignore */
    }
  }

  function pasteFromClipboard(id) {
    readClipboardText()
      .then(function (t) {
        if (t) {
          deliverPaste(id, t);
        } else {
          showPasteRow();
        }
      })
      .catch(function () {
        showPasteRow();
      });
  }

  // ---------- Terminals / xterm ----------

  function fitTerminal(id) {
    var term = terminals[id];
    if (!term) {
      return;
    }
    if (FA) {
      try {
        fitAddons[id].fit();
      } catch (e) {
        /* keep last size */
      }
    } else {
      var dims = proposeDimensions(id);
      if (dims) {
        term.resize(dims.cols, dims.rows);
      }
    }
    try {
      bridge.resizeTerminal(id, term.cols, term.rows);
    } catch (e) {
      /* ignore */
    }
  }

  function proposeDimensions(id) {
    var host = document.getElementById("term" + id);
    var term = terminals[id];
    if (!host || !term) {
      return null;
    }
    if (FA) {
      try {
        return fitAddons[id].proposeDimensions();
      } catch (e) {
        return null;
      }
    }
    var metrics = charMetrics();
    return {
      cols: Math.max(2, Math.floor(host.clientWidth / metrics.width)),
      rows: Math.max(2, Math.floor(host.clientHeight / metrics.height)),
    };
  }

  function charMetrics() {
    var probe = document.createElement("div");
    probe.style.cssText =
      "position:absolute;visibility:hidden;left:-9999px;" +
      "font-family:'Courier New',Courier,monospace;font-size:13px;line-height:16px;";
    probe.textContent = "MMMMMMMMMM";
    document.body.appendChild(probe);
    var width = probe.getBoundingClientRect().width / 10;
    var height = parseFloat(getComputedStyle(probe).lineHeight) || 16;
    document.body.removeChild(probe);
    return { width: width, height: height };
  }

  function makeTerminal(id) {
    var term = new Terminal({
      cursorBlink: true,
      fontSize: 13,
      fontFamily: "'Courier New', Courier, monospace",
      theme: {
        background: "#000000",
        foreground: "#d4d4d4",
        cursor: "#d4d4d4",
        selectionBackground: "#264f78",
      },
      scrollback: 5000,
    });
    if (FA) {
      var addon = new FA();
      term.loadAddon(addon);
      fitAddons[id] = addon;
    }
    var host = document.getElementById("term" + id);
    term.open(host);
    term.onData(function (data) {
      try {
        bridge.writeTerminal(id, data);
      } catch (e) {
        /* ignore */
      }
    });
    term.attachCustomKeyEventHandler(function (ev) {
      if (ev.type !== "keydown") {
        return true;
      }
      var key = ev.key ? ev.key.toLowerCase() : "";
      var isPasteShortcut =
        ((ev.ctrlKey || ev.metaKey) && key === "v") ||
        (ev.shiftKey && key === "insert");
      if (isPasteShortcut) {
        ev.preventDefault();
        pasteFromClipboard(id);
        return false;
      }
      return true;
    });
    host.addEventListener(
      "paste",
      function (ev) {
        var text = "";
        if (ev.clipboardData && ev.clipboardData.getData) {
          try {
            text = ev.clipboardData.getData("text/plain") || "";
          } catch (e) {
            text = "";
          }
        }
        ev.preventDefault();
        ev.stopPropagation();
        if (text) {
          deliverPaste(id, text);
        } else {
          pasteFromClipboard(id);
        }
      },
      true
    );
    if (window.ResizeObserver) {
      var observer = new ResizeObserver(function () {
        requestAnimationFrame(function () {
          fitTerminal(id);
        });
      });
      observer.observe(host);
    }
    terminals[id] = term;
    fitTerminal(id);
    return term;
  }

  function initTerminalsIfNeeded() {
    setLoadingChat(false);
    if (terminals[1]) {
      requestAnimationFrame(function () {
        fitTerminal(1);
      });
      return;
    }
    makeTerminal(1);
    var t1 = terminals[1];
    requestAnimationFrame(function () {
      fitTerminal(1);
      bridge.startTerminals(t1.cols, t1.rows);
    });
  }

  // ---------- Chat ----------

  function appendMessage(role, text, isError) {
    var el = document.createElement("div");
    el.className = "msg " + (role === "user" ? "msg-user" : "msg-ai") + (isError ? " msg-error" : "");
    var label = document.createElement("div");
    label.className = "msg-role";
    label.textContent = role === "user" ? "You" : "Agent Solis";
    var body = document.createElement("div");
    body.className = "msg-text";
    body.textContent = text;
    el.appendChild(label);
    el.appendChild(body);
    chatMessages.appendChild(el);
    chatMessages.scrollTop = chatMessages.scrollHeight;
    return el;
  }

  function setLoadingChat(isLoading) {
    chatSendBtn.disabled = isLoading;
    chatInput.disabled = isLoading;
  }

  function sendChat() {
    var text = chatInput.value.trim();
    if (!text || chatSendBtn.disabled) {
      return;
    }
    chatInput.value = "";
    appendMessage("user", text);
    setLoadingChat(true);
    try {
      bridge.chatSend(text);
    } catch (e) {
      setLoadingChat(false);
      appendMessage("ai", "AI request failed.", true);
    }
    chatInput.focus();
  }

  function onChatResult(success, result) {
    setLoadingChat(false);
    if (success) {
      appendMessage("ai", result);
    } else {
      appendMessage("ai", result || "AI request failed.", true);
    }
    chatInput.focus();
  }

  // ---------- Otonom izleme (review panel altı) ----------

  var TRACE_KINDS = ["ok", "warn", "err", "info"];

  function appendTrace(text, kind) {
    if (!reviewTraceLog) {
      return;
    }
    var cls = TRACE_KINDS.indexOf(kind) !== -1 ? kind : "info";
    var item = document.createElement("div");
    item.className = "review-trace-item trace-" + cls;
    var time = document.createElement("span");
    time.className = "trace-time";
    var d = new Date();
    var pad = function (n) {
      return (n < 10 ? "0" : "") + n;
    };
    time.textContent = pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
    var msg = document.createElement("span");
    msg.textContent = text;
    item.appendChild(time);
    item.appendChild(msg);
    reviewTraceLog.appendChild(item);
    reviewTraceLog.scrollTop = reviewTraceLog.scrollHeight;
  }

  // ---------- Review panel ----------

  var reviewIdle = document.getElementById("review-idle");
  var reviewReject = document.getElementById("review-reject-input");
  var reviewStatus = document.getElementById("review-status");
  var reviewStatusText = document.getElementById("review-status-text");
  var reviewPromptBox = document.getElementById("review-prompt-box");
  var reviewPromptOutput = document.getElementById("review-prompt-output");
  var reviewApproveBtn = document.getElementById("review-approve-btn");
  var reviewRejectBtn = document.getElementById("review-reject-btn");
  var reviewSendBtn = document.getElementById("review-send-btn");
  var reviewCancelBtn = document.getElementById("review-cancel-btn");
  var reviewDoneBtn = document.getElementById("review-done-btn");
  var reviewFeedbackInput = document.getElementById("review-feedback-input");
  var reviewTraceLog = document.getElementById("review-trace-log");

  // ---------- TAM / YARI OTONOM mod seçici ----------

  var modeFullBtn = document.getElementById("mode-full-btn");
  var modeSemiBtn = document.getElementById("mode-semi-btn");
  var currentReviewMode = "full";

  function setReviewMode(mode) {
    currentReviewMode = mode === "semi" ? "semi" : "full";
    modeFullBtn.classList.toggle("active", currentReviewMode === "full");
    modeSemiBtn.classList.toggle("active", currentReviewMode === "semi");
    if (bridge) {
      bridge.setAutonomousMode(currentReviewMode);
    }
  }

  // UI state machine: IDLE / REJECT_INPUT / CHECKPOINT_SAVING /
  // (APPROVED shown as status) / FIX_PROMPT_GENERATING / FIX_PROMPT_READY / ERROR
  var reviewBusy = false;

  function resetReviewPanel() {
    reviewBusy = false;
    reviewPromptOutput.value = "";
    showReviewState("IDLE");
    showReviewStatus("", "");
  }

  function showReviewState(state) {
    reviewIdle.hidden = state !== "IDLE";
    reviewReject.hidden = state !== "REJECT_INPUT";
    reviewPromptBox.hidden = state !== "FIX_PROMPT_READY";
    if (state === "REJECT_INPUT") {
      reviewFeedbackInput.value = "";
      reviewFeedbackInput.focus();
    }
  }

  function showReviewStatus(text, kind) {
    if (!text) {
      reviewStatus.hidden = true;
      reviewStatusText.textContent = "";
      reviewStatus.className = "review-status";
      return;
    }
    reviewStatus.hidden = false;
    reviewStatusText.textContent = text;
    reviewStatus.className =
      "review-status review-status-" + (kind || "pending");
  }

  function setReviewBusy(busy) {
    reviewBusy = busy;
    [reviewApproveBtn, reviewRejectBtn, reviewSendBtn, reviewCancelBtn, reviewDoneBtn]
      .forEach(function (btn) {
        btn.disabled = busy;
      });
    reviewFeedbackInput.disabled = busy;
    reviewApproveBtn.classList.toggle("review-working", busy);
    reviewRejectBtn.classList.toggle("review-working", busy);
  }

  function handleReviewApprove() {
    if (reviewBusy) {
      return;
    }
    resetReviewPanel();
    setReviewBusy(true);
    showReviewState("CHECKPOINT_SAVING");
    showReviewStatus("Checkpoint olu\u015furuluyor...", "pending");
    bridge.reviewApprove();
  }

  function onReviewApprove(success, payloadJson) {
    var data = {};
    try {
      data = JSON.parse(payloadJson);
    } catch (e) {
      data = {};
    }
    setReviewBusy(false);
    if (success && data.success && data.hash) {
      showReviewState("IDLE");
      showReviewStatus(
        "\u2713 APPROVED \u00b7 Checkpoint saved \u00b7 " + data.hash.substring(0, 8),
        "success"
      );
    } else {
      showReviewState("IDLE");
      showReviewStatus("\u2717 " + (data.error || "Checkpoint olu\u015fturulamad\u0131."), "error");
    }
  }

  function handleReviewReject() {
    if (reviewBusy) {
      return;
    }
    showReviewState("REJECT_INPUT");
    showReviewStatus("", "");
  }

  function handleReviewCancel() {
    if (reviewBusy) {
      return;
    }
    showReviewState("IDLE");
    showReviewStatus("", "");
  }

  function handleReviewSend() {
    if (reviewBusy) {
      return;
    }
    var text = reviewFeedbackInput.value.trim();
    if (!text) {
      showReviewStatus("Feedback bo\u015f olamaz.", "error");
      reviewFeedbackInput.focus();
      return;
    }
    setReviewBusy(true);
    showReviewState("FIX_PROMPT_GENERATING");
    showReviewStatus("AI FIX PROMPT olu\u015fturuyor...", "pending");
    bridge.reviewFeedback(text);
  }

  function onReviewFeedback(success, payloadJson) {
    var data = {};
    try {
      data = JSON.parse(payloadJson);
    } catch (e) {
      data = {};
    }
    setReviewBusy(false);
    if (success && data.success && data.prompt) {
      reviewPromptOutput.value = data.prompt;
      showReviewState("FIX_PROMPT_READY");
      showReviewStatus("\u2713 FIX PROMPT haz\u0131r \u2014 OpenCode Agent\u2019a g\u00f6ndermek i\u00e7in kopyala.", "success");
    } else {
      showReviewState("IDLE");
      showReviewStatus("\u2717 " + (data.error || "FIX PROMPT olu\u015fturulamad\u0131."), "error");
    }
  }

  function handleReviewDone() {
    if (reviewBusy) {
      return;
    }
    showReviewState("IDLE");
    reviewPromptOutput.value = "";
    showReviewStatus("", "");
  }

  reviewApproveBtn.addEventListener("click", handleReviewApprove);
  reviewRejectBtn.addEventListener("click", handleReviewReject);
  reviewSendBtn.addEventListener("click", handleReviewSend);
  reviewCancelBtn.addEventListener("click", handleReviewCancel);
  reviewDoneBtn.addEventListener("click", handleReviewDone);
  modeFullBtn.addEventListener("click", function () {
    setReviewMode("full");
  });
  modeSemiBtn.addEventListener("click", function () {
    setReviewMode("semi");
  });

  // ---------- Routing ----------

  function routeByState(state) {
    if (state === "READY") {
      showScreen("main");
      hidePasteRow();
      resetReviewPanel();
      initTerminalsIfNeeded();
    } else if (state === "GEMINI_CONFIGURED") {
      showScreen("workspace");
      loadWorkspaceStatus();
    } else {
      showScreen("setup");
    }
  }

  saveBtn.addEventListener("click", handleSaveContinue);
  apiKeyInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter") {
      handleSaveContinue();
    }
  });
  selectFolderBtn.addEventListener("click", selectFolder);
  enterAppBtn.addEventListener("click", continueToApp);
  if (topbarApiBtn) {
    topbarApiBtn.addEventListener("click", openApiModal);
  }
  if (topbarFolderBtn) {
    topbarFolderBtn.addEventListener("click", switchProjectFolder);
  }
  if (apiModalClose) {
    apiModalClose.addEventListener("click", closeApiModal);
  }
  if (apiModalSave) {
    apiModalSave.addEventListener("click", saveApiKeys);
  }
  if (apiModal) {
    apiModal.addEventListener("click", function (ev) {
      if (ev.target === apiModal) {
        closeApiModal();
      }
    });
  }
  if (topbarMemoryBtn) {
    topbarMemoryBtn.addEventListener("click", openMemoryModal);
  }
  if (memoryModalClose) {
    memoryModalClose.addEventListener("click", closeMemoryModal);
  }
  if (memoryModal) {
    memoryModal.addEventListener("click", function (ev) {
      if (ev.target === memoryModal) {
        closeMemoryModal();
      }
    });
  }
  if (topbarEvilBtn) {
    topbarEvilBtn.addEventListener("click", openEvilModal);
  }
  if (analyzeBtn) {
    analyzeBtn.addEventListener("click", function () {
      if (bridge) {
        bridge.openAnalysisWindow();
      }
    });
  }
  if (evilModalClose) {
    evilModalClose.addEventListener("click", closeEvilModal);
  }
  if (evilModal) {
    evilModal.addEventListener("click", function (ev) {
      if (ev.target === evilModal) {
        closeEvilModal();
      }
    });
  }
  if (evilStartBtn) {
    evilStartBtn.addEventListener("click", evilStart);
  }
  if (evilPauseBtn) {
    evilPauseBtn.addEventListener("click", evilPause);
  }
  if (evilStopBtn) {
    evilStopBtn.addEventListener("click", evilStop);
  }
  if (evilSettingsSave) {
    evilSettingsSave.addEventListener("click", evilSaveSettings);
  }
  if (evilOpenRootBtn) {
    evilOpenRootBtn.addEventListener("click", function () {
      evilOpenFolder(evilRoot ? (evilRoot.value || "").trim() : "");
    });
  }
  if (memorySearchBtn) {
    memorySearchBtn.addEventListener("click", memorySearch);
  }
  if (memorySearchClear) {
    memorySearchClear.addEventListener("click", memoryClearSearch);
  }
  if (memorySearchInput) {
    memorySearchInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        memorySearch();
      }
    });
  }
  if (memoryPrefAdd) {
    memoryPrefAdd.addEventListener("click", memoryAddPreference);
  }
  if (memoryPrefInput) {
    memoryPrefInput.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        memoryAddPreference();
      }
    });
  }
  if (memorySemanticToggle) {
    memorySemanticToggle.addEventListener("change", memoryToggleSemantic);
  }
  if (memoryExportBtn) {
    memoryExportBtn.addEventListener("click", memoryExport);
  }
  if (memoryImportBtn) {
    memoryImportBtn.addEventListener("click", memoryImport);
  }
  if (memoryMaintenanceBtn) {
    memoryMaintenanceBtn.addEventListener("click", memoryMaintenance);
  }
  if (memoryForgetAllBtn) {
    memoryForgetAllBtn.addEventListener("click", memoryForgetAll);
  }
  document.addEventListener("keydown", function (ev) {
    if (ev.key !== "Escape") {
      return;
    }
    if (memoryModal && !memoryModal.hidden) {
      closeMemoryModal();
      return;
    }
    if (apiModal && !apiModal.hidden) {
      closeApiModal();
    }
  });
  if (termPasteBtn) {
    termPasteBtn.addEventListener("click", function () {
      pasteFromClipboard(1);
    });
  }
  if (termPasteSend) {
    termPasteSend.addEventListener("click", function () {
      deliverPaste(1, termPasteInput && termPasteInput.value);
      hidePasteRow();
      var term = terminals[1];
      if (term && term.focus) {
        term.focus();
      }
    });
  }
  if (termPasteCancel) {
    termPasteCancel.addEventListener("click", function () {
      hidePasteRow();
      var term = terminals[1];
      if (term && term.focus) {
        term.focus();
      }
    });
  }
  if (termPasteInput) {
    termPasteInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && !e.shiftKey) {
        e.preventDefault();
        deliverPaste(1, termPasteInput.value);
        hidePasteRow();
        var term = terminals[1];
        if (term && term.focus) {
          term.focus();
        }
      }
    });
  }
  chatSendBtn.addEventListener("click", sendChat);
  chatInput.addEventListener("keydown", function (e) {
    if (e.key === "Enter") {
      sendChat();
    }
  });

  function onTerminalData(termId, text) {
    var term = terminals[termId];
    if (term) {
      term.write(text);
    }
    var data = text || "";
    if (data.indexOf("\x1b[?2004h") !== -1) {
      bracketedPaste[termId] = true;
    }
    if (data.indexOf("\x1b[?2004l") !== -1) {
      bracketedPaste[termId] = false;
    }
  }

  function onViewportResized() {
    Object.keys(terminals).forEach(function (id) {
      requestAnimationFrame(function () {
        fitTerminal(parseInt(id, 10));
      });
    });
  }

  new QWebChannel(qt.webChannelTransport, function (channel) {
    bridge = channel.objects.bridge;
    window.agentBridge = bridge;
    window.agentTerms = terminals;
    bridge.apiKeyResult.connect(onApiKeyResult);
    bridge.geminiKeyResult.connect(onGeminiKeyResult);
    bridge.memoryData.connect(onMemoryData);
    bridge.memoryActionResult.connect(onMemoryActionResult);
    bridge.terminalData.connect(onTerminalData);
    bridge.chatResult.connect(onChatResult);
    bridge.reviewApproveResult.connect(onReviewApprove);
    bridge.reviewFeedbackResult.connect(onReviewFeedback);
    bridge.agentTrace.connect(appendTrace);
    bridge.viewportResized.connect(onViewportResized);
    // Evil Mode (Faz 5): panel sinyalleri.
    bridge.evilStatusChanged.connect(onEvilStatusChanged);
    bridge.evilLog.connect(onEvilLog);
    bridge.evilCycleResult.connect(onEvilCycleResult);
    bridge.evilLaunchResult.connect(onEvilLaunchResult);
    bridge.evilSettingsResult.connect(onEvilSettingsResult);
    bridge.evilFolderResult.connect(onEvilFolderResult);

    bridge.getState(function (stateJson) {
      try {
        var parsedState = JSON.parse(stateJson);
        setupState = parsedState.state || "FIRST_RUN";
        if (parsedState.autonomous_mode) {
          setReviewMode(parsedState.autonomous_mode);
        }
      } catch (e) {
        setupState = "FIRST_RUN";
      }
      routeByState(setupState);
      if (setupState === "READY") {
        // Ust barda aktif proje klasoru gorunsun.
        bridge.getWorkspaceStatus(function (statusJson) {
          try {
            var ws = JSON.parse(statusJson);
            if (ws && ws.configured && ws.folder) {
              setTopbarFolder(ws.folder);
            }
          } catch (e) {
            /* ignore */
          }
        });
      }
    });
  });
})();
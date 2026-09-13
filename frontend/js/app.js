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
    } else {
      currentFolder = "";
      folderStatus.textContent = FOLDER_STATE.pending;
      folderStatus.className = "status-chip status-pending";
      folderPath.textContent = "No folder selected.";
      enterAppBtn.disabled = true;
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
    label.textContent = role === "user" ? "You" : "AgentSpace";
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
    bridge.terminalData.connect(onTerminalData);
    bridge.chatResult.connect(onChatResult);
    bridge.reviewApproveResult.connect(onReviewApprove);
    bridge.reviewFeedbackResult.connect(onReviewFeedback);
    bridge.agentTrace.connect(appendTrace);
    bridge.viewportResized.connect(onViewportResized);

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
    });
  });
})();
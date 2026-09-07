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
    initTerminalsIfNeeded();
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
    if (terminals[1] && terminals[2]) {
      requestAnimationFrame(function () {
        fitTerminal(1);
        fitTerminal(2);
      });
      return;
    }
    makeTerminal(1);
    makeTerminal(2);
    var t1 = terminals[1];
    var t2 = terminals[2];
    requestAnimationFrame(function () {
      fitTerminal(1);
      fitTerminal(2);
      var cols = Math.max(t1.cols, t2.cols);
      var rows = Math.max(t1.rows, t2.rows);
      bridge.startTerminals(cols, rows);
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
      appendMessage("ai", "Gemini API request failed.", true);
    }
    chatInput.focus();
  }

  function onChatResult(success, result) {
    setLoadingChat(false);
    if (success) {
      appendMessage("ai", result);
    } else {
      appendMessage("ai", result || "Gemini API request failed.", true);
    }
    chatInput.focus();
  }

  // ---------- Routing ----------

  function routeByState(state) {
    if (state === "READY") {
      showScreen("main");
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
    bridge.viewportResized.connect(onViewportResized);

    bridge.getState(function (stateJson) {
      try {
        setupState = JSON.parse(stateJson).state || "FIRST_RUN";
      } catch (e) {
        setupState = "FIRST_RUN";
      }
      routeByState(setupState);
    });
  });
})();
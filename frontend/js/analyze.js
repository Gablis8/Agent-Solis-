(function () {
  "use strict";

  var TERM_ID = 2; // backend.terminal_manager.TERM_ANALIZ

  var bridge = null;
  var terminal = null;
  var fitAddon = null;
  var FA = (window.FitAddon && window.FitAddon.FitAddon) || window.FitAddon || null;
  var bracketedPaste = false;
  var lastPaste = null;
  var busy = false;
  var projectName = "";

  var projectEl = document.getElementById("analyze-project");
  var termHost = document.getElementById("term2");
  var pasteBtn = document.getElementById("term-paste-btn");
  var btn = document.getElementById("analyze-btn");
  var statusEl = document.getElementById("analyze-status");
  var resultEl = document.getElementById("analyze-result");
  var hintEl = document.getElementById("analyze-hint");

  // ---------- Pano yardımcıları ----------

  function readClipboardText() {
    if (navigator.clipboard && navigator.clipboard.readText) {
      return navigator.clipboard.readText().catch(function () {
        return Promise.reject(new Error("clipboard-unavailable"));
      });
    }
    return Promise.reject(new Error("clipboard-unavailable"));
  }

  function normalizePasteText(text) {
    if (!text) {
      return "";
    }
    return String(text).replace(/\r\n/g, "\n").replace(/\r/g, "\n");
  }

  function deliverPaste(text) {
    text = normalizePasteText(text);
    if (!text) {
      return;
    }
    var now = Date.now();
    if (lastPaste && now - lastPaste.time < 400 && lastPaste.text === text) {
      return;
    }
    lastPaste = { time: now, text: text };
    if (bracketedPaste) {
      text = "\x1b[200~" + text + "\x1b[201~";
    }
    try {
      bridge.writeTerminal(TERM_ID, text);
    } catch (e) {
      /* ignore */
    }
  }

  function pasteFromClipboard() {
    readClipboardText()
      .then(function (t) {
        if (t) {
          deliverPaste(t);
        }
      })
      .catch(function () {
        /* ignore */
      });
  }

  // ---------- Terminal ----------

  function fitTerminal() {
    if (!terminal) {
      return;
    }
    if (FA && fitAddon) {
      try {
        fitAddon.fit();
      } catch (e) {
        /* keep last size */
      }
    }
    try {
      bridge.resizeTerminal(TERM_ID, terminal.cols, terminal.rows);
    } catch (e) {
      /* ignore */
    }
  }

  function makeTerminal() {
    terminal = new Terminal({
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
      fitAddon = new FA();
      terminal.loadAddon(fitAddon);
    }
    terminal.open(termHost);
    terminal.onData(function (data) {
      try {
        bridge.writeTerminal(TERM_ID, data);
      } catch (e) {
        /* ignore */
      }
    });
    terminal.attachCustomKeyEventHandler(function (ev) {
      if (ev.type !== "keydown") {
        return true;
      }
      var key = ev.key ? ev.key.toLowerCase() : "";
      var isPasteShortcut =
        ((ev.ctrlKey || ev.metaKey) && key === "v") ||
        (ev.shiftKey && key === "insert");
      if (isPasteShortcut) {
        ev.preventDefault();
        pasteFromClipboard();
        return false;
      }
      return true;
    });
    termHost.addEventListener(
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
          deliverPaste(text);
        } else {
          pasteFromClipboard();
        }
      },
      true
    );
    if (window.ResizeObserver) {
      var observer = new ResizeObserver(function () {
        requestAnimationFrame(fitTerminal);
      });
      observer.observe(termHost);
    }
    requestAnimationFrame(function () {
      fitTerminal();
      try {
        bridge.startTerminal(terminal.cols, terminal.rows);
      } catch (e) {
        /* ignore */
      }
    });
  }

  // ---------- Sonuç görselleştirme ----------

  function formatScore(v) {
    var n = Number(v);
    if (isNaN(n)) {
      return String(v);
    }
    return String(Math.round(n * 10) / 10);
  }

  function buildMessage(text, isError) {
    var el = document.createElement("div");
    el.className = isError ? "analyze-error" : "analyze-status";
    el.textContent = text;
    return el;
  }

  function buildScoreRow(c) {
    var row = document.createElement("div");
    row.className = "score-row";

    var top = document.createElement("div");
    top.className = "score-row-top";
    var label = document.createElement("span");
    label.className = "score-label";
    label.textContent = c.label || c.key || "?";
    var val = document.createElement("span");
    val.className = "score-val";
    val.textContent = formatScore(c.score) + "/10";
    top.appendChild(label);
    top.appendChild(val);

    var track = document.createElement("div");
    track.className = "score-track";
    var fill = document.createElement("div");
    fill.className = "score-fill";
    var pct = Math.max(0, Math.min(100, (Number(c.score) || 0) * 10));
    fill.style.width = pct + "%";
    track.appendChild(fill);

    row.appendChild(top);
    row.appendChild(track);

    if (c.note) {
      var note = document.createElement("div");
      note.className = "score-note";
      note.textContent = c.note;
      row.appendChild(note);
    }
    return row;
  }

  function buildScoreCards(cats, average) {
    var wrap = document.createElement("div");
    wrap.className = "score-wrap";

    var head = document.createElement("div");
    head.className = "score-head";
    var title = document.createElement("span");
    title.className = "score-title";
    title.textContent = "UI İmaj Değerlendirmesi";
    head.appendChild(title);
    if (typeof average === "number") {
      var avg = document.createElement("span");
      avg.className = "score-average";
      avg.textContent = "Ortalama " + formatScore(average) + "/10";
      head.appendChild(avg);
    }
    wrap.appendChild(head);

    var list = document.createElement("div");
    list.className = "score-list";
    cats.forEach(function (c) {
      list.appendChild(buildScoreRow(c));
    });
    wrap.appendChild(list);
    return wrap;
  }

  function buildRawText(text) {
    var wrap = document.createElement("div");
    wrap.className = "raw-wrap";
    var label = document.createElement("div");
    label.className = "raw-label";
    label.textContent = "Ham çıktı (Flash Lite)";
    wrap.appendChild(label);
    var pre = document.createElement("pre");
    pre.className = "raw-text";
    pre.textContent = text;
    wrap.appendChild(pre);
    return wrap;
  }

  function renderResult(payloadText) {
    var data = {};
    try {
      data = JSON.parse(payloadText) || {};
    } catch (e) {
      data = { success: false, error: "Sonuç çözümlenemedi." };
    }
    setBusy(false);
    if (hintEl) {
      hintEl.hidden = true;
    }
    resultEl.hidden = false;
    resultEl.innerHTML = "";

    if (!data.success) {
      resultEl.appendChild(buildMessage(data.error || "Analiz başarısız oldu.", true));
      return;
    }

    var cats = data.categories;
    if (cats && cats.length) {
      resultEl.appendChild(buildScoreCards(cats, data.average));
    }
    var text = data.text || data.output || "";
    if (text) {
      resultEl.appendChild(buildRawText(text));
    }
    if (!(cats && cats.length) && !text) {
      resultEl.appendChild(buildMessage("Sonuç alınamadı.", true));
    }
  }

  function setBusy(b) {
    busy = b;
    btn.disabled = b;
    btn.textContent = b ? "ANALİZ EDİLİYOR…" : "ANALİZ ET";
    statusEl.hidden = !b;
    if (b) {
      statusEl.textContent = "Ajan frontend/UI'yi inceliyor… (bu biraz sürebilir)";
    }
  }

  function onTerminalData(termId, text) {
    if (termId !== TERM_ID) {
      return;
    }
    if (terminal) {
      terminal.write(text);
    }
    var data = text || "";
    if (data.indexOf("\x1b[?2004h") !== -1) {
      bracketedPaste = true;
    }
    if (data.indexOf("\x1b[?2004l") !== -1) {
      bracketedPaste = false;
    }
  }

  function loadProjectInfo() {
    try {
      bridge.getProjectInfo(function (json) {
        try {
          var info = JSON.parse(json) || {};
          projectName = info.name || "";
          projectEl.textContent = info.folder || "—";
          projectEl.title = info.folder || "";
        } catch (e) {
          /* ignore */
        }
      });
    } catch (e) {
      /* ignore */
    }
  }

  // ---------- Başlat ----------

  btn.addEventListener("click", function () {
    if (busy || !bridge) {
      return;
    }
    setBusy(true);
    resultEl.hidden = true;
    try {
      bridge.analizEt(projectName);
    } catch (e) {
      renderResult(JSON.stringify({ success: false, error: "analizEt çağrısı başarısız." }));
    }
  });

  if (pasteBtn) {
    pasteBtn.addEventListener("click", pasteFromClipboard);
  }

  new QWebChannel(qt.webChannelTransport, function (channel) {
    bridge = channel.objects.bridge;
    bridge.terminalData.connect(onTerminalData);
    bridge.analizResult.connect(renderResult);
    loadProjectInfo();
    makeTerminal();
  });
})();

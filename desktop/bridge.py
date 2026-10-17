import json
import logging
import os
import tempfile

from PySide6.QtCore import (
    Q_ARG,
    QMetaObject,
    QObject,
    QRunnable,
    QThreadPool,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtWidgets import QFileDialog

from backend import config_manager, gemini_client, service
from backend.bridge_listener import IDLE_QUIET, IDLE_WAIT_TIMEOUT, OpenCodeBridge
from backend.chat_service import ChatSession
from backend.prompt_detector import (
    build_output_contract,
    extract_agent_prompt,
    looks_like_untagged_task,
    split_agent_prompt,
)
from backend.terminal_manager import TerminalManager

logger = logging.getLogger(__name__)

# OpenCode görev sonucunun (AGENT_TASK_DONE marker) bekleneceği azami süre (sn).
AGENT_RESULT_TIMEOUT = 900.0

# Ajan görev devam sinyali: "BEĞENDİM" onayından sonra Gemini'ye gönderilir
# (TEK PROMPT kuralı: kullanıcı onayı gelmeden ikinci prompt üretilmez).
APPROVE_CONTINUE_MESSAGE = "BEĞENDİM. Sıradaki promptu ver."

# FULL OTONOM MOD: bir OpenCode görevi başarıyla bitince sıradaki adımı
# kendiliğinden üretmesi için Gemini'ye otomatik gönderilen devam sinyali.
AUTO_CONTINUE_MESSAGE = "Devam et. Otomatik modda sıradaki adımı üret."

# Otonom modda tek bir proje için çalıştırılabilecek azami adım sayısı
# (güvenlik kapak: limitless döngüye girmesini önler).
AUTONOMOUS_MAX_STEPS = 25

# Gemini tarafından proje bittiği bildirimi (bkz. chat_service SYSTEM_PROMPT kural 6).
PROJECT_COMPLETE_MARKER = "TASK_COMPLETE"

# Gemini etiket olmadan adım üretirse otomatik yeniden-üretme deneme sayısı.
_TAG_RETRY_MAX = 2

# Üretilen etiketsiz adım için Gemini'ye gönderilen yeniden-üretme talimatı.
_TAG_RETRY_MESSAGE = (
    "Bir önceki yanıtındaki kodlama adımını, tek adım olarak, "
    "[AGENTSPACE_PROMPT] ile [/AGENTSPACE_PROMPT] etiketlerinin ARASINA yazarak "
    "yeniden üret. Etiketlerin dışına sadece çok kısa bir açıklama yaz."
)

# Aynı anda bekleyebilecek azami görev sayısı. TEK PROMPT kuralı gereği normalde
# kuyruk 1'i geçmez; yine de bellek/bellek-yönetimi güvenliği için sert sınır.
_MAX_PENDING_PROMPTS = 5


class _Task(QRunnable):
    def __init__(self, fn, args, bridge, delivery_slot):
        super().__init__()
        self.fn = fn
        self.args = args
        self.bridge = bridge
        self.delivery_slot = delivery_slot

    def run(self):
        try:
            result = self.fn(*self.args)
            payload = json.dumps(result, ensure_ascii=False)
        except Exception as e:
            logger.exception("Background task failed: %s", type(e).__name__)
            payload = json.dumps(
                {"success": False, "error": "Unexpected error occurred."},
                ensure_ascii=False,
            )
        QMetaObject.invokeMethod(
            self.bridge,
            self.delivery_slot,
            Qt.ConnectionType.QueuedConnection,
            Q_ARG(str, payload),
        )


class Bridge(QObject):
    apiKeyResult = Signal(bool, str)
    # Coklu API anahtar kaydi (6 Gemini + 1 Groq) sonucu.
    multiKeyResult = Signal(bool, str)
    terminalData = Signal(int, str)
    chatResult = Signal(bool, str)
    reviewApproveResult = Signal(bool, str)
    reviewFeedbackResult = Signal(bool, str)
    # Otonom adim izleme akisi: (metin, tip) — tip: ok | warn | err | info.
    agentTrace = Signal(str, str)
    viewportResized = Signal(int, int)
    # MEMORY FAZ 3: "Hatırladıklarım" paneli veri akışı (JSON) + eylem sonucu.
    memoryData = Signal(str)
    memoryActionResult = Signal(bool, str)
    # G3: Groq bağlantı testi sonucu (başarı, mesaj).
    groqTestResult = Signal(bool, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self.terminals = TerminalManager(on_data=self._on_terminal_data)
        # Kalıcı hafıza: oturum, geçerli proje klasörüne bağlı açılır ve açılışta
        # diskteki hafızadan geri yüklenir (bkz. _new_chat_session).
        self._memory_traced_session = None
        self.chat_session = self._new_chat_session()

        # Gemini ile sol paneldeki OpenCode penceresi arasındaki otomatik köprü.
        # Terminal verisi feed_incoming ile beslenir; promptlar send() ile
        # terminale yazılıp Enter tetiklenir, sonuçlar marker ile dinlenir.
        self.oc_bridge = OpenCodeBridge(
            term_id=1,
            terminal=self.terminals,
            result_timeout=AGENT_RESULT_TIMEOUT,
        )
        self._forwarding = False
        self._pending_prompts = []

        # Son startTerminals'da ogrenilen terminal boyutu (proje degisiminde
        # yeni klasorde cmd'yi ayni boyutla yeniden acmak icin).
        self._term_size = (80, 24)

        # Proje degisimi sirasinda yolda olan eski isteklerin sonuclarinin
        # yeni projeye sizmasini engelleyen bayraklar.
        self._chat_inflight = False
        self._suppress_chat_result = False
        self._suppress_forward_result = False

        # Son gönderilen sohbet metni (otonom devam mesajlarını ayırt etmek için;
        # MEMORY FAZ 2 trace gürültüsünü azaltır).
        self._last_chat_text = ""

        # Proje nesli (epoch): proje klasoru degistiginde artar. Yolda kalan
        # ajan gorevleri bu sayaci kontrol edip yeni projeye YAZMAZ.
        self._project_epoch = 0

        # FULL OTONOM MOD (varsayılan açık): bir görev bitince sıradaki adım
        # otomatik üretilir ve gönderilir; TASK_COMPLETE gelince durur.
        self._autonomous = True
        self._auth_steps = 0          # mevcut proje için otonom adım sayacı
        self._tag_retries = 0         # etiketsiz adım yeniden-üretme sayacı
        self._anchor_tracked = ""     # sayaç sıfırlama için son çapa hedefi
        self._trace_seq = 0           # otonom izleme akışı adım sayacı
        # G3: gözlemlenebilirlik — kaç istek Groq'tan, kaç istek Gemini'den geldi.
        self._ai_stats = {"groq": 0, "gemini": 0}

    @Slot(result=str)
    def getState(self):
        return json.dumps(service.get_state(), ensure_ascii=False)

    @Slot(result=str)
    def getWorkspaceStatus(self):
        return json.dumps(service.get_workspace_status(), ensure_ascii=False)

    @Slot(str)
    def saveApiKey(self, api_key):
        task = _Task(service.save_api_key, (api_key,), self, "deliverSaveApiKeyResult")
        self._pool.start(task)

    @Slot(str)
    def deliverSaveApiKeyResult(self, payload):
        data = json.loads(payload)
        success = bool(data.get("success"))
        message = data.get("message") if success else data.get("error", "Something went wrong.")
        self.apiKeyResult.emit(success, message)

    @Slot(result=str)
    def selectProjectFolder(self):
        path = QFileDialog.getExistingDirectory(self.parent(), "Select Project Folder")
        if not path:
            return json.dumps({"success": False, "cancelled": True}, ensure_ascii=False)
        return json.dumps(service.set_project_folder(path), ensure_ascii=False)

    @Slot(result=str)
    def getApiKeys(self):
        """Setup ekranina gidemeden API yonetimi icin: kayitli anahtarlar + toggle."""
        try:
            return json.dumps(
                {
                    "gemini": config_manager.get_gemini_api_keys(),
                    "groq": config_manager.get_groq_api_key(),
                    "groq_routing": bool(config_manager.groq_routing_enabled()),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.warning("getApiKeys failed: %s", type(e).__name__)
            return json.dumps(
                {"gemini": [], "groq": "", "groq_routing": True}, ensure_ascii=False
            )

    @Slot(result=str)
    def getAiRoutingStats(self):
        """G3: kac istek Groq, kac istek Gemini ile islendi (JSON, oturum ici)."""
        try:
            return json.dumps(
                getattr(self, "_ai_stats", {"groq": 0, "gemini": 0}),
                ensure_ascii=False,
            )
        except Exception:
            return json.dumps({"groq": 0, "gemini": 0})

    @Slot(result=str)
    def switchProjectFolder(self):
        """UST BAR: proje klasorunu degistir (YENI PROJEYE GECIS).

        Secilen klasor config'e yazilir; sohbet/oturum bellegi sifirlanir,
        eski git checkpoint'i birakilir ve OpenCode terminali + git islemleri
        artik YENI klasorde calisir. Hicbir dosya tasima/isleme yapilmaz.
        """
        path = QFileDialog.getExistingDirectory(self.parent(), "Proje Klasörünü Seç")
        if not path:
            return json.dumps({"success": False, "cancelled": True}, ensure_ascii=False)

        result = service.set_project_folder(path)
        if not result.get("success"):
            return json.dumps(result, ensure_ascii=False)

        # Eski projeden tam kopus: git geri-alma noktasi yeni projeye tasinmaz.
        config_manager.clear_approved_commit()

        # Yolda olan isteklerin sonuclarinin yeni projeye sizmasini engelle
        # (sadece gercekten bekleyen bir istek varsa bayrak kurulur).
        self._suppress_forward_result = bool(self._forwarding)
        self._suppress_chat_result = bool(self._chat_inflight)

        # Kota beklemesindeki istek varsa IPTAL et: eski projenin istegi yeni
        # projeye tasinmaz (bekleme thread'i en gec ~0.5 sn icinde kirilir).
        if self._chat_inflight:
            gemini_client.cancel_waiting()
            self._trace("Bekleyen istek iptal edildi (proje değişimi).", "warn")

        # Yolda kalan gorevler bu sayac degisince gonderim yapmaz.
        self._project_epoch += 1

        self._reset_project_state()

        folder = config_manager.get_project_folder()
        term_error = None
        try:
            cols, rows = self._term_size
            self.terminals.start_all(folder, cols=cols, rows=rows)
        except Exception as e:
            logger.error("Proje degisiminde terminal yeniden acilamadi: %s", type(e).__name__)
            term_error = "Yeni klasörde terminal açılamadı."

        self._trace("Yeni proje: %s" % folder, "ok")
        self._trace("Sohbet belleği yeni proje için sıfırlandı.", "info")
        self._trace_memory_loaded()
        return json.dumps(
            {
                "success": True,
                "folder": folder,
                "name": result.get("name", folder),
                "term_error": term_error,
            },
            ensure_ascii=False,
        )

    def _new_chat_session(self):
        """Geçerli proje klasörüne bağlı yeni bir sohbet oturumu açar.

        Kalıcı hafıza (MEMORY FAZ 1): oturum açılışta o projenin diskteki
        hafızasından geri yüklenir. Proje klasörü yoksa hafızasız (session-only)
        çalışır.
        """
        return ChatSession(
            on_event=self._on_chat_event,
            project_path=config_manager.get_project_folder(),
        )

    def _reset_project_state(self):
        """Yeni proje icin tum proje-bagli durumu sifirlar ve terminali yeniden kurar."""
        # 1) Bekleyen ajan gorevini iptal et (await_result BridgeStopped ile biter).
        self.oc_bridge.stop()
        self._pending_prompts = []
        self._forwarding = False
        # 2) Otonom mod sayaclari + sohbet bellegi.
        #    YENI PROJE -> YENI OTURUM: eski projenin kalici hafizasi yeni projeye
        #    karismaz; her proje kendi hafizasindan geri yuklenir.
        self._auth_steps = 0
        self._tag_retries = 0
        self._anchor_tracked = ""
        self._trace_seq = 0
        self._ai_stats = {"groq": 0, "gemini": 0}
        self.chat_session = self._new_chat_session()
        # 3) Terminali kapat; kopru durumunu temizle (stop_event dahil).
        self.terminals.stop_all()
        self.oc_bridge.reset()
        self._chat_inflight = False

    @Slot(int, int)
    def startTerminals(self, cols, rows):
        self._term_size = (cols or 80, rows or 24)
        folder = config_manager.get_project_folder()
        if not folder or not os.path.isdir(folder):
            self.terminalData.emit(0, "Project folder not found. Please select it again.\r\n")
            return
        try:
            self.terminals.start_all(folder, cols=cols, rows=rows)
        except Exception as e:
            logger.error("Failed to start terminals: %s", type(e).__name__)
            self.terminalData.emit(0, "Failed to start terminals.\r\n")
            return
        # Açılışta proje hafızası yüklendiyse bir kez bildir.
        self._trace_memory_loaded()

    @Slot(int, str)
    def writeTerminal(self, term_id, text):
        self.terminals.write(term_id, text)

    @Slot(int, int, int)
    def resizeTerminal(self, term_id, cols, rows):
        self.terminals.resize(term_id, cols, rows)

    @Slot(str)
    def chatSend(self, text):
        self._chat_inflight = True
        self._last_chat_text = text or ""
        self._pool.start(_Task(self.chat_session.send_message, (text,), self, "deliverChatResult"))

    @Slot(str)
    def deliverChatResult(self, payload):
        self._chat_inflight = False
        if self._suppress_chat_result:
            # Proje degistirilirken yolda olan eski sohbet sonucu yoksayilir.
            self._suppress_chat_result = False
            logger.info("Proje değişimi: bekleyen sohbet sonucu yoksayıldı.")
            return
        data = json.loads(payload)
        success = bool(data.get("success"))
        if not success:
            # Kota/anahtar olaylari canli izlendi; burada yalnizca SONUC trace'i.
            if data.get("cancelled"):
                self._trace("🚫 Kota beklemesi iptal edildi.", "warn")
                self.chatResult.emit(False, "Kota beklemesi iptal edildi.")
                return
            switches = int(data.get("switch_count") or 0)
            if switches:
                self._trace(
                    "❌ Gemini yanıt vermedi — %d anahtar denendi (kota/geçersiz): %s"
                    % (max(switches, 1), data.get("error", "")),
                    "err",
                )
            self.chatResult.emit(False, data.get("error", "AI request failed."))
            return

        text = data.get("text") or ""

        # MEMORY FAZ 3: yerel hafıza komutu (Gemini'ye gidilmedi; çapa korunur).
        # Panel gürültüsü olmadan doğrudan sonucu göster.
        if data.get("local_command"):
            self.chatResult.emit(True, text)
            return

        # G3: yonlendirme sayaci — Gemini ile yanitlanan istek.
        if data.get("provider") == "gemini":
            self._bump_ai_stat("gemini")

        prompt = extract_agent_prompt(text)

        # MEMORY FAZ 2: hafıza anlatım bloğu bu istekte enjekte edildiyse tek satır iz.
        # (Otonom "devam" adımlarında panel gürültüsünü azaltmak için atlanır.)
        mem = data.get("memory") or {}
        if mem.get("injected") and self._last_chat_text not in (
            AUTO_CONTINUE_MESSAGE,
            APPROVE_CONTINUE_MESSAGE,
        ):
            self._trace(
                "🧠 Hafıza: proje amacı + %d anı enjekte edildi (~%d token)."
                % (int(mem.get("items") or 0), int(mem.get("tokens") or 0)),
                "info",
            )

        # FIX-2 (tag-recovery): Gemini bir kodlama adımını ETİKETSİZ üretirse
        # otomatik olarak etiketli formatta yeniden üretmesini ister (sınırlı deneme).
        if prompt is None and looks_like_untagged_task(text):
            if self._tag_retries < _TAG_RETRY_MAX:
                self._tag_retries += 1
                self.chatResult.emit(
                    True,
                    "Gemini kodlama adımını etiketsiz üretti; etiketli formatta "
                    "yeniden isteniyor...",
                )
                self.chatSend(_TAG_RETRY_MESSAGE)
                return

        result = text
        if prompt is not None:
            # Ekranı temiz tut: etiket dışı kısa açıklama göster, prompt OpenCode'a gitsin.
            preamble, _ = split_agent_prompt(text)
            result = (preamble or "").rstrip() or "(kodlama adımı)"
            result += "\n\n" + self._queue_agent_forward(prompt)
        self.chatResult.emit(True, result)

        # Proje bitti bildirimi: Gemini etiketli OLMAYAN kapanış mesajında
        # TASK_COMPLETE yazar; çalıştırılabilir giriş noktasını doğrula ve bildir.
        if prompt is None and PROJECT_COMPLETE_MARKER in text:
            self._report_project_completion()

    # ---------- Yardımcılar: otonom izleme + çalıştırılabilirlik ----------

    def _on_chat_event(self, event):
        """Gemini kota/anahtar geçiş olaylarını "OTONOM İZLEME" paneline yazar.

        Sohbet worker thread'inden çağrılır; `agentTrace` sinyali Qt tarafından
        kuyruklanıp GUI thread'inde işlenir (widget'a doğrudan dokunulmaz).
        """
        try:
            etype = (event or {}).get("type")
        except Exception:
            return

        if etype == "switch":
            if event.get("reason") == "invalid":
                return  # geçersizlik mesajı "invalid" olayında yazıldı
            frm = event.get("from", "?")
            to = event.get("to", "?")
            self._trace(
                "🔑 %s. anahtar kotada → %s. anahtara geçildi" % (frm, to), "warn"
            )
        elif etype == "invalid":
            self._trace(
                "❌ %s. anahtar geçersiz (API_KEY_INVALID) — devre dışı"
                % event.get("index", "?"),
                "err",
            )
        elif etype == "all_cooling":
            self._trace(
                "⏳ Tüm Gemini anahtarları kotada — %s sn bekleniyor (%s anahtar dolu)"
                % (event.get("seconds", "?"), event.get("total_keys", "?")),
                "warn",
            )
        elif etype == "wait_done":
            self._trace(
                "✅ Kota beklemesi bitti (%s sn) — devam ediliyor"
                % int(event.get("waited") or 0),
                "ok",
            )
        elif etype == "cancelled":
            self._trace("🚫 Kota beklemesi iptal edildi.", "warn")
        elif etype == "groq_route":
            if event.get("provider") == "groq":
                stats = self._bump_ai_stat("groq")
                suffix = (
                    " · Groq %d / Gemini %d" % (stats["groq"], stats["gemini"])
                    if stats
                    else ""
                )
                self._trace(
                    "🧭 Küçük istek → Groq (Gemini kotası korundu)%s." % suffix, "ok"
                )
            elif event.get("provider") == "gemini-fallback":
                self._trace(
                    "↩ Groq kullanılamadı → istek Gemini'ye düştü.", "info"
                )

    def _bump_ai_stat(self, provider):
        """G3: yonlendirme sayacini artirir (yoksa olusturur). Sozluk/None doner."""
        try:
            stats = getattr(self, "_ai_stats", None)
            if not isinstance(stats, dict):
                stats = {"groq": 0, "gemini": 0}
                self._ai_stats = stats
            if provider in stats:
                stats[provider] += 1
            return stats
        except Exception:
            return None

    @Slot()
    def cancelWaiting(self):
        """Bekleyen kota döngüsünü iptal eder (uygulama kapanışı / proje değişimi)."""
        gemini_client.cancel_waiting()

    def _trace(self, text, kind="info"):
        """Otonom adım izleme akışını UI'daki review-trace paneline gönderir."""
        self.agentTrace.emit((text or "").strip(), kind or "info")

    def _trace_memory_loaded(self):
        """Yüklenen kalıcı hafızayı (oturum başına bir kez) izleme paneline yazar."""
        session = self.chat_session
        if session is self._memory_traced_session:
            return
        self._memory_traced_session = session
        info = session.memory_info()
        if not info.get("enabled"):
            return
        stats = info.get("stats") or {}
        total = int(stats.get("memories") or 0)
        if total <= 0:
            self._trace("🧠 Hafıza: bu proje için kayıtlı anı yok (yeni proje).", "info")
            return
        self._trace(
            "🧠 Hafıza yüklendi: %d anı — %d hedef, %d adım (%s)."
            % (
                total,
                int(stats.get("intents") or 0),
                int(stats.get("steps") or 0),
                info.get("project") or "proje",
            ),
            "ok",
        )

    def _trace_memory_saved(self):
        """Adım sonucu kalıcı hafızaya yazıldıktan sonra tek satırlık iz."""
        info = self.chat_session.memory_info()
        if not info.get("enabled"):
            return
        stats = info.get("stats") or {}
        total = int(stats.get("memories") or 0)
        if total <= 0:
            return
        self._trace(
            "🧠 Hafızaya kaydedildi: %d anı (adım %d)." % (total, self._trace_seq),
            "info",
        )

    def _queue_distill(self, output):
        """Adım bittiğinde hafıza damıtmasını ARKA PLANDA başlatır (MEMORY FAZ 2).

        Kritik olmayan tek JSON çağrısıdır (`critical=False`): kota darsa beklemez,
        uygulama akışını durdurmaz. Sonuç `deliverDistillResult` ile trace edilir.
        """
        session = self.chat_session
        if not session.memory_bound() or not (output or "").strip():
            return
        self._pool.start(
            _Task(session.distill_step, (output,), self, "deliverDistillResult")
        )

    @Slot(str)
    def deliverDistillResult(self, payload):
        """Damıtma sonucunu izleme paneline yazar (başarı/atlandı)."""
        try:
            data = json.loads(payload)
        except Exception:
            return
        if not isinstance(data, dict):
            return
        if data.get("success"):
            self._trace(
                "🧠 Adım damıtıldı: %d gerçek, %d karar, %d sonraki adım."
                % (
                    int(data.get("facts") or 0),
                    int(data.get("decisions") or 0),
                    int(data.get("next_steps") or 0),
                ),
                "ok",
            )
            if data.get("brief"):
                self._trace("🧠 Proje özeti güncellendi.", "info")
            return
        if data.get("skipped") and data.get("reason") == "quota":
            self._trace(
                "🧠 Damıtma atlandı (kota) — sonraki adımda tekrar denenecek.",
                "warn",
            )

    def _summarize_output(self, output, limit=260):
        """OpenCode çıktısının son bölümünü tek satırlık özete indirir."""
        text = " ".join((output or "").split())
        if len(text) > limit:
            text = "..." + text[-(limit - 40):]
        return text or "(boş çıktı)"

    def _list_files(self, folder, max_items=14):
        try:
            names = sorted(os.listdir(folder))
        except Exception:
            return "(klasör okunamadı)"
        items = names[:max_items]
        shown = "\n".join("  - " + n for n in items)
        if len(names) > max_items:
            shown += "\n  ... ve %d dosya/dizin daha" % (len(names) - max_items)
        return shown or "(boş klasör)"

    @staticmethod
    def _find_runnable_entry(folder):
        """Çalıştırılabilir giriş noktasını (web/Node/Python) arar.

        Returns:
            (entry, talimat): bulunursa (entry_yolu, çalıştırma talimatı),
            aksi halde (None, None).
        """
        if not folder or not os.path.isdir(folder):
            return None, "proje klasörü bulunamadı"

        def is_file(*parts):
            return os.path.isfile(os.path.join(folder, *parts))

        if is_file("index.html") or is_file("index.htm"):
            return "index.html", "tarayıcıda aç: index.html"
        for name in ("main.py", "app.py", "manage.py", "run.py"):
            if is_file(name):
                return name, "çalıştır: python %s" % name
        if is_file("package.json"):
            try:
                import json as _json

                with open(
                    os.path.join(folder, "package.json"), "r", encoding="utf-8"
                ) as f:
                    data = _json.load(f)
                if data.get("scripts", {}).get("start"):
                    return "package.json", "çalıştır: npm start"
            except Exception:
                pass
        # Tek düzey alt klasörlerde index.html olabilir (web giriş noktası).
        try:
            for name in sorted(os.listdir(folder)):
                sub = os.path.join(folder, name)
                if os.path.isdir(sub) and (
                    os.path.isfile(os.path.join(sub, "index.html"))
                    or os.path.isfile(os.path.join(sub, "index.htm"))
                ):
                    return "%s\\index.html" % name, "tarayıcıda aç: %s\\index.html" % name
        except Exception:
            pass
        return None, None

    def _report_project_completion(self):
        """TASK_COMPLETE sonrası 'Proje hazır' iddiasını giriş noktasıyla doğrular."""
        folder = config_manager.get_project_folder()
        entry, tip = self._find_runnable_entry(folder)
        if entry:
            self.chatResult.emit(
                True,
                "(Tüm plan adımları tamamlandı. Proje hazır.)\n\nÇalıştır: %s" % tip,
            )
            self._trace("Proje hazır — giriş noktası: %s" % entry, "ok")
            return
        listing = self._list_files(folder)
        self.chatResult.emit(
            True,
            "⚠ Proje adımları bitti ama ÇALIŞTIRILABİLİR bir giriş noktası "
            "bulunamadı (index.html / package.json+start / main.py yok).\n\n"
            "Klasörde görünenler:\n%s\n\n"
            "İstersen 'devam et' diyerek eksik giriş noktasını üretmesini iste."
            % listing,
        )
        self._trace("Proje bitti — giriş noktası BULUNAMADI", "warn")

    # ---------- Gemini -> OpenCode otomatik köprü (TEK PROMPT) ----------

    def _queue_agent_forward(self, prompt):
        """Ayıklanan tekil promptu OpenCode terminaline (Enter ile) kuyruğa alır.

        Tek seferde tek ajan görevi çalışır; görev sürerken gelen yeni promptlar
        sıraya alınır (aynı hedefin adımları kaybolmaz). Çapa hedefi değişince
        otonom adım / etiket-yeniden-üretme sayaçları sıfırlanır.
        """
        if not self.terminals.is_running(1):
            self._trace("OpenCode terminali çalışmıyor; adım gönderilemedi.", "err")
            return "[AGENTSPACE_PROMPT] OpenCode terminali çalışmadığı için gönderilemedi."
        anchor = self.chat_session.get_anchor_goal()
        if anchor != self._anchor_tracked:
            self._anchor_tracked = anchor
            self._auth_steps = 0
            self._tag_retries = 0
            self._trace_seq = 0
        if self._forwarding:
            if len(self._pending_prompts) >= _MAX_PENDING_PROMPTS:
                self._trace("Görev kuyruğu dolu; bu adım atlandı.", "err")
                return (
                    "[AGENTSPACE_PROMPT] Bekleyen görev kuyruğu dolu; bu adım "
                    "atlandı. Lütfen önceki görevin sonucunu değerlendirip "
                    "'devam et' deyin."
                )
            self._pending_prompts.append(prompt)
            self._trace_seq += 1
            self._trace(
                "Adım %d sıraya alındı (OpenCode meşgul, sonucu bekleniyor)."
                % self._trace_seq,
                "warn",
            )
            return "[AGENTSPACE_PROMPT] OpenCode'da bir görev sürüyor; bu adım sıraya alındı."
        self._forwarding = True
        self._trace_seq += 1
        self._trace("Adım %d → OpenCode'a gönderildi." % self._trace_seq, "ok")
        self._pool.start(
            _Task(self._run_agent_forward, (prompt,), self, "deliverAgentForwardResult")
        )
        return "[AGENTSPACE_PROMPT] OpenCode penceresine gönderildi."

    def _run_agent_forward(self, prompt):
        """Promptu OpenCode'a yazar (Enter ile) ve görev sonucunu dinler.

        SONUÇ DİNLEME: prompta OUTPUT CONTRACT eki konur; OpenCode son iletisine
        AGENT_TASK_DONE marker'ı ekleyince tamamlanır. Marker gelmezse timeout'ta
        elindeki kısmi çıktıyla döner (kilitlenme olmaz).

        GÖNDERİM GÜVENLİĞİ (idle kapısı): prompt, OpenCode terminali en az
        IDLE_QUIET sn sessiz kalana dek yazılmaz. Böylece sıradaki adım, önceki
        görevi/ekranı hâlâ işleyen oturumun ORTASINA girip arabelleği bozamaz.
        """
        payload = build_output_contract(prompt)
        # Proje nesli: degistiyse bu gorev artik gecersiz, yeni projeye yazma.
        epoch = self._project_epoch
        # OpenCode hâlâ veri üretiyorsa gönderimi ertele; en fazla
        # IDLE_WAIT_TIMEOUT sn beklenir, aşılırsa uyarıyla devam edilir
        # (sonsuz tıkanmayı engellemek için son çare olarak gönderme).
        if self.oc_bridge.seconds_since_last_data() < IDLE_QUIET:
            self._trace("OpenCode meşgul; boşta duruma geçmesi bekleniyor...", "info")
        idle_ok = self.oc_bridge.wait_until_idle(
            timeout=IDLE_WAIT_TIMEOUT,
            quiet=IDLE_QUIET,
        )
        if epoch != self._project_epoch:
            self._trace("Proje değişti; bekleyen adım yeni projeye gönderilmedi.", "warn")
            return {"success": True, "skipped": True}
        if not idle_ok:
            self._trace(
                "OpenCode %ss içinde boşta duruma geçmedi; gönderime devam ediliyor."
                % IDLE_WAIT_TIMEOUT,
                "warn",
            )
        # Hafıza: bu adımı 'running' olarak aç (yalnızca gerçekten gönderiliyorsa).
        self.chat_session.begin_step(prompt)
        self.oc_bridge.send(payload, capture=True)
        snap = self.oc_bridge.await_result()
        done = False
        if snap is not None and snap.output and epoch == self._project_epoch:
            # Son 3-4 adımın sonuçlarını çapa belleğine yaz (sliding context);
            # aynı zamanda diskteki kalıcı hafızaya işlenir (MEMORY FAZ 1).
            self.chat_session.record_step_result(snap.output)
            self._trace_memory_saved()
            # MEMORY FAZ 2: adım bitti -> hafıza damıtması (kritik olmayan tek JSON
            # çağrısı) ARKA PLANDA başlatılır; ana otonom akışı DURDURMAZ.
            self._queue_distill(snap.output)
            # Echo-sleeve: TASK_COMPLETE aramasına echo bölgesini dahil etme
            # (gönderilen promptun ekoosu literal marker içerebilir).
            body = snap.output
            sleeve = self.oc_bridge.echo_sleeve_len()
            if sleeve:
                body = body[sleeve:]
            done = PROJECT_COMPLETE_MARKER in body
        if snap is None:
            self._trace("Adım sonucu alınamadı (bekleme iptal edildi).", "err")
        elif snap.timed_out:
            self._trace(
                "Adım %d süre aşımı (%ss) — kısmi çıktı bağlama eklendi."
                % (self._trace_seq, AGENT_RESULT_TIMEOUT),
                "warn",
            )
        elif snap.marker_seen:
            self._trace(
                "Adım %d tamamlandı: %s"
                % (self._trace_seq, self._summarize_output(snap.output)),
                "ok",
            )
        else:
            self._trace("Adım %d sonuçsuz döndü (marker yok)." % self._trace_seq, "warn")
        return {
            "success": True,
            "marker_seen": bool(snap and snap.marker_seen),
            "timed_out": bool(snap and snap.timed_out),
            "project_done": done,
        }

    @Slot(str)
    def deliverAgentForwardResult(self, payload):
        """Bir ajan görevi bitti.

        Bekleyen adım varsa önce onu çalıştır; yoksa ve görev başarılıysa FULL
        OTONOM modda sıradaki adımı Gemini'den otomatik iste. Görev timeout/hatalı
        ise ya da plan TASK_COMPLETE ile bittiyse akış durur.
        """
        data = {}
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        if self._suppress_forward_result:
            # Proje degisiminde iptal edilen gorevin sonucu yeni projeye
            # "basarisiz/adim" olarak yansitilmaz.
            self._suppress_forward_result = False
            logger.info("Proje değişimi: bekleyen ajan görevi sonucu yoksayıldı.")
            return
        logger.info("OpenCode görevi tamamlandı: %s", data)

        success = bool(data.get("success"))
        marker_seen = bool(data.get("marker_seen"))
        timed_out = bool(data.get("timed_out"))
        project_done = bool(data.get("project_done"))

        self._forwarding = False

        # Aynı hedefin sıraya alınmış başka adımları varsa önce onları işle
        # (normal akışta olmamalı ama savunma amaçlı kuyruk boşaltılır).
        if self._pending_prompts:
            nxt = self._pending_prompts.pop(0)
            self._forwarding = True
            self._pool.start(
                _Task(self._run_agent_forward, (nxt,), self, "deliverAgentForwardResult")
            )
            return

        if not success:
            self._trace("OpenCode görevi başarısız; otomatik mod durduruldu.", "err")
            self.chatResult.emit(
                False,
                "OpenCode görevi başarısız oldu; otomatik mod durduruldu. "
                "'devam et' ile tekrar denenebilir.",
            )
            return
        if timed_out:
            self._trace(
                "Adım %d süre aşımı — otomatik mod bekletildi." % self._trace_seq, "warn"
            )
            self.chatResult.emit(
                True,
                "(OpenCode görevi süre aşımına uğradı; otomatik mod bekletildi. "
                "Alınan kısmi çıktı bağlama eklendi.)",
            )
            return
        if project_done:
            self._auth_steps = 0
            self._report_project_completion()
            return

        # FULL OTONOM: görev başarıyla bitti -> sıradaki adımı otomatik üret.
        if marker_seen:
            self._continue_autonomous()

    def _continue_autonomous(self):
        """FULL OTONOM adım: OpenCode işini bitirdiyse Gemini'den sıradaki promptu iste.

        Adım sınırı (AUTONOMOUS_MAX_STEPS) dolarsa durur ve kullanıcı onayı ister.
        """
        if not self._autonomous:
            return
        self._auth_steps += 1
        if self._auth_steps >= AUTONOMOUS_MAX_STEPS:
            self._trace("Otomatik mod adım sınırına ulaşıldı; onay bekleniyor.", "warn")
            self.chatResult.emit(
                True,
                "(Otomatik mod adım sınırına ulaştı; kullanıcı onayı bekleniyor.)",
            )
            return
        self._trace("Otomatik devam — sıradaki adım Gemini'den isteniyor.", "info")
        self.chatSend(AUTO_CONTINUE_MESSAGE)

    def set_autonomous(self, enabled: bool):
        """Otonom modu aç/kapat (True = görev bitince otomatik devam eder)."""
        self._autonomous = bool(enabled)
        if not self._autonomous:
            self._auth_steps = 0
        logger.info("Otomatik mod: %s", "AÇIK" if self._autonomous else "KAPALI")

    @Slot()
    def reviewApprove(self):
        self._pool.start(_Task(service.review_approve, (), self, "deliverReviewApproveResult"))

    @Slot(bool)
    def setAutonomous(self, enabled):
        """Otonom modu aç/kapat (UI'dan isteğe bağlı çağrılabilir)."""
        self.set_autonomous(bool(enabled))

    @Slot(str)
    def setAutonomousMode(self, mode):
        """TAM/YARI OTONOM modunu değiştirir.

        Mod seçimi kalıcı olarak yazılır ve UI'a yansıtılır. (Bu modlar
        önceden Groq'un 429 park-retry politikasını yönetiyordu; sağlayıcı
        artık Gemini olduğundan yalnızca tercih olarak saklanır.)
        """
        mode = (mode or "").strip().lower()
        if not config_manager.set_autonomous_mode(mode):
            logger.warning("Bilinmeyen otonom mod: %r", mode)
            return
        label = (
            "TAM OTONOM"
            if mode == config_manager.AUTONOMOUS_MODE_FULL
            else "YARI OTONOM"
        )
        self._trace("Mod: %s" % label, "info")
        logger.info("Otonom mod değiştirildi: %s", label)

    @Slot(str)
    def deliverReviewApproveResult(self, payload):
        data = json.loads(payload)
        self.reviewApproveResult.emit(bool(data.get("success")), payload)
        if (
            data.get("success")
            and self.chat_session.get_anchor_goal()
            and not self._autonomous
        ):
            # Otonom mod AÇIKKEN zaten görev biter bitmez auto-continue çalışır;
            # buradaki BEĞENDİM devam-sinyali yalnızca otonom kapalıyken gönderilir
            # (çift prompt üretimini önlemek için).
            self.chatSend(APPROVE_CONTINUE_MESSAGE)

    @Slot(str)
    def reviewFeedback(self, text):
        self._pool.start(_Task(service.review_reject_feedback, (text,), self, "deliverReviewFeedbackResult"))

    @Slot(str)
    def deliverReviewFeedbackResult(self, payload):
        data = json.loads(payload)
        self.reviewFeedbackResult.emit(bool(data.get("success")), payload)

    def _on_terminal_data(self, term_id, text):
        try:
            self.oc_bridge.feed_incoming(term_id, text)
        except Exception as e:
            logger.debug("oc_bridge feed_incoming hatası: %s", type(e).__name__)
        QMetaObject.invokeMethod(
            self,
            "deliverTerminalData",
            Qt.ConnectionType.QueuedConnection,
            Q_ARG(int, term_id),
            Q_ARG(str, text),
        )

    @Slot(int, str)
    def deliverTerminalData(self, term_id, text):
        self.terminalData.emit(term_id, text)

    def stopTerminals(self):
        self.oc_bridge.stop()
        self.terminals.stop_all()
    @Slot(str)
    def saveMultiApiKeys(self, payload):
        """UST BAR API MODALI: 6 Gemini + 1 Groq anahtari + Groq toggle'i kaydeder."""
        try:
            data = json.loads(payload) if payload else {}
            gemini_keys = data.get("gemini") or []
            groq_key = data.get("groq") or ""
            if isinstance(gemini_keys, str):
                gemini_keys = [gemini_keys]
            gemini_keys = [str(k).strip() for k in gemini_keys if k and str(k).strip()]
            groq_key = str(groq_key).strip()
            # G3: toggle verilmediyse (None) mevcut deger KORUNUR.
            groq_routing = data.get("groq_routing")
            groq_routing = None if groq_routing is None else bool(groq_routing)
            self._pool.start(
                _Task(
                    service.save_multi_api_keys,
                    (gemini_keys, groq_key, groq_routing),
                    self,
                    "deliverMultiKeyResult",
                )
            )
        except Exception as e:
            logger.warning("saveMultiApiKeys failed: %s", type(e).__name__)
            self.multiKeyResult.emit(False, "Anahtarlar kaydedilemedi.")

    @Slot(str)
    def deliverMultiKeyResult(self, payload):
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        success = bool(data.get("success"))
        message = data.get("message") or data.get("error") or ""
        if success:
            self._trace("API anahtarları güncellendi.", "ok")
        self.multiKeyResult.emit(success, message)

    # ---------- G3: Groq baglanti testi ----------

    @Slot(str)
    def testGroqConnection(self, payload):
        """Groq anahtarini dogrular (modal icindeki 'Groq'u test et' dugmesi)."""
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        key = str(data.get("groq") or "").strip()
        self._pool.start(
            _Task(service.test_groq_connection, (key,), self, "deliverGroqTestResult")
        )

    @Slot(str)
    def deliverGroqTestResult(self, payload):
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        success = bool(data.get("success"))
        message = data.get("message") or data.get("error") or ""
        self.groqTestResult.emit(success, message)

    # ---------- MEMORY FAZ 3: "Hatırladıklarım" paneli ----------

    def _memory_payload(self, op, **extra):
        """Panel veri sinyali için JSON paketi üretir (hata yutar)."""
        return json.dumps({"op": op, **extra}, ensure_ascii=False, default=str)

    @Slot(str)
    def getMemories(self, payload):
        """Panel açılışı: proje amacı/brief + anı listesi + istatistik."""
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        kind = data.get("kind") or None
        limit = int(data.get("limit") or 200)
        session = self.chat_session

        def _work():
            return {
                "memories": session.memory_list(kind=kind, limit=limit),
                "stats": session.memory_stats(),
                "preferences": session.get_preferences(),
                "semantic": bool(config_manager.memory_semantic_enabled()),
            }

        self._pool.start(_Task(_work, (), self, "deliverMemoryData"))

    @Slot(str)
    def searchMemories(self, query):
        """Panel araması: hibrit (FTS5+kosinüs) veya FTS5-only."""
        session = self.chat_session

        def _work():
            return {
                "query": query,
                "memories": session.memory_search(query, limit=50),
            }

        self._pool.start(_Task(_work, (), self, "deliverMemoryData"))

    @Slot(str)
    def deliverMemoryData(self, payload):
        """`getMemories`/`searchMemories` arka plan sonucunu panele iletir."""
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        op = "list" if "stats" in data else "search"
        self.memoryData.emit(self._memory_payload(op, **data))

    @Slot(str)
    def forgetMemory(self, memory_id):
        """Tek bir anıyı siler (pinned/intent KORUNUR)."""
        try:
            mid = int(memory_id)
        except (TypeError, ValueError):
            self.memoryActionResult.emit(False, "Geçersiz anı kimliği.")
            return
        session = self.chat_session

        def _work():
            removed = session.forget_memory(mid)
            return {"removed": removed}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot()
    def forgetAllMemories(self):
        """Projenin pinned OLMAYAN tüm anılarını siler."""
        session = self.chat_session

        def _work():
            return {"removed": session.forget_all_memories()}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot(str)
    def addPreference(self, text):
        """Global (projeler arası) kullanıcı tercihi ekler."""
        session = self.chat_session

        def _work():
            mid = session.add_preference(text)
            return {"ok": mid is not None}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot(str)
    def forgetPreference(self, memory_id):
        try:
            mid = int(memory_id)
        except (TypeError, ValueError):
            self.memoryActionResult.emit(False, "Geçersiz tercih kimliği.")
            return
        session = self.chat_session

        def _work():
            return {"removed_pref": session.forget_preference(mid)}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot(bool)
    def setMemorySemantic(self, enabled):
        """Anlamsal (embedding) aramayı aç/kapat (kalıcı)."""
        session = self.chat_session

        def _work():
            session.set_semantic_enabled(bool(enabled))
            return {"semantic": bool(enabled)}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot()
    def exportMemory(self):
        """Proje hafızasını JSON olarak panele verir (kullanıcı dosyaya kaydeder)."""
        session = self.chat_session

        def _work():
            return {"data": session.export_memory()}

        self._pool.start(_Task(_work, (), self, "deliverMemoryExport"))

    @Slot(str)
    def deliverMemoryExport(self, payload):
        """Export sonucunu panele iletir (op=export)."""
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        self.memoryData.emit(
            self._memory_payload("export", data=data.get("data"))
        )

    @Slot(str)
    def importMemory(self, json_text):
        """Panelden yüklenen JSON hafızayı mevcut projeye ekler."""
        session = self.chat_session

        def _work():
            try:
                data = json.loads(json_text) if json_text else {}
            except Exception:
                return {"ok": False, "error": "Geçersiz JSON."}
            rep = session.import_memory(data)
            return {"ok": True, "imported": rep}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot()
    def runMemoryMaintenance(self):
        """Bakım: integrity_check + (ayarlıysa) budama + VACUUM."""
        session = self.chat_session

        def _work():
            return {"report": session.run_maintenance()}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    # ---------- MEMORY FAZ 3: dosya tabanlı yedek (QFileDialog) ----------

    @Slot(str)
    def saveMemoryFile(self, json_text):
        """Hafıza JSON'unu diske yazar (panel 'Dışa aktar'). QFileDialog GUI
        iş parçacığında çalışır; dosya yazımı burada (kısa) yapılır."""
        text = json_text if isinstance(json_text, str) else ""
        if not (text or "").strip():
            self.memoryActionResult.emit(False, "Dışa aktarılacak veri yok.")
            return
        try:
            path, _ = QFileDialog.getSaveFileName(
                self.parent(),
                "Hafızayı kaydet",
                "agentspace-memory.json",
                "JSON (*.json)",
            )
        except Exception as e:
            logger.warning("saveMemoryFile dialog failed: %s", type(e).__name__)
            path = ""
        if not path:
            self.memoryActionResult.emit(False, "Kaydetme iptal edildi.")
            return
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        except Exception as e:
            logger.warning("Hafıza dosyası yazılamadı: %s", type(e).__name__)
            self.memoryActionResult.emit(False, "Dosya yazılamadı: %s" % e)
            return
        self.memoryActionResult.emit(
            True, "Dışa aktarıldı: %s" % os.path.basename(path)
        )

    @Slot()
    def loadMemoryFile(self):
        """Diskten JSON hafıza seçip mevcut projeye aktarır (panel 'İçe aktar')."""
        try:
            path, _ = QFileDialog.getOpenFileName(
                self.parent(), "Hafıza dosyası seç", "", "JSON (*.json)"
            )
        except Exception as e:
            logger.warning("loadMemoryFile dialog failed: %s", type(e).__name__)
            path = ""
        if not path:
            self.memoryActionResult.emit(False, "İçe aktarma iptal edildi.")
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except Exception as e:
            logger.warning("Hafıza dosyası okunamadı: %s", type(e).__name__)
            self.memoryActionResult.emit(False, "Dosya okunamadı: %s" % e)
            return
        session = self.chat_session

        def _work():
            try:
                data = json.loads(text) if text else {}
            except Exception:
                return {"ok": False, "error": "Geçersiz JSON."}
            try:
                rep = session.import_memory(data)
            except Exception as e:
                logger.warning("import_memory failed: %s", type(e).__name__)
                return {"ok": False, "error": "İçe aktarma başarısız."}
            return {"ok": True, "imported": rep}

        self._pool.start(_Task(_work, (), self, "deliverMemoryActionResult"))

    @Slot(str)
    def deliverMemoryActionResult(self, payload):
        """Panel eylemlerinin sonucunu tek sinyalde iletir."""
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        if "ok" in data:
            ok = bool(data.get("ok"))
        else:
            ok = True
        if "report" in data:
            report = data.get("report") or {}
            msg = "Bakım: bütünlük %s, budanan %s, VACUUM %s." % (
                "OK" if report.get("ok") else "HATA",
                report.get("pruned", 0),
                "OK" if report.get("vacuum") else "-",
            )
            self.memoryActionResult.emit(bool(report.get("ok")), msg)
            return
        self.memoryActionResult.emit(ok, self._memory_action_message(data))

    def _memory_action_message(self, data):
        """Panel eylemi için kısa, kullanıcı-dostu mesaj üretir."""
        if data.get("error"):
            return str(data.get("error"))
        if "removed_pref" in data:
            return "%d tercih silindi." % data.get("removed_pref", 0)
        if "removed" in data:
            return "%d anı unutuldu (%s)." % (
                data.get("removed", 0),
                "pinned/ilk istekler korunur",
            )
        if data.get("imported"):
            rep = data.get("imported") or {}
            return "İçe aktarıldı: %d anı, %d adım." % (
                rep.get("memories", 0),
                rep.get("steps", 0),
            )
        if "semantic" in data:
            return "Anlamsal arama %s." % ("açık" if data["semantic"] else "kapalı")
        if "ok" in data:
            if data.get("ok"):
                return "Kaydedildi."
            return "İşlem başarısız (hafıza yazılamadı)."
        return "Tamamlandı."


# ---------------------------------------------------------------------------
# Offline self-test: izleme olayı -> trace metni eşlemesi (Qt gerektirmez)
# ---------------------------------------------------------------------------

def _self_test():
    """Faz 2: kota/anahtar geçiş olayları doğru trace metnine çevriliyor mu?"""

    class _Stub:
        def __init__(self):
            self.msgs = []

        def _trace(self, text, kind="info"):
            self.msgs.append((text, kind))

        _bump_ai_stat = Bridge._bump_ai_stat

    cases = [
        ({"type": "switch", "from": 1, "to": 2, "reason": "quota"}, "kotada", "warn"),
        ({"type": "invalid", "index": 1}, "geçersiz", "err"),
        ({"type": "all_cooling", "seconds": 60, "total_keys": 3}, "bekleniyor", "warn"),
        ({"type": "wait_done", "waited": 90}, "beklemesi bitti", "ok"),
        ({"type": "cancelled"}, "iptal edildi", "warn"),
    ]
    for event, needle, kind in cases:
        stub = _Stub()
        Bridge._on_chat_event(stub, event)
        assert len(stub.msgs) == 1, (event, stub.msgs)
        text, got_kind = stub.msgs[0]
        assert needle in text, (event, text)
        assert got_kind == kind, (event, got_kind)

    # Geçersizlik geçişi AYRI "switch" mesajı ÜRETMEMELİ (çift mesaj olmasın):
    # "❌ N. anahtar geçersiz" mesajı zaten "invalid" olayında yazıldı.
    stub = _Stub()
    Bridge._on_chat_event(
        stub, {"type": "switch", "from": 1, "to": 2, "reason": "invalid"}
    )
    assert stub.msgs == [], stub.msgs

    # Bozuk/bilinmeyen olay: patlamamalı ve trace üretmemeli.
    Bridge._on_chat_event(_Stub(), None)
    Bridge._on_chat_event(_Stub(), {"type": "bilinmeyen"})
    Bridge._on_chat_event(_Stub(), "olay-degil")

    # MEMORY FAZ 1: hafıza yüklendi/kaydedildi trace'leri (sahte oturum).
    class _MemSession:
        def __init__(self, enabled=True, stats=None, project="ProjeA"):
            self._info = {
                "enabled": enabled,
                "stats": stats or {},
                "project": project,
            }

        def memory_info(self):
            return self._info

    class _BridgeStub(_Stub):
        def __init__(self, session):
            super().__init__()
            self.chat_session = session
            self._memory_traced_session = None
            self._trace_seq = 3

    b = _BridgeStub(_MemSession(stats={"memories": 12, "intents": 2, "steps": 4}))
    Bridge._trace_memory_loaded(b)
    assert len(b.msgs) == 1 and "12 anı" in b.msgs[0][0], b.msgs
    assert b.msgs[0][1] == "ok", b.msgs
    # Aynı oturum için yükleme izi TEKRAR edilmemeli.
    Bridge._trace_memory_loaded(b)
    assert len(b.msgs) == 1, b.msgs
    # Adım sonucu kaydedildikten sonra tek satırlık iz.
    Bridge._trace_memory_saved(b)
    assert len(b.msgs) == 2, b.msgs
    assert "Hafızaya kaydedildi" in b.msgs[1][0] and "adım 3" in b.msgs[1][0], b.msgs

    # Yeni proje (kayıtlı anı yok) -> bilgilendirme; hafıza kapalı -> hiç trace yok.
    b2 = _BridgeStub(_MemSession(stats={"memories": 0, "intents": 0, "steps": 0}))
    Bridge._trace_memory_loaded(b2)
    assert len(b2.msgs) == 1 and "kayıtlı anı yok" in b2.msgs[0][0], b2.msgs
    b3 = _BridgeStub(_MemSession(enabled=False))
    Bridge._trace_memory_loaded(b3)
    Bridge._trace_memory_saved(b3)
    assert b3.msgs == [], b3.msgs

    # MEMORY FAZ 2: damıtma kuyruklama koşulları + sonuç trace'leri.
    class _SessionStub:
        def __init__(self, bound=True):
            self._bound = bound

        def memory_bound(self):
            return self._bound

        def distill_step(self, output):
            return {"success": True, "facts": 1, "decisions": 0, "next_steps": 2}

    class _PoolStub:
        def __init__(self):
            self.tasks = []

        def start(self, task):
            self.tasks.append(task)

    class _BridgeQueueStub(_Stub):
        def __init__(self, session):
            super().__init__()
            self.chat_session = session
            self._pool = _PoolStub()

    bs = _BridgeQueueStub(_SessionStub(bound=True))
    Bridge._queue_distill(bs, "adım çıktısı")
    assert len(bs._pool.tasks) == 1, bs._pool.tasks
    bs_off = _BridgeQueueStub(_SessionStub(bound=False))
    Bridge._queue_distill(bs_off, "adım çıktısı")
    Bridge._queue_distill(_BridgeQueueStub(_SessionStub(bound=True)), "   ")
    assert bs_off._pool.tasks == [], bs_off._pool.tasks

    bd = _Stub()
    Bridge.deliverDistillResult(
        bd,
        json.dumps(
            {"success": True, "facts": 3, "decisions": 1, "next_steps": 2, "brief": True}
        ),
    )
    assert len(bd.msgs) == 2, bd.msgs
    assert "3 gerçek" in bd.msgs[0][0] and bd.msgs[0][1] == "ok", bd.msgs
    assert "özeti" in bd.msgs[1][0], bd.msgs
    bd = _Stub()
    Bridge.deliverDistillResult(
        bd, json.dumps({"success": False, "skipped": True, "reason": "quota"})
    )
    assert len(bd.msgs) == 1 and bd.msgs[0][1] == "warn", bd.msgs
    bd = _Stub()
    Bridge.deliverDistillResult(
        bd, json.dumps({"success": False, "skipped": True, "reason": "parse"})
    )
    Bridge.deliverDistillResult(bd, "bozuk-json")
    assert bd.msgs == [], bd.msgs

    # MEMORY FAZ 3: yerel hafıza komutu doğrudan gösterilir (trace üretmez).
    class _Sig:
        def __init__(self):
            self.emits = []

        def emit(self, *args):
            self.emits.append(args)

    class _ChatStub:
        def __init__(self):
            self._chat_inflight = True
            self._suppress_chat_result = False
            self.chatResult = _Sig()
            self.msgs = []

        def _trace(self, text, kind="info"):
            self.msgs.append((text, kind))

        _bump_ai_stat = Bridge._bump_ai_stat

    cs = _ChatStub()
    Bridge.deliverChatResult(
        cs,
        json.dumps(
            {"success": True, "text": "🧠 2 anı unutuldu.", "local_command": True},
            ensure_ascii=False,
        ),
    )
    assert cs.chatResult.emits == [(True, "🧠 2 anı unutuldu.")], cs.chatResult.emits
    assert cs.msgs == [], "yerel komut trace üretmemeli"
    assert cs._chat_inflight is False

    # Panel eylem mesajları (kullanıcı-dostu).
    assert "3 anı unutuldu" in Bridge._memory_action_message(None, {"removed": 3})
    assert Bridge._memory_action_message(None, {"removed_pref": 2}) == "2 tercih silindi."
    assert "açık" in Bridge._memory_action_message(None, {"semantic": True})
    assert "kapalı" in Bridge._memory_action_message(None, {"semantic": False})
    assert "2 anı, 1 adım" in Bridge._memory_action_message(
        None, {"imported": {"memories": 2, "steps": 1}}
    )
    assert Bridge._memory_action_message(None, {"ok": True}) == "Kaydedildi."
    assert Bridge._memory_action_message(None, {"ok": False}) == (
        "İşlem başarısız (hafıza yazılamadı)."
    )
    assert Bridge._memory_action_message(None, {"error": "boom"}) == "boom"

    # deliverMemoryData: getMemories (stats var) -> op=list; search (query var) -> op=search.
    class _MemBridge(_Stub):
        def __init__(self):
            super().__init__()
            self.memoryData = _Sig()

        _memory_payload = Bridge._memory_payload

    md = _MemBridge()
    Bridge.deliverMemoryData(
        md, json.dumps({"memories": [], "stats": {"memories": 0}})
    )
    payload = json.loads(md.memoryData.emits[-1][0])
    assert payload["op"] == "list", payload
    Bridge.deliverMemoryData(md, json.dumps({"query": "x", "memories": []}))
    payload = json.loads(md.memoryData.emits[-1][0])
    assert payload["op"] == "search", payload

    # G3: Groq yonlendirme izi + sayac (kac Groq / kac Gemini).
    g = _Stub()
    Bridge._on_chat_event(g, {"type": "groq_route", "provider": "groq"})
    assert len(g.msgs) == 1 and "Groq" in g.msgs[0][0] and g.msgs[0][1] == "ok", g.msgs
    assert g.msgs[0][0].endswith("· Groq 1 / Gemini 0."), g.msgs
    Bridge._on_chat_event(g, {"type": "groq_route", "provider": "groq"})
    assert "Groq 2 / Gemini 0" in g.msgs[1][0], g.msgs
    Bridge._on_chat_event(g, {"type": "groq_route", "provider": "gemini-fallback"})
    assert "Gemini" in g.msgs[2][0] and g.msgs[2][1] == "info", g.msgs

    # deliverChatResult: Gemini ile yanitlanan istek sayaci artirmali.
    cs2 = _ChatStub()
    cs2._last_chat_text = ""
    Bridge.deliverChatResult(
        cs2, json.dumps({"success": True, "text": "Merhaba!", "provider": "gemini"})
    )
    assert cs2._ai_stats["gemini"] == 1, getattr(cs2, "_ai_stats", None)

    # getAiRoutingStats: JSON sayac paketi doner.
    stats_obj = _Stub()
    stats_obj._ai_stats = {"groq": 4, "gemini": 9}
    assert json.loads(Bridge.getAiRoutingStats(stats_obj)) == {"groq": 4, "gemini": 9}

    # ---- MEMORY FAZ 3: panel slot/sinyal varligi + dosya yedek (save/load) ----
    for slot_name in (
        "getMemories", "searchMemories", "forgetMemory", "forgetAllMemories",
        "addPreference", "forgetPreference", "setMemorySemantic",
        "exportMemory", "importMemory", "runMemoryMaintenance",
        "saveMemoryFile", "loadMemoryFile",
        "deliverMemoryExport", "deliverMemoryActionResult",
    ):
        assert callable(getattr(Bridge, slot_name, None)), slot_name
    assert hasattr(Bridge, "memoryData"), "memoryData sinyali yok"
    assert hasattr(Bridge, "memoryActionResult"), "memoryActionResult sinyali yok"

    # deliverMemoryExport: op=export + veri gecisimi (panel -> saveMemoryFile).
    exp = _MemBridge()
    Bridge.deliverMemoryExport(exp, json.dumps({"data": {"brief": "b"}}))
    exp_payload = json.loads(exp.memoryData.emits[-1][0])
    assert exp_payload["op"] == "export", exp_payload
    assert exp_payload["data"] == {"brief": "b"}, exp_payload

    class _FileBridgeStub:
        def __init__(self):
            self.memoryActionResult = _Sig()
            self.chat_session = None
            self._pool = None

        def parent(self):
            return None

    class _FakeDialog:
        save_path = ""
        open_path = ""

        @classmethod
        def getSaveFileName(cls, *args, **kwargs):
            return (cls.save_path, "JSON (*.json)")

        @classmethod
        def getOpenFileName(cls, *args, **kwargs):
            return (cls.open_path, "JSON (*.json)")

    tmp_save = os.path.join(tempfile.gettempdir(), "agentspace-selftest-mem.json")
    tmp_in = os.path.join(tempfile.gettempdir(), "agentspace-selftest-in.json")
    tmp_bad = os.path.join(tempfile.gettempdir(), "agentspace-selftest-bad.json")

    def _rm(path):
        try:
            os.remove(path)
        except OSError:
            pass

    saved_dialog = globals().get("QFileDialog")
    globals()["QFileDialog"] = _FakeDialog
    try:
        # saveMemoryFile: bos veri -> hata; dialog iptal -> hata; gercek yazim -> OK.
        fb = _FileBridgeStub()
        Bridge.saveMemoryFile(fb, "   ")
        assert fb.memoryActionResult.emits[-1][0] is False
        assert "yok" in fb.memoryActionResult.emits[-1][1]

        Bridge.saveMemoryFile(fb, '{"a": 1}')
        assert fb.memoryActionResult.emits[-1][0] is False
        assert "iptal" in fb.memoryActionResult.emits[-1][1]

        _FakeDialog.save_path = tmp_save
        Bridge.saveMemoryFile(fb, '{"b": 2}')
        assert fb.memoryActionResult.emits[-1][0] is True
        assert "agentspace-selftest-mem.json" in fb.memoryActionResult.emits[-1][1]
        with open(tmp_save, "r", encoding="utf-8") as fh:
            assert fh.read() == '{"b": 2}'

        # loadMemoryFile: dialog iptal -> hata; gecerli dosya -> import calisir;
        # bozuk JSON -> yakalanip hata doner (istek kirilmaz).
        class _ImpSession:
            def __init__(self):
                self.got = None

            def import_memory(self, data):
                self.got = data
                return {"memories": 2, "steps": 1}

        class _PoolCapture:
            def __init__(self):
                self.tasks = []

            def start(self, task):
                self.tasks.append(task)

        lb = _FileBridgeStub()
        lb.chat_session = _ImpSession()
        lb._pool = _PoolCapture()

        Bridge.loadMemoryFile(lb)
        assert lb.memoryActionResult.emits[-1][0] is False
        assert "iptal" in lb.memoryActionResult.emits[-1][1]

        with open(tmp_in, "w", encoding="utf-8") as fh:
            json.dump({"brief": "x"}, fh)
        _FakeDialog.open_path = tmp_in
        Bridge.loadMemoryFile(lb)
        assert len(lb._pool.tasks) == 1, lb._pool.tasks
        out = lb._pool.tasks[0].fn()  # Qt invokeMethod olmadan is fonksiyonunu dene
        assert out.get("ok") is True, out
        assert lb.chat_session.got == {"brief": "x"}, lb.chat_session.got

        with open(tmp_bad, "w", encoding="utf-8") as fh:
            fh.write("{bozuk json")
        _FakeDialog.open_path = tmp_bad
        Bridge.loadMemoryFile(lb)
        out = lb._pool.tasks[-1].fn()
        assert out == {"ok": False, "error": "Geçersiz JSON."}, out
    finally:
        globals()["QFileDialog"] = saved_dialog
        _rm(tmp_save)
        _rm(tmp_in)
        _rm(tmp_bad)

    print("[OK] bridge izleme olayları self-test geçti.")


if __name__ == "__main__":
    _self_test()


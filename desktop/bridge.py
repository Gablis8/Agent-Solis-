import json
import logging
import os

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

from backend import config_manager, service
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

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self.terminals = TerminalManager(on_data=self._on_terminal_data)
        self.chat_session = ChatSession()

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
        """Setup ekranina gidemeden API yonetimi icin: kayitli anahtarlar."""
        try:
            return json.dumps(
                {
                    "gemini": config_manager.get_gemini_api_keys(),
                    "groq": config_manager.get_groq_api_key(),
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.warning("getApiKeys failed: %s", type(e).__name__)
            return json.dumps({"gemini": [], "groq": ""}, ensure_ascii=False)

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
        self._trace("Sohbet ve oturum belleği sıfırlandı.", "info")
        return json.dumps(
            {
                "success": True,
                "folder": folder,
                "name": result.get("name", folder),
                "term_error": term_error,
            },
            ensure_ascii=False,
        )

    def _reset_project_state(self):
        """Yeni proje icin tum proje-bagli durumu sifirlar ve terminali yeniden kurar."""
        # 1) Bekleyen ajan gorevini iptal et (await_result BridgeStopped ile biter).
        self.oc_bridge.stop()
        self._pending_prompts = []
        self._forwarding = False
        # 2) Otonom mod sayaclari + sohbet bellegi.
        self._auth_steps = 0
        self._tag_retries = 0
        self._anchor_tracked = ""
        self._trace_seq = 0
        self.chat_session.reset()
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

    @Slot(int, str)
    def writeTerminal(self, term_id, text):
        self.terminals.write(term_id, text)

    @Slot(int, int, int)
    def resizeTerminal(self, term_id, cols, rows):
        self.terminals.resize(term_id, cols, rows)

    @Slot(str)
    def chatSend(self, text):
        self._chat_inflight = True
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
            self.chatResult.emit(False, data.get("error", "AI request failed."))
            return

        text = data.get("text") or ""
        prompt = extract_agent_prompt(text)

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

        statuses = data.get("statuses")
        if isinstance(statuses, list) and 429 in statuses:
            self._trace(
                "Gemini sınırına takılındı; %d. denemede başarılı." % len(statuses),
                "ok",
            )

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

    def _trace(self, text, kind="info"):
        """Otonom adım izleme akışını UI'daki review-trace paneline gönderir."""
        self.agentTrace.emit((text or "").strip(), kind or "info")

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
        self.oc_bridge.send(payload, capture=True)
        snap = self.oc_bridge.await_result()
        done = False
        if snap is not None and snap.output and epoch == self._project_epoch:
            # Son 3-4 adımın sonuçlarını çapa belleğine yaz (sliding context).
            self.chat_session.record_step_result(snap.output)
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
        """UST BAR API MODALI: 6 Gemini + 1 Groq anahtarini config'e kaydeder."""
        try:
            data = json.loads(payload) if payload else {}
            gemini_keys = data.get("gemini") or []
            groq_key = data.get("groq") or ""
            if isinstance(gemini_keys, str):
                gemini_keys = [gemini_keys]
            gemini_keys = [str(k).strip() for k in gemini_keys if k and str(k).strip()]
            groq_key = str(groq_key).strip()
            self._pool.start(
                _Task(
                    service.save_multi_api_keys,
                    (gemini_keys, groq_key),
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


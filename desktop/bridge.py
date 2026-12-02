import json
import logging
import os
import tempfile
import time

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
from backend.evil import evil_config, evil_engine, evil_stages, evil_state
from backend.prompt_detector import (
    build_output_contract,
    extract_agent_prompt,
    looks_like_untagged_task,
    split_agent_prompt,
)
from backend.terminal_manager import TerminalManager
from desktop.analyze_window import AnalyzeWindow

logger = logging.getLogger(__name__)

# OpenCode görev sonucunun (AGENT_TASK_DONE marker) bekleneceği azami süre (sn).
AGENT_RESULT_TIMEOUT = 900.0

# Ajan görev devam sinyali: "BEĞENDİM" onayından sonra Gemini'ye gönderilir
# (TEK PROMPT kuralı: kullanıcı onayı gelmeden ikinci prompt üretilmez).
APPROVE_CONTINUE_MESSAGE = "BEĞENDİM. Sıradaki promptu ver."

# FULL OTONOM MOD: bir OpenCode görevi başarıyla bitince sıradaki adımı
# kendiliğinden üretmesi için Gemini'ye otomatik gönderilen devam sinyali.
AUTO_CONTINUE_MESSAGE = "Devam et. Otomatik modda sıradaki adımı üret."

# FIX-1 (hata-duzeltme-2): "Devam et" adimi basarisizliginda (orn. Gemini 503)
# yeniden deneme zinciri. 4 deneme; geri cekilme 20/40/80/160 sn.
DEVAM_MAKS_DENEME = 4
DEVAM_GERI_CEKILME = (20, 40, 80, 160)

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
    "[AGENT_SOLIS_PROMPT] ile [/AGENT_SOLIS_PROMPT] etiketlerinin ARASINA yazarak "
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
    # Tek Gemini anahtar kaydi sonucu.
    geminiKeyResult = Signal(bool, str)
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
    # EVIL MODE (Faz 4): otomatik teslim sonucu + proje bitis/basarisizlik sinyalleri.
    evilLaunchResult = Signal(bool, str)
    projectCompleted = Signal(str)
    projectFailed = Signal(str)
    # EVIL MODE (Faz 5): kontrol paneli sinyalleri.
    evilStatusChanged = Signal(str)
    evilLog = Signal(str)
    evilCycleResult = Signal(bool, str)
    evilSettingsResult = Signal(bool, str)
    # FIX-5 (hata-duzeltme-2): klasor acma sonucu.
    evilFolderResult = Signal(bool, str)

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

        # İMAJ ANALİZİ (Faz 3): sağ-alt "ANALİZ ET" butonuyla açılan ayrı pencere.
        # Referans, Qt'nin pencereyi GC etmemesi ve tekrar açılabilmesi için tutulur.
        self._analyze_window = None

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

        # EVIL MODE (Faz 4): otomatik teslim durumu (opencode TUI hazirlik izleyicisi).
        self._evil_tui = None
        self._evil_launch_prompt = ""
        self._evil_launch_folder = ""
        # EVIL MODE (Faz 5): dongu durumu + durdurma/duraklatma istegi.
        self._evil_calisiyor = False
        self._evil_dur_iste = False
        # EVIL MODE (Faz 6): surekli otonom dongu (cooldown/kota geri cekilmesi + resume).
        self._evil_bekle_sn = 0.0
        self._evil_kota_deneme = 0
        self._evil_dongu_aktif = False
        # FIX-1: "Devam et" adimi yeniden deneme durumu.
        self._devam_tekrar = 0
        self._devam_beklemede = False
        self._devam_epoch = self._project_epoch
        try:
            resume = evil_engine.resume_karari()
            if resume.get("mod") in ("izleme", "devam", "kota"):
                # Kullanici otonom modu acik birakti: proje bitince sonraki dongu
                # tetiklensin (uygulama acilisinda kendiliginden uretim BASLATILMAZ).
                self._evil_dongu_aktif = True
        except Exception:
            pass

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
        """Setup ekranina gidemeden API yonetimi icin: kayitli Gemini + Groq anahtarlari."""
        try:
            return json.dumps(
                {
                    "gemini": config_manager.get_gemini_api_keys(),
                    "groq": evil_config.get_evil_groq_api_key(),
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
        return json.dumps(self._do_switch_project_folder(path), ensure_ascii=False)

    def _do_switch_project_folder(self, path):
        """Proje klasoru gecisinin DIYALOGSUZ govdesi (UI + Evil Mode ortak kullanir).

        Ayni islemler yapilir: config yazimi, git checkpoint kopusu, yolda olan
        isteklerin sizmasini engelleme (epoch), proje durumu sifirlama ve
        terminalin yeni klasorde yeniden acilmasi.
        """
        result = service.set_project_folder(path)
        if not result.get("success"):
            return result

        # Eski projeden tam kopus: git geri-alma noktasi yeni projeye tasinmaz.
        config_manager.clear_approved_commit()

        # FIX-2 (seffaflik, hata-duzeltme-2): yolda is varken kesinti acikca uyarilir.
        if self._chat_inflight or self._forwarding:
            self._trace("Uyarı: devam eden iş kesiliyor (proje değişimi).", "warn")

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
        return {
            "success": True,
            "folder": folder,
            "name": result.get("name", folder),
            "term_error": term_error,
        }

    # ---------- İMAJ ANALİZİ (Faz 3): ayrı analiz penceresi ----------

    @Slot()
    def openAnalysisWindow(self):
        """Sağ-alt "ANALİZ ET" butonu: ayrı İmaj Analizi penceresini açar.

        Pencere zaten açıksa öne getirilir. Mevcut OpenCode terminali/sohbet
        akışına dokunulmaz (analiz penceresi kendi terminalini (id=2) yönetir).
        """
        try:
            if self._analyze_window is not None:
                self._analyze_window.showNormal()
                self._analyze_window.raise_()
                self._analyze_window.activateWindow()
                return
            self._analyze_window = AnalyzeWindow(self.parent())
            self._analyze_window.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self._analyze_window.destroyed.connect(self._on_analyze_window_closed)
            self._analyze_window.show()
            self._trace("İmaj Analizi penceresi açıldı.", "info")
        except Exception as e:  # noqa: BLE001
            logger.error("Analiz penceresi açılamadı: %s", type(e).__name__)
            self._trace("İmaj Analizi penceresi açılamadı.", "err")

    def _on_analyze_window_closed(self, *args):
        """Pencere kapanınca referansı temizle (tekrar açılabilir)."""
        self._analyze_window = None

    def closeAnalysisWindow(self):
        """Ana pencere kapanırken analiz penceresini de kapat."""
        if self._analyze_window is not None:
            try:
                self._analyze_window.close()
            except Exception:  # noqa: BLE001
                pass
            self._analyze_window = None

    # ---------- EVIL MODE (Faz 4): otomatik proje teslimi ----------

    @Slot(str)
    def evilLaunchProject(self, payload):
        """EVIL MODE: uretilen proje klasorunu acar; opencode'u OTOMATIK baslatir
        ve baslangic promptunu sohbet akisina verir (TAM OTOMATIK teslim).

        Payload JSON: {"folder", "prompt", "auto_launch_opencode": bool}.
        Gelistirme mevcut zincirden gecer: sohbet -> Gemini planlar ->
        [AGENT_SOLIS_PROMPT] -> OpenCode (mimariyi Agent Solis/OpenCode belirler).
        """
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        folder = str(data.get("folder") or "").strip()
        prompt = str(data.get("prompt") or "").strip()
        auto = data.get("auto_launch_opencode")
        if auto is None:
            auto = evil_config.get_evil_auto_launch_opencode()

        hata = evil_engine.teslim_payload_kontrol(folder, prompt)
        if hata:
            self._trace("Evil Mode teslim hatası: %s" % hata, "err")
            self.evilLaunchResult.emit(False, hata)
            return

        result = self._do_switch_project_folder(folder)
        if not result.get("success"):
            msg = result.get("error") or "Proje klasörü açılamadı."
            self._trace("Evil Mode teslim hatası: %s" % msg, "err")
            self.evilLaunchResult.emit(False, str(msg))
            return

        self._evil_launch_folder = folder
        self._evil_launch_prompt = prompt
        evil_engine.teslim_kaydet(folder)
        self._trace("Evil Mode: %s teslim ediliyor." % folder, "info")
        self._evil_log("Teslim ediliyor: %s" % folder)

        if not auto:
            # Manuel TUI modu: prompt dogrudan sohbet akisina (opencode elle acilir).
            evil_engine.gelistirme_kaydet()
            self.chatSend(prompt)
            self.evilLaunchResult.emit(True, "Prompt gönderildi (opencode elle açılır).")
            return

        if evil_engine.opencode_komut_kontrol() is None:
            self._trace("opencode komutu PATH'te bulunamadı; başlatılamadı.", "err")
            self.evilLaunchResult.emit(False, "opencode komutu bulunamadı (PATH).")
            self._evil_proje_basarisiz(folder, "opencode komutu bulunamadı (PATH)")
            return

        self._evil_tui = evil_engine.TuiHazirlikIzleyici()
        self.terminals.write(1, "opencode\r")
        self._trace("OpenCode otomatik başlatılıyor (cmd)…", "info")
        self._pool.start(_Task(self._evil_wait_tui, (), self, "deliverEvilTuiReady"))

    def _evil_wait_tui(self):
        """(worker) OpenCode TUI'sinin hazir olmasini bekler; sonuc GUI'ye doner."""
        izleyici = self._evil_tui
        if izleyici is None:
            return {"hazir": False, "hata": "TUI izleyicisi yok."}
        return evil_engine.opencode_bekle(
            izleyici,
            timeout_sn=evil_engine.EVIL_TUI_TIMEOUT_SN,
            sessizlik_sn=evil_engine.EVIL_TUI_SESSIZLIK_SN,
        )

    @Slot(str)
    def deliverEvilTuiReady(self, payload):
        """OpenCode bekleme sonucu: hazir ise prompt sohbet akisina verilir."""
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        self._evil_tui = None
        prompt = self._evil_launch_prompt or ""
        folder = self._evil_launch_folder or config_manager.get_project_folder()
        if data.get("hazir"):
            self._trace("OpenCode hazır; başlangıç promptu sohbet akışına veriliyor.", "ok")
            evil_engine.gelistirme_kaydet()
            self.chatSend(prompt)
            self.evilLaunchResult.emit(True, "OpenCode hazır; geliştirme başladı.")
            return
        hata = str(data.get("hata") or "bilinmeyen hata")
        self._trace("OpenCode başlatılamadı: %s" % hata, "err")
        self.evilLaunchResult.emit(False, hata)
        self._evil_proje_basarisiz(folder, "OpenCode başlatılamadı: %s" % hata)

    def _evil_gelistirme_suruyor(self):
        """Evil projesinde gelistirme suruyor mu? (bilgi notu icin; artik engel degil)."""
        try:
            return evil_state.durumu_yukle().get("durum") == evil_state.GELISTIRME
        except Exception:
            return False

    def _evil_araya_girdi_notu(self, yarim=None):
        """Yarim kalan projelere 'ARAYA GİRDİ' notu yazar (sessiz gecis kaydi).

        KULLANICI KARARI (13.11.2026): BASLAT yeni projeye sessizce gecer;
        kesilen projeye yalnizca bu not dusulur — plan kayitli kaldigi icin
        GELISTIRMEYE DEVAM ET ile her zaman surdurulebilir.
        """
        kayitli = {}
        try:
            for k in (yarim or []):
                yol = str(k.get("klasor") or "")
                if yol:
                    kayitli[os.path.normcase(os.path.normpath(yol))] = yol
        except Exception:
            pass
        try:
            if self._evil_gelistirme_suruyor():
                folder = config_manager.get_project_folder()
                if folder and self._evil_proje_mi(folder):
                    kayitli.setdefault(os.path.normcase(os.path.normpath(folder)), folder)
        except Exception:
            pass
        not_ = (
            "ARAYA GİRDİ — yeni proje başlatıldı (%s); "
            "GELİŞTİRMEYE DEVAM ET ile sürdürülebilir." % time.strftime("%Y-%m-%d %H:%M")
        )
        for yol in kayitli.values():
            try:
                evil_state.proje_durumu_yaz(yol, not_)
            except Exception:
                pass

    def _evil_proje_mi(self, folder):
        """Klasor Evil Mode projesi mi? (Evil Mode YALNIZCA kendi klasorlerinde islem yapar)

        FIX-4 (Bug #9): Windows'ta yollar buyuk/kucuk harf duyarsiz oldugu icin
        `normcase` ile karsilastirilir; `realpath` sembolik baglantilari acar.
        """
        try:
            folder = os.path.normcase(os.path.realpath(os.path.normpath(str(folder or ""))))
            kok = os.path.normcase(os.path.realpath(os.path.normpath(evil_state.projeler_koku())))
            return bool(folder) and folder.startswith(kok) and os.path.isfile(
                os.path.join(folder, evil_state.ASAMA_DOSYALARI["S5"])
            )
        except Exception:
            return False

    def _evil_kapanis_baslat(self, durum, folder, entry, tip):
        """Proje bitisi -> Groq'a kapanis bildirimi (yalnizca Evil Mode projelerinde)."""
        if not self._evil_proje_mi(folder):
            return
        kanitlar = {
            "durum": durum,
            "giris_noktasi": entry,
            "not": tip or "",
            "adim_sayisi": self._auth_steps,
        }
        self._trace("Evil Mode: proje bitişi Groq'a bildiriliyor (kapanış değerlendirmesi)…", "info")
        self._pool.start(
            _Task(self._kapanis_tamamlandi, (folder, kanitlar), self, "deliverEvilKapanis")
        )

    def _kapanis_tamamlandi(self, folder, kanitlar):
        """(worker) Kapanis cagrisi + olay etiketi (dongu karari icin)."""
        sonuc = evil_engine.proje_tamamlandi_isle(folder, kanitlar)
        sonuc["olay"] = "tamamlandi"
        return sonuc

    def _kapanis_basarisiz(self, folder, hata):
        """(worker) Basarisizlik kapanisi + olay etiketi (dongu karari icin)."""
        sonuc = evil_engine.proje_basarisiz_isle(folder, hata)
        sonuc["olay"] = "basarisiz"
        return sonuc

    def _evil_proje_basarisiz(self, folder, hata):
        """Basarisizlik: Evil Mode projesinde durum + Groq kapanis bildirimi."""
        if not self._evil_proje_mi(folder):
            return
        self._trace("Evil Mode: başarısızlık kaydediliyor (%s)." % hata, "warn")
        self._pool.start(
            _Task(self._kapanis_basarisiz, (folder, str(hata)), self, "deliverEvilKapanis")
        )

    @Slot(str)
    def deliverEvilKapanis(self, payload):
        """Kapanis cagrisi sonucu: bildirim + Faz 6 dongu karari (sonraki fikir)."""
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        if data.get("bildirim") == "gonderildi":
            self._trace(
                "Evil Mode: kapanış değerlendirmesi Groq'a gönderildi (%s)."
                % data.get("sonuc", "?"),
                "ok",
            )
            self._evil_log("Kapanış değerlendirmesi Groq'a gönderildi (%s)." % data.get("sonuc", "?"))
        else:
            self._trace("Evil Mode: Groq bildirimi BEKLİYOR (%s)." % data.get("hata", "?"), "warn")
            self._evil_log("Groq bildirimi BEKLİYOR (%s)." % data.get("hata", "?"))

        # Faz 6: dongu karari — tamamlaninca cooldown + sonraki fikir;
        # basarisizlikta DONGU DURUR (hicbir durumda "hata -> yeni proje" yok).
        olay = "tamamlandi" if data.get("olay", "tamamlandi") == "tamamlandi" else "basarisiz"
        karar = evil_engine.dongu_karari(
            self._evil_dongu_aktif, self._evil_dur_iste, olay, self._evil_kota_deneme
        )
        if karar["eylem"] == "devam":
            self._evil_bekle_sn = karar["bekle_sn"]
            if not self._evil_calisiyor:
                self._evil_calisiyor = True
                self._pool.start(
                    _Task(self._evil_run_cycle, (), self, "deliverEvilCycleResult")
                )
            self._evil_log(
                "Sıradaki döngü %d sn sonra başlayacak." % int(karar["bekle_sn"])
            )
        else:
            self._evil_dongu_aktif = False
            self._evil_log(karar["neden"])
        self.evilStatusChanged.emit(self._evil_status_json())

    # ---------- EVIL MODE (Faz 5): kontrol paneli slotlari ----------

    def _evil_log(self, text):
        """Panel canli izleme akisina satir yazar (worker thread'den de guvenli)."""
        try:
            self.evilLog.emit(str(text))
        except Exception:
            pass

    def _evil_status_json(self):
        """Panel durum paketi: durum + aktif fikir + fikir listesi + ayarlar + dongu."""
        try:
            state = evil_state.durumu_yukle()
            return json.dumps(
                {
                    "durum": state.get("durum"),
                    "aktif_fikir": state.get("aktif_fikir"),
                    "calisiyor": bool(self._evil_calisiyor),
                    "dongu": bool(self._evil_dongu_aktif),
                    "resume": evil_engine.resume_karari(),
                    "yarim_projeler": evil_engine.yarim_gelistirme_bul(),
                    "son_hata": state.get("son_hata", ""),
                    "fikirler": evil_state.indeksi_yukle()[-20:],
                    "ayarlar": {
                        "groq_key": evil_config.get_evil_groq_api_key(),
                        "groq_model": evil_config.get_evil_groq_model(),
                        "root": evil_config.get_evil_projects_root(),
                        "auto_launch": evil_config.get_evil_auto_launch_opencode(),
                        "daily_limit": evil_config.get_evil_daily_project_limit(),
                    },
                },
                ensure_ascii=False,
            )
        except Exception as e:
            logger.warning("evilStatus paketi üretilemedi: %s", type(e).__name__)
            return json.dumps({"durum": "kapali", "fikirler": []}, ensure_ascii=False)

    @Slot(result=str)
    def evilStatus(self):
        """Panel durum/ayar paketi (JSON)."""
        return self._evil_status_json()

    @Slot(str)
    def evilStart(self, payload=""):
        """EVIL MODE BASLAT: surekli otonom dongu (S1-S5 uretim + tam otomatik teslim).

        KULLANICI KARARI (13.11.2026): yarim/bitmemis proje olsa bile BASLAT
        her zaman YENI fikir bulur ve yeni projeye GECER (sessiz gecis — onay
        sorulmaz). Yarim projeler panelde kalmaya devam eder; GELISTIRMEYE
        DEVAM ET ile istenirse sonradan surdurulur. `payload` geriye donuk
        uyum icin kabul edilir ({"force"} artik gerekmez).
        """
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        # Sessiz gecis kaydi: yarim kalanlara "ARAYA GİRDİ" notu + iz satiri.
        try:
            yarim = evil_engine.yarim_gelistirme_bul()
        except Exception:
            yarim = []
        if yarim or self._evil_gelistirme_suruyor():
            self._evil_araya_girdi_notu(yarim)
            ilk = (yarim[0] if yarim else {}).get("slug") or "mevcut proje"
            self._trace(
                "%s yarım kalmıştı; yeni fikir üretiliyor (GELİŞTİRMEYE DEVAM ET ile sürdürülebilir)." % ilk,
                "info",
            )
        if self._evil_calisiyor:
            self._evil_log("Döngü zaten çalışıyor.")
            return
        self._evil_dur_iste = False
        self._evil_calisiyor = True
        self._evil_dongu_aktif = True
        self._evil_kota_deneme = 0
        self._evil_bekle_sn = 0.0
        try:
            evil_config.set_evil_enabled(True)
        except Exception:
            pass
        self._evil_log("Evil Mode başlatıldı: otonom döngü (üretim + otomatik teslim).")
        self.evilStatusChanged.emit(self._evil_status_json())
        self._pool.start(_Task(self._evil_run_cycle, (), self, "deliverEvilCycleResult"))

    @Slot(str)
    def evilResumeDevelopment(self, payload=""):
        """FIX-3 (hata-duzeltme-2): yarim kalmis gelistirmeyi kaldigi yerden surdurur.

        Payload JSON {"folder", "auto_launch_opencode"} — klasore gecilir,
        gerekirse `opencode` otomatik acilir ve sohbete "Devam et" gonderilir
        (FIX-1'in yeniden deneme guvencesiyle). FIX-2 korumasi bu BILINCLI devam
        yolunu engellemez.
        """
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        folder = str(data.get("folder") or "").strip()
        if not folder or not os.path.isdir(folder):
            self.evilLaunchResult.emit(False, "Proje klasörü bulunamadı.")
            return
        if not self._evil_proje_mi(folder):
            self.evilLaunchResult.emit(False, "Bu klasör bir Evil Mode projesi değil.")
            return
        auto = data.get("auto_launch_opencode")
        if auto is None:
            auto = evil_config.get_evil_auto_launch_opencode()

        result = self._do_switch_project_folder(folder)
        if not result.get("success"):
            msg = result.get("error") or "Proje klasörü açılamadı."
            self.evilLaunchResult.emit(False, str(msg))
            return

        self._evil_launch_folder = folder
        self._evil_launch_prompt = AUTO_CONTINUE_MESSAGE
        self._trace("Geliştirmeye devam ediliyor: %s" % os.path.basename(folder), "ok")
        self._evil_log("Geliştirmeye devam ediliyor: %s" % os.path.basename(folder))

        if not auto:
            # Manuel TUI modu: devam adimi dogrudan sohbet akisina.
            self.chatSend(AUTO_CONTINUE_MESSAGE)
            self.evilLaunchResult.emit(True, "Devam adımı gönderildi (opencode elle açılır).")
            self.evilStatusChanged.emit(self._evil_status_json())
            return

        if evil_engine.opencode_komut_kontrol() is None:
            self._trace("opencode komutu PATH'te bulunamadı; başlatılamadı.", "err")
            self.evilLaunchResult.emit(False, "opencode komutu bulunamadı (PATH).")
            return
        self._evil_tui = evil_engine.TuiHazirlikIzleyici()
        self.terminals.write(1, "opencode\r")
        self._trace("OpenCode başlatılıyor (devam için)…", "info")
        self._pool.start(_Task(self._evil_wait_tui, (), self, "deliverEvilTuiReady"))

    @Slot(str)
    def evilOpenFolder(self, path=""):
        """FIX-5 (hata-duzeltme-2): proje klasorunu dosya yoneticisinde acar.

        Guvenlik: yalnizca Evil Mode kendi kokunde (evil_projects_root) kalan
        klasorler acilabilir; normcase/realpath ile karsilastirilir.
        """
        try:
            folder = os.path.normcase(os.path.realpath(os.path.normpath(str(path or ""))))
            kok = os.path.normcase(
                os.path.realpath(os.path.normpath(evil_config.get_evil_projects_root()))
            )
            if not folder or not folder.startswith(kok) or not os.path.isdir(folder):
                uyari = "Klasör açılamaz: yalnızca Evil Mode kendi klasörleri açılabilir."
                self._evil_log(uyari)
                self.evilFolderResult.emit(False, uyari)
                return
            os.startfile(folder)
            self._evil_log("Klasör açıldı: %s" % folder)
            self.evilFolderResult.emit(True, folder)
        except Exception as e:
            logger.warning("evilOpenFolder failed: %s", type(e).__name__)
            self._evil_log("Klasör açılamadı.")
            self.evilFolderResult.emit(False, "Klasör açılamadı.")

    def _evil_iptal_mi(self):
        """(worker) Kill-switch: durdurma/duraklatma istegi veya dongu kapali mi?"""
        return bool(self._evil_dur_iste or not self._evil_dongu_aktif)

    def _evil_run_cycle(self):
        """(worker) Döngü gövdesi: interruptible bekleme + politika + üretim."""
        try:
            bekle = float(self._evil_bekle_sn or 0.0)
            self._evil_bekle_sn = 0.0
            if bekle > 0:
                self._evil_log("Sonraki döngü %.0f sn sonra başlıyor…" % bekle)
                if not evil_engine.bekleme_durumu(bekle, iptal=self._evil_iptal_mi):
                    self._evil_log("Bekleme iptal edildi (kill-switch).")
                    return {"cycle": True, "sonuc": {"success": False, "hata": "İptal edildi.", "iptal": True}}
            if evil_engine.gunluk_limit_doldu():
                return {
                    "cycle": True,
                    "sonuc": {"success": False, "hata": "Günlük proje limiti doldu.", "limit": True},
                }
            sonuc = evil_stages.asamalari_uret()
            return {"cycle": True, "sonuc": sonuc}
        except Exception as e:
            logger.warning("Evil döngü hatası: %s", e)
            return {"cycle": True, "sonuc": {"success": False, "hata": str(e), "kota": False}}

    @Slot(str)
    def deliverEvilCycleResult(self, payload):
        """Uretim bitti: karar fonksiyonuyla siradaki dongu adimi belirlenir (Faz 6)."""
        self._evil_calisiyor = False
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        sonuc = data.get("sonuc") or {}

        if sonuc.get("iptal"):
            self._evil_dongu_aktif = False
            self._evil_log("Döngü iptal edildi.")
            self.evilStatusChanged.emit(self._evil_status_json())
            self.evilCycleResult.emit(False, "Döngü iptal edildi.")
            return

        if not sonuc.get("success"):
            olay = (
                "anahtar_yok"
                if sonuc.get("anahtar_hatasi")
                else "kota"
                if sonuc.get("kota")
                else "limit"
                if sonuc.get("limit")
                else "basarisiz"
            )
            karar = evil_engine.dongu_karari(
                self._evil_dongu_aktif,
                self._evil_dur_iste,
                olay,
                self._evil_kota_deneme,
                retry_after_sn=sonuc.get("retry_after_sn"),
            )
            self._evil_kota_deneme = karar["kota_deneme"]
            self._evil_log("%s" % karar["neden"])
            if karar["eylem"] == "devam":
                # Kota geri cekilmesi: bekleme + checkpoint'ten yeniden dene.
                self._evil_bekle_sn = karar["bekle_sn"]
                self._evil_calisiyor = True
                self._pool.start(
                    _Task(self._evil_run_cycle, (), self, "deliverEvilCycleResult")
                )
                self.evilStatusChanged.emit(self._evil_status_json())
                self.evilCycleResult.emit(False, str(sonuc.get("hata") or karar["neden"]))
                return
            self._evil_dongu_aktif = False
            self.evilStatusChanged.emit(self._evil_status_json())
            self.evilCycleResult.emit(False, str(sonuc.get("hata") or karar["neden"]))
            return

        klasor = str(sonuc.get("klasor") or "")
        slug = str(sonuc.get("slug") or os.path.basename(os.path.normpath(klasor)))
        if self._evil_dur_iste:
            # Durdurma/duraklatma istendi: teslim EDILMEZ; uretim kayitli kalir.
            self._evil_dongu_aktif = False
            self._evil_log("Durdurma/duraklatma istendi — teslim atlandı: %s" % slug)
            self.evilStatusChanged.emit(self._evil_status_json())
            self.evilCycleResult.emit(True, "Üretim tamam ama teslim durdurma isteği nedeniyle atlandı.")
            return
        prompt = ""
        try:
            with open(sonuc.get("prompt_yolu") or "", "r", encoding="utf-8") as f:
                prompt = f.read()
        except Exception:
            prompt = ""
        self._evil_log("Üretim tamam: %s — teslim ediliyor… (%s)" % (slug, klasor))
        self.evilStatusChanged.emit(self._evil_status_json())
        self.evilCycleResult.emit(True, "Üretim tamam; teslim: %s (%s)" % (slug, klasor))
        self.evilLaunchProject(
            json.dumps(
                {
                    "folder": klasor,
                    "prompt": prompt,
                    "auto_launch_opencode": evil_config.get_evil_auto_launch_opencode(),
                },
                ensure_ascii=False,
            )
        )

    @Slot()
    def evilPause(self):
        """DURAKLAT: mevcut asama guvenle biter; yeni dongu/teslim baslamaz."""
        self._evil_dur_iste = True
        self._evil_dongu_aktif = False
        try:
            evil_state.gec(evil_state.DURAKLATILDI)
        except Exception:
            pass
        self._evil_log("Duraklatıldı: mevcut aşama bitince durur.")
        self.evilStatusChanged.emit(self._evil_status_json())

    @Slot()
    def evilStop(self):
        """EVIL MODU DURDUR: otonom donguyu kapatir (kullanici istedigi an)."""
        self._evil_dur_iste = True
        self._evil_dongu_aktif = False
        try:
            evil_config.set_evil_enabled(False)
            evil_state.gec(evil_state.KAPALI)
        except Exception:
            pass
        self._evil_log("Evil Mode durduruldu.")
        self.evilStatusChanged.emit(self._evil_status_json())

    @Slot(str)
    def evilSaveSettings(self, payload):
        """Panel ayarlarini kaydeder (Groq anahtari/model, kok, limit, auto-launch)."""
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        if not isinstance(data, dict) or not data:
            self.evilSettingsResult.emit(False, "Geçersiz ayar verisi.")
            return
        try:
            ok = True
            key = str(data.get("groq_key") or "").strip()
            if key != evil_config.get_evil_groq_api_key():
                if key and len(key) <= 10:
                    self.evilSettingsResult.emit(False, "Groq anahtarı çok kısa görünüyor.")
                    return
                ok = evil_config.set_evil_groq_api_key(key) and ok
            model = str(data.get("groq_model") or "").strip()
            if model and model != evil_config.get_evil_groq_model():
                ok = evil_config.set_evil_groq_model(model) and ok
            root = str(data.get("root") or "").strip()
            if root and root != evil_config.get_evil_projects_root():
                ok = evil_config.set_evil_projects_root(root) and ok
            try:
                limit = int(data.get("daily_limit") or 0)
            except (TypeError, ValueError):
                limit = 0
            if limit:
                ok = evil_config.set_evil_daily_project_limit(limit) and ok
            auto = data.get("auto_launch")
            if auto is not None:
                ok = evil_config.set_evil_auto_launch_opencode(bool(auto)) and ok
            self.evilSettingsResult.emit(
                bool(ok),
                "Evil Mode ayarları kaydedildi." if ok else "Ayarlar kaydedilemedi.",
            )
        except Exception as e:
            logger.warning("evilSaveSettings failed: %s", type(e).__name__)
            self.evilSettingsResult.emit(False, "Ayarlar kaydedilemedi.")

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
        # FIX-1: devam yeniden deneme durumu da proje ile birlikte sifirlanir.
        self._devam_tekrar = 0
        self._devam_beklemede = False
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
            # FIX-1 (hata-duzeltme-2): "Devam et" adimi basarisizsa (orn. Gemini
            # 503) sessizce olmez — geri cekilmeli olarak yeniden denenir.
            if getattr(self, "_last_chat_text", "") == AUTO_CONTINUE_MESSAGE and self._devam_yeniden_dene():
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

        # FIX-1: "Devam et" adimi basarili geldiyse yeniden deneme sayaci sifirlanir.
        if getattr(self, "_last_chat_text", "") == AUTO_CONTINUE_MESSAGE:
            self._devam_tekrar = 0
            self._devam_beklemede = False

        # FAZ D: yeni hedef için N parçalı üretim planı çıkarıldıysa tek satır iz
        # + adım sayacı sıfırlanır (yeni iş = taze sayaç).
        plan = data.get("plan")
        if isinstance(plan, dict) and plan.get("parts"):
            self._auth_steps = 0
            note = " (yerel yedek plan)" if plan.get("fallback") else ""
            self._trace(
                "📐 Üretim planı: %d parça%s — sırayla üretilecek."
                % (int(plan["parts"]), note),
                "ok",
            )

        # MEMORY FAZ 3: yerel hafıza komutu (Gemini'ye gidilmedi; çapa korunur).
        # Panel gürültüsü olmadan doğrudan sonucu göster.
        if data.get("local_command"):
            self.chatResult.emit(True, text)
            return

        # (Yonlendirme sayaci kaldirildi: tek API — tum istekler Gemini.)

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
        # (Groq yonlendirme izi kaldırıldı: tek API — tüm istekler Gemini.)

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
            self.projectCompleted.emit(
                json.dumps({"folder": folder, "entry": entry, "tip": tip}, ensure_ascii=False)
            )
            self._evil_kapanis_baslat("tamamlandi", folder, entry, tip)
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
        self.projectCompleted.emit(
            json.dumps({"folder": folder, "entry": None, "tip": None}, ensure_ascii=False)
        )
        self._evil_kapanis_baslat("tamamlandi", folder, None, None)

    # ---------- Gemini -> OpenCode otomatik köprü (TEK PROMPT) ----------

    def _queue_agent_forward(self, prompt):
        """Ayıklanan tekil promptu OpenCode terminaline (Enter ile) kuyruğa alır.

        Tek seferde tek ajan görevi çalışır; görev sürerken gelen yeni promptlar
        sıraya alınır (aynı hedefin adımları kaybolmaz). Çapa hedefi değişince
        otonom adım / etiket-yeniden-üretme sayaçları sıfırlanır.
        """
        if not self.terminals.is_running(1):
            self._trace("OpenCode terminali çalışmıyor; adım gönderilemedi.", "err")
            return "[AGENT_SOLIS_PROMPT] OpenCode terminali çalışmadığı için gönderilemedi."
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
                    "[AGENT_SOLIS_PROMPT] Bekleyen görev kuyruğu dolu; bu adım "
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
            return "[AGENT_SOLIS_PROMPT] OpenCode'da bir görev sürüyor; bu adım sıraya alındı."
        self._forwarding = True
        self._trace_seq += 1
        self._trace("Adım %d → OpenCode'a gönderildi." % self._trace_seq, "ok")
        self._pool.start(
            _Task(self._run_agent_forward, (prompt,), self, "deliverAgentForwardResult")
        )
        return "[AGENT_SOLIS_PROMPT] OpenCode penceresine gönderildi."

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
            self.projectFailed.emit(
                json.dumps(
                    {"folder": config_manager.get_project_folder(), "hata": "OpenCode görevi başarısız"},
                    ensure_ascii=False,
                )
            )
            self._evil_proje_basarisiz(
                config_manager.get_project_folder(), "OpenCode görevi başarısız"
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
            self.projectFailed.emit(
                json.dumps(
                    {"folder": config_manager.get_project_folder(), "hata": "süre aşımı"},
                    ensure_ascii=False,
                )
            )
            self._evil_proje_basarisiz(
                config_manager.get_project_folder(),
                "OpenCode görevi süre aşımı (%d sn)" % AGENT_RESULT_TIMEOUT,
            )
            return
        if project_done:
            self._auth_steps = 0
            self._report_project_completion()
            return

        # FULL OTONOM: görev başarıyla bitti -> plan parçası ilerler + sıradaki
        # adımı otomatik üret.
        if marker_seen:
            self._advance_plan_progress()
            self._continue_autonomous()

    def _advance_plan_progress(self):
        """OpenCode adımı başarılı bitince üretim planında bir parça ilerler.

        '✔ Parça i/N' izi; son parça geçildiyse '✔ Tüm parçalar tamamlandı'.
        Bellek kapalıysa/plan yoksa sessizce atlar.
        """
        session = self.chat_session
        if session is None or not hasattr(session, "get_plan"):
            return
        try:
            plan = session.get_plan()
            if not plan:
                return
            done_no = int(plan.get("current_part") or 0)
            total = int(plan.get("parts") or 0)
            nxt = session.advance_plan()
        except Exception:
            logger.warning("Plan ilerletme başarısız", exc_info=True)
            return
        if done_no >= 1 and total and done_no <= total:
            self._trace(
                "✔ Parça %d/%d tamamlandı." % (done_no, total), "ok"
            )
        if nxt is None and done_no >= total and total:
            self._trace(
                "✔ Tüm parçalar tamamlandı (%d/%d)." % (total, total), "ok"
            )

    def _autonomous_limit(self):
        """Otonom mod adım sınırı: planda N varsa N+2 (min 10), yoksa sabit."""
        session = self.chat_session
        try:
            plan = session.get_plan() if (session and hasattr(session, "get_plan")) else None
        except Exception:
            plan = None
        if plan:
            try:
                return max(int(plan.get("parts") or 0) + 2, 10)
            except (TypeError, ValueError):
                pass
        return AUTONOMOUS_MAX_STEPS

    def _continue_autonomous(self):
        """FULL OTONOM adım: OpenCode işini bitirdiyse Gemini'den sıradaki promptu iste.

        Adım sınırı (`_autonomous_limit`; planda N varsa N+2) dolarsa durur ve
        kullanıcı onayı ister.
        """
        if not self._autonomous:
            return
        self._auth_steps += 1
        if self._auth_steps >= self._autonomous_limit():
            self._trace("Otomatik mod adım sınırına ulaşıldı; onay bekleniyor.", "warn")
            self.chatResult.emit(
                True,
                "(Otomatik mod adım sınırına ulaştı; kullanıcı onayı bekleniyor.)",
            )
            # EVIL MODE izleme kancası: gelistirme tikanma sinyali (kapanis DEGIL;
            # engine karar verir — kullanici 'devam et' diyerek sureci surdurebilir).
            self.projectFailed.emit(
                json.dumps(
                    {
                        "folder": config_manager.get_project_folder(),
                        "hata": "otonom adım sınırı",
                    },
                    ensure_ascii=False,
                )
            )
            return
        self._trace("Otomatik devam — sıradaki adım Gemini'den isteniyor.", "info")
        # FIX-1: yeniden denemelerin doğru projeye ait olduğunu bilmek için.
        self._devam_epoch = self._project_epoch
        self.chatSend(AUTO_CONTINUE_MESSAGE)

    # ---------- FIX-1 (hata-duzeltme-2): "Devam et" adimi saglamligi ----------

    def _devam_iptal_mi(self):
        """Yeniden deneme bekleme iptal kosulu (kill-switch / proje degisimi)."""
        return bool(self._evil_dur_iste) or self._devam_epoch != self._project_epoch

    def _devam_durumu(self, metin):
        """Devam bekleme notunu (varsa) Evil proje durumuna yazar."""
        try:
            folder = config_manager.get_project_folder()
            if self._evil_proje_mi(folder):
                evil_state.proje_durumu_yaz(folder, metin)
        except Exception:
            pass

    def _devam_yeniden_dene(self):
        """Devam adimi basarisizliginda geri cekilmeli yeniden deneme baslatir.

        True  -> hata yutuldu (yeniden deneme planlandi veya beklemede).
        False -> denemeler tukendi / proje degisti; `devam_bekliyor` kaydedildi,
                 otonom dongu durdu (yeni fikir URETILMEZ).
        """
        if self._devam_beklemede:
            return True
        if self._devam_epoch != self._project_epoch:
            return False  # proje degisti; yeniden deneme anlamsiz
        if self._devam_tekrar >= DEVAM_MAKS_DENEME:
            not_ = (
                "DEVAM BEKLİYOR — devam adımı üretilemedi; "
                "GELİŞTİRMEYE DEVAM ET ile sürdürülebilir."
            )
            self._devam_durumu(not_)
            self._trace("Geliştirme devamı bekliyor — GELİŞTİRMEYE DEVAM ET ile sürdürülebilir.", "warn")
            self._evil_log("Geliştirme devamı bekliyor (devam adımı üretilemedi).")
            try:
                karar = evil_engine.dongu_karari(
                    self._evil_dongu_aktif, self._evil_dur_iste, "devam_basarisiz"
                )
                if karar["eylem"] == "durdur" and self._evil_dongu_aktif:
                    self._evil_dongu_aktif = False
                    self._evil_log(karar["neden"])
            except Exception:
                pass
            self.evilStatusChanged.emit(self._evil_status_json())
            return False
        bekle = DEVAM_GERI_CEKILME[min(self._devam_tekrar, len(DEVAM_GERI_CEKILME) - 1)]
        self._devam_tekrar += 1
        self._devam_beklemede = True
        self._devam_epoch = self._project_epoch
        self._trace(
            "Devam adımı başarısız; %d sn sonra yeniden denenecek (%d/%d)."
            % (bekle, self._devam_tekrar, DEVAM_MAKS_DENEME),
            "warn",
        )
        self._pool.start(_Task(self._devam_bekle, (bekle,), self, "deliverDevamRetry"))
        return True

    def _devam_bekle(self, bekle_sn):
        """(worker) Yeniden deneme oncesi interruptible bekleme."""
        tamam = evil_engine.bekleme_durumu(bekle_sn, iptal=self._devam_iptal_mi)
        return {"bekledi": bool(tamam)}

    @Slot(str)
    def deliverDevamRetry(self, payload):
        """Bekleme bitti: devam adimi yeniden denenir (iptal edildiyse degil)."""
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        self._devam_beklemede = False
        if not data.get("bekledi"):
            self._trace("Devam yeniden denemesi iptal edildi.", "warn")
            return
        self._trace(
            "Devam adımı yeniden deneniyor (%d/%d)…"
            % (self._devam_tekrar, DEVAM_MAKS_DENEME),
            "info",
        )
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

        Mod seçimi kalıcı olarak yazılır ve UI'a yansıtılır; yalnızca tercih
        olarak saklanır (tek API: tüm istekler Gemini flash-lite'a gider).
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
        # EVIL MODE: opencode otomatik acilis hazirlik izleyicisini besle.
        izleyici = self._evil_tui
        if izleyici is not None:
            try:
                izleyici.besle(text)
            except Exception:
                logger.debug("Evil TUI izleyici besleme hatası", exc_info=True)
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
    def saveGeminiKeys(self, payload):
        """UST BAR API MODALI: Gemini + (varsa) Evil Mode Groq anahtarini kaydeder.

        Payload: {"gemini": key, "groq": key|None} — `groq` yoksa Groq ayarina
        dokunulmaz (eski tek-API cagri uyumu).
        """
        try:
            data = json.loads(payload) if payload else {}
        except Exception:
            data = {}
        key = data.get("gemini") or data.get("key") or ""
        if isinstance(key, list):
            key = key[0] if key else ""
        groq = data.get("groq")
        if isinstance(groq, list):
            groq = groq[0] if groq else ""
        try:
            self._pool.start(
                _Task(
                    service.save_modal_api_keys,
                    (str(key).strip(), None if groq is None else str(groq).strip()),
                    self,
                    "deliverMultiKeyResult",
                )
            )
        except Exception as e:
            logger.warning("saveGeminiKeys failed: %s", type(e).__name__)
            self.geminiKeyResult.emit(False, "Anahtarlar kaydedilemedi.")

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
        self.geminiKeyResult.emit(success, message)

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
                "Agent Solis-memory.json",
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

    # (Groq yonlendirme izi + sayac testi kaldirildi: tek API.)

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

    tmp_save = os.path.join(tempfile.gettempdir(), "Agent Solis-selftest-mem.json")
    tmp_in = os.path.join(tempfile.gettempdir(), "Agent Solis-selftest-in.json")
    tmp_bad = os.path.join(tempfile.gettempdir(), "Agent Solis-selftest-bad.json")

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
        assert "Agent Solis-selftest-mem.json" in fb.memoryActionResult.emits[-1][1]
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

    # ---------- EVIL MODE (Faz 4): kurgu testleri ----------

    class _TermStub:
        def __init__(self):
            self.calls = []

        def start_all(self, folder, cols=80, rows=24):
            self.calls.append((folder, cols, rows))

    class _SwitchStub(_Stub):
        def __init__(self):
            super().__init__()
            self._forwarding = True
            self._chat_inflight = False
            self._suppress_forward_result = False
            self._suppress_chat_result = False
            self._project_epoch = 3
            self._term_size = (80, 24)
            self.terminals = _TermStub()
            self.reset_calls = 0
            self.mem_traced = False

        def _reset_project_state(self):
            self.reset_calls += 1

        def _trace_memory_loaded(self):
            self.mem_traced = True

    # Yeni slot/sinyaller mevcut olmali.
    for slot_name in (
        "evilLaunchProject",
        "deliverEvilTuiReady",
        "deliverEvilKapanis",
        "evilStart",
        "evilPause",
        "evilStop",
        "evilStatus",
        "evilSaveSettings",
        "deliverEvilCycleResult",
    ):
        assert callable(getattr(Bridge, slot_name, None)), slot_name
    for sig_name in (
        "evilLaunchResult",
        "projectCompleted",
        "projectFailed",
        "evilStatusChanged",
        "evilLog",
        "evilCycleResult",
        "evilSettingsResult",
    ):
        assert hasattr(Bridge, sig_name), sig_name

    saved_cfg = {
        "set_project_folder": service.set_project_folder,
        "clear_approved_commit": config_manager.clear_approved_commit,
        "get_project_folder": config_manager.get_project_folder,
    }
    orig_evil_root = evil_config.get_evil_projects_root
    try:
        service.set_project_folder = lambda p: {"success": True, "folder": p, "name": "ornek"}
        config_manager.clear_approved_commit = lambda: True
        config_manager.get_project_folder = lambda: "D:/evil/projeler/001-ornek"

        # 1) Diyalogsuz proje gecisi: epoch artar, durum sifirlanir, terminal
        #    yeni klasorde acilir (evilLaunchProject bunu kullanir).
        stub = _SwitchStub()
        result = Bridge._do_switch_project_folder(stub, "D:/evil/projeler/001-ornek")
        assert result.get("success") is True, result
        assert stub._project_epoch == 4, stub._project_epoch
        assert stub.reset_calls == 1, stub.reset_calls
        assert stub._suppress_forward_result is True
        assert stub.terminals.calls == [("D:/evil/projeler/001-ornek", 80, 24)], stub.terminals.calls
        assert stub.mem_traced is True

        # 2) evilLaunchProject: gecersiz payload sessizce reddedilir.
        class _LaunchStub(_Stub):
            def __init__(self):
                super().__init__()
                self.evilLaunchResult = _Sig()
                self._evil_gelistirme_suruyor = lambda: False
                self._evil_log = lambda text: None
                self.evilStatusChanged = _Sig()
                self._evil_status_json = lambda: "{}"

        ls = _LaunchStub()
        Bridge.evilLaunchProject(ls, '{"folder": "", "prompt": "yeterince uzun bir baslangic promptu"}')
        assert ls.evilLaunchResult.emits and ls.evilLaunchResult.emits[-1][0] is False, ls.evilLaunchResult.emits
        ls2 = _LaunchStub()
        Bridge.evilLaunchProject(ls2, "bozuk-json{")
        assert ls2.evilLaunchResult.emits[-1][0] is False, ls2.evilLaunchResult.emits

        # 3) _evil_proje_mi: yalnizca kendi proje klasorlerini tanir.
        import shutil as _shutil2

        tmp_evil = tempfile.mkdtemp(prefix="bridge_evil_test_")
        try:
            evil_config.get_evil_projects_root = lambda: tmp_evil
            klasor = os.path.join(tmp_evil, "projeler", "001-x")
            os.makedirs(klasor)
            assert Bridge._evil_proje_mi(_SwitchStub(), klasor) is False  # prompt dosyasi yok
            with open(os.path.join(klasor, "50-agentspace-prompt.md"), "w", encoding="utf-8") as fh:
                fh.write("# prompt")
            assert Bridge._evil_proje_mi(_SwitchStub(), klasor) is True
            # FIX-4 (Bug #9): Windows'ta kasa duyarsiz karsilastirma.
            assert Bridge._evil_proje_mi(_SwitchStub(), klasor.upper()) is True
            assert Bridge._evil_proje_mi(_SwitchStub(), klasor.lower()) is True
            assert Bridge._evil_proje_mi(_SwitchStub(), "D:/baska/klasor") is False
            assert Bridge._evil_proje_mi(_SwitchStub(), "") is False
        finally:
            evil_config.get_evil_projects_root = orig_evil_root
            _shutil2.rmtree(tmp_evil, ignore_errors=True)
    finally:
        service.set_project_folder = saved_cfg["set_project_folder"]
        config_manager.clear_approved_commit = saved_cfg["clear_approved_commit"]
        config_manager.get_project_folder = saved_cfg["get_project_folder"]
        evil_config.get_evil_projects_root = orig_evil_root

    # ---------- EVIL MODE (Faz 5): panel slotlari kurgu testleri ----------

    class _PanelStub(_Stub):
        def __init__(self):
            super().__init__()
            self.evilSettingsResult = _Sig()
            self.evilStatusChanged = _Sig()
            self.evilLog = _Sig()
            self._evil_calisiyor = False
            self._evil_dongu_aktif = False

    saved_evil = {
        "set_key": evil_config.set_evil_groq_api_key,
        "set_model": evil_config.set_evil_groq_model,
        "set_root": evil_config.set_evil_projects_root,
        "set_limit": evil_config.set_evil_daily_project_limit,
        "set_auto": evil_config.set_evil_auto_launch_opencode,
        "get_key": evil_config.get_evil_groq_api_key,
        "get_model": evil_config.get_evil_groq_model,
        "get_root": evil_config.get_evil_projects_root,
        "get_auto": evil_config.get_evil_auto_launch_opencode,
        "get_limit": evil_config.get_evil_daily_project_limit,
    }
    try:
        yazilan = {}
        evil_config.get_evil_groq_api_key = lambda: ""
        evil_config.get_evil_groq_model = lambda: "openai/gpt-oss-120b"
        evil_config.get_evil_projects_root = lambda: os.path.join(tempfile.gettempdir(), "evil-status-yok")
        evil_config.get_evil_auto_launch_opencode = lambda: True
        evil_config.get_evil_daily_project_limit = lambda: 3
        evil_config.set_evil_groq_api_key = lambda k: yazilan.__setitem__("key", k) or True
        evil_config.set_evil_groq_model = lambda m: yazilan.__setitem__("model", m) or True
        evil_config.set_evil_projects_root = lambda p: yazilan.__setitem__("root", p) or True
        evil_config.set_evil_daily_project_limit = lambda n: yazilan.__setitem__("limit", n) or True
        evil_config.set_evil_auto_launch_opencode = lambda b: yazilan.__setitem__("auto", b) or True

        # 1) Kisa Groq anahtari REDDEDILIR; ayarlar yazilmaz.
        ps = _PanelStub()
        Bridge.evilSaveSettings(ps, json.dumps({"groq_key": "kisa"}))
        assert ps.evilSettingsResult.emits[-1][0] is False, ps.evilSettingsResult.emits
        assert "key" not in yazilan, yazilan

        # 2) Gecerli payload: tum alanlar config'e yazilir.
        ps2 = _PanelStub()
        Bridge.evilSaveSettings(
            ps2,
            json.dumps(
                {
                    "groq_key": "gsk_test_key_1234567890",
                    "groq_model": "openai/gpt-oss-120b",
                    "root": "D:/evil",
                    "daily_limit": 5,
                    "auto_launch": False,
                }
            ),
        )
        assert ps2.evilSettingsResult.emits[-1][0] is True, ps2.evilSettingsResult.emits
        assert yazilan.get("key") == "gsk_test_key_1234567890", yazilan
        assert yazilan.get("root") == "D:/evil", yazilan
        assert yazilan.get("limit") == 5, yazilan
        assert yazilan.get("auto") is False, yazilan

        # 3) Bozuk payload: patlamaz, hata doner.
        ps3 = _PanelStub()
        Bridge.evilSaveSettings(ps3, "bozuk-json{")
        assert ps3.evilSettingsResult.emits[-1][0] is False, ps3.evilSettingsResult.emits

        # 4) _evil_status_json: parse edilebilir + zorunlu alanlar.
        ps4 = _PanelStub()
        paket = json.loads(Bridge._evil_status_json(ps4))
        for alan in ("durum", "aktif_fikir", "calisiyor", "dongu", "resume", "fikirler", "ayarlar"):
            assert alan in paket, (alan, paket)
        assert paket["ayarlar"]["groq_model"] == "openai/gpt-oss-120b", paket

        # 5) evilStatus slotu JSON dondurur (stub'a yontemi baglayarak).
        ps4._evil_status_json = lambda: Bridge._evil_status_json(ps4)
        assert json.loads(Bridge.evilStatus(ps4))["durum"] in (
            "kapali", "fikir_ariyor", "arastirma", "tasarim", "prompt_hazir",
            "teslim_bekliyor", "gelistirme_uygulamada", "tamamlandi", "hatali",
            "kota_bekliyor", "duraklatildi",
        )
    finally:
        evil_config.set_evil_groq_api_key = saved_evil["set_key"]
        evil_config.set_evil_groq_model = saved_evil["set_model"]
        evil_config.set_evil_projects_root = saved_evil["set_root"]
        evil_config.set_evil_daily_project_limit = saved_evil["set_limit"]
        evil_config.set_evil_auto_launch_opencode = saved_evil["set_auto"]
        evil_config.get_evil_groq_api_key = saved_evil["get_key"]
        evil_config.get_evil_groq_model = saved_evil["get_model"]
        evil_config.get_evil_projects_root = saved_evil["get_root"]
        evil_config.get_evil_auto_launch_opencode = saved_evil["get_auto"]
        evil_config.get_evil_daily_project_limit = saved_evil["get_limit"]

    # ---------- EVIL MODE (Faz 6): surekli dongu karar akisi testleri ----------

    class _LoopStub(_PanelStub):
        def __init__(self):
            super().__init__()
            self._evil_calisiyor = False
            self._evil_dongu_aktif = True
            self._evil_dur_iste = False
            self._evil_kota_deneme = 0
            self._evil_bekle_sn = 0.0
            self.evilCycleResult = _Sig()
            self._pool = _PoolStub()
            self._evil_status_json = lambda: json.dumps({"durum": "test"})
            self._evil_run_cycle = lambda: {"cycle": True}
            self._evil_log = lambda text: self.evilLog.emit(str(text))
            self.launched = []
            self.evilLaunchProject = lambda payload: self.launched.append(payload)

    orig_cooldown = evil_config.get_evil_cycle_cooldown_sn
    try:
        evil_config.get_evil_cycle_cooldown_sn = lambda: 30

        # 1) Kota hatasi: geri cekilme + checkpoint'ten yeniden dene (dongu acik).
        ls = _LoopStub()
        ls._evil_calisiyor = True
        Bridge.deliverEvilCycleResult(
            ls, json.dumps({"cycle": True, "sonuc": {"success": False, "kota": True, "hata": "429"}})
        )
        assert ls._evil_dongu_aktif is True, "kota donguyu kapatmamali"
        assert ls._evil_bekle_sn == 60, ls._evil_bekle_sn
        assert ls._evil_kota_deneme == 1, ls._evil_kota_deneme
        assert len(ls._pool.tasks) == 1, ls._pool.tasks
        assert ls.evilCycleResult.emits[-1][0] is False, ls.evilCycleResult.emits

        # 2) Basarisizlik: dongu DURUR; yeni uretim tetiklenmez.
        ls2 = _LoopStub()
        Bridge.deliverEvilCycleResult(
            ls2, json.dumps({"cycle": True, "sonuc": {"success": False, "hata": "asama hatasi"}})
        )
        assert ls2._evil_dongu_aktif is False, "basarisizlikta dongu durmali"
        assert ls2._pool.tasks == [], ls2._pool.tasks

        # 3) Basari + durdurma istegi: teslim ATLANIR, dongu durur.
        ls3 = _LoopStub()
        ls3._evil_dur_iste = True
        Bridge.deliverEvilCycleResult(
            ls3,
            json.dumps(
                {"cycle": True, "sonuc": {"success": True, "klasor": "C:/p/001-x", "slug": "001-x", "prompt_yolu": ""}}
            ),
        )
        assert ls3.launched == [], "durdurma isteginde teslim olmamali"
        assert ls3._evil_dongu_aktif is False

        # 4) Basari: teslim tetiklenir (evilLaunchProject payload'i).
        ls4 = _LoopStub()
        Bridge.deliverEvilCycleResult(
            ls4,
            json.dumps(
                {"cycle": True, "sonuc": {"success": True, "klasor": "C:/p/002-y", "slug": "002-y", "prompt_yolu": ""}}
            ),
        )
        assert len(ls4.launched) == 1, ls4.launched
        assert json.loads(ls4.launched[0])["folder"] == "C:/p/002-y", ls4.launched

        # 5) Kapanis TAMAMLANDI -> cooldown + sonraki dongu; BASARISIZ -> dongu durur.
        ls5 = _LoopStub()
        Bridge.deliverEvilKapanis(ls5, json.dumps({"bildirim": "gonderildi", "sonuc": "basarili", "olay": "tamamlandi"}))
        assert ls5._evil_dongu_aktif is True
        assert ls5._evil_bekle_sn == 30, ls5._evil_bekle_sn
        assert len(ls5._pool.tasks) == 1, ls5._pool.tasks

        ls6 = _LoopStub()
        Bridge.deliverEvilKapanis(ls6, json.dumps({"bildirim": "bekliyor", "hata": "429", "olay": "basarisiz"}))
        assert ls6._evil_dongu_aktif is False, "basarisiz kapanis donguyu durdurmali"
        assert ls6._pool.tasks == [], ls6._pool.tasks

        # 6) Kill-switch: durdurma isteyince dongu karari hep 'durdur'.
        ls7 = _LoopStub()
        ls7._evil_dur_iste = True
        Bridge.deliverEvilKapanis(ls7, json.dumps({"bildirim": "gonderildi", "sonuc": "basarili", "olay": "tamamlandi"}))
        assert ls7._pool.tasks == [] and ls7._evil_dongu_aktif is False

        # 7) IPTAL edilen bekleme: dongu kapanir, uretim baslamaz.
        ls8 = _LoopStub()
        Bridge.deliverEvilCycleResult(
            ls8, json.dumps({"cycle": True, "sonuc": {"success": False, "iptal": True, "hata": "İptal edildi."}})
        )
        assert ls8._evil_dongu_aktif is False and ls8._pool.tasks == []

        # 8) FIX-3 (Bug #7): anahtar hatasi -> dongu durur; bekleme/retry yok.
        ls9 = _LoopStub()
        ls9._evil_calisiyor = True
        Bridge.deliverEvilCycleResult(
            ls9,
            json.dumps(
                {"cycle": True, "sonuc": {"success": False, "anahtar_hatasi": True, "hata": "Groq API key is not configured."}}
            ),
        )
        assert ls9._evil_dongu_aktif is False, "anahtar hatasinda dongu durmali"
        assert ls9._pool.tasks == [], ls9._pool.tasks

        # ---------- HATA-DÜZELTME-2 FIX-1: "Devam et" yeniden deneme zinciri ----------

        class _DevamStub(_Stub):
            def __init__(self):
                super().__init__()
                self.chatResult = _Sig()
                self.evilStatusChanged = _Sig()
                self.evilLog = _Sig()
                self._pool = _PoolStub()
                self._chat_inflight = False
                self._suppress_chat_result = False
                self._last_chat_text = AUTO_CONTINUE_MESSAGE
                self._devam_tekrar = 0
                self._devam_beklemede = False
                self._project_epoch = 5
                self._devam_epoch = 5
                self._evil_dur_iste = False
                self._evil_dongu_aktif = True
                self.sent = []
                self.durum_notlari = []
                self._evil_status_json = lambda: json.dumps({"durum": "test"})
                self._evil_log = lambda text: self.evilLog.emit(str(text))
                self._devam_durumu = lambda metin: self.durum_notlari.append(metin)
                self._devam_yeniden_dene = lambda: Bridge._devam_yeniden_dene(self)
                self._devam_iptal_mi = lambda: Bridge._devam_iptal_mi(self)
                self._devam_bekle = lambda bekle_sn: Bridge._devam_bekle(self, bekle_sn)

            def chatSend(self, text):
                self.sent.append(text)

        # 1) Basarisiz "Devam et" -> 20 sn bekleme planlanir (1/4).
        ds = _DevamStub()
        Bridge.deliverChatResult(ds, json.dumps({"success": False, "error": "503 UNAVAILABLE"}))
        assert ds._devam_tekrar == 1 and ds._devam_beklemede is True, (ds._devam_tekrar, ds._devam_beklemede)
        assert len(ds._pool.tasks) == 1 and ds._pool.tasks[0].args == (20,), ds._pool.tasks

        # 2) Bekleme bitince yeniden denenir; basarida sayac sifirlanir.
        Bridge.deliverDevamRetry(ds, json.dumps({"bekledi": True}))
        assert ds.sent == [AUTO_CONTINUE_MESSAGE], ds.sent
        assert ds._devam_beklemede is False
        Bridge.deliverChatResult(ds, json.dumps({"success": True, "text": "OK."}))
        assert ds._devam_tekrar == 0, ds._devam_tekrar

        # 3) Denemeler tukenince: devam_bekliyor + dongu durur; yeni fikir YOK.
        ds2 = _DevamStub()
        for i, beklenecek in enumerate((20, 40, 80, 160)):
            Bridge.deliverChatResult(ds2, json.dumps({"success": False, "error": "503 UNAVAILABLE"}))
            assert ds2._devam_tekrar == i + 1, ds2._devam_tekrar
            assert ds2._pool.tasks[-1].args == (beklenecek,), ds2._pool.tasks[-1].args
            Bridge.deliverDevamRetry(ds2, json.dumps({"bekledi": True}))
        Bridge.deliverChatResult(ds2, json.dumps({"success": False, "error": "503 UNAVAILABLE"}))
        assert ds2._devam_tekrar >= DEVAM_MAKS_DENEME
        assert any("DEVAM BEKLİYOR" in n for n in ds2.durum_notlari), ds2.durum_notlari
        assert ds2._evil_dongu_aktif is False, "devam_basarisiz donguyu durdurmali"
        assert ds2.chatResult.emits and ds2.chatResult.emits[-1][0] is False, ds2.chatResult.emits
        assert len(ds2._pool.tasks) == 4, ds2._pool.tasks  # 5. deneme planlanmaz

        # 4) Proje degisimi / iptal: yeniden deneme yok.
        ds3 = _DevamStub()
        Bridge.deliverChatResult(ds3, json.dumps({"success": False, "error": "503"}))
        ds3._project_epoch = 6  # proje degisti
        Bridge.deliverDevamRetry(ds3, json.dumps({"bekledi": False}))
        assert not ds3.sent
        Bridge.deliverChatResult(ds3, json.dumps({"success": False, "error": "503"}))
        assert len(ds3._pool.tasks) == 1, ds3._pool.tasks  # yeni deneme planlanmadi

        # 5) Kota iptali (cancelled) yeniden deneme tetiklemez.
        ds4 = _DevamStub()
        Bridge.deliverChatResult(ds4, json.dumps({"success": False, "cancelled": True}))
        assert not ds4._pool.tasks

        # ---------- KULLANICI KARARI (13.11.2026): BASLAT her zaman YENI
        # projeye gecer — yarim proje ENGEL DEGIL (sessiz gecis). ----------

        orig_yukle = evil_state.durumu_yukle
        orig_set_enabled = evil_config.set_evil_enabled
        orig_bul2 = evil_engine.yarim_gelistirme_bul
        orig_durum_yaz = evil_state.proje_durumu_yaz

        class _KorumaStub(_LoopStub):
            def __init__(self):
                super().__init__()
                self._evil_calisiyor = False
                self._evil_gelistirme_suruyor = lambda: Bridge._evil_gelistirme_suruyor(self)
                self._evil_araya_girdi_notu = lambda yarim=None: Bridge._evil_araya_girdi_notu(self, yarim)
                self.evilLaunchResult = _Sig()
                self.switches = []
                self._do_switch_project_folder = lambda p: self.switches.append(p) or {"success": False, "error": "stub"}

        try:
            evil_config.set_evil_enabled = lambda flag: True
            tmp_koruma = tempfile.mkdtemp(prefix="bridge_koruma_")
            kayitlar = []
            evil_state.proje_durumu_yaz = lambda yol, metin: kayitlar.append((yol, metin)) or True
            evil_engine.yarim_gelistirme_bul = lambda store=None: [
                {"klasor": os.path.join(tmp_koruma, "projeler", "009-x"), "slug": "009-x", "parca": "2/3", "hedef": "x"}
            ]

            # 1) gelistirme suruyorken + yarim proje varken BASLAT YINE
            #    BASLATIR (sessiz gecis): döngü başlar + ARAYA GİRDİ notu düşer.
            evil_state.durumu_yukle = lambda: {"durum": "gelistirme_uygulamada"}
            ks = _KorumaStub()
            Bridge.evilStart(ks, "")
            assert len(ks._pool.tasks) == 1, ks._pool.tasks
            assert ks._evil_calisiyor is True
            assert any("yarım kalmıştı" in m[0] for m in ks.msgs), ks.msgs
            assert kayitlar and "ARAYA GİRDİ" in kayitlar[0][1], kayitlar

            # 2) evilLaunchProject artik REDDETMEZ — yeni proje klasor degistirir.
            lp = _KorumaStub()
            Bridge.evilLaunchProject(
                lp,
                json.dumps({"folder": tmp_koruma, "prompt": "yeterince uzun bir baslangic promptu — proje tanimi burada yer alir"}),
            )
            assert lp.switches, "yeni proje teslimi klasor degistirebilmeli"

            # 3) force parametresi geriye donuk uyumlu; gerekmese de calisir.
            ks2 = _KorumaStub()
            Bridge.evilStart(ks2, json.dumps({"force": True}))
            assert len(ks2._pool.tasks) == 1, ks2._pool.tasks

            # 4) prompt_hazir / tamamlandi durumlarinda da baslar.
            evil_state.durumu_yukle = lambda: {"durum": "prompt_hazir"}
            ks3 = _KorumaStub()
            Bridge.evilStart(ks3, "")
            assert len(ks3._pool.tasks) == 1, ks3._pool.tasks
            evil_state.durumu_yukle = lambda: {"durum": "tamamlandi"}
            ks4 = _KorumaStub()
            Bridge.evilStart(ks4, "")
            assert len(ks4._pool.tasks) == 1, ks4._pool.tasks
        finally:
            evil_state.durumu_yukle = orig_yukle
            evil_config.set_evil_enabled = orig_set_enabled
            evil_engine.yarim_gelistirme_bul = orig_bul2
            evil_state.proje_durumu_yaz = orig_durum_yaz

        # ---------- HATA-DÜZELTME-2 FIX-3: GELİŞTİRMEYE DEVAM ET ----------

        class _ResumeStub(_Stub):
            def __init__(self):
                super().__init__()
                self.evilLaunchResult = _Sig()
                self.evilStatusChanged = _Sig()
                self.evilLog = _Sig()
                self.evilFolderResult = _Sig()
                self._evil_status_json = lambda: "{}"
                self._evil_log = lambda text: self.evilLog.emit(str(text))
                self._evil_proje_mi = lambda f: Bridge._evil_proje_mi(self, f)
                self._evil_gelistirme_suruyor = lambda: False
                self.switches = []
                self._do_switch_project_folder = lambda p: self.switches.append(p) or {"success": True, "folder": p, "name": "x"}
                self.sent = []
                self._pool = _PoolStub()

            def chatSend(self, text):
                self.sent.append(text)

        orig_root3 = evil_config.get_evil_projects_root
        orig_auto3 = evil_config.get_evil_auto_launch_opencode
        orig_bul3 = evil_engine.yarim_gelistirme_bul
        orig_enabled3 = evil_config.set_evil_enabled
        orig_yukle3 = evil_state.durumu_yukle
        orig_durum_yaz3 = evil_state.proje_durumu_yaz
        tmp_resume = tempfile.mkdtemp(prefix="bridge_resume_")
        try:
            evil_config.get_evil_projects_root = lambda: tmp_resume
            evil_config.get_evil_auto_launch_opencode = lambda: False
            evil_config.set_evil_enabled = lambda flag: True
            klasor_resume = os.path.join(tmp_resume, "projeler", "009-devam")
            os.makedirs(klasor_resume, exist_ok=True)
            with open(os.path.join(klasor_resume, "50-agentspace-prompt.md"), "w", encoding="utf-8") as fh:
                fh.write("# prompt")

            # 1) GELİŞTİRMEYE DEVAM ET: klasor gecisi + "Devam et" gonderimi.
            rs = _ResumeStub()
            Bridge.evilResumeDevelopment(rs, json.dumps({"folder": klasor_resume}))
            assert rs.switches == [klasor_resume], rs.switches
            assert rs.sent == [AUTO_CONTINUE_MESSAGE], rs.sent

            # 2) Gecersiz / Evil projesi olmayan klasor REDDEDILIR.
            rs2 = _ResumeStub()
            Bridge.evilResumeDevelopment(rs2, json.dumps({"folder": os.path.join(tmp_resume, "yok")}))
            assert rs2.switches == [] and rs2.evilLaunchResult.emits[-1][0] is False
            rs3 = _ResumeStub()
            Bridge.evilResumeDevelopment(rs3, json.dumps({"folder": tmp_resume}))
            assert rs3.switches == [] and rs3.evilLaunchResult.emits[-1][0] is False

            # 3) KULLANICI KARARI (13.11.2026): yarim proje varken BASLAT yine
            #    YENI fikir baslatir (sessiz gecis) — engel yok; ARAYA GİRDİ notu.
            evil_state.durumu_yukle = lambda: {"durum": "tamamlandi"}
            evil_engine.yarim_gelistirme_bul = lambda store=None: [
                {"klasor": klasor_resume, "slug": "009-devam", "parca": "2/3", "hedef": "x"}
            ]
            kayitlar2 = []
            evil_state.proje_durumu_yaz = lambda yol, metin: kayitlar2.append(metin) or True
            ks5 = _KorumaStub()
            Bridge.evilStart(ks5, "")
            assert len(ks5._pool.tasks) == 1, ks5._pool.tasks  # ENGEL YOK — başladı
            assert any("yarım kalmıştı" in m[0] for m in ks5.msgs), ks5.msgs
            assert any("ARAYA GİRDİ" in m for m in kayitlar2), kayitlar2
            # force parametresi geriye donuk uyumlu.
            ks6 = _KorumaStub()
            Bridge.evilStart(ks6, json.dumps({"force": True}))
            assert len(ks6._pool.tasks) == 1, ks6._pool.tasks
        finally:
            evil_config.get_evil_projects_root = orig_root3
            evil_config.get_evil_auto_launch_opencode = orig_auto3
            evil_engine.yarim_gelistirme_bul = orig_bul3
            evil_config.set_evil_enabled = orig_enabled3
            evil_state.durumu_yukle = orig_yukle3
            evil_state.proje_durumu_yaz = orig_durum_yaz3

        # ---------- HATA-DÜZELTME-2 FIX-5: KLASÖRÜ AÇ guvenlik kontrolu ----------

        orig_root5 = evil_config.get_evil_projects_root
        orig_startfile = getattr(os, "startfile", None)
        tmp_ac = tempfile.mkdtemp(prefix="bridge_ac_")
        acilan = []
        try:
            evil_config.get_evil_projects_root = lambda: tmp_ac
            os.startfile = lambda p: acilan.append(p)
            ic_klasor = os.path.join(tmp_ac, "projeler", "010-ac")
            os.makedirs(ic_klasor, exist_ok=True)

            # 1) kendi kokedeki klasor ACILIR.
            rs4 = _ResumeStub()
            Bridge.evilOpenFolder(rs4, ic_klasor)
            assert acilan == [os.path.normcase(os.path.realpath(ic_klasor))], acilan
            assert rs4.evilFolderResult.emits[-1][0] is True

            # 2) kok DISI klasor REDDEDILIR; startfile cagirilmaz.
            rs5 = _ResumeStub()
            Bridge.evilOpenFolder(rs5, tempfile.gettempdir())
            assert len(acilan) == 1, acilan
            assert rs5.evilFolderResult.emits[-1][0] is False, rs5.evilFolderResult.emits

            # 3) var olmayan yol / bos -> red.
            rs6 = _ResumeStub()
            Bridge.evilOpenFolder(rs6, os.path.join(tmp_ac, "yok"))
            assert rs6.evilFolderResult.emits[-1][0] is False and len(acilan) == 1
            rs7 = _ResumeStub()
            Bridge.evilOpenFolder(rs7, "")
            assert rs7.evilFolderResult.emits[-1][0] is False
        finally:
            evil_config.get_evil_projects_root = orig_root5
            if orig_startfile is not None:
                os.startfile = orig_startfile
    finally:
        evil_config.get_evil_cycle_cooldown_sn = orig_cooldown

    print("[OK] bridge izleme olayları self-test geçti.")


if __name__ == "__main__":
    _self_test()


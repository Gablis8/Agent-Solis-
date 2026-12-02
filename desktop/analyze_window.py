# -*- coding: utf-8 -*-
"""İmaj Analizi — ayrı OS penceresi (QMainWindow) + kendi köprüsü.

Bu modül, ana pencereden BAĞIMSIZ bir "İmaj Analizi" penceresi açar:
  - kendi QWebEngineView + QWebChannel'i vardır (frontend/analyze.html yükler),
  - kendi AnalyzeBridge (QObject) nesnesini "bridge" olarak kaydeder,
  - kendi terminalini (TERM_ANALIZ=2) ve imaj_kopru köprüsünü yönetir.

Ana ekrandaki sağ-alt "ANALİZ ET" butonu `desktop/bridge.py` içindeki
`openAnalysisWindow` slotunu çağırır ve bu pencere açılır. Mevcut ana
OpenCode terminali (id=1) ve sohbet akışına DOKUNULMAZ.

Qt gerektirir; arka plan analiz akışı QThreadPool üzerinde çalışır.
"""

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
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMainWindow

from backend import config_manager
from backend.imaj import imaj_scorer
from backend.imaj.imaj_kopru import ImajKopru
from backend.terminal_manager import TERM_ANALIZ, TerminalManager
from paths import frontend_file

logger = logging.getLogger(__name__)

ANALYZE_TITLE = "İmaj Analizi"


def puanla(output, project_name=""):
    """Ajan çıktısını Gemini (imaj_scorer) ile puanlayıp birleşik sonuç döndürür.

    Saf yardımcıdır (Qt bağımlılığı yok); `_calistir` worker'ı bunu çağırır ve
    self-test'i offline çalıştırılabilir.

    Dönüş:
        - `text`: Flash Lite'ın ham çıktısı (puanlama başarılıysa); puanlama
          başarısız/bozuksa ajanın ham çıktısı (ekranda her zaman bir şey gösterilir).
        - `parsed` + `categories` + `scores` + `average`: puanlama ayrıştırılabildiyse dolu.
    """
    result = {
        "success": True,
        "parsed": False,
        "categories": [],
        "scores": {},
        "average": None,
        "text": output,
        "error": None,
    }
    try:
        puan = imaj_scorer.score(output, project_name=project_name or "")
    except Exception as e:  # noqa: BLE001 - puanlama best-effort; ajan çıktısı korunur
        logger.warning("İmaj puanlama hatası: %s", type(e).__name__)
        return result
    if not puan.get("success"):
        result["error"] = puan.get("error")
        return result
    result["text"] = puan.get("text") or output
    result["parsed"] = bool(puan.get("parsed"))
    result["categories"] = puan.get("categories") or []
    result["scores"] = puan.get("scores") or {}
    result["average"] = puan.get("average")
    return result


class _Task(QRunnable):
    """Analiz akışını arka plan thread'inde çalıştıran küçük görev."""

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
        except Exception as e:  # noqa: BLE001 - zarif bozulma
            logger.exception("Analiz arka plan görevi başarısız: %s", type(e).__name__)
            payload = json.dumps(
                {"success": False, "error": "Beklenmeyen hata oluştu."},
                ensure_ascii=False,
            )
        QMetaObject.invokeMethod(
            self.bridge,
            self.delivery_slot,
            Qt.ConnectionType.QueuedConnection,
            Q_ARG(str, payload),
        )


class AnalyzeBridge(QObject):
    """Analiz penceresinin frontend'i (analyze.js) ile konuşan QObject.

    Sinyaller (analyze.js bunlara bağlanır):
      - terminalData(int, str): analiz terminalinin (id=2) ham çıktı akışı.
      - analizResult(str): analiz akışının JSON sonucu.

    Slotlar (analyze.js bunları çağırır):
      - getProjectInfo() -> seçili proje klasörü/adı (JSON).
      - startTerminal(cols, rows) -> terminali seçili proje klasöründe açar.
      - writeTerminal / resizeTerminal.
      - analizEt(project_name) -> ajan promptunu yazıp sonucu bekler (Faz 5'te
        puanlama eklenir).
    """

    terminalData = Signal(int, str)
    analizResult = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self.terminals = TerminalManager(on_data=self._on_terminal_data, term_ids=(TERM_ANALIZ,))
        self.kopru = ImajKopru(terminal=self.terminals, term_id=TERM_ANALIZ)
        self._analiz_aktif = False

    # ---------- terminal veri akışı ----------

    def _on_terminal_data(self, term_id, text):
        # Köprüyü besle (reader thread'inden; thread-güvenli).
        try:
            self.kopru.feed_incoming(term_id, text)
        except Exception as e:  # noqa: BLE001
            logger.debug("imaj_kopru feed_incoming hatası: %s", type(e).__name__)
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

    # ---------- slotlar ----------

    @Slot(result=str)
    def getProjectInfo(self):
        folder = config_manager.get_project_folder() or ""
        name = os.path.basename(os.path.normpath(folder)) if folder else ""
        return json.dumps({"folder": folder, "name": name}, ensure_ascii=False)

    @Slot(int, int)
    def startTerminal(self, cols, rows):
        folder = config_manager.get_project_folder()
        if not folder or not os.path.isdir(folder):
            self.terminalData.emit(
                TERM_ANALIZ, "Proje klasörü bulunamadı; lütfen önce seçin.\r\n"
            )
            return
        try:
            self.terminals.start_all(folder, cols=cols or 80, rows=rows or 24)
        except Exception as e:  # noqa: BLE001
            logger.error("Analiz terminali başlatılamadı: %s", type(e).__name__)
            self.terminalData.emit(TERM_ANALIZ, "Analiz terminali başlatılamadı.\r\n")

    @Slot(int, str)
    def writeTerminal(self, term_id, text):
        self.terminals.write(term_id, text)

    @Slot(int, int, int)
    def resizeTerminal(self, term_id, cols, rows):
        self.terminals.resize(term_id, cols, rows)

    @Slot(str)
    def analizEt(self, project_name=""):
        """[ANALİZ ET] butonu: ajan promptu → çıktı yakalama → Gemini puanlama.

        Akış (worker thread içinde, `_calistir`):
          imaj_kopru.calistir() → ajan çıktısı → puanla() (imaj_scorer) →
          birleşik sonuç (kategoriler + skorlar + ham metin) → analizResult.
        """
        if self._analiz_aktif:
            self.analizResult.emit(
                json.dumps({"success": False, "error": "Analiz zaten sürüyor."}, ensure_ascii=False)
            )
            return
        self._analiz_aktif = True
        self._pool.start(_Task(self._calistir, (project_name or "",), self, "deliverAnalizResult"))

    def _calistir(self, project_name):
        """(worker) Ajan promptunu yazıp sonucu bekler; Gemini ile puanlar ve birleştirir."""
        if not self.terminals.is_running(TERM_ANALIZ):
            return {
                "success": False,
                "error": "Analiz terminali çalışmıyor; önce cmd'de ajanını aç.",
            }
        folder = config_manager.get_project_folder()
        sonuc = self.kopru.calistir(project_name=project_name, project_folder=folder)
        output = sonuc.get("output") or ""
        if not output.strip():
            return {
                "success": False,
                "error": "Ajan boş çıktı döndü; puanlama yapılamadı.",
            }
        birlesik = puanla(output, project_name=project_name or "")
        birlesik["marker_seen"] = bool(sonuc.get("marker_seen"))
        birlesik["timed_out"] = bool(sonuc.get("timed_out"))
        return birlesik

    @Slot(str)
    def deliverAnalizResult(self, payload):
        self._analiz_aktif = False
        self.analizResult.emit(payload)

    # ---------- kapatma ----------

    def stop(self):
        """Terminali ve köprüyü kapat (pencere kapanışı)."""
        try:
            self.kopru.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.terminals.stop_all()
        except Exception:  # noqa: BLE001
            pass


class AnalyzeWindow(QMainWindow):
    """Ayrı "İmaj Analizi" penceresi."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(ANALYZE_TITLE)
        self.resize(1100, 760)
        self.setMinimumSize(700, 520)

        self.bridge = AnalyzeBridge(self)
        self.channel = QWebChannel()
        self.channel.registerObject("bridge", self.bridge)

        self.view = QWebEngineView(self)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)

        settings = self.view.settings()
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True
        )
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanPaste, True
        )

        self.view.page().setWebChannel(self.channel)

        analyze_path = frontend_file("analyze.html")
        logger.info("Analiz UI yükleniyor: %s", analyze_path)
        self.view.load(QUrl.fromLocalFile(analyze_path))

        self.setCentralWidget(self.view)

    def closeEvent(self, event):
        try:
            self.bridge.stop()
        except Exception as e:  # noqa: BLE001
            logger.debug("Analiz penceresi kapanış hatası: %s", type(e).__name__)
        try:
            self.view.stop()
        except Exception:  # noqa: BLE001
            pass
        event.accept()


# ---------------------------------------------------------------------------
# Offline self-test: python -m desktop.analyze_window
# (Qt import edilir ama pencere/uygulama AÇILMAZ; yalnızca `puanla` mantığı test edilir.)
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print("[analyze_window] FAIL: %s" % label)

    orig_score = imaj_scorer.score
    try:
        # 1) Puanlama başarılı + ayrıştırılmış -> kartlar + skorlar + text=Flash Lite çıktısı.
        imaj_scorer.score = lambda out, project_name="", model=None: {
            "success": True,
            "parsed": True,
            "categories": [{"key": "guven", "label": "Güven", "score": 7, "note": "iyi"}],
            "scores": {"guven": 7},
            "average": 7.0,
            "text": '{"kategoriler":[...]}',
            "error": None,
        }
        r = puanla("ajan çıktısı", "Projem")
        check("parsed true", r["parsed"] is True and r["success"] is True)
        check("kategoriler dolu", len(r["categories"]) == 1 and r["scores"]["guven"] == 7)
        check("text = flash lite çıktısı", r["text"] == '{"kategoriler":[...]}')

        # 2) Puanlama başarılı ama JSON ayrışmaz -> parsed false, text yine flash lite.
        imaj_scorer.score = lambda out, project_name="", model=None: {
            "success": True,
            "parsed": False,
            "categories": [],
            "scores": {},
            "average": None,
            "text": "Güven 7/10 gibi düz metin",
            "error": None,
        }
        r = puanla("ajan çıktısı")
        check("parsed false", r["parsed"] is False and r["categories"] == [])
        check("düz metin korunur", "7/10" in r["text"])

        # 3) Puanlama başarısız -> text ajan çıktısına düşer, error set.
        imaj_scorer.score = lambda out, project_name="", model=None: {
            "success": False, "error": "Gemini rate limit"
        }
        r = puanla("ajan çıktısı", "Projem")
        check("puanlama başarısız -> text ajan çıktısı", r["text"] == "ajan çıktısı")
        check("error set", r["error"] == "Gemini rate limit")

        # 4) Puanlama istisna fırlatırsa -> ajan çıktısı korunur, patlama yok.
        def boom(out, project_name="", model=None):
            raise RuntimeError("kabaca çöktü")

        imaj_scorer.score = boom
        r = puanla("ajan çıktısı")
        check("istisna yutulur", r["success"] is True and r["text"] == "ajan çıktısı" and r["parsed"] is False)
    finally:
        imaj_scorer.score = orig_score

    if failures:
        raise SystemExit("analyze_window self-test FAIL (hata sayısı=%d)" % failures)
    print("[OK] analyze_window self-test geçti.")


if __name__ == "__main__":
    _self_test()

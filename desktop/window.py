import logging

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import QMainWindow

from desktop.bridge import Bridge
from paths import frontend_file

logger = logging.getLogger(__name__)
APP_TITLE = "Agent Solis"


class MainWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(APP_TITLE)
        self.resize(1300, 910)
        self.setMinimumSize(760, 560)
        self.setStyleSheet("background-color: #0a0a0a;")

        self.bridge = Bridge(self)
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

        index_path = frontend_file("index.html")
        logger.info("Loading UI from %s", index_path)
        self.view.load(QUrl.fromLocalFile(index_path))

        self.setCentralWidget(self.view)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        try:
            self.bridge.viewportResized.emit(
                event.size().width(), event.size().height()
            )
        except Exception as e:
            logger.debug("Failed to notify viewport resize: %s", type(e).__name__)

    def closeEvent(self, event):
        # Kota beklemesindeki sohbet thread'i varsa iptal et; yoksa QThreadPool
        # bekleyen thread yüzünden uygulama kapanışta takılabilir.
        try:
            self.bridge.cancelWaiting()
        except Exception as e:
            logger.debug("cancelWaiting failed: %s", type(e).__name__)
        # İMAJ ANALİZİ: ayrı analiz penceresi de kapatılsın (terminali kapanır).
        try:
            self.bridge.closeAnalysisWindow()
        except Exception as e:
            logger.debug("closeAnalysisWindow failed: %s", type(e).__name__)
        self.bridge.stopTerminals()
        self.view.stop()
        QTimer.singleShot(0, lambda: self.view.setHtml("<html><body></body></html>"))
        event.accept()
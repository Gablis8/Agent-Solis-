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
from backend.chat_service import ChatSession
from backend.terminal_manager import TerminalManager

logger = logging.getLogger(__name__)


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
    ollamaResult = Signal(bool, str)
    terminalData = Signal(int, str)
    chatResult = Signal(bool, str)
    reviewApproveResult = Signal(bool, str)
    reviewFeedbackResult = Signal(bool, str)
    viewportResized = Signal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self.terminals = TerminalManager(on_data=self._on_terminal_data)
        self.chat_session = ChatSession()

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

    @Slot()
    def connectOllama(self):
        task = _Task(service.connect_ollama, (), self, "deliverOllamaResult")
        self._pool.start(task)

    @Slot(str)
    def deliverOllamaResult(self, payload):
        data = json.loads(payload)
        success = bool(data.get("success"))
        message = data.get("message") if success else data.get("error", "Something went wrong.")
        self.ollamaResult.emit(success, message)

    @Slot(result=str)
    def selectProjectFolder(self):
        path = QFileDialog.getExistingDirectory(self.parent(), "Select Project Folder")
        if not path:
            return json.dumps({"success": False, "cancelled": True}, ensure_ascii=False)
        return json.dumps(service.set_project_folder(path), ensure_ascii=False)

    @Slot(int, int)
    def startTerminals(self, cols, rows):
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
        self._pool.start(_Task(self.chat_session.send_message, (text,), self, "deliverChatResult"))

    @Slot(str)
    def deliverChatResult(self, payload):
        data = json.loads(payload)
        success = bool(data.get("success"))
        result = data.get("text") if success else data.get("error", "Gemini API request failed.")
        self.chatResult.emit(success, result)

    @Slot()
    def reviewApprove(self):
        self._pool.start(_Task(service.review_approve, (), self, "deliverReviewApproveResult"))

    @Slot(str)
    def deliverReviewApproveResult(self, payload):
        data = json.loads(payload)
        self.reviewApproveResult.emit(bool(data.get("success")), payload)

    @Slot(str)
    def reviewFeedback(self, text):
        self._pool.start(_Task(service.review_reject_feedback, (text,), self, "deliverReviewFeedbackResult"))

    @Slot(str)
    def deliverReviewFeedbackResult(self, payload):
        data = json.loads(payload)
        self.reviewFeedbackResult.emit(bool(data.get("success")), payload)

    def _on_terminal_data(self, term_id, text):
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
        self.terminals.stop_all()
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
from backend.bridge_listener import OpenCodeBridge
from backend.chat_service import ChatSession
from backend.prompt_detector import build_output_contract, extract_agent_prompt, split_agent_prompt
from backend.terminal_manager import TerminalManager

logger = logging.getLogger(__name__)

# OpenCode görev sonucunun (AGENT_TASK_DONE marker) bekleneceği azami süre (sn).
AGENT_RESULT_TIMEOUT = 900.0

# Ajan görev devam sinyali: "BEĞENDİM" onayından sonra Groq'a gönderilir
# (TEK PROMPT kuralı: kullanıcı onayı gelmeden ikinci prompt üretilmez).
APPROVE_CONTINUE_MESSAGE = "BEĞENDİM. Sıradaki promptu ver."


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

        # Groq ile sol paneldeki OpenCode penceresi arasındaki otomatik köprü.
        # Terminal verisi feed_incoming ile beslenir; promptlar send() ile
        # terminale yazılıp Enter tetiklenir, sonuçlar marker ile dinlenir.
        self.oc_bridge = OpenCodeBridge(
            term_id=1,
            terminal=self.terminals,
            result_timeout=AGENT_RESULT_TIMEOUT,
        )
        self._forwarding = False
        self._pending_prompts = []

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
        if not success:
            self.chatResult.emit(False, data.get("error", "AI request failed."))
            return

        text = data.get("text") or ""
        prompt = extract_agent_prompt(text)
        result = text
        if prompt is not None:
            # Ekranı temiz tut: etiket dışı kısa açıklama göster, prompt OpenCode'a gitsin.
            preamble, _ = split_agent_prompt(text)
            result = (preamble or "").rstrip() or "(kodlama adımı)"
            result += "\n\n" + self._queue_agent_forward(prompt)
        self.chatResult.emit(True, result)

    # ---------- Groq -> OpenCode otomatik köprü (TEK PROMPT) ----------

    def _queue_agent_forward(self, prompt):
        """Ayıklanan tekil promptu OpenCode terminaline (Enter ile) kuyruğa alır.

        Tek seferde tek ajan görevi çalışır; görev sürerken gelen yeni promptlar
        sıraya alınır (aynı hedefin adımları kaybolmaz).
        """
        if not self.terminals.is_running(1):
            return "[AGENTSPACE_PROMPT] OpenCode terminali çalışmadığı için gönderilemedi."
        if self._forwarding:
            self._pending_prompts.append(prompt)
            return "[AGENTSPACE_PROMPT] OpenCode'da bir görev sürüyor; bu adım sıraya alındı."
        self._forwarding = True
        self._pool.start(
            _Task(self._run_agent_forward, (prompt,), self, "deliverAgentForwardResult")
        )
        return "[AGENTSPACE_PROMPT] OpenCode penceresine gönderildi."

    def _run_agent_forward(self, prompt):
        """Promptu OpenCode'a yazar (Enter ile) ve görev sonucunu dinler.

        SONUÇ DİNLEME: prompta OUTPUT CONTRACT eki konur; OpenCode son iletisine
        AGENT_TASK_DONE marker'ı ekleyince tamamlanır. Marker gelmezse timeout'ta
        elindeki kısmi çıktıyla döner (kilitlenme olmaz).
        """
        payload = build_output_contract(prompt)
        self.oc_bridge.send(payload, capture=True)
        snap = self.oc_bridge.await_result()
        if snap is not None and snap.output:
            # Son 3-4 adımın sonuçlarını çapa belleğine yaz (sliding context).
            self.chat_session.record_step_result(snap.output)
        return {
            "success": True,
            "marker_seen": bool(snap and snap.marker_seen),
            "timed_out": bool(snap and snap.timed_out),
        }

    @Slot(str)
    def deliverAgentForwardResult(self, payload):
        """Bir ajan görevi bitti; sıradaki bekleyen adımı (varsa) başlat."""
        data = {}
        try:
            data = json.loads(payload)
        except Exception:
            data = {}
        logger.info("OpenCode görevi tamamlandı: %s", data)
        self._forwarding = False
        if self._pending_prompts:
            nxt = self._pending_prompts.pop(0)
            self._forwarding = True
            self._pool.start(
                _Task(self._run_agent_forward, (nxt,), self, "deliverAgentForwardResult")
            )

    @Slot()
    def reviewApprove(self):
        self._pool.start(_Task(service.review_approve, (), self, "deliverReviewApproveResult"))

    @Slot(str)
    def deliverReviewApproveResult(self, payload):
        data = json.loads(payload)
        self.reviewApproveResult.emit(bool(data.get("success")), payload)
        if data.get("success") and self.chat_session.get_anchor_goal():
            # BEĞENDİM sinyali: devam eden bir hedef varsa Groq'tan sıradaki
            # promptu iste (TEK PROMPT / HUMAN-IN-THE-LOOP kuralının 2. yarısı).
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
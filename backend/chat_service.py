import threading

from backend.gemini_client import generate_chat_response


class ChatSession:
    """In-memory Gemini conversation. History lives on the backend only."""

    def __init__(self):
        self._lock = threading.Lock()
        self._messages = []

    def send_message(self, text):
        text = (text or "").strip()
        if not text:
            return {"success": False, "error": "Message cannot be empty."}

        with self._lock:
            self._messages = [*self._messages, {"role": "user", "content": text}]

        result = generate_chat_response(self._messages)

        if result["success"]:
            with self._lock:
                self._messages = [*self._messages, {"role": "model", "content": result["text"]}]
        return result

    def reset(self):
        with self._lock:
            self._messages = []
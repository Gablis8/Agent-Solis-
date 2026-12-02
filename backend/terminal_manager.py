import logging
import os
import threading
import time

from winpty import PtyProcess
from winpty.enums import Backend

logger = logging.getLogger(__name__)

TERM_OPENCODE = 1
# İMAJ ANALİZİ (Faz 2): analiz penceresinin cmd terminali. Ana OpenCode
# terminalinden (TERM_OPENCODE) tamamen ayrıdır; yalnızca analiz akışında kullanılır.
TERM_ANALIZ = 2

INIT_DELAY = 0.5


class Terminal:
    def __init__(self, term_id, on_data):
        self.term_id = term_id
        self.on_data = on_data
        self._proc = None
        self._lock = threading.Lock()
        self._closed = False
        self._reader = None

    def start(self, cwd, cols=80, rows=24):
        with self._lock:
            if self._proc is not None:
                return
            try:
                self._proc = PtyProcess.spawn(
                    ["cmd.exe"],
                    cwd=cwd,
                    dimensions=(rows, cols),
                    backend=int(Backend.ConPTY),
                )
            except Exception as e:
                logger.error("Failed to spawn CMD for term %s: %s", self.term_id, type(e).__name__)
                self._proc = None
                raise
            self._closed = False
            self._reader = threading.Thread(target=self._read_loop, daemon=True, name=f"term-{self.term_id}-reader")
            self._reader.start()

    def _read_loop(self):
        proc = self._proc
        if proc is None:
            return
        try:
            while not self._closed:
                data = proc.read(2048)
                if not self._closed and data:
                    self.on_data(self.term_id, data)
        except Exception as e:
            if not self._closed:
                logger.warning("Terminal %s reader ended: %s", self.term_id, type(e).__name__)

    def write(self, text):
        with self._lock:
            if self._proc is None or self._closed:
                return
            try:
                self._proc.write(text)
            except Exception as e:
                logger.warning("Terminal %s write failed: %s", self.term_id, type(e).__name__)

    def resize(self, cols, rows):
        with self._lock:
            if self._proc is None or self._closed:
                return
            try:
                self._proc.setwinsize(rows, cols)
            except Exception as e:
                logger.warning("Terminal %s resize failed: %s", self.term_id, type(e).__name__)

    def is_running(self):
        with self._lock:
            return self._proc is not None and not self._closed

    def stop(self):
        with self._lock:
            self._closed = True
            proc = self._proc
            self._proc = None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


class TerminalManager:
    def __init__(self, on_data=None, term_ids=None):
        self.on_data = on_data
        # Varsayılan: yalnızca OpenCode terminali (mevcut davranış korunur).
        # İmaj analizi penceresi (Faz 3) term_ids=(TERM_ANALIZ,) ile kendi
        # terminalini açar; ana akışa dokunulmaz.
        ids = term_ids if term_ids is not None else (TERM_OPENCODE,)
        self._terminals = {tid: Terminal(tid, self._emit) for tid in ids}

    def _emit(self, term_id, text):
        if self.on_data is not None:
            try:
                self.on_data(term_id, text)
            except Exception as e:
                logger.error("Data callback for term %s failed: %s", term_id, type(e).__name__)

    def start_all(self, cwd, cols=80, rows=24):
        if not cwd or not os.path.isdir(cwd):
            raise ValueError(f"Project folder does not exist: {cwd}")
        for term in self._terminals.values():
            term.start(cwd, cols, rows)
        time.sleep(INIT_DELAY)
        for term in self._terminals.values():
            if term.is_running():
                term.write("chcp 65001 >nul\r\ncls\r\n")

    def write(self, term_id, text):
        term = self._terminals.get(term_id)
        if term is not None:
            term.write(text)

    def resize(self, term_id, cols, rows):
        term = self._terminals.get(term_id)
        if term is not None:
            term.resize(cols, rows)

    def stop_all(self):
        for term in self._terminals.values():
            term.stop()

    def is_running(self, term_id):
        term = self._terminals.get(term_id)
        return bool(term and term.is_running())
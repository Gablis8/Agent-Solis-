"""
bridge_listener.py — Agent Solis OTONOM DÖNGÜ TETİKLEYİCİSİ (Gemini <-> OpenCode köprüsü).

Bu modül, Agent Solis'in asıl amacı olan "otonom kodlama" döngüsünü kapatır:

    ┌──────────────┐   prompt      ┌──────────────┐   yaz + Enter   ┌────────────────┐
    │  Orchestrator│──────────────►│  OpenCode    │─────────────────►│ OpenCode (yazıyor│
    │  (orchestrator.py · Gemini) │  Bridge      │                  │ terminal #1)     │
    │                              │ (bu modül)   │◄─────────────────│                  │
    │         ◄────────────────────│  sonuç dinle │   stdout/stderr  │        └─────────┘
    └──────────────┘   last_result └──────────────┘
                    (TASK_COMPLETE olana kadar tekrar eder)

3 adımın karşılığı:

  1) PROMPT YAKALAMA (event):
     Orchestrator her yeni alt-görev prompt'u ürettiğinde (StepResult) bu
     modül bunu bir "event" olarak yakalar -> self.on_prompt(step) callback'i.

  2) OPENCODE'A OTOMATİK AKTARIM:
     Prompt, sol paneldeki OpenCode terminaline (term 1 = TERM_OPENCODE) bir
     ConPTY yazma (write) olarak gider: metin "yazılır" + otomatik Enter (\r).
     Çok satırlı promptlar bracketed-paste ile tek parça olarak gönderilir.

  3) SONUÇ DİNLEME (callback + polling watchdog):
     OpenCode'un ürettiği tüm PTY çıktısı dinlenir. Görev bitince ajanın son
     iletisine eklenen "AGENT_TASK_DONE" işaret satırı yakalanır; biriken çıktı
     (stdout/stderr, ANSI'den arındırılmış) alınıp
     orchestrator.generate_next_step_prompt(last_execution_output=..., success=...)
     fonksiyonuna beslenir. Marker hiç gelmezse result_timeout (watchdog) devreye
     girer ve elindeki kısmi çıktıyla döngüyü kilitlenme olmadan sürdürür.

ENTEGRASYON (mevcut dosyaları BOZMAZ, sadece 2 satır eklenir):
    desktop/bridge.py icinde, mevcut _on_terminal_data() yöntemine tek satir:

        oc_bridge.feed_incoming(term_id, text)

    ve bridges'i baglamak icin:

        oc_bridge = OpenCodeBridge(orchestrator=orch, terminal=self.terminals)

    send() yazma ise zaten ayni TerminalManager.write()'i kullanir. Modul Qt'ye
    bagimli degildir; dongu arka planda bir QThreadPool/thread icinde calistirilir.

KISITLAMALAR: Sadece Python standart kutuphanesi. AutoGen/pydantic yok.
            orchestrator.py yalniz olarak proje kokunde durur (import fallback'li).
            terminal_manager import edilmez -> winpty bagimliligi yok (duck-typing).
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Mapping, Optional

logger = logging.getLogger(__name__)

__all__ = [
    "OpenCodeBridge",
    "ExecutionSnapshot",
    "BridgeStopped",
    "BridgeError",
    "DEFAULT_RESULT_MARKER",
]

# ---------------------------------------------------------------------------
# Sabitler
# ---------------------------------------------------------------------------

# Sol paneldeki OpenCode terminalinin id degeri (backend/terminal_manager.py'de TERM_OPENCODE = 1).
TERM_OPENCODE_ID = 1

# Ajanin isi bitince son iletisine eklemesi gereken işaret satiri.
DEFAULT_RESULT_MARKER = "AGENT_TASK_DONE"

# Marker hic gelmezse beklenen azami sure (sn). Watchdog/polling gorevi gorur.
DEFAULT_RESULT_TIMEOUT = 900.0

# Orchestrator'a verilecek ciktiyi sinirlama (token tasarrufu). Son N karakter.
DEFAULT_CAPTURE_SIZE = 12000

# Prompt yazildiktan / Enter basildiktan sonraki bekleme sureleri (sn).
PRE_SEND_DELAY = 0.4
POST_SEND_DELAY = 0.1

# Echo-sleeve guvenlik payi: ConPTY yazilan metni (prompt + literal marker dahil)
# geri ekoslar; marker aramasi echo bolgesini + bu payi gectin.
ECHO_MARGIN = 200

# Marker kabul penceresi (gecmissel arama, char): marker'in hemen oncesinde
# kontrat imzasi aramak icin. Prompt kopyalari (echo/redraw/scrollback) marker,
# "su isareti ekle:" talimat satirinin HEMEN ardidan gelir; ajanin gercek bitis
# satiri kendi calisma logu ile gelir ve boyle bir imza tasimaz.
ECHO_WINDOW = 40

# Idle-kapi: marker goruldu ama terminal hala veri ulastiriyorsa (redraw, spin-
# ner, arabellek vb.) tamamlanma sayilmaz. Terminal sessiz (yeni veri yok)
# bu sure kadar beklenir.
IDLE_QUIET = 1.0       # s: hangi kadar sure yeni veri gelmemeli
IDLE_POLL_INTERVAL = 0.2  # s: polling araligi
IDLE_WAIT_TIMEOUT = 45.0  # s: send() oncesi meşgul terminal bekleme siniri

# OUTPUT CONTRACT (prepare_prompt) metninden alinan imza ifadeleri (kucuk harf).
# Bunlardan birinin marker'a yakin olmasi => "bu bir prompt kopyasi, tamamlanma
# degil" demektir.
CONTRACT_SIGNATURES = (
    "output contract",
    "gorev tamamlaninca",
    "su isareti ekle",
    "bitis bildirimidir",
)

# ---------------------------------------------------------------------------
# Istisnalar
# ---------------------------------------------------------------------------


class BridgeError(Exception):
    """Kopru ile ilgili kalici hatalar (yazar/kanal yok, akis hatasi vb.)."""


class BridgeStopped(Exception):
    """stop() cagrildi; bekleyen sonuc-dinleme iptal edildi."""


# ---------------------------------------------------------------------------
# Veri tasiyici
# ---------------------------------------------------------------------------


@dataclass
class ExecutionSnapshot:
    """OpenCode'un tek gorevlik ciktisinin ozeti (orchestrator'a beslenir)."""

    output: str
    """ANSI'den arindirilmis birikimli cikti (tail ile kirpilmis)."""

    success: Optional[bool] = None
    """Test basarili mi? None ise Orchestrator cikti kalibindan otomatik cikarir."""

    marker_seen: bool = False
    """AGENT_TASK_DONE isareti yakalandi mi?"""

    timed_out: bool = False
    """Marker gelmeden sure doldu mu (watchdog atesi)?"""


# ---------------------------------------------------------------------------
# ANSI / terminal yardimcilari
# ---------------------------------------------------------------------------

# TUI ciktisindaki yaygin ANSI esc'leri, OSC (OSC 8 hyperlink), BEL ve \r temizler.
_ANSI_RE = re.compile(
    r"""
    (?:\x1B\][^\x07]*(?:\x07|\x1B\\))          # OSC ... (BEL | ST)
    |(?:\x1B\[[0-?]*[ -/]*[@-~])               # CSI ... final
    |(?:\x1B[@-Z\\-_])                         # ESC + tek karakter
    |[\x07\x0e\x0f\x80-\x9f\r]                 # BEL, SI/SO, C1 kontrolleri, \r
    """,
    re.VERBOSE,
)

# Bracketed paste acma/kapama dizileri.
_PASTE_ON = "\x1b[?2004h"
_PASTE_OFF = "\x1b[?2004l"


def _strip_ansi(text: str) -> str:
    """Terminal ciktisindan ANSI/kontrol dizilerini temizler, gorunur metni birakir."""
    return _ANSI_RE.sub("", text or "")


def _pty_encode(text: str) -> str:
    """Windows terminaline yazilacak metni satir sonu (\\r) kuralina cevirir."""
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r")


# ---------------------------------------------------------------------------
# OpenCodeBridge
# ---------------------------------------------------------------------------


class OpenCodeBridge:
    """Gemini Orchestrator ile OpenCode (terminal #1) arasindaki otomatik kopru.

    Kullanim:

        orch = Orchestrator(api_key=..., user_goal="...")   # orchestrator.py
        oc = OpenCodeBridge(orchestrator=orch, terminal=self.terminals)

        # Iste bagli: terminal verisi geldikce (mevcut _on_terminal_data icinde):
        oc.feed_incoming(term_id, text)

        # Otomatik dongu (QThreadPool / threading icinde calistirin):
        sonuclar = oc.start_loop()      # is_completed() olana kadar

    manual_mode=True verilirse promptlar otomatik gonderilmez; on_prompt callback'i
    ile UI'da gosterilir, kullanici paste ettikten sonra oc.submit_result(output)
    cagrilir -> yedek/guvenli mod (mevcut review-panel akisinin otomatigi).
    """

    def __init__(
        self,
        orchestrator: Any = None,
        term_id: int = TERM_OPENCODE_ID,
        terminal: Any = None,
        writer: Optional[Callable[[str], None]] = None,
        result_marker: str = DEFAULT_RESULT_MARKER,
        result_timeout: float = DEFAULT_RESULT_TIMEOUT,
        capture_size: int = DEFAULT_CAPTURE_SIZE,
        pre_send_delay: float = PRE_SEND_DELAY,
        manual_mode: bool = False,
    ) -> None:
        """
        Args:
            orchestrator: orchestrator.py'deki Orchestrator ornegi (ya da ayni
                arayuzdeki benzer). None ise dongu test edilemez, sadece kanal kullanilir.
            term_id: OpenCode terminali id'si (varsayilan 1).
            terminal: backend.terminal_manager.TerminalManager ornegi. Verilirse
                send() onun write(term_id, text) yontemini kullanir.
            writer: alternatif yazici fonksiyonu f(text). terminal verilmezse
                bir writer zorunludur.
            result_marker: gorev bitis işaret satiri.
            result_timeout: marker bekleme azami suresi (watchdog/polling).
            capture_size: dynamic cikti kirpma boyutu.
            pre_send_delay: gonderimden once bekleme (TUI input'a hazir olsun).
            manual_mode: True ise otomatik gonderim yapilmaz.
        """
        self._orch = orchestrator
        self._term_id = term_id
        self._marker = result_marker or DEFAULT_RESULT_MARKER
        self._timeout = float(result_timeout or DEFAULT_RESULT_TIMEOUT)
        self._capture_size = int(capture_size or DEFAULT_CAPTURE_SIZE)
        self._pre_send_delay = float(pre_send_delay or 0.0)
        self.manual_mode = bool(manual_mode)

        # Yazma kanali: terminal (TerminalManager) -> write(term_id, ...)
        if terminal is not None and writer is None:
            self._writer: Optional[Callable[[str], None]] = lambda text: terminal.write(
                self._term_id, text
            )
        else:
            self._writer = writer

        # ---- Event callback'leri (prompt yakalama / sonuc bildirme) ----
        self.on_prompt: Optional[Callable[[Any], None]] = None          # yeni StepResult
        self.on_execution: Optional[Callable[[ExecutionSnapshot, Any], None]] = None
        self.on_log: Optional[Callable[[str], None]] = None             # ozel log/UI
        self.on_status: Optional[Callable[[Mapping[str, Any]], None]] = None

        # ---- Durum ----
        self.last_prompt: str = ""
        self.last_step: Any = None
        self.last_execution: Optional[ExecutionSnapshot] = None
        self._busy = False
        self._captured = ""
        self._bracketed = False
        self._sleeve_len = 0          # son send() icin echo-sleeve uzunlugu
        self._sleeve_warned = False   # echo spoof uyarisi yalnizca bir kez
        self._last_data_ts = 0.0      # son veri akisi zamani (idle tespiti)
        self._marker_event = threading.Event()
        self._manual_event = threading.Event()
        self._manual_capture = ""
        self._manual_success: Optional[bool] = None
        self._stop_event = threading.Event()
        self._lock = threading.RLock()

    # ---------------------------------------------------------------
    # 1) PROMPT YAKALAMA (event yayini)
    # ---------------------------------------------------------------

    def _publish_prompt(self, step: Any) -> None:
        """Orchestrator'un urettigi StepResult'u 'event' olarak yayinlar."""
        self.last_step = step
        self.last_prompt = getattr(step, "prompt", "")
        self._log(
            f"PROMPT YAKALANDI [step={getattr(step, 'step_index', 0)}, "
            f"kind={getattr(step, 'kind', '?')}]"
        )
        if self.on_prompt is not None:
            try:
                self.on_prompt(step)
            except Exception as e:  # noqa: BLE001
                logger.warning("on_prompt callback hata: %s", type(e).__name__)
        self._emit_status()

    def _publish_execution(self, snap: ExecutionSnapshot, step: Any) -> None:
        self.last_execution = snap
        self._log(
            f"SONUC ALINDI [chars={len(snap.output)}, marker={snap.marker_seen}, "
            f"timeout={snap.timed_out}] -> orchestrator'a besleniyor"
        )
        if self.on_execution is not None:
            try:
                self.on_execution(snap, step)
            except Exception as e:  # noqa: BLE001
                logger.warning("on_execution callback hata: %s", type(e).__name__)
        self._emit_status()

    def _log(self, message: str) -> None:
        logger.info("bridge: %s", message)
        if self.on_log is not None:
            try:
                self.on_log(message)
            except Exception:  # noqa: BLE001
                pass

    # ---------------------------------------------------------------
    # 2) OPENCODE'A OTOMATİK AKTARIM (PTY yazma + Enter)
    # ---------------------------------------------------------------

    def prepare_prompt(self, prompt: str) -> str:
        """Ajanin bitis işaretini turetmesini saglayan OUTPUT CONTRACT ekler.

        OpenCode ciktisinin nerede bittigini (modele gore guvenilir sekilde)
        yakalayabilmek icin prompt'un sonuna isaret satiri eklenir.
        """
        prompt = (prompt or "").rstrip()
        return (
            f"{prompt}\n\n"
            "--- OUTPUT CONTRACT (Agent Solis otomatik kopru) ---\n"
            "Gorev tamamlaninca, son mesajinin EN SON satirina kelimesi kelimesine "
            f"su isareti ekle:\n{self._marker}\n"
            "Bu sadece bitis bildirimidir; kod degisikliklerini dosyalara yazmaya devam et."
        )

    def send(self, text: str, capture: bool = True) -> None:
        """Metni OpenCode terminaline yazar ve Enter (\r) ile gonderimi tetikler.

        capture=True ise gonderimden once sonuc dinleme tamponu sifirlanir
        (gonderilen promptun echo'su ve cikti ayni kayitta toplanir).

        Cok satirli metinler bracketed-paste (tek parca yapistirma) ile sarmalanir;
        tek satirlik sadece yazilir. Ardindan otomatik Enter basilir.
        """
        if self._writer is None:
            raise BridgeError(
                "Yazma kanali yok: 'terminal' veya 'writer' verilmedi "
                "(veya manual_mode=True ile sadece submit_result kullanilabilir)."
            )
        if self._pre_send_delay > 0:
            time.sleep(self._pre_send_delay)

        payload = _pty_encode(text)
        is_multiline = text.count("\n") > 0
        if is_multiline:
            if self._bracketed:
                payload = "\x1b[200~" + payload + "\x1b[201~"
            else:
                # Bracketed paste YOKSA ham satirlari koru; TUI genelde açar, ama
                # açmadıysa satır sonlarını yorum olarak bırakmak tek satırlık
                # gönderimden daha sağlamdır (oracda yine Enter ile submit edilir).
                payload = " ".join(part.strip() for part in text.splitlines())
        payload += "\r"

        if capture:
            # Echo-sleeve: ekoyu (gonderilen promptun aynen donen hali) yakalama
            # tamponuna dahil edecegimizden, marker aramasi ancak bu uzunlugun
            # otesinde yapilir (bkz. feed_incoming).
            self._begin_capture()
            self._sleeve_len = len(_strip_ansi(payload))
            self._sleeve_warned = False
            self._busy = True  # feed_incoming ancak lobby calisirken kabul eder.

        self._log(
            f"OPENCODE -> {len(payload)} byte yazildi (multi={is_multiline}, "
            f"sleeve={self._sleeve_len})"
        )
        self._writer(payload)
        time.sleep(POST_SEND_DELAY)

    def submit_result(self, output: str, success: Optional[bool] = None) -> None:
        """manual_mode icin: kullanici islemi bitirdi, sonucu sisteme bildir."""
        self._manual_capture = output or ""
        self._manual_success = success
        self._manual_event.set()

    # ---------------------------------------------------------------
    # 3) SONUÇ DİNLEME (callback + polling watchdog)
    # ---------------------------------------------------------------

    def _has_clean_marker(self, text: str) -> bool:
        """Bu metindeki bir marker, ajandan GELEN bitis satiri mi?

        Prompt kopyalari (echo/redraw/scrollback) marker'dan HEMEN once kontrat
        imzalarini tasir ('su isareti ekle:', 'Gorev tamamlaninca' vb.);
        ajanin gercek kapanis satiri ise kendi calisma logu ile gelir. Marker'in
        hemen oncesindeki kisa pencerede kontrat imzasi YOKSA bu, gercek bitistir.
        En az bir temiz ornek varsa True doner.
        """
        hay = text or ""
        start = 0
        while start <= len(hay):
            idx = hay.find(self._marker, start)
            if idx < 0:
                break
            lookback = hay[max(0, idx - ECHO_WINDOW): idx].lower()
            if not any(sig in lookback for sig in CONTRACT_SIGNATURES):
                return True
            start = idx + 1
        return False

    def feed_incoming(self, term_id: int, text: str) -> None:
        """OpenCode terminalinden gelen ham veri akisini isler.

        Mevcut dekstop/bridge.py -> _on_terminal_data() icinden cagrilir:
            oc_bridge.feed_incoming(term_id, text)
        """
        if term_id != self._term_id:
            return
        if not text:
            return

        # Bracketed-paste durumunu guncelle (app.js'teki mantikla ayni).
        if _PASTE_ON in text:
            self._bracketed = True
        if _PASTE_OFF in text:
            self._bracketed = False

        # Idle tespiti: gorev beklenmese bile terminalin ne zaman en son veri
        # urettigini izleriz (siradaki gonderim windowsu).
        now = time.monotonic()
        with self._lock:
            self._last_data_ts = now

        if not self._busy:
            return  # gorev beklenmiyor -> akis bilgisi sadece gorunum icin.

        stripped = _strip_ansi(text)
        with self._lock:
            self._captured = self._captured + stripped
            if self._marker:
                in_echo = self._marker in self._captured and (
                    len(self._captured) <= self._sleeve_len + ECHO_MARGIN
                )
                if in_echo and not self._sleeve_warned:
                    # Echo-spoof korumasi calisiyor: marker gonderilen promptun
                    # ekosunda yakalandi, gercek model ciktisi degil -> yoksay.
                    self._sleeve_warned = True
                    logger.warning(
                        "bridge: marker echo bolgesinde yakalandi, yoksayildi "
                        "(captured=%d, sleeve+ECHO_MARGIN=%d)",
                        len(self._captured),
                        self._sleeve_len + ECHO_MARGIN,
                    )
            cond_passed = len(self._captured) > self._sleeve_len + ECHO_MARGIN
            if cond_passed and self._marker:
                if self._has_clean_marker(self._captured):
                    self._marker_event.set()
                elif not self._sleeve_warned:
                    self._sleeve_warned = True
                    logger.warning(
                        "bridge: marker yalnizca prompt kopyalarinda "
                        "(echo/redraw/scrollback), tamamlanma sayilmadi "
                        "(captured=%d, sleeve+ECHO_MARGIN=%d)",
                        len(self._captured),
                        self._sleeve_len + ECHO_MARGIN,
                    )
            # Bellek guvenligi: sonraki arama sirasinda kirpilir.
            if len(self._captured) > self._capture_size * 2:
                self._captured = self._captured[-(self._capture_size * 2):]

    def echo_sleeve_len(self) -> int:
        """Son send() icin hesaplanan echo-sleeve uzunlugu (chr cinsinden)."""
        return self._sleeve_len

    def _begin_capture(self) -> None:
        with self._lock:
            self._captured = ""
            self._marker_event.clear()

    def _seconds_since_last_data(self) -> float:
        """Son veri akisindan bu yana gecen sure (sn). Veri hic gelmediyse +inf."""
        with self._lock:
            last = self._last_data_ts
        if last <= 0:
            return float("inf")
        return max(0.0, time.monotonic() - last)

    def seconds_since_last_data(self) -> float:
        """UI/gozlem: terminal en son ne kadar once veri uretti (sn)."""
        return self._seconds_since_last_data()

    def wait_until_idle(self, timeout: Optional[float] = None, quiet: Optional[float] = None) -> bool:
        """Terminal 'quiet' sure boyunca sessiz kalana kadar bekler.

        Sifirdaki prompt, OpenCode hala yeni gorevi islerken araya yazilmamasi
        icin send() oncesi kullanilir. Sure icinde sessizlige ulasilamaz veya
        stop() cagrilirsa False doner (cevirmek cagiranin kararindadir).
        """
        limit = IDLE_WAIT_TIMEOUT if timeout is None else max(0.0, float(timeout or 0))
        silent = IDLE_QUIET if quiet is None else max(0.0, float(quiet or 0))
        deadline = time.monotonic() + limit
        while True:
            if self._seconds_since_last_data() >= silent:
                return True
            if time.monotonic() >= deadline or self._stop_event.is_set():
                return False
            time.sleep(IDLE_POLL_INTERVAL)

    def _wait_result(self, timeout: Optional[float] = None) -> ExecutionSnapshot:
        """Marker'i bekle; tamamlanma ancak terminal IDLE_QUIET kadar sessizse.

        Marker goruldugu AN neredeyse bitti sayilmaz: OpenCode gercekten durma
        moduna gectigini (ardindan IDLE_QUIET sure yeni veri gelmemesi) dogrular.
        Bu, redraw/spinner/scrollback akisinin erken 'bitti' yanilmasi imkanini
        kapatur. Sure dolarsa watchdog elindeki kismi ciktiyla doner.
        """
        effective = self._timeout if timeout is None else timeout
        deadline = time.monotonic() + effective
        while True:
            if self._stop_event.is_set():
                raise BridgeStopped("stop() cagrildi; sonuc beklemek iptal edildi.")
            with self._lock:
                marker_seen = self._marker and self._marker_event.is_set()
            if marker_seen and self._seconds_since_last_data() >= IDLE_QUIET:
                with self._lock:
                    output = self._captured[-(self._capture_size * 2):][-self._capture_size:]
                return ExecutionSnapshot(
                    output=output,
                    success=None,  # Orchestrator cikti kalibindan kendi tespit eder.
                    marker_seen=True,
                    timed_out=False,
                )
            if time.monotonic() >= deadline:
                with self._lock:
                    output = self._captured[-(self._capture_size * 2):][-self._capture_size:]
                return ExecutionSnapshot(
                    output=output,
                    success=None,
                    marker_seen=False,
                    timed_out=True,
                )
            time.sleep(IDLE_POLL_INTERVAL)

    def await_result(self, timeout: Optional[float] = None) -> ExecutionSnapshot:
        """Halka acik sonuc bekleme (send() sonrasi).

        OpenCode islemi tamamlanana (AGENT_TASK_DONE marker) ya da timeout dolana
        kadar bekler; birikimli ciktiyi ExecutionSnapshot olarak doner.
        marker hic gelmezse timed_out=True doner -> kilitlenme olmaz.
        """
        try:
            return self._wait_result(timeout)
        finally:
            self._busy = False

    def _wait_manual(self) -> ExecutionSnapshot:
        while not self._manual_event.wait(self._timeout):
            if self._stop_event.is_set():
                raise BridgeStopped("stop() cagrildi; manual sonuc beklemek iptal.")
        return ExecutionSnapshot(
            output=self._manual_capture[-(self._capture_size * 2):][-self._capture_size:],
            success=self._manual_success,
            marker_seen=False,
            timed_out=False,
        )

    # ---------------------------------------------------------------
    # Orkestrasyon: dongu surucusu
    # ---------------------------------------------------------------

    def drive_step(
        self,
        last_output: Optional[str] = None,
        last_success: Optional[bool] = None,
    ) -> tuple[Any, Optional[ExecutionSnapshot]]:
        """Tek adimlik dongu: orchestrator promptu uretir -> OpenCode calisir -> sonuc.

        Returns:
            (step, snap): step = Orkestrator StepResult; snap = ExecutionSnapshot
            (terminal adim ise None).

        Raises:
            PausedError / CompletedError: orchestrator.py istisnalari.
            BridgeStopped: stop() cagrildiysa.
            BridgeError: yazma kanali yoksa.
        """
        if self._orch is None:
            raise BridgeError("Orchestrator verilmedi; 'orchestrator' argumanini doldurun.")

        step = self._orch.generate_next_step_prompt(
            last_execution_output=last_output,
            success=last_success,
        )
        self._publish_prompt(step)

        if getattr(step, "terminal", False):
            return step, None  # TASK_COMPLETE / basarisiz -> yeni prompt yok.

        if self.manual_mode:
            self._manual_event.clear()
            self._manual_capture = ""
            self._manual_success = None
            self._log("MANUAL MODE: prompt UI'ya gonderildi, submit_result() bekleniyor.")
            snap = self._wait_manual()
        else:
            self.send(self.prepare_prompt(step.prompt))  # capture=True (varsayilan)
            snap = self._wait_result()

        self._publish_execution(snap, step)
        return step, snap

    def start_loop(
        self,
        *,
        first_output: Optional[str] = None,
        first_success: Optional[bool] = None,
        max_rounds: Optional[int] = None,
    ) -> list[dict[str, Any]]:
        """Otonom donguyu calistirir: orchestrator.is_completed() olana kadar devam.

        Dongu tamamlandiginda her tur icin
            {"step": {...}, "execution": {...}}  listesi dondurur.

        Not: Bu metod kesintisiz calisir (sonuc bekler). UI'da bir QThreadPool /
        threading icinde calistirilmalidir. Durdurmak icin stop() cagirin.
        """
        if self._orch is None:
            raise BridgeError("Orchestrator verilmedi; 'orchestrator' argumanini doldurun.")
        if self._busy:
            raise BridgeError("start_loop zaten calisiyor; stop() cagirmadan tekrar cagrilamaz.")

        rounds: list[dict[str, Any]] = []
        last_out, last_ok = first_output, first_success
        self._stop_event.clear()
        self._busy = True
        self._log("OTONOM DONGU BASLADI")
        try:
            while not self._orch.is_completed():
                if self._stop_event.is_set():
                    break
                step, snap = self.drive_step(last_out, last_ok)
                if snap is not None:
                    last_out, last_ok = snap.output, snap.success
                rounds.append(
                    {
                        "step": getattr(step, "to_dict", lambda s: {"prompt": str(s)})() if hasattr(step, "to_dict") else {"prompt": str(getattr(step, "prompt", step))},
                        "execution": asdict(snap) if snap is not None else None,
                    }
                )
                if getattr(step, "terminal", False):
                    self._log(f"DONGU SONLANDI (terminal=True): {getattr(step, 'reason', '')}")
                    break
                if max_rounds is not None and len(rounds) >= max_rounds:
                    self._log(f"max_rounds'ya ulasildi: {len(rounds)}")
                    break
        finally:
            self._busy = False
            self._emit_status()
        self._log("OTONOM DONGU BITTI")
        return rounds

    # ---------------------------------------------------------------
    # Durum / orkestrator degilgeleri
    # ---------------------------------------------------------------

    def stop(self) -> None:
        """Bekleyen sonuclari iptal eder ve donguyu guvenle sonlandirir."""
        self._stop_event.set()
        self._marker_event.set()
        self._manual_event.set()

    def pause(self) -> None:
        if self._orch is not None and hasattr(self._orch, "pause"):
            self._orch.pause()

    def resume(self) -> None:
        if self._orch is not None and hasattr(self._orch, "resume"):
            self._orch.resume()

    def reset(self) -> None:
        """Kopru durumunu sifirlar (proje degisimi / yeni oturum icin).

        stop() sonrasi cagrilirsa _stop_event de temizlenir; aksi halde sonraki
        wait_until_idle()/await_result() hemen BridgeStopped firlatir ve yeni
        projede hicbir gorev calismaz.
        """
        with self._lock:
            self._captured = ""
            self._marker_event.clear()
            self._manual_event.clear()
            self._last_data_ts = 0.0
            self.last_prompt = ""
            self.last_step = None
            self.last_execution = None
            self._busy = False
            self._bracketed = False
            self._sleeve_len = 0
            self._sleeve_warned = False
        self._manual_capture = ""
        self._manual_success = None
        self._stop_event.clear()
        if self._orch is not None and hasattr(self._orch, "reset"):
            self._orch.reset()
        self._log("BRIDGE RESET")

    def save_state(self) -> Mapping[str, Any]:
        """Orchestrator durumunu (varsa) ve kopru durumunu birlestirir."""
        state: dict[str, Any] = {
            "bridge": {
                "manual_mode": self.manual_mode,
                "busy": self._busy,
            }
        }
        if self._orch is not None and hasattr(self._orch, "save_state"):
            state["orchestrator"] = dict(self._orch.save_state())
        return state

    def load_state(self, state: Mapping[str, Any]) -> None:
        br = dict(state.get("bridge") or {})
        self.manual_mode = bool(br.get("manual_mode", self.manual_mode))
        if self._orch is not None and hasattr(self._orch, "load_state"):
            orch_state = state.get("orchestrator")
            if orch_state:
                self._orch.load_state(orch_state)

    def get_status(self) -> dict[str, Any]:
        """UI icin hafif durum ozeti."""
        step_index = None
        completed = False
        status = "idle"
        if self._orch is not None:
            step_index = getattr(self._orch, "step_index", None)
            completed = bool(getattr(self._orch, "is_completed", lambda: False)())
            status = getattr(self._orch, "status", "idle") or "idle"
        return {
            "busy": self._busy,
            "manual_mode": self.manual_mode,
            "status": status,
            "completed": completed,
            "step_index": step_index,
            "last_prompt": self.last_prompt,
            "last_marker_seen": bool(self.last_execution and self.last_execution.marker_seen),
        }

    def _emit_status(self) -> None:
        if self.on_status is not None:
            try:
                self.on_status(self.get_status())
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------------------
# Demo: GEMINI_API_KEY veya gercek terminal gerektirmeyen uctan uca dongu testi.
# ---------------------------------------------------------------------------


class _SimpleStep:
    """Stub orchestrator'in broadcast StepResult'u (orchestrator.py ile uyumlu arayuz)."""

    def __init__(self, prompt="", terminal=False, reason=None, kind="first", step_index=0):
        self.prompt = prompt
        self.terminal = terminal
        self.reason = reason
        self.kind = kind
        self.step_index = step_index

    def to_dict(self):
        return {
            "prompt": self.prompt,
            "kind": self.kind,
            "step_index": self.step_index,
            "terminal": self.terminal,
            "reason": self.reason,
        }


class _StubOrchestrator:
    """Gercek Gemini cagirmadan donguyu dogrulayan mini orkestrator."""

    def __init__(self):
        self._completed = False
        self._step = 0
        self.status = "idle"

    @property
    def step_index(self):
        return self._step

    def is_completed(self):
        return self._completed

    def pause(self):
        self.status = "paused"

    def resume(self):
        self.status = "idle"

    def reset(self):
        self._completed = False
        self._step = 0
        self.status = "idle"

    def save_state(self):
        return {"completed": self._completed, "step": self._step}

    def load_state(self, state):
        self._completed = bool(state.get("completed", False))
        self._step = int(state.get("step", 0))

    def generate_next_step_prompt(self, last_execution_output=None, success=None):
        if self._step == 0:
            self._step = 1
            return _SimpleStep(
                prompt="Adim 1: proje iskeletini olustur.",
                kind="first",
                step_index=0,
            )
        # Gercek Orchestrator gibi success verilmezse cikti kalibindan tespit et.
        if success is None:
            output = (last_execution_output or "").lower()
            success = bool(output) and not any(
                word in output for word in ("error", "failed", "traceback", "hata")
            )
        if not success:
            return _SimpleStep(
                prompt="Adim 2 (duzeltme): hatali ciktidaki hatayi duzelt.",
                kind="fix",
                step_index=1,
            )
        self._completed = True
        self._step = 2
        return _SimpleStep(
            prompt="Adim 2: son tuslayan testleri yaz.",
            kind="next",
            step_index=1,
            terminal=True,
            reason="stub: TASK_COMPLETE (is_completed=True)",
        )


def _run_demo() -> None:
    """Bridge mekanigini uctan uca dogrular (ag/GFX yok)."""
    print("=" * 70)
    print("bridge_listener.py — OFFLINE END-TO-END DEMO")
    print("=" * 70)

    orch = _StubOrchestrator()
    prompts_seen: list[str] = []

    # Sahte OpenCode: send() cagrilinca once promptu "yazar" (echo), sonra sonuc uretir.
    def fake_writer(text: str) -> None:
        # prompt yazildi: once echo, sonra bir sure sonra sonuc + marker.
        echo = text  # ConPTY "yazilan" seyi terminale echo eder
        def emit():
            time.sleep(0.05)
            bridge.feed_incoming(1, "\x1b[?2004h" + echo + "\x1b[?2004l\r\n")
            time.sleep(0.3)
            bridge.feed_incoming(
                1,
                "okuma: gorev calistirildi.\r\n"
                "dosyalar olusturuldu, testler GECTI.\r\n"
                "AGENT_TASK_DONE\r\n",
            )
        threading.Thread(target=emit, daemon=True).start()

    bridge = OpenCodeBridge(orchestrator=orch, writer=fake_writer)
    bridge.on_prompt = lambda step: prompts_seen.append(step.prompt)

    sonuclar = bridge.start_loop()

    print("\n[DONGU SONUCLARI]")
    for i, r in enumerate(sonuclar, start=1):
        ex = r["execution"]
        print(f"  tur {i}: kind={r['step']['kind']} terminal={r['step']['terminal']}")
        if ex:
            print(f"         output[...]={ex['output'][-60:]!r}")
            print(f"         marker_seen={ex['marker_seen']} timed_out={ex['timed_out']}")

    ok = orch.is_completed() and len(sonuclar) == 2
    print("\nYakalanan promptlar:", len(prompts_seen))
    print("Orchestrator completed:", orch.is_completed())
    print("\n[RESULT]", "OK - otomatik dongu basariyla kapandi." if ok else "FAIL")

    # manual_mode + submit_result testi
    print("\n--- manual_mode / submit_result testi ---")
    orch2 = _StubOrchestrator()
    b2 = OpenCodeBridge(orchestrator=orch2, manual_mode=True)
    housed: list[str] = []
    b2.on_prompt = lambda step: housed.append(step.prompt)
    thread = threading.Thread(
        target=lambda: (
            time.sleep(0.1),
            b2.submit_result("manuel test gecti"),
        ),
        daemon=True,
    )
    thread.start()
    result = b2.start_loop(max_rounds=1)
    print("manual prompt uretildi:", len(housed) == 1, "| terminal:", b2.last_step.terminal)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _run_demo()
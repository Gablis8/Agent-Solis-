"""
orchestrator.py - Agent Solis'in "Şef / Akış Yöneticisi" modülü.

Bu modül; yüksek seviyeli bir yazılım isteğini (user_goal) alır, Google
Gemini'nin generateContent REST endpoint'ini doğrudan HTTP POST ile çağırarak
küçük, sıralı kodlama adımlarının promptlarını üretir ve aşamalı olarak akışı
yönetir. Mevcut AutoGen dosyalarından (team/task/termination/chat_agent)
esinlenerek şu 4 temel mekanizma burada birebir (ama sıfır bağımlılıkla)
uygulanmıştır:

  1) STATE MANAGEMENT  -> save_state() / load_state()   (JSON-uyumlu dict)
  2) PAUSE / RESUME / RESET -> akış kontrolü
  3) HANDOFF & DYNAMIC PROMPTING -> Gemini API + generate_next_step_prompt()
  4) TASK TERMINATION  -> is_completed() / TASK_COMPLETE sinyali

Bağımlılıklar: Sadece Python standart kütüphanesi (json, os, re, time,
dataclasses, typing, urllib). Hiçbir AutoGen / pydantic / openai / google-genai
paketi import edilmez (REST endpoint doğrudan çağrılır).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence

# ---------------------------------------------------------------------------
# Sabitler
# ---------------------------------------------------------------------------

# Google Gemini generateContent REST endpoint'i (v1beta yolu).
GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"

# Varsayılan model (yapıcıda değiştirilebilir). NOT: Bu modül (orchestrator.py)
# hiçbir yerden import edilmiyor — sadece referans dosyasıdır. Aktif model
# backend/config_manager.py içindeki GEMINI_MODEL (gemini-3.5-flash-lite).
DEFAULT_MODEL = "gemini-3.5-flash-lite"

# Bir görevin tamamlandığını bildiren sinyal. Hem Gemini çıktısında hem de
# ajan çıktısında aranır.
COMPLETION_SIGNAL = "TASK_COMPLETE"

# Varsayılan akış sınırları (yapıcıda değiştirilebilir).
DEFAULT_MAX_STEPS = 50          # Maksimum başarılı kodlama adımı sayısı.
DEFAULT_MAX_FIX_ATTEMPTS = 5    # Tek bir adım için maksimum düzeltme denemesi.
DEFAULT_HISTORY_WINDOW = 12     # Gemini'ye gönderilen son mesaj sayısı (bağlam penceresi).

# Varsayılan HTTP/retry ayarları.
DEFAULT_TIMEOUT = 60            # Saniye cinsinden connection/timeout.
DEFAULT_RETRIES = 3            # 429 / 5xx / ağ hatasında tekrar deneme.
DEFAULT_BACKOFF = 2            # Üstel geri sarma tabanı (2, 4, 8 sn).

# Ajan çıktısında "başarısızlık" olduğunu öneren ortak kalıplar.
# (Autodection için kullanılır; başarı bilgisi açıkça verilirse önemsizdir.)
_FAILURE_PATTERNS = re.compile(
    r"(traceback|failed|failure|exception|error|syntaxerror|assert"
    r"|not defined|segmentation|cannot import|exit code [1-9]\d*)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Özel istisnalar
# ---------------------------------------------------------------------------

class OrchestratorError(Exception):
    """Orchestrator ailesinin temel hata tipi."""


class GeminiAPIError(OrchestratorError):
    """Gemini API çağrısı başarısız olduğunda fırlatılır."""

    def __init__(self, message: str, code: Optional[int] = None) -> None:
        super().__init__(message)
        self.code = code


class PausedError(OrchestratorError):
    """Orchestrator duraklatılmışken prompt üretimi denendiğinde fırlatılır."""


class CompletedError(OrchestratorError):
    """Orchestrator zaten tamamlanmışken prompt üretimi denendiğinde fırlatılır."""


# ---------------------------------------------------------------------------
# Veri taşıyıcılar (AutoGen'in TaskResult / Response mantığının hafif hali)
# ---------------------------------------------------------------------------

@dataclass
class ExecutionResult:
    """Bir kodlama ajanının tek bir adımlık icra etme sonucu.

    Kodlayan ajan (sizin sisteminizdeki backend/terminal aracı) bir promptu
    çalıştırdıktan sonra bu sonucu döndürür.
    """

    output: str
    """Ajanın ürettiği terminal/test çıktısı."""

    success: Optional[bool] = None
    """Test başarılı mı? None verilirse orchestrator çıktıdan otomatik çıkarır."""

    terminated: bool = False
    """Ajan kendi içinde TASK_COMPLETE sinyali üretmişse True."""


@dataclass
class StepResult:
    """generate_next_step_prompt()'un döndürdüğü tek adım sonucu.

    AutoGen'in TaskResult'una karşılık gelir: hangi prompt üretildi, hangi
    adımdayız ve akış sonlandı mı bilgisini taşır.
    """

    prompt: str
    """Kodlama ajanına verilecek instruction prompt'u. Akış sonlandıysa boş olabilir."""

    kind: str = "first"
    """'first' (ilk adım), 'next' (başarılı -> sonraki adım) veya 'fix' (düzeltme)."""

    step_index: int = 0
    """Kaç adım başarıyla tamamlandı (1-bazlı ilerler)."""

    attempt: int = 0
    """Mevcut adım için yapılan toplam deneme sayısı."""

    terminal: bool = False
    """Akış sonlandı mı (tamamlandı / başarısız / sınır aşıldı)."""

    reason: Optional[str] = None
    """Sonlandıysa neden sonlandığı (özet)."""

    def to_dict(self) -> dict[str, Any]:
        return {
            "prompt": self.prompt,
            "kind": self.kind,
            "step_index": self.step_index,
            "attempt": self.attempt,
            "terminal": self.terminal,
            "reason": self.reason,
        }


# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

class Orchestrator:
    """Agent Solis akış yöneticisi.

    Kullanım döngüsü şöyledir:

        orch = Orchestrator(api_key="...", user_goal="Web hesap makinesi yap")
        step = orch.generate_next_step_prompt()          # (a) ilk adım promptu
        sonuc = ajan_kod_yaz_ve_calistir(step.prompt)    # sizin agent'ınız
        step = orch.generate_next_step_prompt(
            last_execution_output=sonuc.output,          # (b) çıktıyı bildir
            success=sonuc.success,                       # (c)/(d) başarı mı?
        )
        if orch.is_completed():
            ...
    """

    def __init__(
        self,
        api_key: str,
        user_goal: str,
        model: str = DEFAULT_MODEL,
        temperature: float = 0.4,
        max_steps: int = DEFAULT_MAX_STEPS,
        max_fix_attempts: int = DEFAULT_MAX_FIX_ATTEMPTS,
        history_window: int = DEFAULT_HISTORY_WINDOW,
        timeout: int = DEFAULT_TIMEOUT,
        retries: int = DEFAULT_RETRIES,
        backoff: int = DEFAULT_BACKOFF,
    ) -> None:
        if not api_key or not api_key.strip():
            raise OrchestratorError("api_key boş olamaz.")
        if not user_goal or not user_goal.strip():
            raise OrchestratorError("user_goal boş olamaz.")

        self._api_key = api_key.strip()
        self._user_goal = user_goal.strip()
        self._model = model
        self._temperature = temperature
        self._max_steps = max_steps
        self._max_fix_attempts = max_fix_attempts
        self._history_window = history_window
        self._timeout = timeout
        self._retries = retries
        self._backoff = backoff

        # ---- Dinamik durum (save_state/load_state/reset bunlarla çalışır) ----
        self._paused = False
        self._completed = False
        self._status = "idle"
        self._has_started = False
        self._step_index = 0          # tamamlanan kodlama adımı sayısı
        self._attempts = 0            # mevcut adım için toplam deneme
        self._fix_attempts = 0        # mevcut adım için düzeltme denemesi
        self._last_step_kind: Optional[str] = None  # 'first' | 'next' | 'fix'
        self._last_prompt = ""
        self._last_output = ""
        self._last_success: Optional[bool] = None
        self._termination_signal: Optional[str] = None
        self._completed_reason: Optional[str] = None
        self._started_at: float = time.time()
        self._updated_at: float = self._started_at

        # Gemini'ye gönderilecek kısa süreli bağlam geçmişi (history window'a kadar).
        self._message_history: list[dict[str, str]] = []

        # Tamamlanan adımların kısa özetleri (bir sonraki adımı bağlamlandırmak için).
        self._steps_log: list[str] = []

    # -------------------------------------------------------------
    # 1) STATE MANAGEMENT (save_state / load_state)
    # -------------------------------------------------------------

    def save_state(self) -> Mapping[str, Any]:
        """Mevcut tüm durumu JSON-uyumlu bir dict olarak döndürür.

        Bu dict'i `json.dumps` ile diske yazabilir; `load_state` ile geri
        yükleyebilirsiniz. AutoGen'deki save_state() ile aynı felsefededir.
        """
        self._updated_at = time.time()
        return {
            "user_goal": self._user_goal,
            "model": self._model,
            "paused": self._paused,
            "completed": self._completed,
            "status": self._status,
            "has_started": self._has_started,
            "step_index": self._step_index,
            "attempts": self._attempts,
            "fix_attempts": self._fix_attempts,
            "last_step_kind": self._last_step_kind,
            "last_prompt": self._last_prompt,
            "last_output": self._last_output,
            "last_success": self._last_success,
            "termination_signal": self._termination_signal,
            "completed_reason": self._completed_reason,
            "started_at": self._started_at,
            "updated_at": self._updated_at,
            "message_history": self._message_history,
            "steps_log": self._steps_log,
        }

    def load_state(self, state: Mapping[str, Any]) -> None:
        """Kaydedilmiş bir durumu geri yükler (oradan devam eder)."""
        def _get(key: str, default: Any = None) -> Any:
            return state.get(key, default)

        self._user_goal = str(_get("user_goal", self._user_goal))
        self._model = str(_get("model", self._model))
        self._paused = bool(_get("paused", False))
        self._completed = bool(_get("completed", False))
        self._status = str(_get("status", "idle"))
        self._has_started = bool(_get("has_started", False))
        self._step_index = int(_get("step_index", 0))
        self._attempts = int(_get("attempts", 0))
        self._fix_attempts = int(_get("fix_attempts", 0))
        self._last_step_kind = _get("last_step_kind")
        self._last_prompt = str(_get("last_prompt", ""))
        self._last_output = str(_get("last_output", ""))
        self._last_success = _get("last_success")
        self._termination_signal = _get("termination_signal")
        self._completed_reason = _get("completed_reason")
        self._started_at = float(_get("started_at", time.time()))
        self._updated_at = time.time()

        history = _get("message_history", [])
        self._message_history = list(history) if isinstance(history, list) else []

        steps_log = _get("steps_log", [])
        self._steps_log = list(steps_log) if isinstance(steps_log, list) else []

    def save_to_file(self, filename: str) -> None:
        """save_state() sonucunu JSON dosyasına yazar (yararlı yardımcı)."""
        with open(filename, "w", encoding="utf-8") as fh:
            json.dump(self.save_state(), fh, ensure_ascii=False, indent=2)

    def load_from_file(self, filename: str) -> None:
        """save_to_file() ile yazılmış bir durumu JSON dosyasından yükler."""
        with open(filename, "r", encoding="utf-8") as fh:
            self.load_state(json.load(fh))

    # -------------------------------------------------------------
    # 2) PAUSE / RESUME / RESET
    # -------------------------------------------------------------

    def pause(self) -> None:
        """Akışı duraklatır.

        Duraklatılmışken generate_next_step_prompt() çağrılırsa PausedError
        fırlatır; böylece yeni prompt üretimi ve Gemini istekleri durur.
        """
        self._paused = True
        self._status = "paused"

    def resume(self) -> None:
        """Duraklatılmış akışı kaldığı yerden devam ettirir."""
        self._paused = False
        if self.is_completed():
            self._status = self._completed_reason or "completed"
        else:
            self._status = "running"

    def reset(self) -> None:
        """Orchestrator'ı ilk kurulum haline döndürür.

        Yapılandırma (api_key, model, user_goal, sınırlar) korunur; sadece
        çalışma durumu (adım sayacı, geçmiş, tamamlanma) sıfırlanır.
        AutoGen'deki Team.reset() ile aynı felsefededir.
        """
        self._paused = False
        self._completed = False
        self._status = "idle"
        self._has_started = False
        self._step_index = 0
        self._attempts = 0
        self._fix_attempts = 0
        self._last_step_kind = None
        self._last_prompt = ""
        self._last_output = ""
        self._last_success = None
        self._termination_signal = None
        self._completed_reason = None
        self._started_at = time.time()
        self._updated_at = self._started_at
        self._message_history.clear()
        self._steps_log.clear()

    # -------------------------------------------------------------
    # 4) TASK TERMINATION
    # -------------------------------------------------------------

    def is_completed(self) -> bool:
        """Görev tamamlandı mı?

        True döner; şu durumlardan biri gerçekleşmişse:
          - Gemini veya ajan çıktısında TASK_COMPLETE sinyali yakalandı,
          - max_steps aşıldı ya da max_fix_attempts tükendi.
        """
        return self._completed or self._status in ("completed", "failed")

    @property
    def status(self) -> str:
        """'idle' | 'running' | 'paused' | 'completed' | 'failed'."""
        return self._status

    @property
    def step_index(self) -> int:
        return self._step_index

    @property
    def completed_reason(self) -> Optional[str]:
        return self._completed_reason

    def _mark_completed(self, reason: str, signal: Optional[str] = None) -> None:
        """İç durumu güvenli şekilde 'completed' yapar."""
        self._completed = True
        self._status = "completed"
        self._termination_signal = signal or COMPLETION_SIGNAL
        self._completed_reason = reason
        self._updated_at = time.time()

    def _mark_failed(self, reason: str) -> None:
        """Düzeltme denemeleri tükendiğinde akışı 'failed' yapar."""
        self._completed = True
        self._status = "failed"
        self._termination_signal = None
        self._completed_reason = reason
        self._updated_at = time.time()

    def _check_signal(self, text: str) -> Optional[str]:
        """Verilen metinde TASK_COMPLETE sinyali var mı diye bakar."""
        match = re.search(r"\bTASK_COMPLETE\b", text, flags=re.IGNORECASE)
        return COMPLETION_SIGNAL if match else None

    # -------------------------------------------------------------
    # 3) HANDOFF & DYNAMIC PROMPTING (Gemini entegrasyonu)
    # -------------------------------------------------------------

    def generate_next_step_prompt(
        self,
        user_goal: Optional[str] = None,
        last_execution_output: Optional[str] = None,
        success: Optional[bool] = None,
    ) -> StepResult:
        """Akışın bir sonraki kodlama adımını üretir.

        Davranış (AutoGen'deki Terminasyon + Handoff mantığı):
          (a) İlk çağrı:  kullanıcı isteğini analiz edip İLK ADIM promptunu üretir.
          (b) Sonraki:    bir önceki ajanın kod/test çıktısını alır.
          (c) Test BAŞARISIZ:  sadece hatayı düzeltmeye odaklanan FIX promptu üretir.
          (d) Test BAŞARILI:   bir sonraki mantıksal adım için NEXT promptu üretir.
              Gemini, görevin tamamlandığını düşünürse "TASK_COMPLETE" sinyali verir
              ve akış is_completed() ile sonlanır.

        Args:
            user_goal: Hedef. İlk çağrıda verilirse yapıcıdakini geçersiz kılar.
            last_execution_output: Bir önceki ajanın terminal/test çıktısı.
            success: Test başarılı mı? None ise çıktıdan otomatik tespit edilir.

        Raises:
            PausedError: Orchestrator duraklatılmışken çağrılırsa.
            CompletedError: Görev zaten tamamlanmışken çağrılırsa.
            GeminiAPIError: Gemini isteği başarısız olursa.
        """
        if self._paused:
            raise PausedError(
                "Orchestrator duraklatıldı. Yeni prompt üretimi durduruldu; "
                "devam etmek için resume() çağırın."
            )
        if self.is_completed():
            raise CompletedError(
                "Görev zaten tamamlandı. Yeni başlamak için reset() çağırın."
            )

        goal = (user_goal or self._user_goal).strip()
        output = (last_execution_output or "").strip()
        self._last_output = output
        self._last_success = success

        # ---- İlk çağrı: henüz hiçbir adım promptu üretilmedi ----
        if not self._has_started:
            if output:
                # İlk çağrı olduğu halde çıktı verildi; bunu başlangıç bağlamı
                # olarak kabul etmek yerine kullanıcı hatası say. Güvenli davran.
                raise OrchestratorError(
                    "İlk generate_next_step_prompt() çağrısı çıktı alamaz; "
                    "önce ilk adım promptunu üretmelisiniz."
                )
            self._has_started = True
            self._status = "running"
            self._last_step_kind = "first"
            meta_prompt = self._compose_first_step_prompt(goal)
            response = self._call_llm(meta_prompt)
            self._last_prompt = response
            return self._finalize_step(response, kind="first", meta_prompt=meta_prompt)

        # ---- Sonraki çağrılar: önceki adımın çıktısını işle ----
        effective_success = self._resolve_success(output, success)

        # Ajan çıktısında bizzat TASK_COMPLETE sinyali varsa hemen bitir.
        signal = self._check_signal(output)
        if signal:
            self._mark_completed("Ajan çıktısında TASK_COMPLETE sinyali bulundu.", signal)
            return StepResult(
                prompt="",
                kind=self._last_step_kind or "next",
                step_index=self._step_index,
                attempt=self._attempts,
                terminal=True,
                reason=self._completed_reason,
            )

        if effective_success:
            return self._handle_step_success(goal)
        else:
            return self._handle_step_failure(goal)

    def _resolve_success(self, output: str, explicit: Optional[bool]) -> bool:
        """Başarı durumunu çözer: açık değer varsa onu, yoksa çıktıdan tahmin."""
        if explicit is not None:
            return explicit
        if not output:
            return False  # Çıktı yok -> doğrulanamıyor -> başarısız kabul et.
        return not bool(_FAILURE_PATTERNS.search(output))

    def _handle_step_success(self, goal: str) -> StepResult:
        """Önceki adım başarılı: tamamlanan adımı kaydet, sıradaki adıma geç."""
        prev_prompt = self._last_prompt
        self._steps_log.append(
            _compact_summary(prev_prompt).strip() or f"(adım {self._step_index + 1})"
        )
        self._step_index += 1
        self._attempts = 0
        self._fix_attempts = 0

        if self._step_index >= self._max_steps:
            self._mark_completed(
                f"Max adım sayısına ulaşıldı ({self._max_steps}). Akış tamamlandı."
            )
            return StepResult(
                prompt="",
                kind="next",
                step_index=self._step_index,
                attempt=0,
                terminal=True,
                reason=self._completed_reason,
            )

        self._last_step_kind = "next"
        meta_prompt = self._compose_next_step_prompt(goal)
        response = self._call_llm(meta_prompt)
        self._last_prompt = response
        return self._finalize_step(response, kind="next", meta_prompt=meta_prompt)

    def _handle_step_failure(self, goal: str) -> StepResult:
        """Önceki adım başarısız: düzeltme denemesini artır, FIX promptu üret."""
        self._fix_attempts += 1
        self._attempts += 1

        if self._fix_attempts > self._max_fix_attempts:
            self._mark_failed(
                f"Adım {self._step_index + 1} için maksimum düzeltme denemesi ({self._max_fix_attempts}) aşıldı."
            )
            return StepResult(
                prompt="",
                kind="fix",
                step_index=self._step_index,
                attempt=self._attempts,
                terminal=True,
                reason=self._completed_reason,
            )

        self._last_step_kind = "fix"
        meta_prompt = self._compose_fix_step_prompt(goal)
        response = self._call_llm(meta_prompt)
        self._last_prompt = response
        return self._finalize_step(response, kind="fix", meta_prompt=meta_prompt)

    def _finalize_step(
        self, response: str, kind: str, meta_prompt: str
    ) -> StepResult:
        """Üretilen yanıtı kontrol edip StepResult'a dönüştürür.

        Gemini yanıtında TASK_COMPLETE varsa akış sonlandırılır.
        """
        signal = self._check_signal(response)
        if signal:
            self._mark_completed(f"Gemini {signal} sinyali verdi (adım {self._step_index}).", signal)
            return StepResult(
                prompt=response,
                kind=kind,
                step_index=self._step_index,
                attempt=self._attempts,
                terminal=True,
                reason=self._completed_reason,
            )
        return StepResult(
            prompt=response,
            kind=kind,
            step_index=self._step_index,
            attempt=self._attempts,
            terminal=False,
            reason=None,
        )

    # ----- Prompt kompozisyonları (Gemini'ye gönderilen meta talimatlar) -----

    def _compose_first_step_prompt(self, goal: str) -> str:
        """(a) İlk adım: hedefi analiz et, en küçük mantıksal ilk adımı iste."""
        self._append_history("user", f"Hedef: {goal}\nBu akışın ilk çağrısı.")
        return (
            "HEDEF (kullanıcının isteği): {goal}\n\n"
            "Bu akışın en başındayız. Hedefi analiz et ve kodlama ajanının "
            "uygulayacağı İLK ADIM için talimat üret. İlk adım kendi başına "
            "uygulanıp doğrulanabilen en küçük yararlı parça olsun (ör. iskelet, "
            "UI, arka uç mantığı vb.). Sadece talimatı yaz; başka yorum ekleme."
        ).format(goal=goal)

    def _compose_next_step_prompt(self, goal: str) -> str:
        """(d) Başarılı adımdan sonraki mantıksal adımı iste."""
        context = "\n".join(f"- {item}" for item in self._steps_log[-10:])
        self._append_history(
            "user",
            "Önceki adım tamamlandı. Özet: {ctx}\nSon çıktı:\n{out}".format(
                ctx=context, out=self._compact_last_output()
            ),
        )
        return (
            "HEDEF: {goal}\n\n"
            "Şu ana kadar başarıyla tamamlanan adımlar:\n{ctx}\n\n"
            "Son çalıştırılan adımın çıktısı:\n{out}\n\n"
            "Bundan bir sonraki mantıksal kodlama adımının talimatını üret. "
            "Önceki adımların üzerine inşa et, küçük ve somut olsun. "
            "Başka mantıksal adım kalmadıysa ve hedef tamamen karşılanıyorsa "
            "kelimesi kelimesine: TASK_COMPLETE yaz (kısa bir özet ekleyebilirsin) ve "
            "başka bir şey üretme."
        ).format(goal=goal, ctx=context, out=self._compact_last_output())

    def _compose_fix_step_prompt(self, goal: str) -> str:
        """(c) Başarısız adıma SADECE hatayı düzeltmeye odaklı talimat üret."""
        self._append_history(
            "user",
            "Önceki adım BAŞARISIZ oldu. Hataya ait terminal/test çıktısı:\n{out}".format(
                out=self._compact_last_output()
            ),
        )
        return (
            "HEDEF: {goal}\n\n"
            "Aşağıdaki kodlama adımı uygulandı:\n{step}\n\n"
            "Test/terminal çıktısında HATA üretildi:\n{out}\n\n"
            "SADECE yukarıdaki hatayı düzeltmeye odaklanan bir DÜZELTME talimatı üret. "
            "Kapsamı genişletme, başka bölümleri yeniden yazma, sadece bu hata. "
            "Sadece talimatı yaz."
        ).format(
            goal=goal,
            step=_compact_summary(self._last_prompt),
            out=self._compact_last_output(),
        )

    def _compact_last_output(self) -> str:
        """Son çıktıyı bağlam penceresine sığacak şekilde küçültür."""
        return _compact_summary(self._last_output, limit=2000)

    def _append_history(self, role: str, content: str) -> None:
        self._message_history.append({"role": role, "content": content})
        if len(self._message_history) > self._history_window * 2:
            del self._message_history[: len(self._message_history) - self._history_window * 2]

    # ----- Gemini API erişimi (saf HTTP POST, REST generateContent) -----

    def _system_prompt(self) -> str:
        return (
            "Sen 'Agent Solis' adlı otonom kodlama sisteminin akış yöneticisi / "
            "orkestratörüsün. Yüksek seviyeli bir yazılım hedefi alır ve ayrı bir "
            "kodlama ajanının çalıştıracağı bir SONRAKİ kodlama adımının talimatını "
            "üretirsin. Kurallar:\n"
            "- Adımları küçük, somut, sıralı ve bir öncekine bağlı tut.\n"
            "- Sen kendin kod yazma; sadece kodlama ajanı için talimat bestele.\n"
            "- Tüm hedef tamamen karşılanınca kelimesi kelimesine 'TASK_COMPLETE' ile "
            "yanıtla (kısa bir özet ekleyebilirsin). Daha fazla adım üretme.\n"
            "- Hedef gerçekten bitmeden TASK_COMPLETE kullanma."
        )

    def _call_llm(self, user_message: str) -> str:
        """Gemini'ye tek turluk istek gönderip metin yanıtını döndürür."""
        conversation = list(self._message_history[-self._history_window:])
        response = self._post_generate_content(conversation, user_message)
        text = _extract_output_text(response)
        if not text:
            raise GeminiAPIError("Gemini boş yanıt döndürdü.")
        return text

    def _build_gemini_contents(
        self, conversation: Sequence[dict[str, str]], user_message: str
    ) -> list[dict[str, Any]]:
        """Sohbet geçmişini Gemini contents formatına çevirir.

        `system` rolü kaldırılır (systemInstruction olarak ayrıca gönderilir);
        `assistant` -> `model`'e, bilinmeyen roller `user`'a çevrilir. Son mesaj
        olarak güncel kullanıcı isteği eklenir.
        """
        contents: list[dict[str, Any]] = []
        for message in conversation:
            role = message.get("role", "user")
            text = message.get("content", "") or ""
            if role == "system":
                continue
            if role == "assistant":
                role = "model"
            if role not in ("user", "model"):
                role = "user"
            contents.append({"role": role, "parts": [{"text": text}]})
        contents.append({"role": "user", "parts": [{"text": user_message}]})
        return contents

    def _post_generate_content(
        self, conversation: Sequence[dict[str, str]], user_message: str
    ) -> dict[str, Any]:
        """Google Gemini generateContent REST endpoint'ine HTTP POST yapar.

        API anahtarı URL query parametresi (`?key=...`) ile gönderilir (Google
        AI Studio anahtarları için desteklenen yöntem); gövdede asla anahtar yok.
        """
        body = {
            "contents": self._build_gemini_contents(
                conversation[-self._history_window:], user_message
            ),
            "systemInstruction": {"parts": [{"text": self._system_prompt()}]},
            "generationConfig": {"temperature": self._temperature},
        }
        payload = json.dumps(body).encode("utf-8")
        url = f"{GEMINI_ENDPOINT}/{self._model}:generateContent?key={self._api_key}"
        request = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )

        last_error: Exception = GeminiAPIError("Bilinmeyen Gemini hatası.")
        for attempt in range(1, self._retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if "candidates" not in parsed:
                    raise GeminiAPIError("Gemini yanıtında 'candidates' bulunamadı.")
                return parsed
            except urllib.error.HTTPError as exc:
                detail = _read_http_error_body(exc)
                last_error = GeminiAPIError(friendly_http_error(exc.code, detail), code=exc.code)
                if exc.code in (429,) or exc.code >= 500:
                    if attempt < self._retries:
                        time.sleep(self._backoff * attempt)
                        continue
                raise last_error
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = GeminiAPIError(f"Gemini'ye ulaşılamadı: {exc}")
                if attempt < self._retries:
                    time.sleep(self._backoff * attempt)
                    continue
                raise last_error

        raise last_error

    # ----- Uçtan uca kolaylık döngüsü -----

    def run(
        self,
        executor: Callable[[str], ExecutionResult],
        *,
        stop_after: Optional[int] = None,
    ) -> list[StepResult]:
        """Akışı kendisi ilerletir (denetimli döngü).

        Executor, üretilen promptu çalıştırıp ExecutionResult döndüren ajan
        fonksiyonudur. Orch orchestrator, her prompttan sonra executor'ı çağırır,
        sonucu işler ve is_completed() olana kadar (ya da stop_after adıma kadar)
        devam eder. Tüm StepResult'ları sırayla döndürür.

        Örnek:
            sonuclar = orch.run(lambda prompt: ExecutionResult(
                output=my_agent(prompt), success=check(prompt)
            ))
        """
        results: list[StepResult] = []
        last_output: Optional[str] = None
        last_success: Optional[bool] = None

        while not self.is_completed():
            if stop_after is not None and len(results) >= stop_after:
                break
            step = self.generate_next_step_prompt(
                last_execution_output=last_output,
                success=last_success,
            )
            results.append(step)
            if step.terminal:
                break
            executed = executor(step.prompt)
            last_output = executed.output
            last_success = executed.success
            if executed.terminated:
                self._mark_completed(
                    "Executer ajan TASK_COMPLETE sinyali üretti.",
                    COMPLETION_SIGNAL,
                )
                break
        return results


# ---------------------------------------------------------------------------
# Yardımcılar (modül seviyesi)
# ---------------------------------------------------------------------------

def _extract_output_text(response: dict[str, Any]) -> str:
    """Gemini candidates[0].content.parts[*].text alanını güvenle çıkarır."""
    try:
        parts = response["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts if isinstance(p, dict))
    except (KeyError, IndexError, TypeError):
        return ""


def _read_http_error_body(exc: urllib.error.HTTPError) -> str:
    """HTTP hata yanıtının gövdesinden bilgi okumaya çalışır."""
    try:
        raw = exc.read().decode("utf-8", errors="replace")
        parsed = json.loads(raw)
        if isinstance(parsed, dict):
            error = parsed.get("error")
            if isinstance(error, dict):
                return str(error.get("message", raw))
            return str(error or raw)
        return raw
    except Exception:
        return ""


def friendly_http_error(code: int, detail: str = "") -> str:
    """HTTP durum kodunu kullanıcı dostu bir mesaja çevirir."""
    prefix = f" (API detayı: {detail})" if detail.strip() else ""
    if code == 400:
        if "API_KEY_INVALID" in detail:
            return "Gemini API anahtarı geçersiz." + prefix
        return "Gemini isteği reddetti (400). Mesaj veya model yapılandırması geçersiz olabilir." + prefix
    if code in (401, 403):
        return "Gemini kimlik doğrulaması başarısız. API anahtarını kontrol et." + prefix
    if code == 404:
        return f"Gemini modeli bulunamadı ({code})." + prefix
    if code == 429:
        return "Gemini hız limiti aşıldı; bir dakika bekleyip tekrar deneyin." + prefix
    return f"Gemini API isteği başarısız oldu (HTTP {code})." + prefix


def _compact_summary(text: str, limit: int = 500) -> str:
    """Uzun metni limit karakterde keserek özet bağlama çevirir."""
    text = (text or "").strip().replace("\r\n", "\n")
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + " ...[kesildi]"


# ---------------------------------------------------------------------------
# Alıştırma / demo bloğu: GEMINI_API_KEY ortam değişkeni ile test edilebilir.
# ---------------------------------------------------------------------------

def _offline_demo() -> None:
    """GEMINI_API_KEY gerektirmeyen durum-çekirdeği (state machine) testleri."""
    orch = Orchestrator(api_key="test-key", user_goal="Demo görev")

    # save_state -> JSON -> load_state yuvarlak yol (round-trip) testi.
    state = orch.save_state()
    assert state["user_goal"] == "Demo görev"
    orch._step_index = 7  # noqa: SLF001 - ilerleme simülasyonu
    orch.pause()
    orch.load_state(state)
    assert orch.step_index == 0, "load_state durumu geri yüklemeli"
    orch.resume()

    # TASK_COMPLETE sinyal tespiti.
    assert orch._check_signal("done TASK_COMPLETE özet") == COMPLETION_SIGNAL
    assert orch._check_signal("continuing...") is None

    # Başarı algılama (autodetect).
    assert orch._resolve_success("All tests passed.", None) is True
    assert orch._resolve_success("Traceback ...", None) is False
    print("[OK] Offline durum-çekirdeği testleri geçti.")


def _online_demo(api_key: str) -> None:
    """Gemini API anahtarı ile gerçek uçtan uca mini akış (2 adım)."""
    goal = "Şık, geçmişi tutan bir web hesap makinesi yap"
    orch = Orchestrator(api_key=api_key, user_goal=goal)

    print("=" * 70)
    print("HEDEF:", goal)
    print("=" * 70)

    # (a) İlk adım promptu.
    step = orch.generate_next_step_prompt()
    print("\n[Adım 1 / ilk]  ->", step.prompt[:200], "...")
    assert not step.terminal

    # Simüle ajan: promptu "çalıştırdık", başarılı çıktı ürettik.
    sim_output = "Build OK, sayfa açılıyor, hesap makinesi hesaplama testleri geçti."
    step = orch.generate_next_step_prompt(last_execution_output=sim_output, success=True)
    print("\n[Adım 2 / sonraki]", "-> (TASK_COMPLETE)" if step.terminal else ("-> " + step.prompt[:200] + "..."))

    # (b) save_state -> JSON round-trip, devam akışı per çalışma arası kalıcılık.
    state_json = json.dumps(orch.save_state())
    orch2 = Orchestrator(api_key=api_key, user_goal=goal)
    orch2.load_state(json.loads(state_json))
    print("\nDurum yuvarlak yolu (save_state/load_state):")

    # is_completed() kontrolü.
    print("is_completed() =", orch.is_completed())

    print("\n[DURUM]", json.dumps(orch.save_state(), ensure_ascii=False, indent=2))

    # Duraklatma davranışı testi.
    orch.pause()
    try:
        orch.generate_next_step_prompt()
        print("\n[UYARI] Duraklatılmışken prompt üretildi! (beklenmeyen)")
    except PausedError:
        print("\nPause testi OK: duraklatılmışken PausedError fırlatıldı.")
    orch.resume()


def _main() -> None:
    api_key = (
        os.environ.get("GEMINI_API_KEY")
        or os.environ.get("AGENTSPACE_GEMINI_API_KEY")
        or ""
    ).strip()

    if not api_key:
        print(
            "GEMINI_API_KEY ortam değişkeni yok.\n"
            "Sadece çevrimdışı (offline) durum-çekirdeği testleri çalıştırılacak.\n"
            "Gerçek Gemini akışı için:  set GEMINI_API_KEY=<anahtar>  &&  python orchestrator.py\n"
        )
        _offline_demo()
        return

    _offline_demo()
    print()
    _online_demo(api_key)


if __name__ == "__main__":
    _main()
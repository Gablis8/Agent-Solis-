"""
agent_prompt_service.py — Agent Solis otomatik kodlama-prompt servisi.

Akis:
    kullanici (chat)  ->  Gemini (kontrat talimati ile)  ->  kodlama promptu
                     ->  [AGENT_SOLIS_PROMPT]...[/AGENT_SOLIS_PROMPT]  icinde doner
                     ->  prompt_detector.extract_agent_prompt() ayiklar
                     ->  OpenCode'a otomatik gonderilir (bridge)
                     ->  sonuc terminalden alinir
                     ->  Gemini'ye "devam/sonraki adim" olarak beslenir
                     ->  TASK_COMPLETE olana kadar tekrar.

SIradan mesajlar (selamlasma vb.) etiket uretmez -> asla OpenCode'a gitmez.
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from backend import config_manager
from backend.gemini_client import generate_chat_response as _gemini_chat
from backend.prompt_detector import (
    AGENT_TASK_MARKER,
    extract_agent_prompt,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Sabitler
# ---------------------------------------------------------------------------

DEFAULT_MODEL = None  # None -> config_manager.get_model() kullanilir.

# Tek dongude en fazla (uret + gonder + sonuc-dinle) tur sayisi.
DEFAULT_MAX_ROUNDS = 30

# Orchestrator'a/sonraki tura gonderilen cikti kirpma boyutu (token tasarrufu).
_CONTEXT_OUTPUT_LIMIT = 4000

CONTRACT_INSTRUCTION = (
    "Sen Agent Solis'in akis planlayicisisin: kullanici bir yazilim isi soyler, "
    "sen o isi yurutecek kodlama ajanina (OpenCode) verilecek teknik, dogrudan "
    "calistirilabilir bir prompt uretirsin.\n"
    "KURALLAR:\n"
    "1) Bir kodlama promptu uretirsen onu TAMAMIYLA [AGENT_SOLIS_PROMPT] ve "
    "[/AGENT_SOLIS_PROMPT] etiketlerinin ARASINA yaz. Etiketlerden once veya sonra "
    "kisa bir aciklama yazabilirsin (ornegin: 'Iste istedigin prompt:').\n"
    "2) Kullanici siradan bir sohbet mesaji (selam, soru, tesekkur) yazarsa normal "
    "cevap ver ve ETIKET KULLANMA.\n"
    "3) Prompt yapilandirilmis olsun: ROLE, CONTEXT, OBJECTIVE, IMPLEMENTATION, "
    "TESTING ve ACCEPTANCE CRITERIA gibi basliklar kullan.\n"
    "4) Buyuk islerde tek oturumda bitebilecek kucuk, siral cadimlar halinde prompt "
    "uretmeye calis; kapsami tek adimda asiri sisirme.\n"
    "5) 'TASK_COMPLETE' yazma ve bu metni tagged prompt disinda kullanma; gorev "
    "bitis bilgisi devam turunda verilecek ciktiya gore degerlendirilir."
)

_CONTINUE_INSTRUCTION = (
    "Bir kodlama ajan (OpenCode) bir onceki adimi tamamladi. Terminal/test ciktisi:\n"
    "----\n{output}\n----\n\n"
    "Bu sonuca gore karar ver:\n"
    "- Gorev tamamen tamamlandiysa sadece: TASK_COMPLETE yaz; [AGENT_SOLIS_PROMPT] "
    "etiketi KULLANMA.\n"
    "- Tamamlanmadiysa bir SONRAKI adimin calistirilabilir promptunu "
    "[AGENT_SOLIS_PROMPT] ... [/AGENT_SOLIS_PROMPT] etiketleri arasinda uret "
    "(kural 1'deki yapiyi koru)."
)


# ---------------------------------------------------------------------------
# Oturum
# ---------------------------------------------------------------------------


class CodingPromptSession:
    """Konusma gecmisini tutar ve Gemini'den (kontratli) kodlama promptu alir.

    backend_call parametresi inject edilebilir; boylece API gerektirmeden
    test edilebilir (offline demo).
    """

    def __init__(
        self,
        model: Optional[str] = None,
        backend_call: Optional[Callable[[list, Optional[str]], dict]] = None,
        history_window: int = 12,
    ) -> None:
        self._model = model if model else config_manager.get_model()
        self._backend_call = backend_call or _gemini_chat
        self._window = history_window
        self._history: list[dict[str, str]] = []
        self._stop = False

    # ---- Kontrol ----

    def stop(self) -> None:
        """Aktif otonom donguyu bir sonraki tur sinirinda durdurmayi ister."""
        self._stop = True

    def reset(self) -> None:
        self._history.clear()
        self._stop = False

    def get_history(self) -> list[dict[str, str]]:
        """UI/debug icin salt-okunur kopya."""
        return list(self._history)

    # ---- Uretim ----

    def generate(self, user_text: str) -> dict[str, Any]:
        """Kullanici metnini kontrat talimati + gecmis ile Gemini'ye gonderir.

        Returns: {"success", "text"} / {"success", "error"} (gemini_client formati).
        """
        user_text = (user_text or "").strip()
        if not user_text:
            return {"success": False, "error": "Gorev metni bos olamaz."}

        messages = [{"role": "user", "content": CONTRACT_INSTRUCTION}]
        messages.extend(self._history[-self._window * 2:])
        messages.append({"role": "user", "content": user_text})

        result = self._backend_call(messages, model=self._model)
        if result.get("success"):
            text = (result.get("text") or "").strip()
            self._history.append({"role": "user", "content": user_text})
            self._history.append({"role": "assistant", "content": text})
            # Bellek siniri: gecmisi cogaltmadan kirp.
            if len(self._history) > self._window * 4:
                del self._history[: len(self._history) - self._window * 4]
        return result

    # ---- Otonom dongu ----

    def run_autonomous(
        self,
        user_task: str,
        oc: Any,
        auto_forward: bool = True,
        max_rounds: int = DEFAULT_MAX_ROUNDS,
        result_timeout: Optional[float] = None,
        on_event: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> list[dict[str, Any]]:
        """Faz 1 + Faz 2 dongusu bir arada.

        Kullanicinin ilk isteginden baslar; her turda:
          1) Gemini'den kodlama promptu alinir (kontratli),
          2) Agent prompt var mi? Yoksa -> siradan mesaj, dongu biter.
          3) auto_forward ise prompt OpenCode'a gonderilir (oc.send),
          4) oc.await_result(timeout) ile OpenCode ciktisi dinlenir,
          5) Cikti Gemini'ye "devam" olarak beslenir (CONTINUE_INSTRUCTION),
          6) TASK_COMPLETE / etiket yok -> biter.

        Olaylar (on_event dict'leri) sirayla toplanip donulur:
          type: "reply" | "prompt" | "sent" | "result" | "skipped"
                | "done" | "error" | "stopped"
        """
        events: list[dict[str, Any]] = []

        def emit(event: dict[str, Any]) -> None:
            events.append(event)
            if on_event is not None:
                try:
                    on_event(event)
                except Exception:  # noqa: BLE001
                    logger.debug("on_event callback hatasi", exc_info=True)

        user_task = (user_task or "").strip()
        if not user_task:
            emit({"type": "error", "message": "Gorev metni bos olamaz."})
            return events

        first = self.generate(user_task)
        if not first.get("success"):
            emit({"type": "error", "message": first.get("error", "AI istegi basarisiz.")})
            return events
        reply = first["text"]
        emit({"type": "reply", "reply": reply})

        round_no = 0
        while round_no < max_rounds:
            round_no += 1
            prompt = extract_agent_prompt(reply)
            if prompt is None:
                # TASK_COMPLETE ya da siradan sohbet mesaji -> dongu bitti.
                emit({"type": "done", "reply": reply, "rounds": round_no - 1})
                break
            emit({"type": "prompt", "prompt": prompt, "reply": reply, "round": round_no})

            if not auto_forward:
                emit({"type": "skipped", "prompt": prompt, "round": round_no})
                break

            if self._stop:
                emit({"type": "stopped", "round": round_no})
                break

            from backend.prompt_detector import build_output_contract

            oc.send(build_output_contract(prompt))
            emit({"type": "sent", "round": round_no})

            snapshot = oc.await_result(timeout=result_timeout)
            emit(
                {
                    "type": "result",
                    "round": round_no,
                    "output": snapshot.output,
                    "marker_seen": snapshot.marker_seen,
                    "timed_out": snapshot.timed_out,
                }
            )

            continuation = self._continue_task_text(snapshot.output)
            next_result = self.generate(continuation)
            if not next_result.get("success"):
                emit({"type": "error", "message": next_result.get("error", "Devam istegi basarisiz.")})
                break
            reply = next_result["text"]
            emit({"type": "reply", "reply": reply, "round": round_no})

            # AI TASK_COMPLETE bildirdi ve artira prompt etiketi yok mu?
            if extract_agent_prompt(reply) is None and "TASK_COMPLETE" in reply.upper():
                emit({"type": "done", "reply": reply, "rounds": round_no})
                break
        else:
            emit({"type": "done", "reply": reply, "rounds": max_rounds,
                  "note": "Maksimum tur sinirina ulasildi."})

        # Sonraki akislar icin stop bayragini temizle.
        self._stop = False
        return events

    def _continue_task_text(self, output: str) -> str:
        output = (output or "").strip()
        if len(output) > _CONTEXT_OUTPUT_LIMIT:
            output = "[...onceki kismi atlandi...]\n" + output[-_CONTEXT_OUTPUT_LIMIT:]
        return _CONTINUE_INSTRUCTION.format(output=output or "(bos cikti)")


# ---------------------------------------------------------------------------
# Offline uctan uca demo: API / Gemini gerektirmez.
#      python -m backend.agent_prompt_service
# ---------------------------------------------------------------------------


def _run_offline_demo() -> None:
    """Fake Gemini + fake OpenCode ile Faz 2 dongusunu dogrular."""
    import threading
    import time

    from backend.bridge_listener import OpenCodeBridge

    print("=" * 72)
    print("agent_prompt_service — OFFLINE OTONOM DONGU DEMO")
    print("=" * 72)

    # ---- Fake Gemini: kontrat sartlarina uyan deterministik yanitlar ----
    class FakeAI:
        def __init__(self):
            self.calls = 0

        def __call__(self, messages, model=None):
            self.calls += 1
            last = messages[-1]["content"]
            if self.calls == 1:
                return {
                    "success": True,
                    "text": (
                        "Iste istedigin prompt:\n"
                        "[AGENT_SOLIS_PROMPT]\n"
                        "ROLE\nYou are a senior web engineer.\n"
                        "OBJECTIVE\nBuild a stylish web calculator that keeps history.\n"
                        "IMPLEMENTATION\nCreate index.html/app.js/style.css in the project folder.\n"
                        "TESTING\nRun the app and verify addition works.\n"
                        "[/AGENT_SOLIS_PROMPT]\nIyi calismalar!"
                    ),
                }
            # Devam turlari: cikti hataliysa fix, degilse TASK_COMPLETE.
            # (Not: "TypeError" gibi kelimelerdeki "error" alt-dizesi yanlis
            # tetiklenme yapmamasi icin spesifik isaret kullaniliyor.)
            if "BASARISIZ" in last:
                return {
                    "success": True,
                    "text": (
                        "[AGENT_SOLIS_PROMPT]\n"
                        "FIX: only fix the TypeError in the previous output; "
                        "do not change other features.\n"
                        "[/AGENT_SOLIS_PROMPT]"
                    ),
                }
            return {"success": True, "text": "TASK_COMPLETE gorev basariyla tamamlandi."}

    fake_ai = FakeAI()

    # ---- Fake OpenCode kanali: send() cagrilinca sonucu + marker'i "yazar" ----
    send_count: dict[str, int] = {"n": 0}
    bridge_log: list[str] = []

    def fake_writer(text: str) -> None:
        count = send_count["n"]
        send_count["n"] += 1
        echo = text

        def emit():
            time.sleep(0.03)
            # bracketed-paste acilip prompt ekrana yaziliyor (echo).
            bridge.feed_incoming(1, "\x1b[?2004h" + echo + "\x1b[?2004l\r\n")
            time.sleep(0.05)
            if count == 0:
                bridge.feed_incoming(
                    1,
                    "calculator kodu yazildi.\r\ntest BASARISIZ: TypeError\r\nAGENT_TASK_DONE\r\n",
                )
            else:
                bridge.feed_incoming(
                    1,
                    "duzeltme uygulandi, hesap makinesi acildi.\r\ntestler GECTI\r\nAGENT_TASK_DONE\r\n",
                )

        threading.Thread(target=emit, daemon=True).start()

    bridge = OpenCodeBridge(writer=fake_writer)
    session = CodingPromptSession(model="fake-model", backend_call=fake_ai)

    events = session.run_autonomous(
        "bana hesap makinesi yapma promtu ver",
        oc=bridge,
        auto_forward=True,
        on_event=lambda evt: bridge_log.append(evt.get("type", "?")),
    )

    types = [e.get("type") for e in events]
    print("\nOlay akisi:", " -> ".join(types))

    ok = (
        "sent" in types
        and types.count("result") == 2
        and types.count("sent") == 2
        and types[-1] == "done"
        and any("TASK_COMPLETE" in e.get("reply", "") for e in events if e.get("type") == "done")
    )
    result_rounds = [e for e in events if e.get("type") == "result"]
    if ok:
        print("  tur1 (hesap makinesi)  -> BASARISIZ cikti yakalandi, fix promptu istendi")
        print("  tur2 (fix)             -> basarili cikti, TASK_COMPLETE")
        print("\n[RESULT] OK — otomatik dongu (Faz 1 + Faz 2) calisiyor.")
        print("Kontrol: selam olsaydi hicbir sey gonderilmezdi (kontrat garantisi).")
    else:
        print("\n[RESULT] FAIL", events)
        raise SystemExit(1)


def _run_live_check(api_key: str) -> None:
    """Google Gemini API anahtari / kayitli anahtar ile gercek Gemini'den kontratli prompt dogrular."""
    import json

    from backend import config_manager
    from backend.gemini_client import generate_chat_response
    from backend.prompt_detector import has_agent_prompt

    config_manager.save_api_key(api_key)  # provider=gemini ayarlar
    session = CodingPromptSession()
    result = session.generate("bana bir hesap makinesi yapma promtu ver")
    if not result.get("success"):
        print("[LIVE] FAIL —", result.get("error"))
        return False
    text = result["text"]
    print("\n[LIVE] AI yaniti (ilk 300 karakter):")
    print(text[:300])
    print("\n[LIVE] Etiketli prompt varligi:", has_agent_prompt(text))
    ok = has_agent_prompt(text)
    print("[LIVE]", "OK — gercek Gemini kontratli prompt uretti." if ok else "FAIL")
    return ok


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    _run_offline_demo()
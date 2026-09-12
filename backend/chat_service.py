"""
chat_service.py — AgentSpace'in Orta Panel (Chat) sohbet servisi.

Bu modül, Groq (veya sağlayıcıya göre Gemini) ile haberleşen oturum bazlı
(in-memory) sohbeti yönetir. AgentSpace'in mimarisinde Groq yüksek seviyeli
hedefi analiz edip alt görev promptları üreten ORCHESTRATOR'dur; burada üretilen
tekli `[AGENTSPACE_PROMPT] ... [/AGENTSPACE_PROMPT]` bloğu desktop/bridge.py
tarafından sol paneldeki OpenCode penceresine otomatik aktarılır.

Hafıza (SESSION-ONLY MEMORY):
    - Hafıza ASLA diske yazılmaz (JSON/SQLite yok). Uygulama kapanınca sıfırlanır.
    - Sliding context iki katmandan oluşur:
        1) ÇAPA (ANCHOR): Sistem talimatı + kullanıcının ana hedefi. Her istekte
           sabit olarak gönderilir, asla bellekten düşürülmez.
        2) KAYAR PENCERE (RECENT): kullanıcının son mesajları + en fazla son 3-4
           adımın sonuçları. Eski ara mesajlar bellekten düşürülerek Groq'un
           bağlam sınırı korunur.

TEK PROMPT / İNSAN OLAYI (bkz. SYSTEM_PROMPT): Groq bir seferde yalnızca sıradaki
alt görevin promptunu üretir; kullanıcı açıkça "devam et" / "BEĞENDİM" demeden
ikinci bir prompt üretmez.
"""

import re
import threading
from collections import deque
from typing import Optional

from backend.gemini_client import generate_chat_response

# ---------------------------------------------------------------------------
# Sabitler / kontrat
# ---------------------------------------------------------------------------

# Kayar pencerede tutulan son mesaj sayısı (yaklaşık son 4 tur).
_HISTORY_WINDOW = 8

# Bellekten düşürülmeyen en fazla "adım sonucu" sayısı (son 3-4 adım).
_STEP_RESULT_WINDOW = 4

# Tek bir adım sonucunun bağlama giren azami uzunluğu (token tasarrufu).
_STEP_RESULT_LIMIT = 1500

_STEP_RESULT_PREFIX = "[ADIM SONUCU]"
_ANCHOR_HEADER = "ANA HEDEF"

# "Devam / onay" ifadeleri: bunlar ana hedefi DEĞİŞTİRMEZ, sadece Groq'a sıradaki
# alt görevi üretmesi için sinyal verir. Belirleme Türkçe/İngilizce başlangıç
# anahtar sözcüklerine göre yapılır (küçük-büyük harf duyarsız).
_CONTINUATION_PHRASES = (
    "devam",
    "devam et",
    "sıradaki",
    "sıradaki prompt",
    "sıradaki promptu",
    "sıradaki adım",
    "sıradaki alt görev",
    "sonraki",
    "sonrakini",
    "ilerle",
    "beğendim",
    "beğenmedim",
    "continue",
    "go on",
    "next",
    "next step",
    "next prompt",
    "proceed",
    "approved",
    "accept",
    "more",
)


def _is_continuation_command(text: str) -> bool:
    """'devam et', 'BEĞENDİM' vb. komutları yeni hedef olmasından ayırır."""
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-zçğıöşü0-9 ]", "", s)
    if not s:
        return False
    for phrase in _CONTINUATION_PHRASES:
        if s == phrase or s.startswith(phrase + " "):
            return True
    return False


# ---------------------------------------------------------------------------
# Groq System Prompt (orchestrator kuralları)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "Sen AgentSpace'in akış planlayıcısısın (Groq Orchestrator). Kullanıcı bir "
    "yazılım işi söyler; sen o işi yürütecek kodlama ajanına (OpenCode) verilecek "
    "tekil, teknik ve doğrudan çalıştırılabilir bir prompt üretirsin. Kendin kod "
    "yazmazsın; sadece OpenCode için talimat bestelersin.\n"
    "\n"
    "ÇALIŞMA KURALLARI:\n"
    "1) BÜYÜK İŞLERİ 3 FAZDA PLANLA (zihninde, sırayla):\n"
    "   FAZ 1: UI / Arayüz Yapısı ve Görsel Bileşenler\n"
    "   FAZ 2: Teknik Alt Yapı, Veri Tabanı ve Çekirdek Mantık (Core Backend)\n"
    "   FAZ 3: İnce Ayarlar, Hata Kontrolleri ve Son Eklemeler\n"
    "   Planlamayı zihninde yap; planın TAMAMINI kullanıcıya ve OpenCode'a asla "
    "tek mesajda dökme.\n"
    "2) TEK PROMPT KURALI: Sadece o an sıradaki İLK alt görevi "
    "[AGENTSPACE_PROMPT] ... [/AGENTSPACE_PROMPT] etiketlerinin ARASINA yaz. "
    "Etiketlerin DIŞINA yalnızca çok kısa bir açıklama yazabilirsin "
    "(örneğin: '1. Adım: Arayüz tasarlanıyor...').\n"
    "3) İNSAN OLAYI (HUMAN-IN-THE-LOOP): İlk promptu verdikten SONRA DUR. "
    "Kullanıcı açıkça 'sıradaki promptu ver' / 'devam et' komutunu yazana veya "
    "sağ paneldan 'BEĞENDİM' sinyali gelene kadar KESİNLİKLE ikinci bir "
    "[AGENTSPACE_PROMPT] üretme; sadece bekle.\n"
    "4) Sıradan sohbet mesajları (selam, soru, teşekkür) gelirse normal cevap "
    "ver, bu tür mesajlarda etiket KULLANMA.\n"
    "5) Üreteceğin prompt yapılandırılmış olsun: ROLE, CONTEXT, OBJECTIVE, "
    "IMPLEMENTATION, TESTING ve ACCEPTANCE CRITERIA gibi başlıklar kullan; "
    "adımları küçük, somut ve bir öncekine bağlı tut.\n"
    "6) Görev tamamen bittiğinde kısa bir kapanış mesajı yaz; bu mesajda etiket "
    "kullanma ve 'TASK_COMPLETE' yazma."
)


class ChatSession:
    """Oturum bazlı in-memory AI sohbeti (çapa + kayar pencere).

    Tüm durum yalnızca RAM'dedir; diske hiçbir şey yazılmaz. Kapanışta/restart'ta
    bellek tamamen sıfırlanır.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._anchor_goal = ""
        self._recent = deque(maxlen=_HISTORY_WINDOW)
        self._step_results = deque(maxlen=_STEP_RESULT_WINDOW)

    # ---- Durum ----

    def get_anchor_goal(self) -> str:
        """Mevcut çapa hedefi (devam sinyallerinin çalışıp çalışmadığına bakmak için)."""
        with self._lock:
            return self._anchor_goal

    def get_history(self):
        """UI/debug için salt-okunur kopya (çapa + adım sonuçları + kayar pencere)."""
        with self._lock:
            return [
                {"role": "user", "content": f"{_ANCHOR_HEADER}: {self._anchor_goal}"},
                *[{"role": "user", "content": f"{_STEP_RESULT_PREFIX}:\n{s}"} for s in self._step_results],
                *list(self._recent),
            ]

    def reset(self):
        """Oturum belleğini sıfırlar (yeni ana hedef için temiz başlangıç)."""
        with self._lock:
            self._anchor_goal = ""
            self._recent.clear()
            self._step_results.clear()

    # ---- Adım sonuçları (son 3-4 adımın çıktıları) ----

    def record_step_result(self, result_text: str) -> None:
        """OpenCode'un tamamladığı bir adımın çıktısını kayar pencereye ekler.

        En fazla `_STEP_RESULT_WINDOW` sonuç tutulur; eski sonuçlar düşürülür.
        """
        compacted = (result_text or "").strip() or "(boş çıktı)"
        if len(compacted) > _STEP_RESULT_LIMIT:
            compacted = "[...önceki kısmı atlandı...]\n" + compacted[-_STEP_RESULT_LIMIT:]
        with self._lock:
            self._step_results.append(compacted)

    # ---- Mesaj gönderme ----

    def send_message(self, text):
        """Kullanıcı mesajını (çapa + kayar pencere + yeni mesaj) Groq'a gönderir.

        Yeni bir hedef (devam komutu değilse) çapayı günceller; devam komutları
        çapayı korur. Başarılı model yanıtı kayar pencereye eklenir.
        """
        text = (text or "").strip()
        if not text:
            return {"success": False, "error": "Message cannot be empty."}

        is_continuation = _is_continuation_command(text)

        with self._lock:
            if not self._anchor_goal:
                self._anchor_goal = text
            elif not is_continuation:
                # Yeni ana hedef: eski adım sonuçları ve kayar pencere temizlenir.
                self._anchor_goal = text
                self._recent.clear()
                self._step_results.clear()
            self._recent.append({"role": "user", "content": text})

        result = generate_chat_response(self._build_request_messages())

        if result.get("success"):
            with self._lock:
                self._recent.append({"role": "assistant", "content": result.get("text", "")})
        return result

    def _build_request_messages(self):
        """Groq'a gönderilecek mesaj listesi: [çapa] + [adım sonuçları] + [pencere]."""
        anchor = {
            "role": "user",
            "content": (
                f"{SYSTEM_PROMPT}\n\n-----\n{_ANCHOR_HEADER}: {self._anchor_goal}\n"
                "Bu hedef bağlamdan asla çıkarılmaz; kayar pencere yalnızca son "
                "mesajları ve son adım sonuçlarını ekler."
            ),
        }
        with self._lock:
            step_blocks = [
                {"role": "user", "content": f"{_STEP_RESULT_PREFIX} {i}:\n{content}"}
                for i, content in enumerate(self._step_results, start=1)
            ]
            recent = list(self._recent)
        return [anchor, *step_blocks, *recent]


# ---------------------------------------------------------------------------
# Self-test (offline, API gerektirmez): python backend/chat_service.py
# ---------------------------------------------------------------------------

def _self_test() -> None:
    from backend.prompt_detector import AGENT_PROMPT_START, extract_agent_prompt

    failures = 0

    # 1) Devam komutu tespiti.
    cases = [
        ("devam et", True),
        ("BEĞENDİM", True),
        ("sıradaki promptu ver", True),
        ("next prompt", True),
        ("bana bir web uygulaması yap", False),
        ("hesap makinesi kodla", False),
    ]
    for text, expected in cases:
        if _is_continuation_command(text) != expected:
            failures += 1
            print(f"[cont] FAIL: {text!r} -> beklenen {expected}")

    # 2) Çapa + kayar pencere davranışı (backend çağrısı yerine RAM üzerinde test).
    s = ChatSession()
    # send eşleme: gerçek API yerine yalnızca üretilen payload'ı yakalayalım.
    sent_payloads = []

    def wrapped(text):
        # ChatSession.send_message ile aynı çapa/pencere mantığı (API'siz).
        with s._lock:
            is_cont = _is_continuation_command(text)
            if not s._anchor_goal:
                s._anchor_goal = text
            elif not is_cont:
                s._anchor_goal = text
                s._recent.clear()
                s._step_results.clear()
            s._recent.append({"role": "user", "content": text})
        payload = s._build_request_messages()
        sent_payloads.append(payload)
        return {"success": True, "text": "ANCHOR-OK"}

    s.send_message = wrapped  # type: ignore[method-assign]

    s.send_message("Şık bir web sitesi kur")  # ilk mesaj -> çapa
    assert s._anchor_goal == "Şık bir web sitesi kur"

    s.send_message("devam et")  # çapa KORUNUR
    assert s._anchor_goal == "Şık bir web sitesi kur", "devam çapayı DEĞİŞTİRMEMELİ"

    # Çapa her istekte ve başta mevcut olmalı.
    first_msg = sent_payloads[-1][0]
    if "Şık bir web sitesi kur" not in first_msg["content"] or _ANCHOR_HEADER not in first_msg["content"]:
        failures += 1
        print("[anchor] FAIL: çapa her istekte sabit taşınmalı")

    # Adım sonucu kaydı (max 4 tutulur — son 3-4 adım; 3 kayıt sonrası hepsi mevcut).
    s.record_step_result("sonuç-1")
    s.record_step_result("sonuç-2")
    s.record_step_result("sonuç-3")
    with s._lock:
        results_snapshot = list(s._step_results)
    if results_snapshot != ["sonuç-1", "sonuç-2", "sonuç-3"]:
        failures += 1
        print("[step_results] FAIL: son 4 sonuç tutulmalı")
    payload = s._build_request_messages()
    joined = "\n".join(m["content"] for m in payload)
    if "[ADIM SONUCU]" not in joined or "sonuç-3" not in joined:
        failures += 1
        print("[step_results] FAIL: adım sonuçları bağlama girmeli")

    # Kayar pencere aşınca yalnızca en eski kayıt düşer (maxlen=4, 5 kayıt -> 1 düşer).
    s.record_step_result("sonuç-4")
    s.record_step_result("sonuç-5")
    with s._lock:
        results_snapshot = list(s._step_results)
    assert len(results_snapshot) <= 4, "adım sonucu penceresi sınırlı kalmalı"
    if results_snapshot != ["sonuç-2", "sonuç-3", "sonuç-4", "sonuç-5"]:
        failures += 1
        print("[step_results] FAIL: en eski adım sonucu bellekten düşmelidir")

    # 3) Uzun sonuç kırpma + kayar pencere sınırı.
    long_result = "X" * 5000
    s.record_step_result(long_result)
    with s._lock:
        last_len = len(s._step_results[-1])
    if last_len >= 5000:
        failures += 1
        print("[trim] FAIL: uzun sonuç kırpılmalı")

    # 4) SYSTEM_PROMPT gerekli kuralları içermeli.
    for required in (
        "FAZ 1",
        "FAZ 2",
        "FAZ 3",
        "TEK PROMPT KURALI",
        "HUMAN-IN-THE-LOOP",
        AGENT_PROMPT_START,
    ):
        if required not in SYSTEM_PROMPT:
            failures += 1
            print(f"[system_prompt] FAIL: '{required}' eksik")

    if failures:
        raise SystemExit(f"chat_service self-test FAIL (hata sayısı={failures})")
    print("[OK] chat_service self-test: çapa + kayar pencere + sistem promptu geçti.")


if __name__ == "__main__":
    _self_test()
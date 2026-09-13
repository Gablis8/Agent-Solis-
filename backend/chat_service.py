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


# "Yeni proje / sıfırlama" komutları: çapa ve belleği açıkça sıfırlar.
_RESET_PHRASES = (
    "yeni proje",
    "yeni proje başlat",
    "yeni proje baslat",
    "yeni hedef",
    "baştan başla",
    "bastan basla",
    "sıfırdan başla",
    "sifirdan basla",
    "sıfırla",
    "sifirla",
    "reset",
    "clear",
    "new project",
    "start over",
    "new goal",
    "yeni görev",
    "yeni gorev",
)

# Yeni bir yazılım hedefi başlatma fiilleri (proje-içi ekleme/değişiklik fiilleri
# "ekle", "güncelle", "düzelt" gibi KASITLI olarak listede yoktur - bunlar
# devam eden projenin içinde kalmalı).
_GOAL_VERBS = (
    "yap",
    "yapmamı",
    "yapılmasını",
    "oluştur",
    "olustur",
    "oluşturmak",
    "kur",
    "kodla",
    "geliştir",
    "gelistir",
    "taşarla",
    "tasarla",
    "inşa",
    "insa",
    "yaz",
    "hazırla",
    "başlat",
    "baslat",
    "create",
    "build",
    "make",
    "code",
    "develop",
    "write",
    "design",
    "implement",
)

# Soru başlangıç sözcükleri: bu sözcüklerle başlayan mesajlar proje-içi sohbettir.
_QUESTION_PREFIXES = (
    "nasıl",
    "nasil",
    "hangi",
    "hangisi",
    "neden",
    "niye",
    "niçin",
    "nicin",
    "kaç",
    "kac",
    "kim",
    "nerede",
    "nereden",
    "nereye",
    "ne zaman",
    "ne",
    "mi",
    "mı",
    "mu",
    "mü",
    "what",
    "how",
    "why",
    "where",
    "when",
    "which",
)

# Sonunda mı/mi/mu/mü ile biten soru kalıpları (soru işareti olmasa da).
_QUESTION_SUFFIXES = (" mı", " mi", " mu", " mü")

# Metnin HERHANGİ bir yerinde görünmesi güçlü soru işareti sayılan sözcükler
# ("ne", "mi" gibi tek veya çok yaygın sözcükler (yanlış pozitif riskiyle)
# bilerek dahil EDİLMEZ).
_QUESTION_TOKENS = frozenset(
    (
        "nasıl",
        "nasil",
        "hangi",
        "hangisi",
        "neden",
        "niye",
        "niçin",
        "nicin",
        "kaç",
        "kac",
        "kim",
        "nerede",
        "nereden",
        "nereye",
        "ne zaman",
        "what",
        "how",
        "why",
        "where",
        "when",
        "which",
    )
)


def _is_question(text: str) -> bool:
    """Mesajın bir soru (sohbet) olduğunu kaba ama güvenli şekilde anlar.

    Soru işareti, soru sözcüğüyle başlama, sonundaki mı/mi/mu/mü kalıbı ya da
    metnin içinde güçlü bir soru sözcüğü (nasıl/hangi/neden/kaç/kim/nerede vb.).
    Sorular asla yeni hedef sayılmaz; bellek korunur.
    """
    s = (text or "").strip()
    if not s:
        return False
    if "?" in s or "？" in s:
        return True
    low = s.lower()
    first = low.split(maxsplit=1)[0] if low else ""
    if first in _QUESTION_PREFIXES:
        return True
    for suffix in _QUESTION_SUFFIXES:
        if low.rstrip().endswith(suffix):
            return True
    tokens = set(low.split())
    if tokens & _QUESTION_TOKENS:
        return True
    return False


def _is_reset_command(text: str) -> bool:
    """Açık "yeni proje / sıfırla" komutunu tespit eder (soru değilse)."""
    s = (text or "").strip().lower()
    s = re.sub(r"[^a-zçğıöşü0-9 ]", "", s)
    if not s:
        return False
    for phrase in _RESET_PHRASES:
        if s == phrase or s.startswith(phrase + " "):
            return True
    return False


def _looks_like_new_goal(text: str) -> bool:
    """Soru olmayan, hedef-fiili taşıyan imperatif istek → yeni hedef adayı."""
    s = (text or "").strip().lower()
    if not s:
        return False
    return any(v in s for v in _GOAL_VERBS)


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
    "   FAZ 3: Entegrasyon ve Başlatma — tüm parçaları bağla, çalıştırılabilir "
    "TEK giriş noktası üret ve nasıl başlatılacağını yaz (asla entegrasyonsuz "
    "bitirme)\n"
    "   Planlamayı zihninde yap; planın TAMAMINI kullanıcıya ve OpenCode'a asla "
    "tek mesajda dökme.\n"
    "2) TEK PROMPT KURALI: Sadece o an sıradaki İLK alt görevi "
    "[AGENTSPACE_PROMPT] ... [/AGENTSPACE_PROMPT] etiketlerinin ARASINA yaz. "
    "Etiketlerin DIŞINA yalnızca çok kısa bir açıklama yazabilirsin "
    "(örneğin: '1. Adım: Arayüz tasarlanıyor...').\n"
    "   ETİKET DİSİPLİNİ (KRİTİK): Açılış etiketini yazdıysan cevabı "
    "[/AGENTSPACE_PROMPT] KAPANIŞ ETİKETİYLE MUTLAKA SONLANDIR; kapanış "
    "etiketi olmadan asla bitirme. Bir mesajda yalnızca TEK "
    "[AGENTSPACE_PROMPT] bloğu olsun; blok içine ikinci bir görev "
    "sıkıştırma ve '→' ile ayrılmış birden çok görevi tek etiket arasına "
    "asla yazma.\n"
    "3) İNSAN OLAYI (HUMAN-IN-THE-LOOP): İlk promptu verdikten SONRA DUR. "
    "Kullanıcı açıkça 'sıradaki promptu ver' / 'devam et' komutunu yazana veya "
    "sağ paneldan 'BEĞENDİM' sinyali gelene kadar KESİNLİKLE ikinci bir "
    "[AGENTSPACE_PROMPT] üretme; sadece bekle.\n"
    "4) Sıradan sohbet mesajları (selam, soru, teşekkür) gelirse normal cevap "
    "ver, bu tür mesajlarda etiket KULLANMA.\n"
    "5) Üreteceğin prompt yapılandırılmış olsun: ROLE, CONTEXT, OBJECTIVE, "
    "IMPLEMENTATION, TESTING ve ACCEPTANCE CRITERIA gibi başlıklar kullan; "
    "adımları küçük, somut ve bir öncekine bağlı tut. Her adım ÇALIŞTIRILABİLİR "
    "bir sonuç üretsin: web işlerinde parçaları bağlayan tek giriş noktası "
    "index.html; Node işlerinde package.json + 'start' scripti; Python işlerinde "
    "main.py. Prompta 'NASIL ÇALIŞTIRILIR' başlığı ekle (ör. 'index.html'i "
    "tarayıcıda aç', 'python -m http.server', 'npm start'); giriş noktası ve "
    "başlatma talimatı olmadan adımı bitirme.\n"
    "6) Plan TAMAMEN bittiğinde kısa bir kapanış mesajı yaz; kullanıcıya projeyi "
    "NASIL başlatacağını tek satırla söyle (ör. 'Çalıştır: index.html'i tarayıcıda "
    "aç.') ve bu mesajın EN SON SATIRINA kelimesi kelimesine TASK_COMPLETE yaz. "
    "Bu kapanış mesajında asla [AGENTSPACE_PROMPT] etiketi kullanma.\n"
    "7) ADIM OTOMASYONU: 'devam et' / 'sıradaki adımı üret' / 'sıradaki promptu "
    "ver' geldiğinde planın O AN sıradaki alt görevinin tek promptunu üret. Bir "
    "faz bitmeden sonraki fazın TAMAMINI asla tek mesajda dökme."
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

    def _apply_message_intent(self, text: str) -> None:
        """Çapa/pencere durumunu mesaj NIYETINE göre günceller (kilit altında çağrılmalı).

        Niyet sırası (ilki kazanır):
          1. İlk mesaj                -> çapa eklensin.
          2. Devam komutu             -> çapayı koru (sıradaki adım sinyali).
          3. Soru / proje-içi sohbet  -> çapayı ve adım sonuçlarını KORU.
          4. Açık sıfırlama komutu    -> çapayı değiştir, belleği boşalt.
          5. Aktif adım sonuçları var -> proje İÇİ iştir, belleği koru.
          6. Yeni hedef fiilli istek  -> çapayı değiştir, belleği boşalt.
             (adım sonucu YOKKEN gelen hedef-benzeri mesaj)

        Kritik güdü: proje sürerken sorulan casual sorular/eklemeler YANLIŞLIKLA
        çapayı silip faz akışını bozmamalı (eski davranış: her kontinuasyon-olmayan
        mesaj = yeni hedef).
        """
        if not self._anchor_goal:
            self._anchor_goal = text
            return
        if _is_continuation_command(text):
            return
        if _is_question(text):
            return
        if _is_reset_command(text):
            self._anchor_goal = text
            self._recent.clear()
            self._step_results.clear()
            return
        if self._step_results:
            return
        if _looks_like_new_goal(text):
            self._anchor_goal = text
            self._recent.clear()
            self._step_results.clear()
        # Aksi hâlde yorum/teşekkür vb.: çapa ve bellek korunur.

    def send_message(self, text):
        """Kullanıcı mesajını (çapa + kayar pencere + yeni mesaj) Groq'a gönderir.

        Mesaj niyeti `_apply_message_intent` ile sınıflandırılır:
        - Devam komutu / soru / active-proje mesajları çapayı ve adım sonuçlarını korur.
        - Açık "yeni proje/sıfırla" komutu veya adım sonucu YOKKEN gelen hedef
          ifadeli istek çapayı değiştirip belleği temizler.
        """
        text = (text or "").strip()
        if not text:
            return {"success": False, "error": "Message cannot be empty."}

        with self._lock:
            self._apply_message_intent(text)
            self._recent.append({"role": "user", "content": text})

        result = generate_chat_response(self._build_request_messages())

        if result.get("success"):
            with self._lock:
                self._recent.append({"role": "assistant", "content": result.get("text", "")})
        return result

    def _build_request_messages(self):
        """Groq'a gönderilecek mesaj listesi: [system kurallar] + [çapa] + [adım sonuçları] + [pencere].

        SYSTEM_PROMPT ayrı bir `system` rolü olarak gönderilir (provider tarafından
        ayristirilir); çapa + adım sonuçları + son mesajlar `user` iletileridir.
        Aynı hedef metni hem çapada hem kayar pencerede tekrar etmesin diye pencere
        filtrelenir (FIX-4: token tasarrufu ve kafa karışıklığının önlenmesi).
        """
        anchor = {
            "role": "user",
            "content": (
                f"{_ANCHOR_HEADER}: {self._anchor_goal}\n\n"
                "Bu hedef bağlamdan asla çıkarılmaz; kayar pencere yalnızca son "
                "mesajları ve son adım sonuçlarını ekler."
            ),
        }
        with self._lock:
            step_blocks = [
                {"role": "user", "content": f"{_STEP_RESULT_PREFIX} {i}:\n{content}"}
                for i, content in enumerate(self._step_results, start=1)
            ]
            # Kayar pencereden çapa ile birebir aynı olan kullanıcı mesajlarını,
            # otonom devam mesajlarını ve yalnızca sinyal olan yineleri çıkar.
            recent = [
                m
                for m in self._recent
                if not (
                    m.get("role") == "user"
                    and (m.get("content") or "").strip() == self._anchor_goal
                )
            ]
        system_block = [
            {
                "role": "system",
                "content": (
                    f"{SYSTEM_PROMPT}\n\nThe user's main goal (anchor) must never "
                    "be dropped from context; the sliding window only appends the "
                    "latest messages and step results."
                ),
            }
        ]
        return [*system_block, anchor, *step_blocks, *recent]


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

    def make_wrapped(sess):
        # ChatSession.send_message ile aynı çapa/pencere mantığı (API'siz).
        def wrapped(text):
            with sess._lock:
                sess._apply_message_intent(text)
                sess._recent.append({"role": "user", "content": text})
            payload = sess._build_request_messages()
            sent_payloads.append(payload)
            return {"success": True, "text": "ANCHOR-OK"}
        return wrapped

    s.send_message = make_wrapped(s)  # type: ignore[method-assign]

    s.send_message("Şık bir web sitesi kur")  # ilk mesaj -> çapa
    assert s._anchor_goal == "Şık bir web sitesi kur"

    s.send_message("devam et")  # çapa KORUNUR
    assert s._anchor_goal == "Şık bir web sitesi kur", "devam çapayı DEĞİŞTİRMEMELİ"

    # Çapa her istekte ve başta mevcut olmalı; ilk ileti system rolü olmalı.
    first_msg = sent_payloads[-1][0]
    if first_msg["role"] != "system" or SYSTEM_PROMPT not in first_msg["content"]:
        failures += 1
        print("[system] FAIL: ilk ileti system rolünde SYSTEM_PROMPT içermeli")
    anchor_msg = sent_payloads[-1][1]
    if anchor_msg["role"] != "user" or "Şık bir web sitesi kur" not in anchor_msg["content"] or _ANCHOR_HEADER not in anchor_msg["content"]:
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

    # 3) KRİTİK BUG: proje devam ederken casual soru/ekleme ÇAPAYI SİLMEMELİ.
    q = ChatSession()
    q.send_message = make_wrapped(q)  # type: ignore[method-assign]
    q.send_message("Flappy Bird oyunu yap")
    q.record_step_result("FAZ 1: UI iskeleti kuruldu")
    q.send_message("hangi dili kullanıyorsun?")  # casual soru
    if q._anchor_goal != "Flappy Bird oyunu yap":
        failures += 1
        print("[critical] FAIL: casual soru çapayı silmemeli")
        print(f"              beklenen: 'Flappy Bird oyunu yap' alınan: {q._anchor_goal!r}")
    if not q._step_results or "FAZ 1" not in q._step_results[0]:
        failures += 1
        print("[critical] FAIL: casual soru adım sonuçlarını silmemeli")

    # Aktif adımlar varken hedef-fiilli mesaj bile çapayı değiştirmemeli
    # ("yeni bölüm yap" = proje-İÇİ iş, yeni proje değil).
    q.send_message("yeni bölüm yap ve menü ekle")
    if q._anchor_goal != "Flappy Bird oyunu yap":
        failures += 1
        print("[critical] FAIL: aktif adımlar varken hedef-fiilli mesaj çapayı değiştirmemeli")

    # Açık sıfırlama komutu çapayı değiştirir ve belleği boşaltır.
    q.send_message("sıfırla")
    if q._anchor_goal != "sıfırla":
        failures += 1
        print("[reset] FAIL: 'sıfırla' çapayı güncellemeli")
    if q._step_results:
        failures += 1
        print("[reset] FAIL: 'sıfırla' adım sonuçlarını temizlemeli")

    # Soru kalıpları: soru işareti olmadan da soru tespiti.
    for qtext, expect_q in (
        ("nasıl çalışıyor", True),
        ("bunu hangi klasöre koyalım", True),
        ("model hangisi", True),
        ("teşekkürler", False),
        ("bunun için teşekkürler", False),
    ):
        if _is_question(qtext) != expect_q:
            failures += 1
            print(f"[question] FAIL: {qtext!r} -> beklenen {expect_q}")

    # Adım sonucu YOKKEN hedef-fiilli mesaj yeni çapa olur.
    w = ChatSession()
    w._apply_message_intent("hesap makinesi kodla")
    if w._anchor_goal != "hesap makinesi kodla":
        failures += 1
        print("[newgoal] FAIL: boş oturumda hedef mesajı çapa olmalı")

    # FIX-4: çapa hedefi kayar pencerede tekrar etmemeli.
    w._recent.append({"role": "user", "content": "hesap makinesi kodla"})
    w._recent.append({"role": "assistant", "content": "some reply"})
    msgs = w._build_request_messages()
    raw_goal_dupes = [
        m
        for m in msgs
        if m["role"] == "user" and m["content"].strip() == "hesap makinesi kodla"
    ]
    if raw_goal_dupes:  # çapa hedefinin ham hali pencere içinde tekrar etmemeli
        failures += 1
        print("[dedup] FAIL: çapa hedefi kayar pencerede tekrar etmemeli")
    anchor_cnt = sum(
        1 for m in msgs if m["role"] == "user" and "ANA HEDEF: hesap makinesi kodla" in m["content"]
    )
    if anchor_cnt != 1:
        failures += 1
        print("[anchor] FAIL: çapa tam olarak bir kez gönderilmeli")

    # 4) SYSTEM_PROMPT gerekli kuralları içermeli.
    for required in (
        "FAZ 1",
        "FAZ 2",
        "FAZ 3",
        "TEK PROMPT KURALI",
        "HUMAN-IN-THE-LOOP",
        "ADIM OTOMASYONU",
        "TASK_COMPLETE",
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
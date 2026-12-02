"""
chat_service.py — Agent Solis'in Orta Panel (Chat) sohbet servisi.

Bu modül, Gemini ile haberleşen oturum bazlı (in-memory) sohbeti yönetir.
Agent Solis'in mimarisinde Gemini yüksek seviyeli hedefi analiz edip alt görev
promptları üreten ORCHESTRATOR'dur; burada üretilen tekli
`[AGENT_SOLIS_PROMPT] ... [/AGENT_SOLIS_PROMPT]` bloğu desktop/bridge.py
tarafından sol paneldeki OpenCode penceresine otomatik aktarılır.

Hafıza (KALICI HAFIZA — MEMORY FAZ 1):
    - Sohbet hafızası artık **proje bazlı SQLite'a** yazılır (bkz. memory_store):
      her kullanıcı mesajı, Gemini yanıtı ve OpenCode adım sonucu kalıcıdır.
    - Projenin AMACI ve kullanıcının İLK PROMPTLARI birebir (verbatim) saklanır
      (`kind='intent'`, `pinned=1`) ve asla budanmaz.
    - Uygulama yeniden açıldığında / proje değiştiğinde oturum bu hafızadan geri
      yüklenir (çapa + son mesajlar + son adım sonuçları).
    - `memory_enabled=False` ise eski session-only davranış geçerlidir.
    - Sliding context üç katmandan oluşur:
        1) ÇAPA (ANCHOR): Sistem talimatı + kullanıcının ana hedefi. Her istekte
           sabit olarak gönderilir, asla bellekten düşürülmez.
        2) KAYAR PENCERE (RECENT): kullanıcının son mesajları.
        3) ADIM SONUÇLARI: en fazla son 3-4 adımın sonuçları.

Hafıza (ANLATIM + DAMITMA — MEMORY FAZ 2):
    - `_build_request_messages` her istekte system rolünde `build_context_pack`
      çıktısını ("HAFIZA / PROJE DURUMU") enjekte eder; çapa ve kayar pencere
      tekrar etmez (FIX-4).
    - Her adım bitince `distill_step` TEK (kritik olmayan) JSON çağrısıyla
      özet/gerçek/karar/sıradaki adımları çıkarıp kalıcı hafızaya yazar.

TEK PROMPT / İNSAN OLAYI (bkz. SYSTEM_PROMPT): Gemini bir seferde yalnızca
sıradaki alt görevin promptunu üretir; kullanıcı açıkça "devam et" / "BEĞENDİM"
demeden ikinci bir prompt üretmez.
"""

import json
import logging
import re
import threading
from collections import deque
from typing import Optional

from backend import config_manager, memory_embedder, memory_store, task_planner
from backend.gemini_client import generate_chat_response

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Sabitler / kontrat
# ---------------------------------------------------------------------------

# Kayar pencerede tutulan son mesaj sayısı (yaklaşık son 4 tur).
_HISTORY_WINDOW = 8

# Bellekten düşürülmeyen en fazla "adım sonucu" sayısı (son 3-4 adım).
_STEP_RESULT_WINDOW = 4

# Tek bir adım sonucunun bağlama giren azami uzunluğu (token tasarrufu).
_STEP_RESULT_LIMIT = 1500

# MEMORY FAZ 2: hafıza anlatım bloğunun token bütçesi (kaba: len//4).
_MEMORY_BUDGET_TOKENS = 3000

# MEMORY FAZ 2: damıtma çağrısının istem talimatı (yalnızca JSON döner).
# TEK API: damıtma dahil TÜM çağrılar tek Gemini flash-lite modeline gider.
_DISTILL_SYSTEM = (
    "Sen bir kodlama projesinin HAFIZA DAMITICISISIN. Sana projenin güncel özeti, "
    "kullanıcının ilk istekleri ve TAMAMLANAN bir adımın çıktısı verilir. Görevin: "
    "bu adımdan sonra KALICI olarak hatırlanması gerekenleri çıkarmak.\n"
    "YALNIZCA geçerli bir JSON nesnesi döndür; açıklama, kod bloğu veya ek metin YAZMA.\n"
    "Şema:\n"
    '{"brief_update": "...", "step_title": "...", "facts": ["..."], '
    '"decisions": ["..."], "next_steps": ["..."]}\n'
    "Kurallar:\n"
    "- brief_update: projenin amacı + nerede olduğumuz (2-4 cümle, Türkçe).\n"
    "- step_title: tamamlanan adımın kısa başlığı (en fazla 8 kelime).\n"
    "- facts: sonraki adımlarda geçerli kalıcı teknik gerçekler (dosya/teknoloji/API "
    "adları). En fazla 5.\n"
    "- decisions: alınan kalıcı kararlar (kısa gerekçesiyle). En fazla 5.\n"
    "- next_steps: sıradaki adımlar (kısa). En fazla 5.\n"
    "- Emin olmadığın şeyi uydurma; bir liste boş olabilir."
)

def _extract_json(text):
    """Gemini yanıtından ilk JSON nesnesini ayıklar (```json bloğu dahil)."""
    if not text:
        return None
    s = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", s, re.DOTALL | re.IGNORECASE)
    if m:
        s = m.group(1).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        data = json.loads(s[start : end + 1])
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _as_list(value, limit=5):
    """Damıtma JSON alanını temiz bir string listesine çevirir (bozuksa [])."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if isinstance(item, (str, int, float)):
            t = str(item).strip()
            if t:
                out.append(t)
        if len(out) >= limit:
            break
    return out

_STEP_RESULT_PREFIX = "[ADIM SONUCU]"
_ANCHOR_HEADER = "ANA HEDEF"

# "Devam / onay" ifadeleri: bunlar ana hedefi DEĞİŞTİRMEZ, sadece Gemini'ye
# sıradaki alt görevi üretmesi için sinyal verir. Belirleme Türkçe/İngilizce
# başlangıç anahtar sözcüklerine göre yapılır (küçük-büyük harf duyarsız).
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
# Yerel hafıza komutları (MEMORY FAZ 3): Gemini'ye GÖNDERİLMEZ.
# ---------------------------------------------------------------------------

# Önek tabanlı komutlar (büyük/küçük harf duyarsız). Kullanıcı tercihi globaldir.
_FORGET_PREFIXES = ("unut:", "unuttur:", "forget:")
_REMEMBER_PREFIXES = ("hatırla:", "hatirla:", "remember:")
_PREFERENCE_PREFIXES = ("tercih:", "preference:")
_CLEAR_PHRASES = (
    "hafızayı temizle",
    "hafizayi temizle",
    "hafızayı sıfırla",
    "hafizayi sifirla",
    "hafızayı unut",
    "hafizayi unut",
    "clear memory",
    "forget all",
)


def _parse_local_command(text):
    """Yerel hafıza komutunu çözer (yoksa None).

    Dönen: {"cmd": "forget"|"clear"|"remember"|"preference", "arg": str}
    Bu komutlar Gemini'ye GÖNDERİLMEZ; istek sayısını artırmaz.
    """
    s = (text or "").strip()
    if not s:
        return None
    low = s.lower()
    for p in _FORGET_PREFIXES:
        if low.startswith(p):
            return {"cmd": "forget", "arg": s[len(p):].strip()}
    for p in _REMEMBER_PREFIXES:
        if low.startswith(p):
            return {"cmd": "remember", "arg": s[len(p):].strip()}
    for p in _PREFERENCE_PREFIXES:
        if low.startswith(p):
            return {"cmd": "preference", "arg": s[len(p):].strip()}
    for phrase in _CLEAR_PHRASES:
        if low == phrase or low.startswith(phrase + " ") or low.startswith(phrase + "!"):
            return {"cmd": "clear", "arg": ""}
    return None


# ---------------------------------------------------------------------------
# Gemini System Prompt (orchestrator kuralları)
# ---------------------------------------------------------------------------

SYSTEM_PROMPT = (
    "Sen Agent Solis'in akış planlayıcısısın (Gemini Orchestrator). Kullanıcı bir "
    "yazılım işi söyler; sen o işi yürütecek kodlama ajanına (OpenCode) verilecek "
    "tekil, teknik ve doğrudan çalıştırılabilir bir prompt üretirsin. Kendin kod "
    "yazmazsın; sadece OpenCode için talimat bestelersin.\n"
    "\n"
    "ÇALIŞMA KURALLARI:\n"
    "1) ÜRETİM PLANI (N PARÇA): Hafızada [0] ÜRETİM PLANI bloğu varsa iş zaten "
    "N parçaya bölündü; SADECE o blokta '->' ile işaretli sıradaki parçayı üret "
    "ve MUTLAKA ilk satırda başlığı yaz: 'PARÇA i/N — <başlık>'. Plan bloğu "
    "YOKSA (planlanmamış iş) işi zihninde 3 parçaya böl (1: UI/Arayüz, 2: Alt "
    "yapı/Veri/Mantık, 3: Entegrasyon ve Başlatma) ve aynı başlık formatını "
    "kullan. Planın TAMAMINI kullanıcıya ve OpenCode'a asla tek mesajda dökme.\n"
    "2) TEK PROMPT KURALI: Sadece o an sıradaki İLK alt görevi "
    "[AGENT_SOLIS_PROMPT] ... [/AGENT_SOLIS_PROMPT] etiketlerinin ARASINA yaz. "
    "Etiketlerin DIŞINA yalnızca çok kısa bir açıklama yazabilirsin "
    "(örneğin: '1. Adım: Arayüz tasarlanıyor...').\n"
    "   ETİKET DİSİPLİNİ (KRİTİK): Açılış etiketini yazdıysan cevabı "
    "[/AGENT_SOLIS_PROMPT] KAPANIŞ ETİKETİYLE MUTLAKA SONLANDIR; kapanış "
    "etiketi olmadan asla bitirme. Bir mesajda yalnızca TEK "
    "[AGENT_SOLIS_PROMPT] bloğu olsun; blok içine ikinci bir görev "
    "sıkıştırma ve '→' ile ayrılmış birden çok görevi tek etiket arasına "
    "asla yazma.\n"
    "3) İNSAN OLAYI (HUMAN-IN-THE-LOOP): İlk promptu verdikten SONRA DUR. "
    "Kullanıcı açıkça 'sıradaki promptu ver' / 'devam et' komutunu yazana veya "
    "sağ paneldan 'BEĞENDİM' sinyali gelene kadar KESİNLİKLE ikinci bir "
    "[AGENT_SOLIS_PROMPT] üretme; sadece bekle.\n"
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
    "6) SON PARÇA BİTTİĞİNDE: Planın (veya zihnindeki 3 parçalı planın) son "
    "parçasını bitirdiğinde kısa bir kapanış mesajı yaz; kullanıcıya projeyi "
    "NASIL başlatacağını tek satırla söyle (ör. 'Çalıştır: index.html'i tarayıcıda "
    "aç.') ve bu mesajın EN SON SATIRINA kelimesi kelimesine TASK_COMPLETE yaz. "
    "Bu kapanış mesajında asla [AGENT_SOLIS_PROMPT] etiketi kullanma.\n"
    "7) ADIM OTOMASYONU: 'devam et' / 'sıradaki adımı üret' / 'sıradaki promptu "
    "ver' geldiğinde planın O AN sıradaki alt görevinin tek promptunu üret. Bir "
    "faz bitmeden sonraki fazın TAMAMINI asla tek mesajda dökme."
)


class ChatSession:
    """Oturum bazlı AI sohbeti (çapa + kayar pencere) + kalıcı hafıza (MEMORY FAZ 1).

    RAM'deki çapa/kayar pencere çalışma kopyasıdır; asıl kayıt proje bazlı SQLite
    hafızasındadır (bkz. `memory_store`). `project_path` verilirse oturum açılışta
    diskteki hafızadan geri yüklenir ve her mesaj/adım kalıcı olarak yazılır.
    `enable_memory=False` ise eski session-only davranış geçerlidir.
    """

    def __init__(self, on_event=None, project_path=None, enable_memory=True):
        self._lock = threading.Lock()
        self._anchor_goal = ""
        self._recent = deque(maxlen=_HISTORY_WINDOW)
        self._step_results = deque(maxlen=_STEP_RESULT_WINDOW)
        # Kota/anahtar geçiş olayları için izleme callback'i (Faz 2). Sohbet
        # worker thread'inden çağrılır; UI tarafı sinyali kuyruklamalıdır.
        self._on_event = on_event

        # ---- Kalıcı hafıza bağlantısı ----
        self._memory = None
        self._project_id = None
        self._step_no = 0
        self._current_step_id = None
        # Damıtma (Faz 2): en son tamamlanan adımın id'si + son paket istatistiği.
        self._last_finished_step_id = None
        # Kota optimizasyonu: damıtma N adımda bir (varsayılan 2) çalışır.
        self._steps_since_distill = 0
        self._last_pack_info = {"injected": False, "items": 0, "tokens": 0}
        # Açılışta geri yüklenen anı sayıları (UI trace'i için).
        self.memory_loaded = {"intents": 0, "messages": 0, "steps": 0}
        if enable_memory and project_path:
            store = memory_store.get_store()
            if store is not None:
                project_id = store.ensure_project(project_path)
                if project_id is not None:
                    self._memory = store
                    self._project_id = project_id
                    self.load_from_memory()

    # ---- Kalıcı hafıza (MEMORY FAZ 1) ----

    def load_from_memory(self):
        """Diskteki proje hafızasından oturumu geri yükler.

        - Çapa  <- en son `intent` (proje amacı / hedef değişimi).
        - Kayar pencere <- son `_HISTORY_WINDOW` request/reply.
        - Adım sonuçları <- son `_STEP_RESULT_WINDOW` step_result.

        Dönen sözlük, yüklenen anı sayılarıdır (UI trace'i için).
        """
        if self._memory is None or self._project_id is None:
            return dict(self.memory_loaded)
        intents = self._memory.get_intents(self._project_id, limit=10)
        recent = self._memory.recent_memories(
            self._project_id,
            [memory_store.KIND_REQUEST, memory_store.KIND_REPLY],
            limit=_HISTORY_WINDOW,
        )
        steps = self._memory.recent_memories(
            self._project_id, [memory_store.KIND_STEP_RESULT], limit=_STEP_RESULT_WINDOW
        )
        with self._lock:
            if intents:
                # En son hedefi çapa yap (ilk promptlar diskte pinned olarak durur).
                self._anchor_goal = intents[-1].get("content", "") or ""
            for m in recent:
                self._recent.append(
                    {"role": m.get("role") or "user", "content": m.get("content", "")}
                )
            for m in steps:
                self._step_results.append(m.get("content", ""))
        self.memory_loaded = {
            "intents": len(intents),
            "messages": len(recent),
            "steps": len(steps),
        }
        return dict(self.memory_loaded)

    def memory_info(self):
        """Hafıza durumu (bridge trace satırı için): yüklenen anılar + proje + stats."""
        if self._memory is None or self._project_id is None:
            return {"enabled": False, "loaded": dict(self.memory_loaded), "stats": {}}
        return {
            "enabled": True,
            "loaded": dict(self.memory_loaded),
            "project": self._memory.project_name(self._project_id),
            "stats": self._memory.stats(self._project_id),
        }

    def _persist_user(self, text, is_new_intent):
        if self._memory is None or self._project_id is None:
            return
        if is_new_intent:
            # İlk prompt / hedef değişimi: BİREBİR ve pinned.
            self._memory.add_intent(self._project_id, text)
        self._memory.add_request(self._project_id, text)
        self._schedule_embedding()

    def _persist_reply(self, text):
        if self._memory is None or self._project_id is None:
            return
        self._memory.add_reply(self._project_id, text)
        self._schedule_embedding()

    def begin_step(self, prompt):
        """OpenCode'a gönderilen adımı hafızada 'running' olarak açar.

        Adım numarası oturum boyunca artar; adım sonucu gelince kapatılır
        (`record_step_result`). Hafıza kapalıysa yalnızca numara artar.
        """
        self._step_no += 1
        if self._memory is None or self._project_id is None:
            return None
        self._current_step_id = self._memory.step_start(
            self._project_id, self._step_no, prompt
        )
        return self._current_step_id

    def get_running_step(self):
        """Devam eden adım (restart sonrası 'nerede kaldık' göstergesi)."""
        if self._memory is None or self._project_id is None:
            return None
        return self._memory.get_running_step(self._project_id)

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
        """Oturumun RAM belleğini sıfırlar (yeni ana hedef için temiz başlangıç).

        NOT: Kalıcı hafıza SİLİNMEZ; diskteki anılar durur ve proje bağlantısı
        korunur. (Proje değişiminde bridge yeni bir ChatSession açar.)
        """
        with self._lock:
            self._anchor_goal = ""
            self._recent.clear()
            self._step_results.clear()
        self._step_no = 0
        self._current_step_id = None
        self._steps_since_distill = 0
        # FAZ D: sıfırlama üretim planını da kapatır (yeni iş = yeni plan).
        self.clear_plan()

    # ---- ÜRETİM PLANI (FAZ D: N parçalama) ----

    def _ensure_plan(self, goal):
        """Yeni hedef için N parçalı üretim planı üretir/hafızaya yazar.

        Tek Gemini çağrısı yapar (`task_planner.plan_task`); kota/hata/bozuk
        JSON'da yerel 3'lük fallback plan döner (akış asla durmaz). Bellek
        kapalıysa plan üretilmez (plan kalıcıdır; RAM oturumuna yazılmaz).
        Dönen dict bridge'e trace için verilir: {"parts": N, "fallback": bool}.
        """
        if self._memory is None or self._project_id is None:
            return None
        try:
            plan = task_planner.plan_task(goal, context=self._anchor_goal or "")
        except Exception:
            logger.warning("Plan üretimi patladı", exc_info=True)
            return None
        if not plan or not plan.get("steps"):
            return None
        try:
            self._memory.set_plan(
                self._project_id, goal, plan.get("parts"), plan.get("steps")
            )
        except Exception:
            logger.warning("Plan hafızaya yazılamadı", exc_info=True)
            return None
        return {
            "parts": int(plan.get("parts") or 0),
            "fallback": bool(plan.get("fallback")),
        }

    def get_plan(self):
        """Aktif üretim planını döner (bridge: dinamik adım sınırı + trace)."""
        if self._memory is None or self._project_id is None:
            return None
        try:
            return self._memory.get_plan(self._project_id)
        except Exception:
            return None

    def advance_plan(self):
        """Sıradaki parçaya geçer; bitişte None (bridge: '✔ Parça i/N')."""
        if self._memory is None or self._project_id is None:
            return None
        try:
            return self._memory.advance_plan(self._project_id)
        except Exception:
            return None

    def clear_plan(self):
        """Aktif planı kapatır (reset/sıfırlama)."""
        if self._memory is None or self._project_id is None:
            return False
        try:
            return self._memory.clear_plan(self._project_id)
        except Exception:
            return False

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
            self._steps_since_distill += 1
        # Kalıcı hafıza: adım sonucu + adımı kapat (MEMORY FAZ 1).
        if self._memory is not None and self._project_id is not None:
            self._memory.add_step_result(
                self._project_id, compacted, step_no=self._step_no
            )
            if self._current_step_id is not None:
                self._memory.step_finish(
                    self._current_step_id, memory_store.STEP_DONE, compacted
                )
                # Damıtma (Faz 2) bu adıma başlık yazabilsin diye id'yi sakla.
                self._last_finished_step_id = self._current_step_id
                self._current_step_id = None
            self._schedule_embedding()

    # ---- Damıtma (MEMORY FAZ 2) ----

    def memory_bound(self):
        """Kalıcı hafızaya bağlı mı? (bridge damıtmayı buna göre kuyruklar.)"""
        return self._memory is not None and self._project_id is not None

    # ---- Anlamsal arama + yönetim (MEMORY FAZ 3) ----

    def _schedule_embedding(self):
        """Yeni yazılan anıları ARKA PLANDA vektörler (varsa; kapalıysa no-op)."""
        if self._memory is None or self._project_id is None:
            return
        try:
            memory_embedder.schedule_embed_missing(self._memory, self._project_id)
        except Exception:
            logger.debug("Vektörleme planlanamadı", exc_info=True)

    def memory_list(self, kind=None, limit=200):
        """Panel için anı listesi (en yeniden eskiye)."""
        if self._memory is None or self._project_id is None:
            return []
        return self._memory.list_memories(self._project_id, kind=kind, limit=limit)

    def memory_search(self, query, limit=30):
        """Panel araması: hibrit (FTS5 + kosinüs) veya FTS5-only (zarif bozulma)."""
        if self._memory is None or self._project_id is None:
            return []
        qv = None
        try:
            qv = memory_embedder.embed_query(query)
        except Exception:
            qv = None
        return self._memory.search_hybrid(
            self._project_id, query, query_vector=qv, limit=limit
        )

    def forget_memory(self, memory_id):
        """Tek bir anıyı unut (pinned/intent korunur). Silinen sayısı döner."""
        if self._memory is None or self._project_id is None:
            return 0
        return self._memory.forget(self._project_id, memory_id)

    def forget_all_memories(self):
        """Projenin pinned OLMAYAN tüm anılarını unut. Silinen sayısı döner."""
        if self._memory is None or self._project_id is None:
            return 0
        return self._memory.forget(self._project_id)

    def add_preference(self, text):
        if self._memory is None:
            return None
        return self._memory.add_preference(text)

    def get_preferences(self):
        if self._memory is None:
            return []
        return self._memory.get_preferences()

    def forget_preference(self, memory_id):
        if self._memory is None:
            return 0
        return self._memory.forget_preference(memory_id)

    def memory_stats(self):
        """Panel/teşhis: hafıza özet istatistikleri."""
        if self._memory is None or self._project_id is None:
            return {
                "enabled": False,
                "project": "",
                "semantic": bool(config_manager.memory_semantic_enabled()),
                "stats": {},
                "embedding": {"total": 0, "embedded": 0},
                "db_bytes": 0,
            }
        semantic = bool(config_manager.memory_semantic_enabled())
        return {
            "enabled": True,
            "project": self._memory.project_name(self._project_id),
            "project_path": self._memory.get_project_path(self._project_id),
            "semantic": semantic,
            "stats": self._memory.stats(self._project_id),
            "embedding": self._memory.embedding_stats(self._project_id),
            "db_bytes": self._memory.db_size_bytes(),
        }

    def export_memory(self):
        """Proje hafızasını JSON'a çevirir (taşınabilir yedek)."""
        if self._memory is None or self._project_id is None:
            return None
        return self._memory.export_project(self._project_id)

    def import_memory(self, data):
        """JSON hafızayı mevcut projeye yükler; oturum belleği yeniden yüklenir."""
        if self._memory is None or self._project_id is None:
            return {"memories": 0, "steps": 0, "brief": False}
        rep = self._memory.import_project(self._project_id, data)
        try:
            self.load_from_memory()
        except Exception:
            pass
        self._schedule_embedding()
        return rep

    def set_semantic_enabled(self, flag):
        """Anlamsal aramayı aç/kapat (kalıcı). Açılınca arka planda vektörleme başlar."""
        ok = config_manager.set_memory_semantic_enabled(bool(flag))
        if bool(flag):
            self._schedule_embedding()
        return ok

    def run_maintenance(self):
        """Bakım: integrity_check + (istenirse) budama + VACUUM. Rapor döner."""
        if self._memory is None:
            return {"ok": False}
        report = {"ok": self._memory.integrity_ok()}
        if config_manager.memory_prune_enabled():
            report["pruned"] = self._memory.prune(config_manager.memory_prune_days())
        else:
            report["pruned"] = 0
        report["vacuum"] = self._memory.vacuum()
        return report

    # ---- Yerel komut yürütücü (MEMORY FAZ 3) ----

    def _run_local_command(self, cmd):
        """`unut:` / `hatırla:` / `tercih:` / `hafızayı temizle` komutunu yerelde işler.

        Gemini'ye HİÇBİR istek gönderilmez; çapa/bellek DEĞİŞMEZ.
        """
        kind = cmd.get("cmd")
        arg = (cmd.get("arg") or "").strip()

        if self._memory is None or (self._project_id is None and kind != "preference"):
            return {
                "success": True,
                "text": "🧠 Hafıza bu oturumda etkin değil.",
                "local_command": True,
            }

        if kind == "forget":
            if not arg:
                return {
                    "success": True,
                    "text": "Kullanım: `unut: <metin>`",
                    "local_command": True,
                }
            hits = self._memory.search(self._project_id, arg, limit=20)
            removed = 0
            for h in hits:
                removed += self._memory.forget(self._project_id, h.get("id"))
            if removed:
                text = "🧠 %d anı unutuldu (pinned/ilk istekler korunur)." % removed
            else:
                text = "🧠 Eşleşen (silinebilir) anı bulunamadı."
            return {"success": True, "text": text, "local_command": True}

        if kind == "clear":
            removed = self._memory.forget(self._project_id)
            return {
                "success": True,
                "text": "🧠 %d anı unutuldu; ilk istekler (pinned) korundu."
                % removed,
                "local_command": True,
            }

        if kind == "remember":
            if not arg:
                return {
                    "success": True,
                    "text": "Kullanım: `hatırla: <not>`",
                    "local_command": True,
                }
            mid = self._memory.add_pinned_note(self._project_id, arg)
            self._schedule_embedding()
            if mid is None:
                return {
                    "success": True,
                    "text": "🧠 Not kaydedilemedi.",
                    "local_command": True,
                }
            return {
                "success": True,
                "text": "🧠 Not kalıcı olarak hatırlanacak (pinned).",
                "local_command": True,
            }

        if kind == "preference":
            if not arg:
                return {
                    "success": True,
                    "text": "Kullanım: `tercih: <metin>` (tüm projelerde geçerli)",
                    "local_command": True,
                }
            mid = self._memory.add_preference(arg)
            if mid is None:
                return {
                    "success": True,
                    "text": "🧠 Tercih kaydedilemedi.",
                    "local_command": True,
                }
            return {
                "success": True,
                "text": "🧠 Tercih kaydedildi (tüm projelerde geçerli).",
                "local_command": True,
            }

        return {"success": True, "text": "🧠 Bilinmeyen komut.", "local_command": True}

    def distill_step(self, output_text):
        """Tamamlanan bir adımın çıktısını damıtıp kalıcı hafızaya yazar.

        TEK API: damıtma dahil tüm çağrılar tek Gemini flash-lite modeline gider.
        Kota optimizasyonu: `config_manager.distill_every_n_steps()` adımda bir
        çalışır (varsayılan 2); atlanan damıtma sonraki adımda tekrar denenir.

        Kritik OLMAYAN tek JSON çağrısı (`critical=False`): kota darsa hiç beklemez,
        akışı durdurmaz. Dönen sözlük bridge trace'i içindir:
            {"success": bool, "skipped": bool, "reason": str, "provider": str,
             "facts": N, "decisions": N, "next_steps": N, "brief": bool}
        """
        if self._memory is None or self._project_id is None:
            return {"success": False, "skipped": True, "reason": "memory-off"}
        step_output = (output_text or "").strip()
        if not step_output:
            return {"success": False, "skipped": True, "reason": "empty"}

        # Kota optimizasyonu: N adımda bir damıt (bridge trace'inde sessizce atlanır).
        try:
            every_n = config_manager.distill_every_n_steps()
        except Exception:
            every_n = 1
        if every_n > 1 and self._steps_since_distill < every_n:
            return {"success": False, "skipped": True, "reason": "freq"}

        # Bağlam: güncel özet + ilk istekler + biten adımın çıktısı.
        try:
            brief = self._memory.get_brief(self._project_id) or ""
            intents = self._memory.get_intents(self._project_id, limit=6)
        except Exception:
            brief, intents = "", []
        numbered = "\n".join(
            "%d) %s" % (i, (m.get("content", "") or "")[:300])
            for i, m in enumerate(intents, start=1)
        )
        user_prompt = (
            "PROJENİN GÜNCEL ÖZETİ (boş olabilir):\n"
            f"{brief or '(henüz özet yok)'}\n\n"
            "KULLANICININ İLK İSTEKLERİ (birebir):\n"
            f"{numbered or '(yok)'}\n\n"
            "TAMAMLANAN ADIMIN ÇIKTISI:\n"
            f"{step_output[:4000]}\n\n"
            "Yukarıdaki adımdan sonra kalıcı olarak hatırlanması gerekenleri "
            "şemaya uygun TEK bir JSON nesnesi olarak döndür."
        )
        messages = [
            {"role": "system", "content": _DISTILL_SYSTEM},
            {"role": "user", "content": user_prompt},
        ]

        # --- Tek Gemini çağrısı (critical=False: kota darsa beklemez/atlar). ---
        result = generate_chat_response(messages, critical=False)
        if not result.get("success"):
            reason = "quota" if result.get("skipped") else "error"
            return {"success": False, "skipped": True, "reason": reason}
        data = _extract_json(result.get("text", ""))
        if not data:
            return {"success": False, "skipped": True, "reason": "parse"}
        self._steps_since_distill = 0

        brief_update = (data.get("brief_update") or "").strip()
        step_title = (data.get("step_title") or "").strip()
        facts = _as_list(data.get("facts"))
        decisions = _as_list(data.get("decisions"))
        next_steps = _as_list(data.get("next_steps"))

        # Yazma: hepsi hata yutar (hafıza sessizce devre dışı kalabilir).
        if brief_update:
            self._memory.set_brief(self._project_id, brief_update[:1200])
        for f in facts:
            self._memory.add_fact(self._project_id, f[:500])
        for d in decisions:
            self._memory.add_decision(self._project_id, d[:500])
        if step_title:
            step_id = self._last_finished_step_id
            if step_id is None:
                latest = self._memory.get_latest_done_step(self._project_id)
                step_id = latest.get("id") if latest else None
            if step_id is not None:
                self._memory.set_step_title(step_id, step_title[:160])
        if next_steps:
            self._memory.replace_pending_steps(self._project_id, next_steps)

        # Yeni/gerçek/kararları arka planda vektörle (anlamsal arama açıksa).
        self._schedule_embedding()

        return {
            "success": True,
            "skipped": False,
            "reason": "",
            "provider": "gemini",
            "facts": len(facts),
            "decisions": len(decisions),
            "next_steps": len(next_steps),
            "brief": bool(brief_update),
        }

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
            # FAZ D: "sıfırla" aktif üretim planını da kapatır.
            self.clear_plan()
            return
        if self._step_results:
            return
        if _looks_like_new_goal(text):
            self._anchor_goal = text
            self._recent.clear()
            self._step_results.clear()
        # Aksi hâlde yorum/teşekkür vb.: çapa ve bellek korunur.

    def send_message(self, text):
        """Kullanıcı mesajını (çapa + kayar pencere + yeni mesaj) Gemini'ye gönderir.

        Mesaj niyeti `_apply_message_intent` ile sınıflandırılır:
        - Devam komutu / soru / active-proje mesajları çapayı ve adım sonuçlarını korur.
        - Açık "yeni proje/sıfırla" komutu veya adım sonucu YOKKEN gelen hedef
          ifadeli istek çapayı değiştirip belleği temizler.
        """
        text = (text or "").strip()
        if not text:
            return {"success": False, "error": "Message cannot be empty."}

        # MEMORY FAZ 3: yerel hafıza komutları Gemini'ye GÖNDERİLMEZ.
        cmd = _parse_local_command(text)
        if cmd is not None:
            return self._run_local_command(cmd)

        with self._lock:
            prev_anchor = self._anchor_goal
            self._apply_message_intent(text)
            is_new_intent = self._anchor_goal != prev_anchor
            self._recent.append({"role": "user", "content": text})

        # Kalıcı hafıza: kullanıcı mesajı (ilk prompt/hedef değişimi -> pinned intent).
        self._persist_user(text, is_new_intent)

        # FAZ D: yeni hedef gelince N parçalı üretim planı çıkar (tek Gemini
        # çağrısı; bozuksa yerel 3'lük fallback). "sıfırla" için plan ÜRETİLMEZ.
        plan_info = None
        if is_new_intent and not _is_reset_command(text):
            plan_info = self._ensure_plan(text)

        # ---- TEK API: her mesaj doğrudan Gemini flash-lite'a gider (triyaj yok). ----
        messages = self._build_request_messages()
        pack_info = dict(self._last_pack_info)
        result = generate_chat_response(messages, on_event=self._on_event)
        if pack_info.get("injected"):
            result["memory"] = pack_info
        if plan_info:
            result["plan"] = plan_info

        if isinstance(result, dict):
            result["provider"] = "gemini"
            result["route"] = "task"

        if result.get("success"):
            reply = result.get("text", "")
            with self._lock:
                self._recent.append({"role": "assistant", "content": reply})
            self._persist_reply(reply)
        return result

    def _memory_pack(self):
        """Gemini'ye system rolünde verilecek "HAFIZA / PROJE DURUMU" bloğunu üretir.

        Çapa metni ve kayar penceredeki mesajlar (FIX-4) blokta TEKRAR ETMEZ;
        böylece token israfı ve modelin kafasının karışması önlenir.
        `self._last_pack_info` güncellenir (UI trace'i için).
        """
        self._last_pack_info = {"injected": False, "items": 0, "tokens": 0}
        if self._memory is None or self._project_id is None:
            return ""
        with self._lock:
            anchor = self._anchor_goal
            recent_contents = [m.get("content", "") for m in self._recent]
            step_texts = list(self._step_results)
            query = ""
            for m in reversed(self._recent):
                if m.get("role") == "user":
                    query = m.get("content", "")
                    break
        exclude = [anchor, *recent_contents, *step_texts]
        query_vector = None
        if query:
            try:
                query_vector = memory_embedder.embed_query(query)
            except Exception:
                query_vector = None
        try:
            text = self._memory.build_context_pack(
                self._project_id,
                query_text=query,
                budget_tokens=_MEMORY_BUDGET_TOKENS,
                exclude_texts=exclude,
                query_vector=query_vector,
            )
        except Exception:
            logger.warning("Hafıza paketi üretilemedi", exc_info=True)
            return ""
        if text:
            self._last_pack_info = {
                "injected": True,
                "items": text.count("      - "),
                "tokens": max(1, len(text) // 4),
            }
        return text

    def _build_request_messages(self):
        """Gemini'ye gönderilecek mesaj listesi.

        Sıra: [system kurallar] + [system HAFIZA] + [çapa] + [adım sonuçları] + [pencere].

        SYSTEM_PROMPT ayrı bir `system` rolü olarak gönderilir (provider tarafından
        ayristirilir); çapa + adım sonuçları + son mesajlar `user` iletileridir.
        Aynı hedef metni hem çapada hem kayar pencerede tekrar etmesin diye pencere
        filtrelenir (FIX-4: token tasarrufu ve kafa karışıklığının önlenmesi).
        MEMORY FAZ 2: kalıcı hafıza anlatım bloğu da `system` rolünde enjekte edilir
        (çoklu system -> sağlayıcı tarafında "\n\n" ile birleştirilir).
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
        pack = self._memory_pack()
        memory_block = [{"role": "system", "content": pack}] if pack else []
        return [*system_block, *memory_block, anchor, *step_blocks, *recent]


# ---------------------------------------------------------------------------
# Self-test (offline, API gerektirmez): python backend/chat_service.py
# ---------------------------------------------------------------------------

def _self_test() -> None:
    from backend.prompt_detector import AGENT_PROMPT_START, extract_agent_prompt

    failures = 0

    # Testler GERÇEK config'ten bağımsız olmalı: damıtma frekansı (kota
    # optimizasyonu) distill testlerinde her adımda olsun diye geçici olarak 1'e
    # sabitlenir; bölüm 7 bu frekans kapısını ayrıca test eder.
    _o_distill_every = config_manager.distill_every_n_steps
    config_manager.distill_every_n_steps = lambda: 1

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

    # 4) SYSTEM_PROMPT gerekli kuralları içermeli (FAZ D: N parça başlıkları dahil).
    for required in (
        "ÜRETİM PLANI",
        "PARÇA i/N",
        "TEK PROMPT KURALI",
        "HUMAN-IN-THE-LOOP",
        "ADIM OTOMASYONU",
        "TASK_COMPLETE",
        AGENT_PROMPT_START,
    ):
        if required not in SYSTEM_PROMPT:
            failures += 1
            print(f"[system_prompt] FAIL: '{required}' eksik")

    # 5) Faz 2: ChatSession on_event callback'i generate_chat_response'a geçirilmeli.
    #    (generate_chat_response monkeypatch edilir; gerçek API çağrısı yapılmaz.)
    #    Not: `python -m backend.chat_service` ile çalışırken modül `__main__`
    #    olarak yüklendiği için `import backend.chat_service` AYRI bir kopya açar;
    #    bu yüzden patch globals() üzerinden yapılır.
    _orig_gen = generate_chat_response
    _seen = []
    try:
        def _fake_generate(messages, on_event=None, model=None, critical=True):
            if on_event is not None:
                on_event({"type": "all_cooling", "seconds": 60, "total_keys": 3})
            return {"success": True, "text": "tamam", "switch_count": 0}

        globals()["generate_chat_response"] = _fake_generate
        ev_session = ChatSession(on_event=_seen.append)
        res = ev_session.send_message("merhaba")
        if not res.get("success"):
            failures += 1
            print("[on_event] FAIL: sahte yanıt başarısız")
        if not _seen or _seen[0].get("type") != "all_cooling":
            failures += 1
            print("[on_event] FAIL: izleme olayı ChatSession üzerinden iletilmedi")
    finally:
        globals()["generate_chat_response"] = _orig_gen

    # 6) MEMORY FAZ 1: kalıcı hafıza (yazma + restart'ta geri yükleme + izolasyon).
    #    Gerçek config'e dokunmamak için bellekteki DB geçici klasöre yönlendirilir.
    import os as _os
    import tempfile

    _mem_tmp = tempfile.mkdtemp(prefix="Agent Solis_chat_mem_")
    _mem_db = _os.path.join(_mem_tmp, "chat_memory.db")
    _proj_a = _os.path.join(_mem_tmp, "ProjeA")
    _proj_b = _os.path.join(_mem_tmp, "ProjeB")
    memory_store.reset_for_tests(_mem_db)
    try:
        globals()["generate_chat_response"] = (
            lambda messages, on_event=None, model=None, critical=True: {
                "success": True,
                "text": "ONAY",
            }
        )
        m1 = ChatSession(project_path=_proj_a)
        m1.send_message("Flappy Bird oyunu yap")  # ilk prompt -> pinned intent
        m1.begin_step("FAZ 1: iskelet kur")
        m1.record_step_result("FAZ 1 tamamlandı")
        m1.send_message("devam et")  # devam -> çapa korunur, request olarak yazılır

        # Restart simülasyonu: aynı proje için yeni oturum geri yüklenmeli.
        m2 = ChatSession(project_path=_proj_a)
        if m2._anchor_goal != "Flappy Bird oyunu yap":
            failures += 1
            print(f"[memory] FAIL: çapa geri yüklenmedi: {m2._anchor_goal!r}")
        if "FAZ 1 tamamlandı" not in list(m2._step_results):
            failures += 1
            print("[memory] FAIL: adım sonuçları geri yüklenmedi")
        if m2.memory_info().get("loaded", {}).get("intents", 0) < 1:
            failures += 1
            print("[memory] FAIL: ilk prompt (intent) kalıcı olmadı")
        if m2.get_running_step() is not None:
            failures += 1
            print("[memory] FAIL: biten adım hâlâ 'running' görünüyor")

        # Proje izolasyonu: B boş başlamalı.
        m3 = ChatSession(project_path=_proj_b)
        if m3._anchor_goal or list(m3._step_results):
            failures += 1
            print("[memory] FAIL: proje hafızası sızdı (izolasyon bozuk)")

        # enable_memory=False -> hiçbir şey yazılmamalı.
        m4 = ChatSession(project_path=_proj_b, enable_memory=False)
        m4.send_message("gizli hedef")
        m5 = ChatSession(project_path=_proj_b)
        if m5._anchor_goal:
            failures += 1
            print("[memory] FAIL: enable_memory=False olmasına rağmen yazdı")
    finally:
        globals()["generate_chat_response"] = _orig_gen
        memory_store.reset_for_tests()

    # 7) MEMORY FAZ 2: anlatım bloğu enjeksiyonu + damıtma (tek JSON çağrısı).
    _pack_tmp = tempfile.mkdtemp(prefix="Agent Solis_chat_pack_")
    _pack_db = _os.path.join(_pack_tmp, "pack_memory.db")
    _pack_proj = _os.path.join(_pack_tmp, "ProjeP")
    memory_store.reset_for_tests(_pack_db)
    try:
        captured = {}

        def _fake_pack(messages, on_event=None, model=None, critical=True):
            captured["messages"] = messages
            return {"success": True, "text": "ONAY"}

        globals()["generate_chat_response"] = _fake_pack
        s1 = ChatSession(project_path=_pack_proj)
        s1.send_message("Flappy Bird oyunu yap")
        s1.begin_step("FAZ 1: iskelet kur")
        s1.record_step_result("FAZ 1 tamamlandı: main.py oluşturuldu")
        # [7] geri çağırmasına düşecek bir anı (reply hiçbir bölümde gösterilmez).
        s1._memory.add_reply(s1._project_id, "Kota havuzu Lock ile korunuyor.")
        s1.send_message("kota havuzu nasıl çalışıyor?")

        msgs = captured["messages"]
        system_texts = [m["content"] for m in msgs if m["role"] == "system"]
        joined = "\n".join(system_texts)
        if len(system_texts) < 2 or "=== HAFIZA / PROJE DURUMU" not in joined:
            failures += 1
            print("[pack] FAIL: hafıza bloğu system rolünde enjekte edilmedi")
        if "[4] TAMAMLANAN ADIMLAR" not in joined or "[7] İLGİLİ GEÇMİŞ" not in joined:
            failures += 1
            print("[pack] FAIL: adım/ilgili geçmiş bölümleri eksik")
        pack_text = "\n".join(t for t in system_texts if "HAFIZA" in t)
        if "Flappy Bird oyunu yap" in pack_text:
            failures += 1
            print("[pack] FAIL: çapa metni hafıza bloğunda tekrar etti (dedupe)")
        if not captured.get("messages") or captured["messages"][0]["role"] != "system":
            failures += 1
            print("[pack] FAIL: ilk ileti system olmalı")

        # Damıtma: JSON dönen sahte yanıt kalıcı hafızaya yazılmalı.
        distill_payload = {
            "brief_update": "Flappy Bird klonu; iskelet kuruldu.",
            "step_title": "İskelet kurulumu",
            "facts": ["Pygame kullanılıyor."],
            "decisions": ["Fizik motoru elle yazılacak."],
            "next_steps": ["kuş hareketi", "boru üretimi"],
        }

        def _fake_distill(messages, on_event=None, model=None, critical=True):
            assert critical is False, "damıtma kritik OLMAMALI (sonsuz beklememeli)"
            return {"success": True, "text": json.dumps(distill_payload)}

        globals()["generate_chat_response"] = _fake_distill
        rep = s1.distill_step("FAZ 1 tamamlandı: main.py oluşturuldu")
        if rep.get("provider") != "gemini":
            failures += 1
            print(f"[distill] FAIL: Gemini yolu provider='gemini' olmalı: {rep}")
        if not rep.get("success") or rep.get("facts") != 1 or rep.get("decisions") != 1:
            failures += 1
            print(f"[distill] FAIL: damıtma sonucu beklenmedik: {rep}")
        if s1._memory.get_brief(s1._project_id) != "Flappy Bird klonu; iskelet kuruldu.":
            failures += 1
            print("[distill] FAIL: brief güncellenmedi")
        fd = s1._memory.get_facts_and_decisions(s1._project_id)
        if [x["kind"] for x in fd] != ["fact", "decision"]:
            failures += 1
            print(f"[distill] FAIL: fact/decision yazılmadı: {fd}")
        pend = [x["title"] for x in s1._memory.get_pending_steps(s1._project_id)]
        if pend != ["kuş hareketi", "boru üretimi"]:
            failures += 1
            print(f"[distill] FAIL: yapılacak adımlar yazılmadı: {pend}")
        if s1._memory.get_latest_done_step(s1._project_id)["title"] != "İskelet kurulumu":
            failures += 1
            print("[distill] FAIL: adım başlığı yazılmadı")

        # Damıtma: JSON olmayan yanıt -> 'parse' skipped.
        globals()["generate_chat_response"] = (
            lambda messages, on_event=None, model=None, critical=True: {
                "success": True,
                "text": "üzgünüm, JSON veremem",
            }
        )
        rep2 = s1.distill_step("başka bir adım")
        if not rep2.get("skipped") or rep2.get("reason") != "parse":
            failures += 1
            print(f"[distill] FAIL: bozuk JSON 'parse' skipped olmalı: {rep2}")

        # Damıtma: kota (skipped=True) -> 'quota' skipped, uygulama akışı durmaz.
        globals()["generate_chat_response"] = (
            lambda messages, on_event=None, model=None, critical=True: {
                "success": False,
                "skipped": True,
                "error": "all cooling",
            }
        )
        rep3 = s1.distill_step("üçüncü adım")
        if not rep3.get("skipped") or rep3.get("reason") != "quota":
            failures += 1
            print(f"[distill] FAIL: kota durumu 'quota' skipped olmalı: {rep3}")

        # Kota optimizasyonu: damıtma frekans kapısı (N adımda bir çalışır).
        gemini_calls = {"n": 0}

        def _fake_gemini_count(messages, on_event=None, model=None, critical=True):
            gemini_calls["n"] += 1
            return {"success": True, "text": json.dumps(distill_payload)}

        globals()["generate_chat_response"] = _fake_gemini_count
        config_manager.distill_every_n_steps = lambda: 2
        # Önce bir adım kaydet ki sayaç artsın; N=2 iken 1 adım -> atlanmalı.
        s1.begin_step("FAZ 2: adım")
        s1.record_step_result("FAZ 2 devam")
        rep_f = s1.distill_step("frekans kapalı iken çağrılan adım")
        if not rep_f.get("skipped") or rep_f.get("reason") != "freq":
            failures += 1
            print(f"[distill] FAIL: frekans kapısı 'freq' skipped olmalı: {rep_f}")
        if gemini_calls["n"] != 0:
            failures += 1
            print("[distill] FAIL: frekans kapısı açıkken Gemini çağrıldı")
        # İkinci adım -> sayaç N'e ulaşır; damıtma çalışır ve sayacı sıfırlar.
        s1.begin_step("FAZ 3: adım")
        s1.record_step_result("FAZ 3 devam")
        rep_f2 = s1.distill_step("frekans açık iken çağrılan adım")
        if not rep_f2.get("success") or gemini_calls["n"] != 1:
            failures += 1
            print(f"[distill] FAIL: frekans açıldığında damıtma çalışmalı: {rep_f2}")
        if s1._steps_since_distill != 0:
            failures += 1
            print("[distill] FAIL: başarılı damıtma sayaçı sıfırlamalı")
        # Sayaç sıfırlandı: hemen ardındaki tek adım tekrar 'freq' ile atlanır.
        s1.begin_step("FAZ 4: adım")
        s1.record_step_result("FAZ 4 devam")
        rep_f3 = s1.distill_step("seri ikinci adım")
        if not rep_f3.get("skipped") or rep_f3.get("reason") != "freq":
            failures += 1
            print(f"[distill] FAIL: sayaç sıfırlandıktan sonra 'freq' beklenir: {rep_f3}")
        # Frekans 1'e çekilirse her adımda damıtma çalışır.
        config_manager.distill_every_n_steps = lambda: 1
        rep_f4 = s1.distill_step("frekans=1 iken son adım")
        if not rep_f4.get("success"):
            failures += 1
            print(f"[distill] FAIL: frekans=1 her adımda damıtmalı: {rep_f4}")
    finally:
        globals()["generate_chat_response"] = _orig_gen
        config_manager.distill_every_n_steps = _o_distill_every
        memory_store.reset_for_tests()

    # 8) MEMORY FAZ 3: yerel komutlar Gemini'ye GİTMEZ + panel API + hibrit sorgu.
    _f3_tmp = tempfile.mkdtemp(prefix="Agent Solis_chat_f3_")
    _f3_db = _os.path.join(_f3_tmp, "f3_memory.db")
    _f3_proj = _os.path.join(_f3_tmp, "ProjeF3")
    memory_store.reset_for_tests(_f3_db)
    calls = {"n": 0}
    try:

        def _fake_count(messages, on_event=None, model=None, critical=True):
            calls["n"] += 1
            return {"success": True, "text": "ONAY"}

        globals()["generate_chat_response"] = _fake_count
        c1 = ChatSession(project_path=_f3_proj)
        c1.send_message("Flappy Bird oyunu yap")  # çapa
        base_calls = calls["n"]
        if base_calls != 1:
            failures += 1
            print(f"[f3] FAIL: normal mesaj Gemini'ye gitmeli (calls={base_calls})")

        # hatırla: -> pinned not; Gemini çağrısı ARTMAZ
        r = c1.send_message("hatırla: Pygame 2.5 kullanılıyor")
        if calls["n"] != base_calls:
            failures += 1
            print("[f3] FAIL: 'hatırla:' Gemini'ye gönderildi")
        if not r.get("local_command"):
            failures += 1
            print("[f3] FAIL: 'hatırla:' yerel işlenmedi")
        pinned_notes = [
            m
            for m in c1.memory_list()
            if m["pinned"] == 1 and "Pygame 2.5" in m["content"]
        ]
        if not pinned_notes:
            failures += 1
            print("[f3] FAIL: 'hatırla:' pinned not yazmadı")

        # tercih: -> global tercih; Gemini çağrısı ARTMAZ
        c1.send_message("tercih: Kod yorumları Türkçe olsun")
        if calls["n"] != base_calls:
            failures += 1
            print("[f3] FAIL: 'tercih:' Gemini'ye gönderildi")
        if not any("Türkçe" in p["content"] for p in c1.get_preferences()):
            failures += 1
            print("[f3] FAIL: 'tercih:' global tercih yazmadı")

        # unut: <şey> -> eşleşen (pinned olmayan) anıyı siler; pinned KORUNUR
        c1._memory.add_reply(c1._project_id, "silinmesi gereken kayit zzz")
        c1.send_message("unut: silinmesi gereken kayit")
        if calls["n"] != base_calls:
            failures += 1
            print("[f3] FAIL: 'unut:' Gemini'ye gönderildi")
        if any("silinmesi gereken" in m["content"] for m in c1.memory_list()):
            failures += 1
            print("[f3] FAIL: 'unut:' eşleşen anıyı silmedi")
        if pinned_notes and pinned_notes[0]["id"] not in {
            m["id"] for m in c1.memory_list()
        }:
            failures += 1
            print("[f3] FAIL: 'unut:' pinned notu sildi")

        # Komutlar çapayı BOZMAMALI.
        if c1.get_anchor_goal() != "Flappy Bird oyunu yap":
            failures += 1
            print(f"[f3] FAIL: komutlar çapayı bozdu: {c1.get_anchor_goal()!r}")

        # hafızayı temizle -> pinned dışı hepsi gider, Gemini çağrısı ARTMAZ
        c1.send_message("hafızayı temizle")
        if calls["n"] != base_calls:
            failures += 1
            print("[f3] FAIL: 'hafızayı temizle' Gemini'ye gönderildi")
        if any(m["pinned"] == 0 for m in c1.memory_list()):
            failures += 1
            print("[f3] FAIL: 'hafızayı temizle' pinned olmayanları silmedi")

        # Panel API: stats + export/import round-trip
        stats = c1.memory_stats()
        if not stats.get("enabled") or "stats" not in stats:
            failures += 1
            print(f"[f3] FAIL: memory_stats beklenmedik: {stats}")
        exported = c1.export_memory()
        if not exported or not exported.get("memories"):
            failures += 1
            print("[f3] FAIL: export_memory boş")
        c2 = ChatSession(project_path=_os.path.join(_f3_tmp, "ProjeF3b"))
        rep_imp = c2.import_memory(exported)
        if rep_imp.get("memories", 0) != len(exported["memories"]):
            failures += 1
            print(f"[f3] FAIL: import_memory sayısı: {rep_imp}")

        # Anlamsal açıkken _memory_pack hibrit yola girer (sahte sorgu vektörü).
        _orig_sem = config_manager.memory_semantic_enabled
        _orig_embed_q = memory_embedder.embed_query
        config_manager.memory_semantic_enabled = lambda: True
        memory_embedder.embed_query = lambda q, model=None: [1.0, 0.0, 0.0]
        try:
            c1._memory.set_embedding(pinned_notes[0]["id"], [1.0, 0.0, 0.0], "test-model")
            pack = c1._memory_pack()
            if "[3b] KULLANICI TERCİHLERİ" not in pack:
                failures += 1
                print("[f3] FAIL: hibrit/blok üretimi tercihleri içermedi")
        finally:
            config_manager.memory_semantic_enabled = _orig_sem
            memory_embedder.embed_query = _orig_embed_q
    finally:
        globals()["generate_chat_response"] = _orig_gen
        memory_store.reset_for_tests()

    # 9) TEK API: her mesaj doğrudan Gemini'ye gider (provider/route tutarlı).
    _g2_tmp = tempfile.mkdtemp(prefix="Agent Solis_chat_single_")
    _g2_db = _os.path.join(_g2_tmp, "single_memory.db")
    _g2_proj = _os.path.join(_g2_tmp, "ProjeSingle")
    memory_store.reset_for_tests(_g2_db)
    try:
        counts = {"gemini": 0}

        def _fake_gemini_route(messages, on_event=None, model=None, critical=True):
            counts["gemini"] += 1
            return {"success": True, "text": "GEMINI-CEVAP"}

        globals()["generate_chat_response"] = _fake_gemini_route

        g2 = ChatSession(project_path=_g2_proj)

        # "merhaba" gibi kısa bir mesaj bile (triyaj yok) Gemini'ye gider.
        rg = g2.send_message("merhaba")
        if rg.get("provider") != "gemini" or rg.get("route") != "task":
            failures += 1
            print(f"[single] FAIL: her mesaj gemini/task olmalı: {rg}")
        if counts["gemini"] != 1:
            failures += 1
            print(f"[single] FAIL: tek Gemini çağrısı beklenirdi: {counts}")

        # Görev mesajı da aynı yoldan gider (classify/triyaj artık YOK).
        rt = g2.send_message("bana bir web sitesi yap")
        if rt.get("provider") != "gemini" or counts["gemini"] != 2:
            failures += 1
            print(f"[single] FAIL: görev mesajı Gemini'ye gitmeli: {rt} {counts}")

        # Casual teşekkür de Gemini'ye gider (tek model, ikinci yol yok).
        rf = g2.send_message("teşekkürler")
        if rf.get("provider") != "gemini" or counts["gemini"] != 3:
            failures += 1
            print(f"[single] FAIL: casual mesaj da Gemini'ye gitmeli: {rf} {counts}")
    finally:
        globals()["generate_chat_response"] = _orig_gen
        memory_store.reset_for_tests()

    config_manager.distill_every_n_steps = _o_distill_every

    # 10) FAZ D: N parçalama — yeni hedef plan üretir/saklar; devam mesajı üretmez;
    #     ilerleme ve sıfırlama planı kapatır. (task_planner.plan_task patch'lenir.)
    _pl_tmp = tempfile.mkdtemp(prefix="Agent Solis_chat_plan_")
    _pl_db = _os.path.join(_pl_tmp, "plan_memory.db")
    _pl_proj = _os.path.join(_pl_tmp, "ProjePlan")
    memory_store.reset_for_tests(_pl_db)

    def _fake_gemini_quiet(messages, on_event=None, model=None, critical=True):
        return {"success": True, "text": "PLANLI-CEVAP"}

    globals()["generate_chat_response"] = _fake_gemini_quiet
    _o_plan_task = task_planner.plan_task
    _plan_calls = {"n": 0}

    def _fake_plan_task(goal, context=""):
        _plan_calls["n"] += 1
        return {
            "parts": 4,
            "steps": [
                {"no": i, "title": "parça %d" % i, "scope": "", "deliverable": ""}
                for i in range(1, 5)
            ],
            "fallback": False,
            "goal": goal,
        }

    task_planner.plan_task = _fake_plan_task
    try:
        pl = ChatSession(project_path=_pl_proj)

        # Yeni hedef -> plan üretilir + sonuçta "plan" anahtarı gelir.
        r1 = pl.send_message("blog sitesi yap")
        if not isinstance(r1.get("plan"), dict) or r1["plan"].get("parts") != 4:
            failures += 1
            print(f"[plan] FAIL: yeni hedef sonucu plan içermeli: {r1.get('plan')}")
        if _plan_calls["n"] != 1:
            failures += 1
            print(f"[plan] FAIL: tek plan çağrısı beklenirdi: {_plan_calls}")
        st = pl.get_plan()
        if not st or st.get("parts") != 4 or st.get("current_part") != 1:
            failures += 1
            print(f"[plan] FAIL: plan hafızaya yazılmalı: {st}")

        # "devam et" YENİ plan üretmez (aynı hedef).
        pl.send_message("devam et")
        if _plan_calls["n"] != 1:
            failures += 1
            print(f"[plan] FAIL: devam mesajı plan üretmemeli: {_plan_calls}")

        # Soru da plan üretmez (çapa korunur).
        pl.send_message("hangi veritabanını kullanacağız?")
        if _plan_calls["n"] != 1:
            failures += 1
            print(f"[plan] FAIL: soru plan üretmemeli: {_plan_calls}")

        # İlerleme: 1->2->3->4; 4 sonrası bitiş (None) + aktif plan kalkar.
        for expected in (2, 3, 4):
            got = pl.advance_plan()
            if got != expected:
                failures += 1
                print(f"[plan] FAIL: advance {expected} beklenirdi, geldi {got}")
        if pl.advance_plan() is not None:
            failures += 1
            print("[plan] FAIL: son parça sonrası None (bitti) beklenirdi")
        if pl.get_plan() is not None:
            failures += 1
            print("[plan] FAIL: biten plan artık aktif olmamalı")

        # Yeni hedef eski planı kapatıp yenisini açar (tek aktif plan).
        r2 = pl.send_message("fatura takip programı yaz")
        if not isinstance(r2.get("plan"), dict) or _plan_calls["n"] != 2:
            failures += 1
            print(f"[plan] FAIL: yeni hedef yeni plan üretmeli: {r2.get('plan')}")
        st2 = pl.get_plan()
        if not st2 or st2.get("goal") != "fatura takip programı yaz":
            failures += 1
            print(f"[plan] FAIL: tek aktif plan güncellenmeli: {st2}")

        # "sıfırla": plan ÜRETİLMEZ ve aktif plan kapanır.
        r3 = pl.send_message("sıfırla")
        if not r3.get("success"):
            failures += 1
            print(f"[plan] FAIL: sıfırlama başarılı olmalı: {r3}")
        if _plan_calls["n"] != 2:
            failures += 1
            print(f"[plan] FAIL: sıfırlama plan üretmemeli: {_plan_calls}")
        if pl.get_plan() is not None:
            failures += 1
            print("[plan] FAIL: sıfırlama aktif planı kapatmalı")

        # Bellek kapalıysa plan ÜRETİLMEZ (RAM oturumuna yazılmaz).
        ram = ChatSession(project_path=_pl_proj, enable_memory=False)
        rr = ram.send_message("blog sitesi yap")
        if rr.get("plan") is not None:
            failures += 1
            print(f"[plan] FAIL: belleksiz oturumda plan olmamalı: {rr.get('plan')}")
    finally:
        task_planner.plan_task = _o_plan_task
        globals()["generate_chat_response"] = _orig_gen
        memory_store.reset_for_tests()

    if failures:
        raise SystemExit(f"chat_service self-test FAIL (hata sayısı={failures})")
    print(
        "[OK] chat_service self-test: çapa + kayar pencere + kalıcı hafıza "
        "(Faz 1+2+3) + tek API yolu + FAZ D N parçalama geçti."
    )

if __name__ == "__main__":
    _self_test()
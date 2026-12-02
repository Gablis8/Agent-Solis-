# -*- coding: utf-8 -*-
"""Evil Mode — asamali uretim motoru (S1-S5).

Her asama AYRI bir Groq (GPT-OSS-120B) cagrisidir; ciktisi proje klasorune
dosya olarak yazilir ve checkpoint'lenir. Asamalar arasina yalnizca OZET
tasinir (token verimliligi, gereksinim §7).

  S1 Kesif    -> 10-kesif.md            (arastirma destekli problem adaylari)
  S2 Fikir    -> 20-fikir.md            (12 soruluk girisimci degerlendirmesi + imza)
  S3 Dogrulama-> 30-pazar-analizi.md    (rakip analizi + farklilasma; zorunlu web arastirmasi)
  S4 Tasarim  -> 40-urun-tanimi.md      (16 baslikli tam urun tanimi)
  S5 Prompt   -> 50-agentspace-prompt.md(Agent Solis baslangic promptu + kalite kontrolu)

Kurallar:
  - Asama basarisizligi: 2 tekrar -> sonra `hatali`; dongu durur (kontrolsuz
    uretim yok, gereksinim §8).
  - Kota hatasi (429/anahtar yok) -> `kota_bekliyor`; yeni fikir uretilmez.
  - S2 sonrasi DEDUPE: benzer fikir (Jaccard >= 0.7 veya GPT-OSS hakem "EVET")
    reddedilir; en fazla 2 red/gun.
  - Urun tasarimi olgunlasmadan (S5 tamamlanmadan) Agent Solis'e aktarim YOK.

Offline self-test: python -m backend.evil.evil_stages
"""

import json
import logging
import os
import re
import time

from backend.evil import (
    evil_config,
    evil_groq_client,
    evil_prompt,
    evil_research,
    evil_state,
)

logger = logging.getLogger(__name__)

ASAMALAR = ("S1", "S2", "S3", "S4", "S5")
_MAX_TEKRAR = 2          # asama basarisizliginda yeniden deneme
_JACCARD_ESIK = 0.7      # bu ustu benzerlik -> red (hakeme gerek yok)
_HAKEM_ESIK = 0.2        # bu arasi benzerlik -> GPT-OSS hakem karari
_OZET_KARAKTER = 1200    # asamalar arasi ozet uzunlugu

_TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _norm(metin):
    return (metin or "").translate(_TR_FOLD).lower()


def _ozet(metin, uzunluk=_OZET_KARAKTER):
    """Onceki asama ciktisinin ozeti (baglam tasimak icin)."""
    text = re.sub(r"\s+", " ", str(metin or "")).strip()
    return text if len(text) <= uzunluk else text[: uzunluk - 3].rstrip() + "..."


# ---------------------------------------------------------------------------
# Asama sistem promptlari
# ---------------------------------------------------------------------------

_S1_SISTEM = """Sen deneyimli bir girisimci ve urun arastirmacisisin.
Gorevin: gercek KULLANICI PROBLEMLERINI kesfetmek. Rastgele uygulama fikri
URETME; gozlemlenebilir, onemli ve cozulmemis ihtiyaclara odaklan.

3-5 PROBLEM ADAYI uret. Her aday su bolumle baslasin: "## PROBLEM ADAYI N: <baslik>"
ve altinda su sorulari cevapla:
- Problem nedir?
- Kim yasiyor? (hedef kesim)
- Simdi nasil cozuluyor?
- Mevcut cozum neden yetersiz?
- KAYNAK: <kaynak URL veya "dogrulanmadi — arastirilacak">

KURALLAR:
- Sana verilen arastirma bulgularindaki GERCEK URL'leri kaynak olarak kullan.
- Uydurma URL yazma. Kanitin yoksa "dogrulanmadi — arastirilacak" de.
- CESITLILIK (kritik): adaylar EN AZ 3 FARKLI sektorden olsun; daha once
  islenen alanlara tekrar girme (sana verilen baglamda gecen alanlar).
- Ciktilar Turkce markdown olsun; sadece problem adaylarini uret, urun fikri
  secimini bir sonraki adima birak."""

_S2_SISTEM = """Sen deneyimli bir girisimci ve urun yoneticisisin.
Gorevin: verilen problem adaylarindan TEK bir urun fikri secegini olgunlastirmak.

Asagidaki 12 soruyu secilen fikir icin tek tek cevapla (her soru "### S. <soru>"
basiyla):
1. Bu urun hangi problemi cozuyor?
2. Bu problemi kim yasiyor?
3. Hedef kullanici kitlesi kim?
4. Bu problem gercekten onemli mi?
5. Kullanicilar simdi bu problemi nasil cozuyor?
6. Mevcut cozumler neden yetersiz?
7. Mevcut urunlerden nasil daha iyi olabiliriz?
8. Kullanici neden bizim urunumuzu tercih etsin?
9. Urunun temel deger onerisi nedir?
10. MVP surumunde hangi ozellikler bulunmali?
11. Urun teknik acidan gerceklestirilebilir mi?
12. Tek bir gelistirici, AI yardimiyla bu uretimi yapabilir mi?

Cikti bolumleri (BUYUK HARFLE):
## ÜRÜN FİKRİ
## GİRİŞİMCİ DEĞERLENDİRME
## DEĞER ÖNERİSİ
## MVP KAPSAMI
## TEKNİK FİZİBİLİTE

EN SONTA mutlaka su bicimde tek bir JSON blogu ekle (baska JSON yok):
```json
{"urun_adi": "...", "problem_alani": "...", "hedef_kitle": "...", "anahtar_kelimeler": ["...", "...", "...", "...", "..."], "problem": "...", "cozum_yaklasimi": "...", "ana_ozellikler": ["...", "...", "..."], "alan": "sektor adi"}
```
alanlar: `problem` (tek cumle), `cozum_yaklasimi` (urunu farkli kilan yaklasim),
`ana_ozellikler` (3-5 adet), `alan` (sektor: saglik, egitim, lojistik...).
anahtar_kelimeler: 5-8 adet, kucuk harf, tek kelimelik veya ikili ifadeler.

TEKRAR KURALLARI (kritik): sana verilen ONCEKI URUNLER listesindeki urunlerle
AYNI problem alanina girme. Farkli bir alana odaklan; ayni alana girmek
zorundaysan yaklasiminin NEDEN farkli oldugunu acikca kanitla.
Dil: Turkce. Kod yazma."""

_S3_SISTEM = """Sen deneyimli bir pazar arastirmacisisin.
Gorevin: secilen urun fikri icin PAZAR DOGRULAMASI yapmak. Kendi varsayimlarini
gercek bilgi gibi sunma (gereksinim: dogrulanmamis varsayimlar acikca isaretlenir).

Asagidaki arastirma bulgularini (gercek kaynak URL'li) kullan. Bulgu yoksa
bilginle devam et ama o iddialari isaretle.

Cikti bolumleri (BUYUK HARFLE):
## RAKİP ANALİZİ
Her rakip icin: ad, nasil calisiyor, guclu/zayif yanlari, fiyat/erişim.
## MEVCUT ÇÖZÜMLERİN YETERSİZLİKLERİ
## FARKLILAŞMA STRATEJİSİ
## DOĞRULANMIŞ BİLGİ / VARSAYIMLAR
Iki alt liste: "DOĞRULANMIŞ (kaynaklı)" ve "⚠️ VARSAYIM (doğrulanmadı)".

KURALLAR:
- Kaynak URL'li her iddia icin URL'yi yaz.
- Dogrulanmamis her iddianin BASINA "⚠️ VARSAYIM" etiketi koy.
- Dil: Turkce. Kod yazma."""

_S4_SISTEM = """Sen deneyimli bir urun yoneticisisin.
Gorevin: onceki asamalardaki urun tanimini OLUGUN bir URUN TANIMI belgesine
donusturmek. Icerikte celiski olmasin; MVP kapsamini gercekci tut.

Cikti TAM OLARAK su 16 bolumu icersin (her biri "## " ile BUYUK HARF baslik):
## ÜRÜN VİZYONU
## ÇÖZÜLEN PROBLEM
## HEDEF KULLANICILAR
## DEĞER ÖNERİSİ
## RAKİP ANALİZİ ÖZETİ
## FARKLILAŞMA STRATEJİSİ
## ÜRÜNÜN ÇALIŞMA MANTIĞI
## KULLANICI AKIŞLARI
## TEMEL ÖZELLİKLER
## İLERİ SEVİYE ÖZELLİKLER
## MVP KAPSAMI
## TEKNİK BEKLENTİLER
## PERFORMANS GEREKSİNİMLERİ
## KULLANICI ARAYÜZÜ BEKLENTİLERİ
## GELİŞTİRME AŞAMALARI
## BAŞARI KRİTERLERİ

KULLANICI AKIŞLARI bolumunde ana akislari adim adim tarif et.
GELİŞTİRME AŞAMALARI bolumunde gelistirmenin genel sirasini oner.
Dil: Turkce. Kod yazma."""

_KESIF_SORGULARI = (
    ("I wish there was a tool that", ["smallbusiness", "productivity"]),
    ("most annoying repetitive task software", ["Entrepreneur", "freelance"]),
)

# FIX-2 (tekrar onleme): sektor havuzu — her dongude farkli alanlardan aday
# istenir; islenen alanlar indeksten okunup S1'e "tekrar girme" diye verilir.
_SEKTOR_HAVUZU = (
    "saglik operasyonlari",
    "egitim",
    "yerel ticaret",
    "lojistik",
    "insan kaynaklari",
    "tarim",
    "emlak",
    "hukuk operasyonlari",
    "uretim",
    "perakende",
    "finansal islemler",
    "ulasim",
    "enerji yonetimi",
    "etkinlik organizasyonu",
)

# FIX-1: hakem sistemi — kelime farki kurtarmasin diye URUN OZETLERI karsilastirilir.
HAKEM_SISTEM = """Sen urun tekrari hakemisin. YENI fikri ONCEKI URUNLERLE karsilastir.
Kural (DENGE):
- AYNI urun ya da neredeyse ayni cozum -> "ayni"
- AYNI problemi temelde AYNI yolla cozen -> "cok_benzer"
- AYNI problem alani ama anlamli farkli yaklasim/kitle/ozellik -> "farkli" (gec)
Yalnizca su JSON'u don (baska metin yok):
{"karar": "ayni"|"cok_benzer"|"farkli", "eslesen": "slug", "gerekce": "tek cumle"}"""


def _urun_ozeti(kayit):
    """Urunun kisa kimlik ozeti — hakem karsilastirmasinda kullanilir (FIX-1).

    Eski kayitlarda `ozet` yoksa `imza` alanlarindan turetilir (gecis uyumu).
    """
    oz = (kayit or {}).get("ozet") or {}
    imza = (kayit or {}).get("imza") or {}
    problem = oz.get("problem") or imza.get("problem_alani") or ""
    cozum = oz.get("cozum_yaklasimi") or ""
    ozellikler = ", ".join([str(x) for x in (oz.get("ana_ozellikler") or [])][:5])
    alan = oz.get("alan") or ""
    return "problem: %s | yaklasim: %s | ozellikler: %s | alan: %s" % (
        problem,
        cozum,
        ozellikler,
        alan,
    )


def _indeks_alanlari(indeks):
    """Indekste islenmis alan/sektor listesi (tekrar onleme — FIX-2)."""
    alanlar = []
    for k in indeks or []:
        alan = ((k or {}).get("ozet") or {}).get("alan") or (
            (k or {}).get("imza") or {}
        ).get("problem_alani") or ""
        alan = str(alan).strip()
        if alan and alan not in alanlar:
            alanlar.append(alan)
    return alanlar


def _s1_ek_bolumu(indeks):
    """S1 baglami: islenen alanlar + sektor havuzu + cesitlilik kurallari (FIX-2)."""
    islenen = _indeks_alanlari(indeks)
    satirlar = []
    if islenen:
        satirlar.append("DAHA ONCE ISLENEN ALANLAR (tekrar girme): " + "; ".join(islenen[:10]))
    satirlar.append("SEKTOR HAVUZU (farkli sektorlerden aday bul): " + "; ".join(_SEKTOR_HAVUZU))
    satirlar.append("KURAL: adaylar EN AZ 3 FARKLI sektorden olsun.")
    return "\n".join(satirlar)


def _s2_ek_bolumu(indeks):
    """S2 baglami: onceki urunlerin tek satirlik listesi (tekrar onleme — FIX-2)."""
    satirlar = []
    for k in (indeks or [])[-10:]:
        satirlar.append("- %s | %s" % ((k or {}).get("slug", "?"), _urun_ozeti(k)))
    if not satirlar:
        return ""
    return (
        "ONCEKI URUNLER (bunlarla ayni alana girme; gireceksen neden farkli "
        "oldugunu kanitla):\n" + "\n".join(satirlar)
    )


# ---------------------------------------------------------------------------
# Groq cagri katmani
# ---------------------------------------------------------------------------

# Son cagri zamani (FIX-1: asamalar arasi nefes araligi icin).
_son_cagri_zamani = {"t": 0.0}


def _nefes_al(simdi=None, uyu=None):
    """Çağrılar arası minimum nefes aralığı (burst kırar; rate-limit dostu).

    `evil_cagri_araligi_sn` (varsayılan 3 sn) kadar bekler; asla istisna atmaz.
    """
    simdi = simdi or time.time
    uyu = uyu or time.sleep
    try:
        aralik = float(evil_config.get_evil_cagri_araligi_sn())
        kalan = _son_cagri_zamani["t"] + aralik - simdi()
        if kalan > 0:
            uyu(kalan)
    except Exception:
        logger.debug("cagri nefesi atlandi", exc_info=True)
    _son_cagri_zamani["t"] = simdi()


def _asama_reasoning(asama):
    """Aşama için reasoning eforu: S4 (en yapısal/uzun çıktı) 'low'ken 'medium'.

    Kullanıcı `evil_reasoning_effort` ile tabanı değiştirebilir; S4 yalnızca
    taban 'low'ken bir üst efora çıkar (FIX-2: thinking bütçeyi yemesin).
    """
    taban = evil_config.get_evil_reasoning_effort()
    if str(asama or "").upper() == "S4" and taban == "low":
        return "medium"
    return taban


def _cagri(sistem, kullanici, asama, json_mode=False, max_tokens=None):
    """Tek Groq cagrisi. {"success", "metin" | "hata", "kota", "retry_after_sn"} doner.

    FIX-2: `max_tokens` asamaya gore verilir (S4/S5 2x); `reasoning_effort`
    asamaya gore gonderilir (thinking butceyi bolmesin diye).
    """
    _nefes_al()
    try:
        res = evil_groq_client.chat(
            [
                {"role": "system", "content": sistem},
                {"role": "user", "content": kullanici},
            ],
            temperature=0.6,
            max_tokens=max_tokens or evil_config.get_evil_stage_max_tokens(asama),
            json_mode=json_mode,
            reasoning_effort=_asama_reasoning(asama),
            stage=asama,
        )
    except Exception as e:  # asla beklenmez; yine de akisi kirma
        logger.warning("Groq çağrısı beklenmeyen hata: %s", e)
        return {"success": False, "hata": str(e), "kota": False, "anahtar_hatasi": False, "retry_after_sn": None}
    if res.get("success"):
        return {"success": True, "metin": res.get("text", "")}
    # FIX-3 (Bug #7): kota ve anahtar hatasi AYRIDIR. `reason` alanindan
    # ayirt edilir; eski `skipped` tek basina kota sayilmaz (geriye donuk
    # uyum: reason yoksa skipped=True kota olarak yorumlanir).
    reason = str(res.get("reason") or ("kota" if res.get("skipped") else "hata"))
    return {
        "success": False,
        "hata": res.get("error", "bilinmeyen hata"),
        "kota": reason == "kota",
        "anahtar_hatasi": reason in ("anahtar_yok", "gecersiz_anahtar"),
        "retry_after_sn": res.get("retry_after_sn"),
    }


def _json_blok_ayikla(metin):
    """Metindeki son JSON blogunu ayiklar (```json ...``` veya duz {...})."""
    if not metin:
        return None
    fences = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", str(metin), re.S)
    adaylar = fences or re.findall(r"\{[^{}]*\}", str(metin), re.S)
    for aday in reversed(adaylar):
        try:
            data = json.loads(aday)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Asama dogrulamalari
# ---------------------------------------------------------------------------

def _dogrula_s1(metin):
    eksik = []
    norm = _norm(metin)
    if len(re.findall(r"problem aday", norm)) < 2:
        eksik.append("en az 2 '## PROBLEM ADAYI' bölümü")
    if "kaynak" not in norm:
        eksik.append("'KAYNAK:' satırları")
    return eksik


def _dogrula_s2(metin):
    eksik = []
    norm = _norm(metin)
    for kelime in ("urun fikri", "deger onerisi", "mvp"):
        if kelime not in norm:
            eksik.append("'%s' bölümü" % kelime)
    blok = _json_blok_ayikla(metin)
    if not blok:
        eksik.append("son JSON bloğu")
    else:
        # FIX-1: kimlik ozeti alanlari (hakem karsilastirmasi icin zorunlu).
        for anahtar in (
            "urun_adi",
            "problem_alani",
            "hedef_kitle",
            "anahtar_kelimeler",
            "problem",
            "cozum_yaklasimi",
            "ana_ozellikler",
        ):
            if not blok.get(anahtar):
                eksik.append("JSON alanı: %s" % anahtar)
    return eksik


def _dogrula_s3(metin):
    eksik = []
    norm = _norm(metin)
    for kelime in ("rakip", "farklilasma"):
        if kelime not in norm:
            eksik.append("'%s' bölümü" % kelime)
    return eksik


def _dogrula_s4(metin):
    eksik = []
    norm = _norm(metin)
    # Alt-dize kontrolleri cogul eklerden etkilenmeyecek kisa koklerle yapilir.
    for kelime in ("vizyon", "hedef kullanici", "kullanici akis", "mvp", "basari kriter"):
        if kelime not in norm:
            eksik.append("'%s' bölümü" % kelime)
    return eksik


def _dogrula_s5(metin, urun_adi=None):
    sonuc = evil_prompt.kalite_kontrol(metin, urun_adi)
    return list(sonuc.get("eksikler") or [])


_DOGRULAYICILAR = {
    "S1": _dogrula_s1,
    "S2": _dogrula_s2,
    "S3": _dogrula_s3,
    "S4": _dogrula_s4,
    "S5": _dogrula_s5,
}


# ---------------------------------------------------------------------------
# Asama uretimi
# ---------------------------------------------------------------------------

def _asama_uret(ad, klasor, baglam, ek_bolum="", urun_adi=None):
    """Tek asamayi uretir, dogrular ve dosyaya yazar.

    - Basarisiz cikti -> 2 tekrar (eksik listesi geri bildirim olarak gider).
    - S5'te eksik cikti -> 1 duzeltme turu (evil_prompt.duzeltme_talebi).
    - FIX-4: S5'in sistem promptu `urun_adi` ile kurulur (kimlik sizintisi
      onlenir); dogrulamasi da urun adina gore yapilir.
    Donus: {"success", "metin", "hata", "kota"}.
    """
    if ad == "S5":
        sistem = evil_prompt.s5_sistem(urun_adi)
        dogrula = lambda metin: _dogrula_s5(metin, urun_adi)
    else:
        sistem = _SISTEMLER[ad]
        dogrula = _DOGRULAYICILAR[ad]
    return _asama_uret_impl(ad, sistem, dogrula, klasor, baglam, ek_bolum)


def _asama_uret_impl(ad, sistem, dogrula, klasor, baglam, ek_bolum):
    def _user(ek):
        parcalar = []
        if baglam:
            parcalar.append("Onceki asamalarin ozeti:\n%s\n" % baglam)
        if ek_bolum:
            parcalar.append("%s\n" % ek_bolum)
        parcalar.append("GOREV: %s asamasini uret. Asagidaki sistem kurallarina uy." % ad)
        if ek:
            parcalar.append("\nGERI BILDIRIM (duzelt):\n%s" % ek)
        return "\n".join(parcalar)

    metin = ""
    hata = ""
    kota = False
    retry_after = None  # FIX-1: 429 bekleme suresi dongu katmanina aktarilir.
    # S5: 1 duzeltme turu (ilk + duzeltme = 2 deneme); diger asamalar: 1+2 tekrar.
    toplam = 2 if ad == "S5" else _MAX_TEKRAR + 1
    for deneme in range(toplam):
        if ad == "S5" and deneme == 1 and metin:
            # S5: eksik bolumler icin 1 duzeltme turu (onceki ciktiyla birlikte).
            kullanici = _user("") + "\n\nBIR ONCEKI DENEME:\n" + metin + "\n\n" + evil_prompt.duzeltme_talebi(hata)
        else:
            kullanici = _user(hata)
        cikti = _cagri(sistem, kullanici, ad)
        if not cikti.get("success"):
            hata, kota = cikti.get("hata", "bilinmeyen hata"), bool(cikti.get("kota"))
            retry_after = cikti.get("retry_after_sn")
            anahtar = bool(cikti.get("anahtar_hatasi"))
            if kota or anahtar:
                # Kota/anahtar hatasinda tekrarlamak anlamsiz: hemen don.
                return {
                    "success": False,
                    "metin": "",
                    "hata": hata,
                    "kota": kota,
                    "anahtar_hatasi": anahtar,
                    "retry_after_sn": retry_after,
                }
            continue
        metin = cikti.get("metin", "")
        eksik = dogrula(metin)
        if not eksik:
            dosya_ad = evil_state.ASAMA_DOSYALARI[ad]
            try:
                with open(os.path.join(klasor, dosya_ad), "w", encoding="utf-8") as f:
                    f.write(metin.rstrip() + "\n")
            except Exception as e:
                return {"success": False, "metin": metin, "hata": "Dosya yazılamadı: %s" % e, "kota": False, "retry_after_sn": None}
            return {"success": True, "metin": metin, "hata": "", "kota": False}
        hata = "Eksik bolumler: " + ", ".join(eksik)
    return {"success": False, "metin": metin, "hata": hata or "asama ciktisi gecersiz", "kota": kota, "anahtar_hatasi": False, "retry_after_sn": retry_after}


_SISTEMLER = {
    "S1": _S1_SISTEM,
    "S2": _S2_SISTEM,
    "S3": _S3_SISTEM,
    "S4": _S4_SISTEM,
    "S5": evil_prompt.S5_SISTEM,
}


# ---------------------------------------------------------------------------
# Arastirma destekli kesif (S1) ve dogrulama (S3)
# ---------------------------------------------------------------------------

def _kesif_arastirmasi():
    """S1 icin genel problem kesif taramasi (kaynakli bulgular)."""
    bulgular = []
    for sorgu, sublar in _KESIF_SORGULARI:
        try:
            bulgular.extend(evil_research.arastir(sorgu, subreddits=sublar, limit=3))
        except Exception as e:
            logger.info("Keşif araması atlandı: %s", e)
    tek = {}
    for b in bulgular[:8]:
        url = (b or {}).get("url")
        if url and url not in tek:
            tek[url] = b
    return list(tek.values())


def _bulgu_ozeti(bulgular):
    """Bulgulari prompt icin kisa, kaynakli listeye cevirir."""
    satirlar = []
    for b in bulgular or []:
        satirlar.append(
            "- [%s](%s) — %s"
            % ((b or {}).get("baslik", ""), (b or {}).get("url", ""), evil_research.ozetle((b or {}).get("ozet", ""), 140))
        )
    return "\n".join(satirlar) if satirlar else "(arastirma bulgusu yok — iddialari '⚠️ VARSAYIM' olarak isaretle)"


def _hakem_karari(ozet, indeks):
    """(karar, eslesen_slug, gerekce) — DENGE hakemi (FIX-1).

    Yeni fikir, onceki urunlerin OZETLERIYLE karsilastirilir (kelime farki
    kurtarmasin diye). Kararlar: "ayni" | "cok_benzer" (ikisi de RED) |
    "farkli" (gec). Hakem calismazsa "farkli" doner — Jaccard sonucuna
    guvenilir, uretim durmaz.
    """
    try:
        oncekiler = []
        for k in (indeks or [])[-10:]:
            oncekiler.append("- %s | %s" % ((k or {}).get("slug", "?"), _urun_ozeti(k)))
        yeni = _urun_ozeti({"ozet": ozet or {}})
        kullanici = "YENI FIKIR:\n%s\n\nONCEKI URUNLER:\n%s" % (
            yeni,
            "\n".join(oncekiler) or "(yok)",
        )
        cikti = _cagri(HAKEM_SISTEM, kullanici, "dedupe-hakem", json_mode=True, max_tokens=400)
        if not cikti.get("success"):
            return "farkli", "", "hakem calismadi — Jaccard sonucuna guvenildi"
        blok = _json_blok_ayikla(cikti.get("metin", "")) or {}
        karar = str(blok.get("karar") or "farkli").strip().lower()
        if karar not in ("ayni", "cok_benzer", "farkli"):
            karar = "farkli"
        return karar, str(blok.get("eslesen") or ""), str(blok.get("gerekce") or "")
    except Exception:
        return "farkli", "", "hakem hatasi"


def _benzerlik_kontrol(imza, indeks, ozet=None):
    """(sonuc, eslesen_slug, gerekce). sonuc: 'benzersiz' | 'reddedildi'.

    FIX-1 (denge): Jaccard yalnizca BIREBIR KOPYA suzgecidir (>= 0.7 -> aninda
    red, hakem cagirmadan). Diger TUM durumlarda GPT-OSS hakem, urun
    ozetlerine bakarak karar verir — boylece ayni urunun farkli kelimelerle
    anlatimi yakalanir.
    """
    en_yuksek, en_kayit = 0.0, None
    for kayit in indeks or []:
        skor = evil_state.benzerlik(imza, (kayit or {}).get("imza") or {})
        if skor > en_yuksek:
            en_yuksek, en_kayit = skor, (kayit or {})
    en_slug = (en_kayit or {}).get("slug", "")
    if en_yuksek >= _JACCARD_ESIK:
        return "reddedildi", en_slug, "birebir benzer (Jaccard %.2f)" % en_yuksek
    if not indeks:
        return "benzersiz", "", ""
    karar, eslesen, gerekce = _hakem_karari(ozet, indeks)
    if karar in ("ayni", "cok_benzer"):
        return "reddedildi", eslesen or en_slug, gerekce or ("hakem: %s" % karar)
    return "benzersiz", eslesen or en_slug, gerekce or "hakem: farkli"


# ---------------------------------------------------------------------------
# Ana uretim dongusu (S1 -> S5)
# ---------------------------------------------------------------------------

def asamalari_uret(max_red=5):
    """Bir fikri bastan sona uretir: 5 dokuman + kaynaklar + prompt.

    Donus: {"success", "klasor", "slug", "prompt_yolu", "reddedilen", "hata", "kota"}.
    ISTEK DIŞI istisna firlatmaz; hata durumunda durum `hatali`ya gecer.

    Faz 6: checkpoint'te yarim kalmis fikir varsa (kota hatasi veya kopma)
    once ONU tamamlar; yeni fikir uretmez.

    NOT (13.11.2026 kullanici karari): gelistirme suruyorken uretim engeli
    KALDIRILDI — BASLAT her zaman yeni fikir/dongu baslatabilir (sessiz gecis).
    `max_red` = gunluk BENZERLIK red limiti (FIX-2: daha cesitli fikir uretsin
    diye yuksek; cunku artik dedupe anlamsal — daha cok red olabilir).
    """
    yarim = _yarim_fikir_klasoru()
    if yarim:
        slug = os.path.basename(os.path.normpath(yarim))
        evil_state.fikir_baslat(slug, yarim, sayac_artir=False)
        sonuc = _fikir_kosu(yarim, devam=True)
        sonuc.setdefault("klasor", yarim)
        sonuc.setdefault("slug", slug)
        return _devam_sonucu(sonuc)

    red_sayaci = 0
    while True:
        klasor, slug = evil_state.proje_klasoru_olustur("aday")
        evil_state.fikir_baslat(slug, klasor)
        sonuc = _fikir_kosu(klasor)
        if sonuc.get("reddedildi"):
            red_sayaci += 1
            klasor = sonuc.get("klasor", klasor)
            slug = sonuc.get("slug", slug)
            evil_state.fikir_kapat("reddedildi")
            evil_state.indekse_ekle(
                {
                    "slug": slug,
                    "imza": sonuc.get("imza") or {},
                    "ozet": sonuc.get("ozet") or {},
                    "sonuc": "reddedildi",
                    "klasor": klasor,
                }
            )
            evil_state.proje_durumu_yaz(
                klasor,
                "REDDEDILDI — benzer fikir: %s (%s) [deneme %d]"
                % (sonuc.get("eslesen", "?"), sonuc.get("gerekce", ""), red_sayaci),
            )
            if red_sayaci >= max_red:
                evil_state.hata_kaydet("Bugünlük benzer fikir limiti doldu (%d red)." % red_sayaci)
                evil_state.gec(evil_state.HATALI)
                return {
                    "success": False,
                    "klasor": klasor,
                    "slug": slug,
                    "hata": "Benzer fikir limiti doldu (%d red)." % red_sayaci,
                    "kota": False,
                    "reddedilen": red_sayaci,
                }
            continue  # yeni fikir dene

        if not sonuc.get("success"):
            kota = bool(sonuc.get("kota"))
            anahtar = bool(sonuc.get("anahtar_hatasi"))
            klasor = sonuc.get("klasor", klasor)
            slug = sonuc.get("slug", slug)
            if kota or anahtar:
                # FIX-3 (Bug #7): kota/anahtar hatasinda fikir KAPANMAZ —
                # anahtar eklenince/pencere acilinca checkpoint'ten devam edilir.
                evil_state.hata_kaydet(sonuc.get("hata", ""))
                if kota:
                    evil_state.gec(evil_state.KOTA_BEKLIYOR)
                    evil_state.proje_durumu_yaz(klasor, "KOTA BEKLİYOR — %s" % sonuc.get("hata", ""))
                else:
                    evil_state.gec(evil_state.HATALI)
                    evil_state.proje_durumu_yaz(
                        klasor,
                        "ANAHTAR HATASI — %s (API GİR'den Groq anahtarı ekleyip BAŞLAT ile devam edin)" % sonuc.get("hata", ""),
                    )
                return {
                    "success": False,
                    "klasor": klasor,
                    "slug": slug,
                    "hata": sonuc.get("hata", "asama hatasi"),
                    "kota": kota,
                    "anahtar_hatasi": anahtar,
                    "retry_after_sn": sonuc.get("retry_after_sn"),
                    "reddedilen": red_sayaci,
                }
            evil_state.fikir_kapat("basarisiz")
            evil_state.indekse_ekle(
                {"slug": slug, "imza": sonuc.get("imza") or {}, "sonuc": "basarisiz", "klasor": klasor}
            )
            evil_state.proje_durumu_yaz(klasor, "BASARISIZ — %s" % sonuc.get("hata", ""))
            evil_state.hata_kaydet(sonuc.get("hata", ""))
            evil_state.gec(evil_state.KOTA_BEKLIYOR if kota else evil_state.HATALI)
            return {
                "success": False,
                "klasor": klasor,
                "slug": slug,
                "hata": sonuc.get("hata", "asama hatasi"),
                "kota": kota,
                "reddedilen": red_sayaci,
            }

        # Basarili: S5 tamamlandi -> prompt_hazir.
        evil_state.fikir_kapat("uretildi")
        evil_state.indekse_ekle(
            {
                "slug": sonuc.get("slug", slug),
                "imza": sonuc.get("imza") or {},
                "ozet": sonuc.get("ozet") or {},
                "sonuc": "uretildi",
                "klasor": sonuc.get("klasor", klasor),
            }
        )
        evil_state.proje_durumu_yaz(
            sonuc.get("klasor", klasor),
            "PROMPT_HAZIR — teslim bekliyor.\nPrompt: 50-agentspace-prompt.md",
        )
        return {
            "success": True,
            "klasor": sonuc.get("klasor", klasor),
            "slug": sonuc.get("slug", slug),
            "prompt_yolu": os.path.join(sonuc.get("klasor", klasor), evil_state.ASAMA_DOSYALARI["S5"]),
            "reddedilen": red_sayaci,
            "hata": "",
            "kota": False,
        }


_ASAMA_SIRASI = ("S1", "S2", "S3", "S4", "S5")


def _dosya_oku(klasor, ad):
    """Asama dosyasini okur (yoksa bos metin; asla istisna atmaz)."""
    try:
        with open(os.path.join(klasor, evil_state.ASAMA_DOSYALARI[ad]), "r", encoding="utf-8") as f:
            return f.read()
    except Exception:
        return ""


def _yarim_fikir_klasoru():
    """Checkpoint'te yarim kalmis fikir varsa klasor yolunu dondurur (yoksa None).

    Kullanici 'ATLA' / yeniden BAŞLAT dediginde sistem bu fikirden devam eder;
    yeni fikir uretmez (kota hatasinda fikir kapanmadigi icin kota sonrasi da
    ayni fikirden surer).
    """
    try:
        bilgi = evil_state.resume_bilgisi()
        fikir = bilgi.get("aktif_fikir") or {}
        klasor = str(fikir.get("klasor") or "")
        if klasor and os.path.isdir(klasor):
            return klasor
    except Exception:
        pass
    return None


def _fikir_kosu(klasor, devam=False):
    """Tek fikir icin S1..S5 kosusu. {'success'...} doner; reddedildi bayragi tasir.

    - `devam=False` (varsayilan): SIFIRDAN kosu (klasoru `asamalari_uret` olusturur).
    - `devam=True`: CHECKPOINT'TEN DEVAM — eksik ilk asamadan baslanir, yazili
      dosyalar baglama eklenir, DEDUPE atlanir (zaten gecilmisti).
    """
    baglam_parcalari = []
    imza = {}
    blok = {}
    ozet = {}
    baslama = 0
    if devam:
        eksik = evil_state.mevcut_asama(klasor)
        if eksik is None:
            # Hepsi yazilmis (kapanista kopma olmus olabilir).
            return {
                "success": True,
                "reddedildi": False,
                "imza": {},
                "klasor": klasor,
                "slug": os.path.basename(os.path.normpath(klasor)),
            }
        baslama = _ASAMA_SIRASI.index(eksik)
        for ad in _ASAMA_SIRASI[:baslama]:
            baglam_parcalari.append(_ozet(_dosya_oku(klasor, ad)))
        blok = _json_blok_ayikla(_dosya_oku(klasor, "S2")) or {}
        imza = evil_state.imza_uret(
            blok.get("problem_alani", ""),
            blok.get("hedef_kitle", ""),
            blok.get("anahtar_kelimeler", []),
        )
        ozet = {
            "problem": str(blok.get("problem") or blok.get("problem_alani") or ""),
            "cozum_yaklasimi": str(blok.get("cozum_yaklasimi") or ""),
            "ana_ozellikler": [str(x) for x in (blok.get("ana_ozellikler") or [])][:5],
            "alan": str(blok.get("alan") or ""),
        }
        # FIX-3 (Bug #5): once FIKIR_ARIYOR (_TEMEL kacis; her yerden serbest),
        # sonra durumu baslama asamasina ILERI tasi. Boylece S5-only resume'da
        # ara durumlar atlansa bile kapanistaki gec(PROMPT_HAZIR) hep gecerli
        # kalir ve geriye yonlu (gecersiz) gecis uretilmez.
        evil_state.gec(evil_state.FIKIR_ARIYOR)
        if eksik == "S3":
            evil_state.gec(evil_state.ARASTIRMA)
        elif eksik in ("S4", "S5"):
            evil_state.gec(evil_state.TASARIM)
    else:
        evil_state.gec(evil_state.FIKIR_ARIYOR)

    # S1 — Kesif
    if baslama <= 0:
        evil_state.fikir_asama("S1")
        bulgular = _kesif_arastirmasi()
        if bulgular:
            try:
                evil_research.kaynaklari_kaydet(klasor, bulgular)
            except Exception:
                pass
        ek = (
            "ARASTIRMA BULGULARI (gercek kaynakli):\n"
            + _bulgu_ozeti(bulgular)
            + "\n\n"
            + _s1_ek_bolumu(evil_state.indeksi_yukle())
        )
        s1 = _asama_uret("S1", klasor, "\n".join(baglam_parcalari), ek_bolum=ek)
        if not s1.get("success"):
            return {"success": False, "hata": "S1: %s" % s1.get("hata"), "kota": s1.get("kota"), "anahtar_hatasi": s1.get("anahtar_hatasi"), "retry_after_sn": s1.get("retry_after_sn")}
        baglam_parcalari.append(_ozet(s1["metin"]))

    # S2 — Fikir secimi + imza
    if baslama <= 1:
        evil_state.fikir_asama("S2")
        s2 = _asama_uret(
            "S2",
            klasor,
            "\n".join(baglam_parcalari),
            ek_bolum=_s2_ek_bolumu(evil_state.indeksi_yukle()),
        )
        if not s2.get("success"):
            return {"success": False, "hata": "S2: %s" % s2.get("hata"), "kota": s2.get("kota"), "anahtar_hatasi": s2.get("anahtar_hatasi"), "retry_after_sn": s2.get("retry_after_sn")}
        baglam_parcalari.append(_ozet(s2["metin"]))
        blok = _json_blok_ayikla(s2["metin"]) or {}
        imza = evil_state.imza_uret(
            blok.get("problem_alani", ""), blok.get("hedef_kitle", ""), blok.get("anahtar_kelimeler", [])
        )
        # FIX-1: urun kimlik ozeti (hakem karsilastirmasinda kullanilir).
        ozet = {
            "problem": str(blok.get("problem") or blok.get("problem_alani") or ""),
            "cozum_yaklasimi": str(blok.get("cozum_yaklasimi") or ""),
            "ana_ozellikler": [str(x) for x in (blok.get("ana_ozellikler") or [])][:5],
            "alan": str(blok.get("alan") or ""),
        }
        # Fikir adi belli oldu: klasoru yeniden adlandir (NNN-<urun-slug>).
        yeni_klasor = evil_state.proje_klasoru_yeniden_adlandir(klasor, blok.get("urun_adi") or "fikir")
        if yeni_klasor != klasor:
            klasor = yeni_klasor
            evil_state.fikir_klasor_guncelle(klasor)

        # DEDUPE (FIX-1): Jaccard birebir kopya suzgeci; gerisi URUN OZETLERIYLE
        # hakem karari. S2 bu oturumda calisiyorsa HER ZAMAN kontrol edilir.
        indeks = evil_state.indeksi_yukle()
        karar, eslesen, gerekce = _benzerlik_kontrol(imza, indeks, ozet)
        if karar == "reddedildi":
            return {
                "success": False,
                "reddedildi": True,
                "imza": imza,
                "ozet": ozet,
                "eslesen": eslesen,
                "gerekce": gerekce,
                "klasor": klasor,
                "slug": os.path.basename(os.path.normpath(klasor)),
            }

    # S3 — Pazar dogrulama (zorunlu web arastirmasi)
    if baslama <= 2:
        evil_state.gec(evil_state.ARASTIRMA)
        evil_state.fikir_asama("S3")
        kelimeler = (imza.get("anahtar_kelimeler") or [])[:3] or [blok.get("problem_alani", "")]
        pazar_bulgulari = []
        try:
            pazar_bulgulari = evil_research.arastir(", ".join(k for k in kelimeler if k), limit=3)
            if pazar_bulgulari:
                evil_research.kaynaklari_kaydet(klasor, pazar_bulgulari)
        except Exception as e:
            logger.info("Pazar araması atlandı: %s", e)
        s3 = _asama_uret(
            "S3",
            klasor,
            "\n".join(baglam_parcalari),
            ek_bolum="ARASTIRMA BULGULARI (rakip/mevcut cozum aramasi):\n" + _bulgu_ozeti(pazar_bulgulari),
        )
        if not s3.get("success"):
            return {"success": False, "hata": "S3: %s" % s3.get("hata"), "kota": s3.get("kota"), "anahtar_hatasi": s3.get("anahtar_hatasi"), "imza": imza, "retry_after_sn": s3.get("retry_after_sn")}
        baglam_parcalari.append(_ozet(s3["metin"]))

    # S4 — Urun tanimi
    if baslama <= 3:
        evil_state.gec(evil_state.TASARIM)
        evil_state.fikir_asama("S4")
        s4 = _asama_uret("S4", klasor, "\n".join(baglam_parcalari))
        if not s4.get("success"):
            return {"success": False, "hata": "S4: %s" % s4.get("hata"), "kota": s4.get("kota"), "anahtar_hatasi": s4.get("anahtar_hatasi"), "imza": imza, "retry_after_sn": s4.get("retry_after_sn")}
        baglam_parcalari.append(_ozet(s4["metin"], 2000))

    # S5 — Agent Solis baslangic promptu
    if baslama <= 4:
        evil_state.fikir_asama("S5")
        urun_adi = (blok or {}).get("urun_adi", "")
        s5 = _asama_uret(
            "S5",
            klasor,
            "\n".join(baglam_parcalari),
            ek_bolum="URUN ADI: %s — promptta urunu bu adla tanit; baska bir ad kullanma."
            % (urun_adi or "(tanımdaki ad)"),
            urun_adi=urun_adi,
        )
        if not s5.get("success"):
            return {"success": False, "hata": "S5: %s" % s5.get("hata"), "kota": s5.get("kota"), "anahtar_hatasi": s5.get("anahtar_hatasi"), "imza": imza, "retry_after_sn": s5.get("retry_after_sn")}

    evil_state.gec(evil_state.PROMPT_HAZIR)
    return {
        "success": True,
        "reddedildi": False,
        "imza": imza,
        "ozet": ozet,
        "klasor": klasor,
        "slug": os.path.basename(os.path.normpath(klasor)),
    }


def _devam_sonucu(sonuc):
    """Checkpoint'ten devam kosusunun sonucunu isler (red yolu yoktur)."""
    klasor = sonuc.get("klasor", "")
    slug = sonuc.get("slug") or os.path.basename(os.path.normpath(str(klasor)))
    if sonuc.get("success"):
        evil_state.fikir_kapat("uretildi")
        if not evil_state.indeksi_guncelle(slug, {"sonuc": "uretildi", "klasor": klasor, "ozet": sonuc.get("ozet") or {}}):
            evil_state.indekse_ekle(
                {
                    "slug": slug,
                    "imza": sonuc.get("imza") or {},
                    "ozet": sonuc.get("ozet") or {},
                    "sonuc": "uretildi",
                    "klasor": klasor,
                }
            )
        evil_state.proje_durumu_yaz(
            klasor, "PROMPT_HAZIR — teslim bekliyor.\nPrompt: 50-agentspace-prompt.md"
        )
        return {
            "success": True,
            "klasor": klasor,
            "slug": slug,
            "prompt_yolu": os.path.join(klasor, evil_state.ASAMA_DOSYALARI["S5"]),
            "reddedilen": 0,
            "hata": "",
            "kota": False,
        }
    kota = bool(sonuc.get("kota"))
    anahtar = bool(sonuc.get("anahtar_hatasi"))
    if kota or anahtar:
        # Kota/anahtar hatasinda fikir KAPANMAZ: checkpoint'ten devam edilir.
        evil_state.hata_kaydet(sonuc.get("hata", ""))
        if kota:
            evil_state.gec(evil_state.KOTA_BEKLIYOR)
            evil_state.proje_durumu_yaz(klasor, "KOTA BEKLİYOR — %s" % sonuc.get("hata", ""))
        else:
            evil_state.gec(evil_state.HATALI)
            evil_state.proje_durumu_yaz(klasor, "ANAHTAR HATASI — %s" % sonuc.get("hata", ""))
    else:
        evil_state.fikir_kapat("basarisiz")
        if not evil_state.indeksi_guncelle(slug, {"sonuc": "basarisiz", "klasor": klasor}):
            evil_state.indekse_ekle(
                {"slug": slug, "imza": sonuc.get("imza") or {}, "sonuc": "basarisiz", "klasor": klasor}
            )
        evil_state.proje_durumu_yaz(klasor, "BASARISIZ — %s" % sonuc.get("hata", ""))
        evil_state.hata_kaydet(sonuc.get("hata", ""))
        evil_state.gec(evil_state.HATALI)
    return {
        "success": False,
        "klasor": klasor,
        "slug": slug,
        "hata": sonuc.get("hata", "asama hatasi"),
        "kota": kota,
        "anahtar_hatasi": anahtar,
        "retry_after_sn": sonuc.get("retry_after_sn"),
        "reddedilen": 0,
    }


# ---------------------------------------------------------------------------
# Offline self-test (ag'a/gercek API'ye GITMEZ):
#   python -m backend.evil.evil_stages
# ---------------------------------------------------------------------------


def _self_test():
    import shutil
    import tempfile

    failures = 0
    tmp = tempfile.mkdtemp(prefix="evil_stages_test_")
    orig_root = evil_config.get_evil_projects_root
    orig_chat = evil_groq_client.chat
    orig_arastir = evil_research.arastir
    orig_kaydet = evil_research.kaynaklari_kaydet
    cagri_sayaci = {}

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print(f"[evil_stages] FAIL: {label}")

    # --- Sahte model ciktilari ---
    def _s1():
        return (
            "## PROBLEM ADAYI 1: Fatura hatirlatma\n- Problem: ...\n- Kim yasiyor: kucuk isletmeler\n"
            "- Simdi nasil: excel + hafiza\n- Neden yetersiz: ...\n- KAYNAK: https://reddit.com/r/x/1\n\n"
            "## PROBLEM ADAYI 2: Abonelik takibi\n- Problem: ...\n- Kim yasiyor: tuketiciler\n"
            "- Simdi nasil: manuel liste\n- Neden yetersiz: ...\n- KAYNAK: dogrulanmadi — arastirilacak\n"
        )

    def _s2(ayni=False):
        ad = "Fatura Takip" if ayni else "Abonelik Takip"
        return (
            "## ÜRÜN FİKRİ\n%s araci.\n## GİRİŞİMCİ DEĞERLENDİRME\n### 1. ...\n"
            "## DEĞER ÖNERİSİ\nOtomatik hatirlatma.\n## MVP KAPSAMI\n3 ozellik.\n"
            "## TEKNİK FİZİBİLİTE\nTek gelistiriciye uygun.\n\n"
            '```json\n{"urun_adi": "%s", "problem_alani": "fatura hatirlatma", '
            '"hedef_kitle": "kucuk isletmeler", "anahtar_kelimeler": ["fatura", "hatirlatma", "odeme", "tahsilat", "kobi"], '
            '"problem": "odemelerin unutulmasi", "cozum_yaklasimi": "otomatik hatirlatma takvimi", '
            '"ana_ozellikler": ["hatirlatma", "takvim", "rapor"], "alan": "finansal islemler"}\n```'
            % (ad, ad)
        )

    def _s3():
        return (
            "## RAKİP ANALİZİ\n- Rakip A: zayif yan ...\n## MEVCUT ÇÖZÜMLERİN YETERSİZLİKLERİ\n- ...\n"
            "## FARKLILAŞMA STRATEJİSİ\n- Daha basit akis\n## DOĞRULANMIŞ BİLGİ / VARSAYIMLAR\n"
            "DOĞRULANMIŞ (kaynaklı):\n- ... (https://example.com/x)\n⚠️ VARSAYIM (doğrulanmadı):\n- Kullanicilar bunu ister.\n"
        )

    def _s4():
        basliklar = [
            "ÜRÜN VİZYONU", "ÇÖZÜLEN PROBLEM", "HEDEF KULLANICILAR", "DEĞER ÖNERİSİ",
            "RAKİP ANALİZİ ÖZETİ", "FARKLILAŞMA STRATEJİSİ", "ÜRÜNÜN ÇALIŞMA MANTIĞI",
            "KULLANICI AKIŞLARI", "TEMEL ÖZELLİKLER", "İLERİ SEVİYE ÖZELLİKLER",
            "MVP KAPSAMI", "TEKNİK BEKLENTİLER", "PERFORMANS GEREKSİNİMLERİ",
            "KULLANICI ARAYÜZÜ BEKLENTİLERİ", "GELİŞTİRME AŞAMALARI", "BAŞARI KRİTERLERİ",
        ]
        return "\n".join("## %s\nIcerik burada yeterli detayla anlatilir." % b for b in basliklar)

    def _s5():
        govde = "\n".join(
            "## %s\n" % b + ("Urun bu bolumde ayrintili anlatilir. " * 40)
            for b in evil_prompt.ZORUNLU_BASLIKLAR
        )
        # FIX-4: urun adi en az 2 kez gecmeli (kalite kontrolu); 'Agent Solis' YOK.
        return "Abonelik Takip\n\n" + govde + "\n\nAbonelik Takip urunu hakkinda ozet."

    sahte_bulgular = [
        {"kaynak": "reddit", "baslik": "Invoices are a pain", "url": "https://reddit.com/r/x/1", "ozet": "complaint", "tarih": "2026-01-01", "dogrulama": "dogrulandi", "ek": {}}
    ]

    def _fake_arastir(konu, subreddits=None, limit=3):
        return list(sahte_bulgular)

    def _fake_kaydet(klasor, bulgular):
        return os.path.join(klasor, "kaynaklar", "sources.json")

    try:
        evil_config.get_evil_projects_root = lambda: tmp
        evil_research.arastir = _fake_arastir
        evil_research.kaynaklari_kaydet = _fake_kaydet

        # 1) TAM KOSU: S1..S5 -> 5 dosya + basari + state prompt_hazir + indeks.
        def _chat_tam(messages, **kw):
            cagri_sayaci["tam"] = cagri_sayaci.get("tam", 0) + 1
            sistem = messages[0]["content"]
            # Sira onemli: S3 de "arastirmacisisin" icerir.
            if "BASLANGIC PROMPTU" in sistem:
                return {"success": True, "text": _s5(), "usage": {}, "skipped": False}
            if "PAZAR DOGRULAMASI" in sistem:
                return {"success": True, "text": _s3(), "usage": {}, "skipped": False}
            if "12 soruyu" in sistem:
                return {"success": True, "text": _s2(), "usage": {}, "skipped": False}
            if "PROBLEM ADAYI" in sistem:
                return {"success": True, "text": _s1(), "usage": {}, "skipped": False}
            return {"success": True, "text": _s4(), "usage": {}, "skipped": False}

        evil_groq_client.chat = _chat_tam
        sonuc = asamalari_uret()
        check("tam kosu basarili", sonuc.get("success") is True)
        klasor = sonuc.get("klasor") or ""
        check("5 dokuman yazildi", klasor and all(os.path.exists(os.path.join(klasor, ad)) for ad in evil_state.ASAMA_DOSYALARI.values()))
        check("state prompt_hazir", evil_state.durumu_yukle()["durum"] == evil_state.PROMPT_HAZIR)
        check("klasor yeniden adlandi", "abonelik-takip" in os.path.basename(os.path.normpath(klasor)))
        check("indeks uretildi", any(k.get("sonuc") == "uretildi" for k in evil_state.indeksi_yukle()))
        check("prompt_yolu gecerli", sonuc.get("prompt_yolu") and os.path.exists(sonuc["prompt_yolu"]))

        # 2) ASAMA DOGRULAMA HATASI: hep bozuk cikti -> 3 deneme (1+2 tekrar) -> hatali.
        sayac = {"n": 0}

        def _chat_bozuk(messages, **kw):
            sayac["n"] += 1
            return {"success": True, "text": "kisa bos sey", "usage": {}, "skipped": False}

        evil_groq_client.chat = _chat_bozuk
        sonuc = asamalari_uret()
        check("bozuk cikti basarisiz", sonuc.get("success") is False and not sonuc.get("kota"))
        check("asama basi 3 deneme", sayac["n"] == 3)
        check("state hatali", evil_state.durumu_yukle()["durum"] == evil_state.HATALI)
        check("basarisiz indekslendi", any(k.get("sonuc") == "basarisiz" for k in evil_state.indeksi_yukle()))

        # 3) KOTA: chat skipped -> kota_bekliyor, yeni fikir uretilmez.
        def _chat_kota(messages, **kw):
            sayac["n"] += 1
            return {"success": False, "error": "Groq rate limit (429)", "skipped": True, "usage": {}}

        evil_groq_client.chat = _chat_kota
        sonuc = asamalari_uret()
        check("kota -> basarisiz+kota", sonuc.get("success") is False and sonuc.get("kota") is True)
        check("state kota_bekliyor", evil_state.durumu_yukle()["durum"] == evil_state.KOTA_BEKLIYOR)
        # Faz 6: kota fikri KAPATMAZ (checkpoint'ten devam icin acik kalir).
        check("kota fikri kapatmaz", evil_state.durumu_yukle()["aktif_fikir"] is not None)
        evil_state.fikir_kapat("temizlik")  # sonraki testler icin temizle

        # 4) DEDUPE: ayni imzali fikir red edilir; red limiti asilirsa dongu durur.
        evil_groq_client.chat = _chat_tam
        ilk = evil_state.indeksi_yukle()
        # indeksi ayni imzayla doldur (S2 ciktidaki imzayla birebir).
        imza = evil_state.imza_uret("fatura hatirlatma", "kucuk isletmeler", ["fatura", "hatirlatma", "odeme", "tahsilat", "kobi"])
        for i in range(2):
            evil_state.indekse_ekle({"slug": "eski-%d" % i, "imza": imza, "sonuc": "uretildi", "klasor": ""})
        sonuc = asamalari_uret(max_red=2)
        check("benzer fikir red limiti", sonuc.get("success") is False and sonuc.get("reddedilen") == 2)
        reddedilenler = [k for k in evil_state.indeksi_yukle() if k.get("sonuc") == "reddedildi"]
        check("red indekslendi", len(reddedilenler) >= 2)
        check("state hatali (red limiti)", evil_state.durumu_yukle()["durum"] == evil_state.HATALI)

        # 5) S5 DUZELTME TURU: ilk cikti eksik, ikinci tam.
        # (Onceki testlerin ayni imzali kayitlari red'i tetikler; indeksi temizle.)
        with open(evil_state.indeks_yolu(), "w", encoding="utf-8") as f:
            json.dump([], f)
        s5_sayaci = {"n": 0}

        def _chat_s5_duzelt(messages, **kw):
            sistem = messages[0]["content"]
            if "BASLANGIC PROMPTU" in sistem:
                s5_sayaci["n"] += 1
                if s5_sayaci["n"] == 1:
                    return {"success": True, "text": "## ÜRÜN TANIMI kisa metin", "usage": {}, "skipped": False}
                return {"success": True, "text": _s5(), "usage": {}, "skipped": False}
            return _chat_tam(messages, **kw)

        evil_groq_client.chat = _chat_s5_duzelt
        sonuc = asamalari_uret(max_red=9)
        check("s5 duzeltme sonrasi basari", sonuc.get("success") is True)
        check("s5 tam 2 deneme", s5_sayaci["n"] == 2)

        # 6) Yardimci birimler: json blok + dogrulayicilar.
        check("json blok ayiklama", (_json_blok_ayikla(_s2()) or {}).get("urun_adi") == "Abonelik Takip")
        check("json blok yok -> None", _json_blok_ayikla("duz metin") is None)
        check("s1 dogrulama", not _dogrula_s1(_s1()) and _dogrula_s1("kisa"))
        check("s2 dogrulama", not _dogrula_s2(_s2()) and _dogrula_s2("## ÜRÜN FİKRİ"))
        check("s4 dogrulama", not _dogrula_s4(_s4()))

        # 7) RESUME (Faz 6): yarim kalmis fikir checkpoint'ten devam eder;
        #    S1-S3 yazili oldugu icin yalnizca S4+S5 calisir.
        with open(evil_state.indeks_yolu(), "w", encoding="utf-8") as f:
            json.dump([], f)
        klasor7 = os.path.join(tmp, "projeler", "007-yarim")
        os.makedirs(klasor7, exist_ok=True)
        for ad, metin in (("S1", _s1()), ("S2", _s2()), ("S3", _s3())):
            with open(os.path.join(klasor7, evil_state.ASAMA_DOSYALARI[ad]), "w", encoding="utf-8") as f:
                f.write(metin)
        evil_state.fikir_baslat("007-yarim", klasor7, sayac_artir=False)
        sayaci = {"S1": 0, "S2": 0, "S3": 0, "S4": 0, "S5": 0}

        def _chat_sayac(messages, **kw):
            sistem = messages[0]["content"]
            if "BASLANGIC PROMPTU" in sistem:
                sayaci["S5"] += 1
                return {"success": True, "text": _s5(), "usage": {}, "skipped": False}
            if "PAZAR DOGRULAMASI" in sistem:
                sayaci["S3"] += 1
                return {"success": True, "text": _s3(), "usage": {}, "skipped": False}
            if "12 soruyu" in sistem:
                sayaci["S2"] += 1
                return {"success": True, "text": _s2(), "usage": {}, "skipped": False}
            if "PROBLEM ADAYI" in sistem:
                sayaci["S1"] += 1
                return {"success": True, "text": _s1(), "usage": {}, "skipped": False}
            sayaci["S4"] += 1
            return {"success": True, "text": _s4(), "usage": {}, "skipped": False}

        evil_groq_client.chat = _chat_sayac
        sonuc = asamalari_uret()
        check("resume basarili", sonuc.get("success") is True)
        check(
            "resume yalniz S4+S5",
            sayaci["S1"] == 0 and sayaci["S2"] == 0 and sayaci["S3"] == 0
            and sayaci["S4"] == 1 and sayaci["S5"] == 1,
        )
        check("resume klasor ayni", sonuc.get("klasor") == klasor7)
        check("resume 5 dosya tamam", all(os.path.exists(os.path.join(klasor7, a)) for a in evil_state.ASAMA_DOSYALARI.values()))
        check("resume indekse yazildi", any(k.get("slug") == "007-yarim" for k in evil_state.indeksi_yukle()))

        # 8) FIX-1: cagri nefesi — asamalar arasi minimum aralik (burst kirar).
        saat3 = {"t": 100.0}
        uyku3 = []

        def _uyku_nefes(s):
            uyku3.append(round(float(s), 2))
            saat3["t"] += s

        _son_cagri_zamani["t"] = 100.0
        _nefes_al(simdi=lambda: saat3["t"], uyu=_uyku_nefes)
        check("nefes araligi beklendi", uyku3 and abs(uyku3[0] - 3.0) < 0.01)
        uyku3.clear()
        _son_cagri_zamani["t"] = 0.0
        _nefes_al(simdi=lambda: saat3["t"], uyu=_uyku_nefes)
        check("yeterli gecmisse nefes yok", not uyku3)

        # 9) FIX-2: asama butceleri + reasoning eforu dogru gonderilir.
        orig_aralik = evil_config.get_evil_cagri_araligi_sn
        try:
            evil_config.get_evil_cagri_araligi_sn = lambda: 0  # test hizli olsun
            yakalanan = []

            def _chat_capture(messages, **kw):
                yakalanan.append(
                    {
                        "max_tokens": kw.get("max_tokens"),
                        "effort": kw.get("reasoning_effort"),
                        "stage": kw.get("stage"),
                    }
                )
                return {"success": True, "text": "OK", "usage": {}, "skipped": False}

            evil_groq_client.chat = _chat_capture
            _cagri("sistem", "gorev", "S1")
            _cagri("sistem", "gorev", "S4")
            _cagri("sistem", "gorev", "S5")
            check("S1 butce taban", yakalanan[0]["max_tokens"] == evil_config.get_evil_stage_max_tokens())
            check(
                "S4 butce 2x + medium",
                yakalanan[1]["max_tokens"] == evil_config.get_evil_stage_max_tokens("S4")
                and yakalanan[1]["effort"] == "medium",
            )
            check(
                "S5 butce 2x + low",
                yakalanan[2]["max_tokens"] == evil_config.get_evil_stage_max_tokens("S5")
                and yakalanan[2]["effort"] == "low",
            )
        finally:
            evil_config.get_evil_cagri_araligi_sn = orig_aralik

        # 10) FIX-3 (Bug #7): kota ve anahtar hatasi AYRIDIR.
        orig_aralik2 = evil_config.get_evil_cagri_araligi_sn
        try:
            evil_config.get_evil_cagri_araligi_sn = lambda: 0
            # 10a) reason yok + skipped=True -> geriye donuk kota sayilir.
            evil_groq_client.chat = lambda messages, **kw: {"success": False, "error": "rate", "skipped": True, "usage": {}}
            c = _cagri("s", "u", "S1")
            check("legacy skipped -> kota", c.get("kota") is True and not c.get("anahtar_hatasi"))
            # 10b) reason=anahtar_yok -> kota DEGIL, anahtar_hatasi.
            evil_groq_client.chat = lambda messages, **kw: {"success": False, "error": "no key", "skipped": True, "reason": "anahtar_yok", "usage": {}}
            c = _cagri("s", "u", "S1")
            check("anahtar_yok -> anahtar_hatasi", c.get("anahtar_hatasi") is True and c.get("kota") is False)

            # 10c) Tam kosuda anahtar hatasi: fikir KAPANMAZ, state hatali,
            #      sonucta anahtar_hatasi bayragi (dongu 'anahtar_yok' ile durur).
            sonuc = asamalari_uret()
            check(
                "anahtar -> sonuc anahtar_hatasi",
                sonuc.get("success") is False and sonuc.get("anahtar_hatasi") is True and sonuc.get("kota") is False,
            )
            check("anahtar -> fikir acik kalir", evil_state.durumu_yukle()["aktif_fikir"] is not None)
            check("anahtar -> state hatali", evil_state.durumu_yukle()["durum"] == evil_state.HATALI)
            check("anahtar -> klasor kayitli", sonuc.get("klasor") and os.path.isdir(sonuc.get("klasor")))
            evil_state.fikir_kapat("temizlik")  # sonraki testler icin
        finally:
            evil_config.get_evil_cagri_araligi_sn = orig_aralik2

        # 11) KULLANICI KARARI (13.11.2026): gelistirme suruyorken uretim
        #     BASLATILABILIR — eski engel kaldirildi (sessiz gecis).
        for hedef in (
            evil_state.FIKIR_ARIYOR,
            evil_state.ARASTIRMA,
            evil_state.TASARIM,
            evil_state.PROMPT_HAZIR,
            evil_state.TESLIM_BEKLIYOR,
            evil_state.GELISTIRME,
        ):
            evil_state.gec(hedef)
        check("gelistirme durumu kuruldu", evil_state.durumu_yukle()["durum"] == evil_state.GELISTIRME)
        cagrilar = []
        evil_groq_client.chat = lambda messages, **kw: cagrilar.append(1) or {"success": True, "text": "OK", "usage": {}}
        sonuc = asamalari_uret()
        check("uretim engeli yok", sonuc.get("uretim_engelli") is None)
        check("uretim gercekten calisti", len(cagrilar) > 0)

        # 12) FIX-4 (hata-duzeltme-2): S5 sistem promptu urun adini icerir,
        #     placeholder sizmaz; cagri baglaminda URUN ADI gecirilir.
        sistem5 = evil_prompt.s5_sistem("Fatura Takip")
        check("s5 sistemde urun adi", "URUNUN ADI: Fatura Takip" in sistem5)
        check("s5 placeholder sizmaz", "{urun_adi}" not in sistem5)
        yakalanan5 = []

        def _chat_s5(messages, **kw):
            yakalanan5.append({"sistem": messages[0]["content"], "kullanici": messages[1]["content"]})
            return {"success": True, "text": _s5(), "usage": {}}

        evil_groq_client.chat = _chat_s5
        sonuc = _asama_uret(
            "S5",
            os.path.join(tmp, "projeler"),
            "baglam",
            ek_bolum="URUN ADI: Abonelik Takip",
            urun_adi="Abonelik Takip",
        )
        check("s5 uretim basarili", sonuc.get("success") is True)
        check(
            "s5 sistem + baglam urun adini tasiyor",
            yakalanan5
            and "URUNUN ADI: Abonelik Takip" in yakalanan5[0]["sistem"]
            and "URUN ADI: Abonelik Takip" in yakalanan5[0]["kullanici"],
        )

        # 13) FIX-1: anlamsal dedupe — kelime farki kurtarmaz (hakem karari).
        imza_yeni = evil_state.imza_uret("kurye rota optimizasyonu", "lojistik", ["kurye", "rota", "optimizasyon"])
        eski_ozet = {"problem": "AI araclarini tek yerde toplama", "cozum_yaklasimi": "tek panelde birlesik AI hub", "ana_ozellikler": ["chat", "gorsel", "ses"], "alan": "AI"}
        eski = [{"slug": "001-ai-fusion", "imza": evil_state.imza_uret("AI", "ureticiler", ["ai", "hub", "birlestirme"]), "ozet": eski_ozet}]
        ozet_yeni = {"problem": "AI araclarini birlestirme", "cozum_yaklasimi": "tek panel", "ana_ozellikler": ["chat"], "alan": "AI"}
        evil_groq_client.chat = lambda messages, **kw: {"success": True, "text": '{"karar": "cok_benzer", "eslesen": "001-ai-fusion", "gerekce": "ayni urun"}', "usage": {}}
        karar, slug, gerekce = _benzerlik_kontrol(imza_yeni, eski, ozet_yeni)
        check("hakem red (cok benzer)", karar == "reddedildi" and slug == "001-ai-fusion")
        evil_groq_client.chat = lambda messages, **kw: {"success": True, "text": '{"karar": "farkli", "eslesen": "", "gerekce": "farkli yaklasim"}', "usage": {}}
        karar, _, _ = _benzerlik_kontrol(imza_yeni, eski, ozet_yeni)
        check("hakem gec (farkli)", karar == "benzersiz")
        # birebir kopya: Jaccard >= 0.7 -> hakem cagirmadan aninda red.
        sayim = {"n": 0}

        def _sayimli(messages, **kw):
            sayim["n"] += 1
            return {"success": True, "text": '{"karar": "farkli"}', "usage": {}}

        evil_groq_client.chat = _sayimli
        ayni_imza = evil_state.imza_uret("AI hub toplama", "ureticiler", ["ai", "hub", "toplama"])
        karar, _, _ = _benzerlik_kontrol(ayni_imza, [{"slug": "x", "imza": ayni_imza}], None)
        check("birebir kopya -> aninda red", karar == "reddedildi" and sayim["n"] == 0)
        # hakem calismazsa Jaccard'a duser — uretim durmaz.
        evil_groq_client.chat = lambda messages, **kw: {"success": False, "error": "503", "skipped": False}
        karar, _, _ = _benzerlik_kontrol(imza_yeni, eski, ozet_yeni)
        check("hakem hatasi -> gec", karar == "benzersiz")

        # 14) FIX-2: cesitlilik baglamlari — S1'e islenen alanlar/sektor havuzu,
        #     S2'ye onceki urunler listesi.
        check("sektor havuzu genis", len(_SEKTOR_HAVUZU) >= 8)
        ek1 = _s1_ek_bolumu([{"slug": "001", "ozet": {"alan": "AI hub"}, "imza": {}}])
        norm1 = _norm(ek1)
        check("s1 ek: islenen alanlar", "daha once islenen alanlar" in norm1)
        check("s1 ek: sektor havuzu", "sektor havuzu" in norm1)
        check("s1 ek: cesitlilik kurali", "3 farkli sektor" in norm1)
        ek2 = _s2_ek_bolumu(
            [{"slug": "001-ai-fusion", "ozet": {"problem": "AI birlestirme", "cozum_yaklasimi": "hub", "ana_ozellikler": ["chat"], "alan": "AI"}}]
        )
        check("s2 ek: onceki urunler", "001-ai-fusion" in ek2 and "AI birlestirme" in ek2)
        check("s2 ek: bos indeks", _s2_ek_bolumu([]) == "")
        check("urun ozeti imzadan turetilir", "fatura" in _urun_ozeti({"imza": {"problem_alani": "fatura takibi"}}))
    finally:
        evil_config.get_evil_projects_root = orig_root
        evil_groq_client.chat = orig_chat
        evil_research.arastir = orig_arastir
        evil_research.kaynaklari_kaydet = orig_kaydet
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        raise SystemExit("evil_stages self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] evil_stages self-test gecti.")


if __name__ == "__main__":
    _self_test()

# -*- coding: utf-8 -*-
"""Evil Mode — Agent Solis baslangic promptu (S5) + kalite kontrolu.

Gorev (gereksinim §5): Evil Mode Agent Solis'e KOD YAZDIRMAZ; urunu eksiksiz
tanimlayan, Agent Solis'in kendi mimarisini/dosya yapisini/kodlama yaklasimini
belirleyebilecegi profesyonel bir baslangic talimati uretir.

Kalite kontrolu, uretilen promptun gereksinim §5'teki 9 zorunlu bolumu
icerdigini dogrular; eksikse TEK bir duzeltme turu istenir.

Offline self-test: python -m backend.evil.evil_prompt
"""

# Gereksinim §5'teki 9 madde -> promptta zorunlu basliklar.
ZORUNLU_BASLIKLAR = (
    "ÜRÜN TANIMI",
    "ÇÖZÜLEN PROBLEM",
    "HEDEF KİTLE",
    "ÇALIŞMA MANTIĞI",
    "ÖZELLİKLER VE İLİŞKİLERİ",
    "KULLANICI AKIŞLARI",
    "TEKNİK BEKLENTİLER",
    "PERFORMANS VE GÜVENİLİRLİK",
    "GELİŞTİRME SÜRECİ",
)

_TR_FOLD = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")


def _norm(metin):
    return (metin or "").translate(_TR_FOLD).lower()


S5_SISTEM = """Sen deneyimli bir urun yoneticisi ve yazilim girimcisisin.
Gorevin, asagidaki urun tanimindan hareketle bir GELISTIRME ORTAMI icin
BASLANGIC PROMPTU yazmak.

URUNUN ADI: {urun_adi}
Urunu TANITIRKEN BU ADI KULLAN; tanittigin urun budur.

KRITIK KURALLAR:
- 'Agent Solis' adini KULLANMA ve promptta gecirme. Bu ad yalnizca promptu
  okuyan gelistirme ortamina aittir; urunle HICBIR ilgisi yoktur. Urunu
  "gelistirme ortami" olarak da tanimlama — tanittigin urun {urun_adi}dir.
- Verilen talimati okuyan bir yapay zeka gelistirme ajani urunu sifirdan
  insaa eder; mimariyi, dosya yapisini ve kodlama yaklasimini AJAN KENDISI
  belirler. Bu yuzden:
- ASLA kod yazma, dosya listesi veya kod ornegi verme.
- Urunu ve calisma mantigini eksiksiz anlat; kararlari ajana birak.
- Ozelliklerin birbirleriyle iliskisini acikla.
- Kullanici deneyimini ve kullanici akislarini somut adimlarla tarif et.
- Teknik beklentileri, performans ve guvenilirlik gereksinimlerini yaz.
- Gelisstirme surecinin nasil ilerlemesi gerektigini genel hatlariyla anlat.

Yazacagin prompt TAM OLARAK su zorunlu basliklari icersin (birebir, BUYUK
HARFLE, "## " ile basliyan bolumler):

## ÜRÜN TANIMI
## ÇÖZÜLEN PROBLEM
## HEDEF KİTLE
## ÇALIŞMA MANTIĞI
## ÖZELLİKLER VE İLİŞKİLERİ
## KULLANICI AKIŞLARI
## TEKNİK BEKLENTİLER
## PERFORMANS VE GÜVENİLİRLİK
## GELİŞTİRME SÜRECİ

Dil: Turkce. Uzunluk: 700-1400 kelime. Sadece markdown metni uret; basina
aciklama, sonuna ozet koyma."""


def s5_sistem(urun_adi=None):
    """S5 sistem promptu — urun adi yerlestirilir (FIX-4: kimlik sizintisi onleme).

    `urun_adi` bos ise genel bir ifade kullanilir; `{urun_adi}` placeholder'i
    asla disari sizmaz.
    """
    ad = str(urun_adi or "").strip() or "Ürün tanımındaki aday"
    return S5_SISTEM.replace("{urun_adi}", ad)


def duzeltme_talebi(eksikler):
    """Modelden eksik bolumleri tamamlamasini isteyen duzeltme talimati."""
    liste = "\n".join("- " + e for e in eksikler)
    return (
        "Bir onceki baslangic promptunda su zorunlu bolumler eksik veya "
        "bulunamadi:\n%s\n\nLutfen promptu TAm haliyle YENIDEN yaz: yukaridaki "
        "9 zorunlu basligi birebir (BUYUK HARF, '## ' ile) icersin. Onceki "
        "icerigi koru; yalnizca eksikleri tamamla. Sadece markdown metni uret."
        % liste
    )


def kalite_kontrol(metin, urun_adi=None):
    """Promptun 9 zorunlu bolumu + urun kimligi kurallarini dogrular.

    FIX-4 (hata-duzeltme-2):
      - `urun_adi` verilmisse metinde en az 2 kez gecmeli.
      - "Agent Solis" kelimesi HIC gecmemeli (urun kimligi sizintisi tespiti).

    Donus: {"gecerli": bool, "eksikler": [...]} — eslesmeler Turkce karakter
    duyarsiz yapilir (`## ` basliklari veya duz metin olarak aranir).
    """
    eksikler = []
    norm = _norm(metin)
    for baslik in ZORUNLU_BASLIKLAR:
        if _norm(baslik) not in norm:
            eksikler.append(baslik)
    kisa = len((metin or "").split()) < 300
    if kisa:
        eksikler.append("(prompt cok kisa: en az 300 kelime gerekli)")
    ad = str(urun_adi or "").strip()
    if ad:
        if norm.count(_norm(ad)) < 2:
            eksikler.append("(ürün adı en az 2 kez geçmeli: %s)" % ad)
    if "agent solis" in norm:
        eksikler.append("(ürün kimliği sızıntısı: 'Agent Solis' geçmemeli)")
    return {"gecerli": not eksikler, "eksikler": eksikler}


# ---------------------------------------------------------------------------
# Offline self-test: python -m backend.evil.evil_prompt
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print(f"[evil_prompt] FAIL: {label}")

    tam = " ".join("## " + b + " metni burada. " * 40 for b in ZORUNLU_BASLIKLAR)
    sonuc = kalite_kontrol(tam)
    check("tam prompt gecerli", sonuc["gecerli"] is True)
    check("tam promptta eksik yok", sonuc["eksikler"] == [])

    eksik = tam.replace("## HEDEF KİTLE metni", "Baska bir metin parasi")
    sonuc = kalite_kontrol(eksik)
    check("eksik bolum tespiti", sonuc["gecerli"] is False and "HEDEF KİTLE" in sonuc["eksikler"])

    # Türkçe karakter duyarsizligi: ASCII katlamasi ile yazilan baslik da bulunur.
    katli = tam.replace("## ÇALIŞMA MANTIĞI", "## CALISMA MANTIGI")
    check("tr karakter duyarsiz", kalite_kontrol(katli)["gecerli"] is True)

    kisa = "## ÜRÜN TANIMI kisa"
    sonuc = kalite_kontrol(kisa)
    check("kisa prompt gecersiz", sonuc["gecerli"] is False and len(sonuc["eksikler"]) >= 2)

    talep = duzeltme_talebi(["HEDEF KİTLE", "GELİŞTİRME SÜRECİ"])
    check("duzeltme talebi eksikleri listeler", "HEDEF KİTLE" in talep and "GELİŞTİRME SÜRECİ" in talep)

    check("bos metin gecersiz", kalite_kontrol("")["gecerli"] is False)

    # FIX-4: urun kimligi kurallari (sizinti + urun adi adedi).
    sistem = s5_sistem("Fatura Takip")
    check("s5 sistemde urun adi", "URUNUN ADI: Fatura Takip" in sistem)
    check("s5 placeholder sizmaz", "{urun_adi}" not in sistem)
    check("s5 sistem bos adla da calisir", "{urun_adi}" not in s5_sistem(None))
    sizintili = tam + " Bu Agent Solis uygulamasidir."
    sonuc = kalite_kontrol(sizintili)
    check("sizinti gecersiz", sonuc["gecerli"] is False)
    check("sizinti notu", any("sizintisi" in _norm(e) for e in sonuc["eksikler"]))
    adli = tam.replace("metni burada", "Fatura Takip urunu metni burada")
    check("urun adi yeterli -> gecerli", kalite_kontrol(adli, "Fatura Takip")["gecerli"] is True)
    sonuc = kalite_kontrol(tam, "Fatura Takip")
    check("urun adi eksik -> gecersiz", sonuc["gecerli"] is False and any("en az 2 kez" in e for e in sonuc["eksikler"]))

    if failures:
        raise SystemExit("evil_prompt self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] evil_prompt self-test gecti.")


if __name__ == "__main__":
    _self_test()

# -*- coding: utf-8 -*-
"""Evil Mode — durum makinesi, checkpoint ve proje klasörleri.

Sorumluluklar (bkz. plan/evil-mode/faz-3-asamali-motor.md):
  - `state.json`: otonom dongunun durumu + aktif fikir + gunluk sayaç.
    Her geciste ATOMIK yazilir (tmp + os.replace) — elektrik kesilse bile
    dosya asla yarim kalmaz.
  - Resume: uygulama yeniden baslatildiginda `resume_bilgisi()` ile hangi
    asamadan devam edilecegi soylenir (proje klasorundeki cikti dosyalarina
    bakarak).
  - `fikir-indeksi.json`: uretilen/reddedilen fikirlerin imzalari (dedupe icin).
  - Proje klasorleri: `NNN-slug` duzeni; her fikir kendi klasorunde izole.

Durumlar (gereksinim §8-§9): kapali | fikir_ariyor | arastirma | tasarim |
prompt_hazir | teslim_bekliyor | gelistirme_uygulamada | tamamlandi | hatali |
kota_bekliyor | duraklatildi.

Offline self-test: python -m backend.evil.evil_state
"""

import json
import logging
import os
import re
import time

from backend.evil import evil_config

logger = logging.getLogger(__name__)

# --- Durumlar ---------------------------------------------------------------

KAPALI = "kapali"
FIKIR_ARIYOR = "fikir_ariyor"
ARASTIRMA = "arastirma"
TASARIM = "tasarim"
PROMPT_HAZIR = "prompt_hazir"
TESLIM_BEKLIYOR = "teslim_bekliyor"
GELISTIRME = "gelistirme_uygulamada"
TAMAMLANDI = "tamamlandi"
HATALI = "hatali"
KOTA_BEKLIYOR = "kota_bekliyor"
DURAKLATILDI = "duraklatildi"

DURUMLAR = (
    KAPALI,
    FIKIR_ARIYOR,
    ARASTIRMA,
    TASARIM,
    PROMPT_HAZIR,
    TESLIM_BEKLIYOR,
    GELISTIRME,
    TAMAMLANDI,
    HATALI,
    KOTA_BEKLIYOR,
    DURAKLATILDI,
)

# Her durumdan temel kacislar (durdur/ata/kota her zaman mumkun).
_TEMEL = {KAPALI, DURAKLATILDI, HATALI, KOTA_BEKLIYOR, FIKIR_ARIYOR}

# --- FIX-3 (Bug #5): gecis kurallari GEVSETILDI -----------------------------
# Eski katı dogrusal harita, checkpoint'ten devam (resume) senaryolarinda
# gecisleri sessizce REDDEDIP durumu yozlastiriyordu (orn. S5-only resume'da
# fikir_ariyor -> prompt_hazir gecersizdi; sonraki teslim/gelistirme/tamamlandi
# kaydedilemez oluyordu). Yeni kural:
#   1) ayni durum -> serbest
#   2) _TEMEL kacis hedefleri -> her zaman serbest
#   3) kurtarma kaynaklari (hatali/kota/duraklatildi) -> her hedefe serbest
#   4) pipeline -> pipeline ILERI sicramalar serbest (resume icin zorunlu)
#   5) istisna: tamamlandi -> teslim_bekliyor (yeniden teslim)
#   6) kapali -> pipeline: arastirma/tasarim/prompt_hazir (acilista devam)
#   7) diger geriye donusler gecersiz.
_PIPELINE = (
    FIKIR_ARIYOR,
    ARASTIRMA,
    TASARIM,
    PROMPT_HAZIR,
    TESLIM_BEKLIYOR,
    GELISTIRME,
    TAMAMLANDI,
)
_DURUM_SIRA = {ad: i for i, ad in enumerate(_PIPELINE)}
_KURTARMA = {HATALI, KOTA_BEKLIYOR, DURAKLATILDI}
_ISTISNA_GECISLER = {(TAMAMLANDI, TESLIM_BEKLIYOR)}
_KAPALIDAN_DEVAM = {ARASTIRMA, TASARIM, PROMPT_HAZIR}


def _gecis_serbest(mevcut, yeni):
    """Durum gecisi kural kontrolu (bkz. yukaridaki 7 madde)."""
    if mevcut == yeni:
        return True
    if yeni in _TEMEL:
        return True
    if mevcut in _KURTARMA:
        return True
    if (mevcut, yeni) in _ISTISNA_GECISLER:
        return True
    if mevcut == KAPALI:
        return yeni in _KAPALIDAN_DEVAM
    return (
        mevcut in _DURUM_SIRA
        and yeni in _DURUM_SIRA
        and _DURUM_SIRA[yeni] > _DURUM_SIRA[mevcut]
    )

# Aşama çıktı dosyalari (resume icin sirayla kontrol edilir).
ASAMA_DOSYALARI = {
    "S1": "10-kesif.md",
    "S2": "20-fikir.md",
    "S3": "30-pazar-analizi.md",
    "S4": "40-urun-tanimi.md",
    "S5": "50-agentspace-prompt.md",
}
_ASAMA_SIRASI = ("S1", "S2", "S3", "S4", "S5")

_GECMIS_LIMIT = 50


# --- Yardimcilar ------------------------------------------------------------

def _tr_slug(metin):
    """Türkçe karakterleri sadelestirip URL-dostu slug üretir."""
    tablo = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    slug = (metin or "").translate(tablo).lower()
    slug = re.sub(r"[^a-z0-9]+", "-", slug).strip("-")
    return slug[:48].strip("-") or "fikir"


def _simdi():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# --- state.json -------------------------------------------------------------

def state_yolu():
    return os.path.join(evil_config.get_evil_projects_root(), "state.json")


def _varsayilan_state():
    return {
        "durum": KAPALI,
        "aktif_fikir": None,
        "son_guncelleme": "",
        "son_hata": "",
        "bugun_tarih": time.strftime("%Y-%m-%d"),
        "bugun_proje_sayisi": 0,
        "gecmis": [],
    }


def durumu_yukle():
    """state.json okur; yoksa/bozuksa varsayilan durum doner (asla istisna atmaz)."""
    try:
        with open(state_yolu(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            return _varsayilan_state()
        state = _varsayilan_state()
        state.update(data)
        if state.get("durum") not in DURUMLAR:
            state["durum"] = KAPALI
        return state
    except Exception:
        return _varsayilan_state()


def durumu_kaydet(state):
    """state.json'a ATOMIK yazar (tmp + os.replace). Basarida True."""
    try:
        path = state_yolu()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception as e:
        logger.warning("state.json yazılamadı: %s", e)
        return False


def gec(durum, bilgi=None):
    """Durum gecisi yapar. Gecersiz durum/gecis -> False (kaydetmez).

    `bilgi` sozlugu state'e ortak alan olarak yazilir (orn. not).
    Ayni duruma tekrar gecis serbesttir.
    """
    if durum not in DURUMLAR:
        logger.warning("Gecersiz durum: %r", durum)
        return False
    state = durumu_yukle()
    mevcut = state.get("durum", KAPALI)
    if mevcut != durum and not _gecis_serbest(mevcut, durum):
        logger.warning("Gecersiz gecis: %s -> %s", mevcut, durum)
        return False

    # Gunluk sayaç gün değiştiyse sıfırla.
    bugun = time.strftime("%Y-%m-%d")
    if state.get("bugun_tarih") != bugun:
        state["bugun_tarih"] = bugun
        state["bugun_proje_sayisi"] = 0

    state["durum"] = durum
    state["son_guncelleme"] = _simdi()
    if isinstance(bilgi, dict):
        for k, v in bilgi.items():
            state[k] = v
    if durum != HATALI:
        state["son_hata"] = state.get("son_hata", "") if durum == KOTA_BEKLIYOR else ""
    gecmis = state.setdefault("gecmis", [])
    gecmis.append({"zaman": _simdi(), "durum": durum})
    if len(gecmis) > _GECMIS_LIMIT:
        del gecmis[: len(gecmis) - _GECMIS_LIMIT]
    return durumu_kaydet(state)


def hata_kaydet(mesaj):
    """Son hatayı state'e yazar (durum degistirmez)."""
    state = durumu_yukle()
    state["son_hata"] = str(mesaj or "")
    state["son_guncelleme"] = _simdi()
    return durumu_kaydet(state)


# --- Aktif fikir takibi -----------------------------------------------------

def fikir_baslat(slug, klasor, sayac_artir=True):
    """Yeni aktif fikir acar.

    `sayac_artir=False` verilirse gunluk proje sayaci ARTMAZ (checkpoint'ten
    resume — ayni proje yeniden sayilmaz).
    """
    state = durumu_yukle()
    bugun = time.strftime("%Y-%m-%d")
    if state.get("bugun_tarih") != bugun:
        state["bugun_tarih"] = bugun
        state["bugun_proje_sayisi"] = 0
    if sayac_artir:
        state["bugun_proje_sayisi"] = int(state.get("bugun_proje_sayisi") or 0) + 1
    state["aktif_fikir"] = {
        "slug": slug,
        "klasor": klasor,
        "asama": "S0",
        "baslangic": _simdi(),
    }
    state["son_guncelleme"] = _simdi()
    return durumu_kaydet(state)


def fikir_asama(asama):
    """Aktif fikrin asamasini gunceller (S1..S5)."""
    state = durumu_yukle()
    fikir = state.get("aktif_fikir") or {}
    if not fikir:
        return False
    fikir["asama"] = str(asama or "")
    fikir["klasor"] = fikir.get("klasor") or ""
    state["aktif_fikir"] = fikir
    state["son_guncelleme"] = _simdi()
    return durumu_kaydet(state)


def fikir_klasor_guncelle(yeni_klasor):
    """Aktif fikrin klasor yolunu gunceller (yeniden adlandirma sonrasi)."""
    state = durumu_yukle()
    fikir = state.get("aktif_fikir") or {}
    if not fikir:
        return False
    fikir["klasor"] = yeni_klasor
    fikir["slug"] = os.path.basename(os.path.normpath(yeni_klasor))
    state["aktif_fikir"] = fikir
    return durumu_kaydet(state)


def fikir_kapat(sonuc):
    """Aktif fikri kapatir; sonuc indekse islenir (uretildi|reddedildi|basarisiz)."""
    state = durumu_yukle()
    fikir = state.get("aktif_fikir") or {}
    state["aktif_fikir"] = None
    state["son_guncelleme"] = _simdi()
    state["son_fikir_sonuc"] = {"slug": fikir.get("slug"), "sonuc": sonuc, "zaman": _simdi()}
    return durumu_kaydet(state)


def resume_bilgisi():
    """Yeniden baslatma icin 'nerede kaldik' ozeti.

    Donen sozluk: {"durum", "aktif_fikir", "devam_asamasi", "var"} —
    `devam_asamasi` proje klasorundeki eksik ilk asama dosyasidir (S1..S5)
    veya tumu yazildiysa None.
    """
    state = durumu_yukle()
    fikir = state.get("aktif_fikir") or {}
    klasor = fikir.get("klasor") if isinstance(fikir, dict) else ""
    devam = None
    if klasor and os.path.isdir(klasor):
        devam = mevcut_asama(klasor)
    return {
        "durum": state.get("durum"),
        "aktif_fikir": fikir or None,
        "devam_asamasi": devam,
        "var": bool(fikir),
    }


# --- Fikir indeksi (dedupe) -------------------------------------------------

def indeks_yolu():
    return os.path.join(evil_config.get_evil_projects_root(), "fikir-indeksi.json")


def indeksi_yukle():
    try:
        with open(indeks_yolu(), "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def indekse_ekle(kayit):
    """Indekse fikir kaydi ekler: {slug, imza, tarih, sonuc, klasor}."""
    try:
        path = indeks_yolu()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        indeks = indeksi_yukle()
        indeks.append(
            {
                "slug": str((kayit or {}).get("slug") or ""),
                "imza": (kayit or {}).get("imza") or {},
                "ozet": (kayit or {}).get("ozet") or {},
                "tarih": _simdi(),
                "sonuc": str((kayit or {}).get("sonuc") or ""),
                "klasor": str((kayit or {}).get("klasor") or ""),
            }
        )
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(indeks, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception as e:
        logger.warning("fikir-indeksi.json yazılamadı: %s", e)
        return False


def indeksi_guncelle(slug, alanlar):
    """Slug'i eslesen SON indeks kaydini gunceller (kapanis sonuclari icin).

    Kayit bulunamazsa False; aksi halde True. Asla istisna firlatmaz.
    """
    try:
        path = indeks_yolu()
        indeks = indeksi_yukle()
        hedef = None
        for kayit in indeks:
            if (kayit or {}).get("slug") == str(slug or ""):
                hedef = kayit
        if hedef is None:
            return False
        for k, v in (alanlar or {}).items():
            hedef[k] = v
        hedef["guncelleme"] = _simdi()
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(indeks, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except Exception as e:
        logger.warning("fikir-indeksi.json güncellenemedi: %s", e)
        return False


def imza_uret(problem_alani, hedef_kitle, anahtar_kelimeler):
    """Fikir imzasi: benzerlik olcumu icin normalize anahtar kelime kumesi."""
    kelimeler = set()
    for kaynak in (problem_alani, hedef_kitle):
        for kelime in re.split(r"[^0-9a-zA-ZçğıöşüÇĞİÖŞÜ]+", str(kaynak or "")):
            k = kelime.strip().lower()
            if len(k) > 2:
                kelimeler.add(k)
    for kelime in (anahtar_kelimeler or []):
        for alt in re.split(r"[^0-9a-zA-ZçğıöşüÇĞİÖŞÜ]+", str(kelime or "")):
            k = alt.strip().lower()
            if len(k) > 2:
                kelimeler.add(k)
    return {
        "problem_alani": str(problem_alani or ""),
        "hedef_kitle": str(hedef_kitle or ""),
        "anahtar_kelimeler": sorted(kelimeler),
    }


def benzerlik(imza1, imza2):
    """Iki imza arasinda Jaccard benzerligi (0.0-1.0)."""
    k1 = set((imza1 or {}).get("anahtar_kelimeler") or [])
    k2 = set((imza2 or {}).get("anahtar_kelimeler") or [])
    if not k1 or not k2:
        return 0.0
    return len(k1 & k2) / float(len(k1 | k2))


# --- Proje klasorleri -------------------------------------------------------

def projeler_koku():
    return os.path.join(evil_config.get_evil_projects_root(), "projeler")


def proje_klasoru_olustur(baslik="aday"):
    """Yeni proje klasoru acar: `projeler/NNN-slug` + `00-durum.md` iskeleti.

    (klasor_yolu, slug) doner. NNN mevcut klasorlerin sirasindan uretilir.
    """
    kok = projeler_koku()
    os.makedirs(kok, exist_ok=True)
    mevcut = 0
    for ad in os.listdir(kok):
        m = re.match(r"^(\d+)-", ad)
        if m:
            mevcut = max(mevcut, int(m.group(1)))
    slug = _tr_slug(baslik)
    ad = "%03d-%s" % (mevcut + 1, slug)
    klasor = os.path.join(kok, ad)
    os.makedirs(klasor, exist_ok=True)
    proje_durumu_yaz(
        klasor,
        "Durum: uretiliyor\nOlusturma: %s\nBaslik: %s\n" % (_simdi(), baslik or "aday"),
    )
    return klasor, ad


def proje_klasoru_yeniden_adlandir(klasor, yeni_baslik):
    """Fikir adi belli olunca klasoru `NNN-<fikir-slug>` olarak yeniden adlandirir."""
    eski = os.path.normpath(klasor)
    m = re.match(r"^(\d+)-", os.path.basename(eski))
    if not m:
        return eski
    yeni_ad = "%s-%s" % (m.group(1), _tr_slug(yeni_baslik))
    yeni = os.path.join(os.path.dirname(eski), yeni_ad)
    if yeni == eski or os.path.exists(yeni):
        return eski
    try:
        os.rename(eski, yeni)
        return yeni
    except Exception as e:
        logger.warning("Klasör yeniden adlandırılamadı: %s", e)
        return eski


def proje_durumu_yaz(klasor, durum_metni):
    """`00-durum.md` dosyasini yazar/gunceller (asla istisna atmaz)."""
    try:
        path = os.path.join(klasor, "00-durum.md")
        baslik = "# Proje Durumu\n\n"
        icerik = baslik + str(durum_metni or "").rstrip() + "\n"
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    eski = f.read()
                if eski.startswith(baslik):
                    icerik = eski.rstrip() + "\n\n---\n\n" + str(durum_metni or "").rstrip() + "\n"
            except Exception:
                pass
        with open(path, "w", encoding="utf-8") as f:
            f.write(icerik)
        return True
    except Exception as e:
        logger.warning("00-durum.md yazılamadı: %s", e)
        return False


def mevcut_asama(klasor):
    """Proje klasorundeki asama dosyalarina bakarak siradaki asamayi dondurur.

    Donus: "S1".."S5" (eksik ilk asama) veya None (hepsi yazilmis).
    """
    for asama in _ASAMA_SIRASI:
        if not os.path.exists(os.path.join(klasor, ASAMA_DOSYALARI[asama])):
            return asama
    return None


# ---------------------------------------------------------------------------
# Offline self-test (gercek config'e DOKUNMAZ): python -m backend.evil.evil_state
# ---------------------------------------------------------------------------


def _self_test():
    import shutil
    import tempfile

    failures = 0
    tmp = tempfile.mkdtemp(prefix="evil_state_test_")
    orig_root = evil_config.get_evil_projects_root

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print(f"[evil_state] FAIL: {label}")

    try:
        evil_config.get_evil_projects_root = lambda: tmp

        # 1) Bos durum + gecerli gecisler.
        check("varsayilan durum kapali", durumu_yukle()["durum"] == KAPALI)
        check("fikir_ariyor gecisi", gec(FIKIR_ARIYOR))
        check("arastirma gecisi", gec(ARASTIRMA))
        check("tasarim gecisi", gec(TASARIM))
        check("prompt_hazir gecisi", gec(PROMPT_HAZIR))
        check("durum kayitli", durumu_yukle()["durum"] == PROMPT_HAZIR)

        # 2) FIX-3: gecis kurallari — ileri sicramalar serbest (resume), geriye
        #    donusler (kacis/kurtarma disi) gecersiz.
        check("ileri sicrama serbest (resume)", gec(GELISTIRME) is True)  # prompt_hazir -> gelistirme
        check("durum kayitli", durumu_yukle()["durum"] == GELISTIRME)
        check("geriye donus GECERSIZ", gec(ARASTIRMA) is False)  # gelistirme -> arastirma
        check("durum degismedi", durumu_yukle()["durum"] == GELISTIRME)
        check("gecersiz durum adi", gec("ucube") is False)
        check("kacis her zaman serbest", gec(HATALI) is True)
        check("kurtarmanin geri donusu serbest", gec(ARASTIRMA) is True)  # hatali -> arastirma
        check("kapali gecisi", gec(KAPALI) is True)
        check("kapali -> tamamlandi GECERSIZ", gec(TAMAMLANDI) is False)

        # 2b) FIX-3 (Bug #5) SENARYOSU: S5-only resume zinciri kesintisiz
        #     kaydedilebilmeli (eski haritada fikir_ariyor -> prompt_hazir patliyordu).
        check("s5-resume: fikir_ariyor", gec(FIKIR_ARIYOR) is True)
        check("s5-resume: prompt_hazir", gec(PROMPT_HAZIR) is True)
        check("s5-resume: teslim_bekliyor", gec(TESLIM_BEKLIYOR) is True)
        check("s5-resume: gelistirme", gec(GELISTIRME) is True)
        check("s5-resume: tamamlandi", gec(TAMAMLANDI) is True)
        check("yeniden teslim istisnasi", gec(TESLIM_BEKLIYOR) is True)  # tamamlandi -> teslim_bekliyor

        # 3) Temel kacislar her zaman serbest + hata kaydi.
        check("hatali gecisi", gec(HATALI))
        check("hata kaydet", hata_kaydet("test hatasi"))
        check("son_hata yazildi", durumu_yukle()["son_hata"] == "test hatasi")
        check("kota gecisi", gec(KOTA_BEKLIYOR))
        check("duraklatildi gecisi", gec(DURAKLATILDI))
        check("devam gecisi", gec(FIKIR_ARIYOR))

        # 4) Aktif fikir + gunluk sayaç + kapanis.
        check("fikir_baslat", fikir_baslat("001-aday", os.path.join(tmp, "projeler", "001-aday")))
        check("gunluk sayac 1", durumu_yukle()["bugun_proje_sayisi"] == 1)
        check("fikir_baslat (sayacsiz resume)", fikir_baslat("001-aday", os.path.join(tmp, "projeler", "001-aday"), sayac_artir=False))
        check("sayac artmadi (resume)", durumu_yukle()["bugun_proje_sayisi"] == 1)
        check("fikir_asama", fikir_asama("S3"))
        check("asama kayitli", durumu_yukle()["aktif_fikir"]["asama"] == "S3")
        check("resume var", resume_bilgisi()["var"] is True)
        check("fikir_kapat", fikir_kapat("uretildi"))
        check("aktif fikir kapandi", durumu_yukle()["aktif_fikir"] is None)

        # 5) Atomik yazma: state.json parse edilebilir + tmp artmaz.
        with open(state_yolu(), "r", encoding="utf-8") as f:
            check("state.json parse", isinstance(json.load(f), dict))
        check("tmp dosya kalmadi", not os.path.exists(state_yolu() + ".tmp"))

        # 6) Bozuk state.json -> varsayilan (zarif bozulma).
        with open(state_yolu(), "w", encoding="utf-8") as f:
            f.write("{bozuk json")
        check("bozuk state -> kapali", durumu_yukle()["durum"] == KAPALI)

        # 7) Proje klasoru: NNN sirasi + 00-durum.md + yeniden adlandirma.
        k1, ad1 = proje_klasoru_olustur("Fatura Takip SaaS")
        check("klasor adi 001", ad1 == "001-fatura-takip-saas")
        check("00-durum.md yazildi", os.path.exists(os.path.join(k1, "00-durum.md")))
        k2, ad2 = proje_klasoru_olustur("Ikinci Fikir")
        check("klasor adi 002", ad2 == "002-ikinci-fikir")
        yeni = proje_klasoru_yeniden_adlandir(k2, "Abonelik Takip Araci")
        check("yeniden adlandirma", os.path.basename(yeni) == "002-abonelik-takip-araci" and os.path.isdir(yeni))
        check("fikir_baslat (yeniden)", fikir_baslat("002-ikinci-fikir", yeni))
        check("fikir_klasor_guncelle", fikir_klasor_guncelle(yeni))
        check("resume klasor guncel", durumu_yukle()["aktif_fikir"]["klasor"] == yeni)

        # 8) Asama tespiti (resume): dosyalar yazildikca asama ilerler.
        check("mevcut_asama S1", mevcut_asama(yeni) == "S1")
        for ad in ("S1", "S2"):
            with open(os.path.join(yeni, ASAMA_DOSYALARI[ad]), "w", encoding="utf-8") as f:
                f.write("test")
        check("mevcut_asama S3", mevcut_asama(yeni) == "S3")
        for ad in ("S3", "S4", "S5"):
            with open(os.path.join(yeni, ASAMA_DOSYALARI[ad]), "w", encoding="utf-8") as f:
                f.write("test")
        check("mevcut_asama None", mevcut_asama(yeni) is None)

        # 9) Indeks + imza + Jaccard benzerligi.
        imza1 = imza_uret("fatura takibi", "kucuk isletmeler", ["fatura", "hatirlatma", "odeme"])
        imza2 = imza_uret("fatura hatirlatma", "serbest calisanlar", ["fatura", "hatirlatma", "tahsilat"])
        imza3 = imza_uret("fitness antrenman", "sporcular", ["antrenman", "fitness", "beslenme"])
        check("imza kumesi", "fatura" in imza1["anahtar_kelimeler"])
        check("benzer imza hakem bandinda", 0.2 <= benzerlik(imza1, imza2) < 0.7)
        check("farkli imza dusuk", benzerlik(imza1, imza3) < 0.2)
        check("indekse_ekle", indekse_ekle({"slug": "001-x", "imza": imza1, "ozet": {"problem": "p", "alan": "a"}, "sonuc": "uretildi", "klasor": k1}))
        check("indeks okundu", len(indeksi_yukle()) == 1 and indeksi_yukle()[0]["sonuc"] == "uretildi")
        check("indeks ozet saklanir", indeksi_yukle()[0].get("ozet", {}).get("problem") == "p")
        check("indeksi_guncelle", indeksi_guncelle("001-x", {"sonuc": "tamamlandi", "kapanis_sonuc": "basarili"}))
        check("guncelleme yazildi", indeksi_yukle()[0]["sonuc"] == "tamamlandi" and indeksi_yukle()[0]["kapanis_sonuc"] == "basarili")
        check("olmayan slug guncellenmez", indeksi_guncelle("999-yok", {"sonuc": "x"}) is False)

        # 10) slug sadelestirme.
        check("tr slug", _tr_slug("Şifre Yöneticisi! 2026") == "sifre-yoneticisi-2026")
    finally:
        evil_config.get_evil_projects_root = orig_root
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        raise SystemExit("evil_state self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] evil_state self-test gecti.")


if __name__ == "__main__":
    _self_test()

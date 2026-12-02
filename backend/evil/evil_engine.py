# -*- coding: utf-8 -*-
"""Evil Mode — teslim motoru (Faz 4).

Sorumluluklar (bkz. plan/evil-mode/faz-4-otomatik-teslim.md):
  - OpenCode otomatik acilis: `opencode` komutu cmd PTY'ye yazilir; TUI'nin
    hazir oldugu PTY ciktisindaki TUI izleri + sessizlik penceresiyle
    dogrulanir (timeout'ta guvenli hata; döngü kirilmaz).
  - Teslim durum gecisleri: prompt_hazir -> teslim_bekliyor -> gelistirme.
  - Proje bitisinde GROQ'A BILDIRIM (gereksinim §8): kapanis degerlendirmesi
    GPT-OSS-120B'ye cagrilir, `60-kapanis.md` yazilir, fikir indeksi
    guncellenir. Groq'a ulasilamazsa yerel kayit + `BILDIRIM: bekliyor`.

Bu modul Qt'den BAGIMSIZDIR; bridge onu cagirir. Butun fonksiyonlar asla
istisna firlatmaz (zarif bozulma).

Offline self-test: python -m backend.evil.evil_engine
"""

import json
import logging
import os
import re
import shutil
import time

from backend.evil import evil_config, evil_groq_client, evil_state

logger = logging.getLogger(__name__)

# TUI izleri: kutu cizgi karakterleri (OpenCode TUI cercevesi) + agirlikli blok.
TUI_ISARETLERI = "─│┌┐└┘├┤┬┴┼═║╔╗╚╝╬█▓"

# Komutun hic calismadigini gosteren acik hata desenleri (timeout beklemeden don).
HATA_DESENLERI = (
    "is not recognized",
    "not recognized as",
    "command not found",
    "komut bulunamadi",
    "komut taninmiyor",
)

EVIL_TUI_TIMEOUT_SN = 60.0
EVIL_TUI_SESSIZLIK_SN = 1.5
KAPANIS_DOSYA = "60-kapanis.md"


# ---------------------------------------------------------------------------
# OpenCode TUI hazirlik izleme
# ---------------------------------------------------------------------------

class TuiHazirlikIzleyici:
    """PTY ciktisindan OpenCode TUI'sinin hazirligini izler (durum nesnesi).

    - `besle(metin)`: her PTY parcasi buraya gecirilir.
    - `hazir_mi()`: TUI izi bulundu VE `sessizlik_sn` boyunca yeni veri yok.
    - `hata_bulundu`: komut hic calismadiysa acik hata metni.
    """

    def __init__(self, sessizlik_sn=EVIL_TUI_SESSIZLIK_SN, simdi=None):
        self._simdi = simdi or time.time
        self._sessizlik = float(sessizlik_sn)
        self.tui_bulundu = False
        self.hata_bulundu = ""
        self.son_veri_zamani = self._simdi()
        self.toplam_karakter = 0

    def besle(self, metin):
        if not metin:
            return
        self.son_veri_zamani = self._simdi()
        self.toplam_karakter += len(metin)
        if not self.tui_bulundu and any(isaret in metin for isaret in TUI_ISARETLERI):
            self.tui_bulundu = True
        if not self.hata_bulundu:
            dusuk = str(metin).lower()
            for desen in HATA_DESENLERI:
                if desen in dusuk:
                    self.hata_bulundu = desen
                    break

    def hazir_mi(self, sessizlik_sn=None):
        if not self.tui_bulundu:
            return False
        sessizlik = self._sessizlik if sessizlik_sn is None else float(sessizlik_sn)
        return (self._simdi() - self.son_veri_zamani) >= sessizlik


def opencode_bekle(izleyici, timeout_sn=EVIL_TUI_TIMEOUT_SN, sessizlik_sn=EVIL_TUI_SESSIZLIK_SN, uyu=None, simdi=None):
    """TUI hazir olana kadar bekler. {"hazir": bool, "hata": str} — istisna ATMaz.

    `uyu`/`simdi` enjeksiyonu offline testler icin; varsayilan gercek zaman.
    """
    uyu = uyu or time.sleep
    simdi = simdi or time.time
    baslangic = simdi()
    while True:
        try:
            if izleyici.hata_bulundu:
                return {"hazir": False, "hata": "OpenCode komutu çalıştırılamadı (%s)." % izleyici.hata_bulundu}
            if izleyici.hazir_mi(sessizlik_sn):
                return {"hazir": True, "hata": ""}
            if (simdi() - baslangic) >= float(timeout_sn):
                return {
                    "hazir": False,
                    "hata": "OpenCode TUI %s sn içinde hazır olmadı (zaman aşımı)." % int(timeout_sn),
                }
            uyu(0.2)
        except Exception as e:
            logger.warning("opencode_bekle hatası: %s", e)
            return {"hazir": False, "hata": "Bekleme hatası: %s" % type(e).__name__}


def opencode_komut_kontrol():
    """PATH'te `opencode` komutu var mi? (yol veya None)"""
    try:
        return shutil.which("opencode")
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Faz 6: otonom dongu politikalari (saf; offline test edilebilir)
# ---------------------------------------------------------------------------

KOTA_DENEYE_LIMITI = 5      # ustuste kota denemesi limiti (sonra dongu durur)
BEKLEME_DILIMI_SN = 1.0     # kill-switch her dilimde kontrol edilir


def gunluk_limit_doldu(state=None):
    """Bugunku uretilen proje sayisi gunluk limiti asti mi?"""
    try:
        state = state if state is not None else evil_state.durumu_yukle()
        return int(state.get("bugun_proje_sayisi") or 0) >= evil_config.get_evil_daily_project_limit()
    except Exception:
        return False


def kota_bekleme_suresi(deneme):
    """Kota geri cekilme suresi (ustel): 60 -> 120 -> 240 -> 480 -> 600 (cap)."""
    try:
        deneme = max(1, int(deneme))
    except Exception:
        deneme = 1
    return min(600, 60 * (2 ** (deneme - 1)))


def bekleme_durumu(bekle_sn, uyu=None, simdi=None, iptal=None):
    """Interruptible bekleme: dilimli uyku; kill-switch her dilimde kontrol.

    True = sure doldu; False = iptal edildi. Asla istisna firlatmaz.
    """
    uyu = uyu or time.sleep
    simdi = simdi or time.time
    try:
        bekle_sn = max(0.0, float(bekle_sn))
    except Exception:
        bekle_sn = 0.0
    try:
        hedef = simdi() + bekle_sn
        while simdi() < hedef:
            if iptal is not None and iptal():
                return False
            kalan = hedef - simdi()
            uyu(min(BEKLEME_DILIMI_SN, max(kalan, 0.05)))
        return not (iptal is not None and iptal())
    except Exception as e:
        logger.warning("bekleme_durumu hatası: %s", e)
        return False


def dongu_karari(dongu_aktif, dur_iste, olay, kota_deneme=0, retry_after_sn=None):
    """Otonom dongunun siradaki adimini kararlastirir (SAF; offline test).

    `olay`: "basladi" | "tamamlandi" | "basarisiz" | "kota" | "limit".
    `retry_after_sn`: Groq'un 429'da istedigi bekleme suresi (varsa backoff ile
    birlestirilir; dongu pencere acilmadan yeniden denemez).
    Donus: {"eylem": "devam"|"durdur", "bekle_sn", "kota_deneme", "neden"}.

    Kurallar (gereksinim §8-§9):
      - Hata -> döngü DURUR (hicbir durumda "hata -> yeni proje" yok).
      - Kota -> ustel geri cekilme ile yeniden dener; limitte durur.
      - Gunluk limit -> durur.
      - Tamamlandi -> cooldown bekleme + sonraki fikir.
    """
    if not dongu_aktif or dur_iste:
        return {"eylem": "durdur", "bekle_sn": 0, "kota_deneme": 0, "neden": "Döngü kapalı veya durduruldu."}
    olay = str(olay or "")
    if olay == "anahtar_yok":
        # FIX-3 (Bug #7): anahtar eksikligi kota DEGILDIR — bekleme/retry
        # anlamsiz; döngü durur ve kullanıcı bilgilendirilir.
        return {
            "eylem": "durdur",
            "bekle_sn": 0,
            "kota_deneme": 0,
            "neden": "Groq anahtarı tanımlı değil; API GİR'den ekleyin.",
        }
    if olay == "devam_basarisiz":
        # FIX-1 (hata-duzeltme-2): gelistirme devami uretilemediyse döngü
        # YENI FIKIR URETMEZ; durur ve GELISTIRMEYE DEVAM ET yolunu isaret eder.
        return {
            "eylem": "durdur",
            "bekle_sn": 0,
            "kota_deneme": 0,
            "neden": "Geliştirme devamı üretilemedi; döngü durdu (GELİŞTİRMEYE DEVAM ET ile sürdürülebilir).",
        }
    if olay == "kota":
        yeni = int(kota_deneme or 0) + 1
        if yeni >= KOTA_DENEYE_LIMITI:
            return {
                "eylem": "durdur",
                "bekle_sn": 0,
                "kota_deneme": yeni,
                "neden": "Kota deneme limiti doldu (%d); döngü durdu." % yeni,
            }
        # FIX-1: Groq'un istedigi sure, ustel geri cekilmeden kisa olamaz.
        try:
            istenen = max(0.0, float(retry_after_sn or 0))
        except (TypeError, ValueError):
            istenen = 0.0
        return {
            "eylem": "devam",
            "bekle_sn": max(kota_bekleme_suresi(yeni), istenen),
            "kota_deneme": yeni,
            "neden": "Kota geri çekilmesi (%d. deneme%s)."
            % (yeni, ", Groq ~%d sn istedi" % int(istenen) if istenen else ""),
        }
    if olay == "limit":
        return {"eylem": "durdur", "bekle_sn": 0, "kota_deneme": 0, "neden": "Günlük proje limiti doldu."}
    if olay == "basarisiz":
        return {
            "eylem": "durdur",
            "bekle_sn": 0,
            "kota_deneme": 0,
            "neden": "Geliştirme başarısız; döngü durdu. (ATLA: BAŞLAT ile sıradaki fikir)",
        }
    bekle = evil_config.get_evil_cycle_cooldown_sn() if olay == "tamamlandi" else 0
    return {"eylem": "devam", "bekle_sn": bekle, "kota_deneme": 0, "neden": "Sıradaki döngü."}


def yarim_gelistirme_bul(store=None):
    """Gelistirmesi yarim kalmis Evil projelerini dondurur (FIX-3, hata-duzeltme-2).

    Kriter: hafizada plani `active` ve `current_part < parts` (devam edilecek
    parca var) + klasor Evil proje kokunde ve diskte mevcut.

    Donus: [{"klasor", "slug", "parca", "hedef"}] — hatalar sessizce atlanir.
    `store` enjeksiyonu offline test icindir.
    """
    out = []
    try:
        if store is None:
            from backend import memory_store

            store = memory_store.get_store()
        kok = os.path.normcase(
            os.path.realpath(os.path.normpath(evil_state.projeler_koku()))
        )
        for plan in store.list_active_plans() or []:
            try:
                parts = int(plan.get("parts") or 1)
                mevcut = int(plan.get("current_part") or 0)
                if mevcut >= parts:
                    continue  # bitmis sayilir
                path = str(plan.get("path") or "")
                if not path or not os.path.isdir(path):
                    continue
                klasor = os.path.normcase(os.path.realpath(os.path.normpath(path)))
                if not klasor.startswith(kok):
                    continue  # yalnizca Evil projeleri
                out.append(
                    {
                        "klasor": path,
                        "slug": os.path.basename(os.path.normpath(path)),
                        "parca": "%d/%d" % (mevcut, parts),
                        "hedef": str(plan.get("goal") or "")[:80],
                    }
                )
            except Exception:
                continue
    except Exception:
        logger.debug("yarim_gelistirme_bul hatasi", exc_info=True)
    return out


def resume_karari(state=None, etkin=None):
    """Uygulama yeniden baslatildiginda izlenecek mod (saf).

    Donus: {"mod": "kapali"|"izleme"|"devam"|"kota"|"bekle", "neden"}.
      - izleme: proje gelistirme asamasinda (OpenCode calisiyor olabilir).
      - devam:  yarim kalmis uretim var; BAŞLAT checkpoint'ten devam eder.
    """
    try:
        state = state if state is not None else evil_state.durumu_yukle()
        etkin = evil_config.get_evil_enabled() if etkin is None else bool(etkin)
        if not etkin:
            return {"mod": "kapali", "neden": "Evil Mode kapalı."}
        durum = state.get("durum")
        if durum == evil_state.GELISTIRME:
            return {"mod": "izleme", "neden": "Geliştirme sürüyor; izleme moduna dönüldü."}
        if durum in (evil_state.FIKIR_ARIYOR, evil_state.ARASTIRMA, evil_state.TASARIM):
            return {"mod": "devam", "neden": "Yarım kalan üretim; BAŞLAT ile checkpoint'ten devam."}
        if durum == evil_state.KOTA_BEKLIYOR:
            return {"mod": "kota", "neden": "Kota bekleniyor."}
        return {"mod": "bekle", "neden": "Durum: %s" % (durum,)}
    except Exception as e:
        return {"mod": "kapali", "neden": "Resume okunamadı: %s" % type(e).__name__}


# ---------------------------------------------------------------------------
# Teslim yardimcilari (payload dogrulama + durum gecisleri)
# ---------------------------------------------------------------------------

def teslim_payload_kontrol(folder, prompt):
    """Teslim payload'ini dogrular. Sorun yoksa "" (bos), yoksa hata metni."""
    if not folder or not os.path.isdir(folder):
        return "Proje klasörü bulunamadı: %s" % (folder or "(boş)")
    if not prompt or len(str(prompt).strip()) < 50:
        return "Başlangıç promptu çok kısa veya boş."
    return ""


def teslim_kaydet(klasor=None):
    """Teslim baslangici: prompt_hazir -> teslim_bekliyor (hata olsa da ATMaz)."""
    try:
        bilgi = {}
        if klasor:
            bilgi["teslim_klasoru"] = str(klasor)
        return evil_state.gec(evil_state.TESLIM_BEKLIYOR, bilgi)
    except Exception as e:
        logger.warning("teslim_kaydet hatası: %s", e)
        return False


def gelistirme_kaydet():
    """Gelistirme baslangici: teslim_bekliyor -> gelistirme_uygulamada."""
    try:
        return evil_state.gec(evil_state.GELISTIRME)
    except Exception as e:
        logger.warning("gelistirme_kaydet hatası: %s", e)
        return False


def _json_blok(metin):
    """Metindeki son JSON dict blogunu ayiklar (yoksa None)."""
    if not metin:
        return None
    for aday in reversed(re.findall(r"\{[^{}]*\}", str(metin), re.S)):
        try:
            data = json.loads(aday)
            if isinstance(data, dict):
                return data
        except Exception:
            continue
    return None


# ---------------------------------------------------------------------------
# Proje bitisinde Groq'a kapanis bildirimi (gereksinim §8)
# ---------------------------------------------------------------------------

KAPANIS_SISTEM = """Sen deneyimli bir urun yoneticisi ve gelistirme surec
denetcisisin. Bir Agent Solis projesi tamamlandi ya da basarisiz oldu.
Kapanis degerlendirmesi yaz.

Cikti TAM olarak su bolumleri icersin:
## SONUÇ
(basari/basarisiz + tek cumle gerekce)
## DEĞERLENDİRME
(ne yapildi; calistirilabilir giris noktasi dogrulandi mi)
## DERSLER
(bir sonraki projede dikkat edilecek 2-3 madde)

EN SONTA mutlaka tek bir JSON blogu ekle:
```json
{"sonuc": "basarili", "dersler": "...", "yeni_dongu_onerisi": "..."}
```
`sonuc` yalnizca "basarili" veya "basarisiz" olabilir. Dil: Turkce. Kod yazma."""


def _yerel_kapanis_metni(kanitlar):
    """Groq'a ulasilamazsa yazilacak yerel kapanis ozeti."""
    return (
        "## SONUÇ\nYerel kayıt — Groq bildirimi gönderilemedi.\n\n"
        "## DEĞERLENDİRME\n- Durum: %s\n- Giriş noktası: %s\n- Adım sayısı: %s\n- Not: %s\n\n"
        "## DERSLER\n- (Bildirim bekliyor; bağlantı gelince yeniden gönderilmeli.)\n"
        % (
            (kanitlar or {}).get("durum", "?"),
            (kanitlar or {}).get("giris_noktasi") or "(yok)",
            (kanitlar or {}).get("adim_sayisi", "?"),
            (kanitlar or {}).get("not") or "-",
        )
    )


def kapanis_cagrisi(klasor, kanitlar=None):
    """Proje bitisinde Groq'a bildirim gonderir ve `60-kapanis.md` yazar.

    {"success", "bildirim": "gonderildi"|"bekliyor", "sonuc", "hata"} —
    ASLA istisna firlatmaz. Groq'a ulasilamazsa yerel kayit + "bekliyor".
    """
    try:
        kanitlar = dict(kanitlar or {})
        durum = str(kanitlar.get("durum") or "tamamlandi")
        slug = os.path.basename(os.path.normpath(str(klasor)))
        kanitlar.setdefault("adim_sayisi", "?")
        kanitlar.setdefault("giris_noktasi", None)

        kullanici = (
            "PROJE BITIS BILGISI\n"
            "- Durum: %s\n"
            "- Proje: %s\n"
            "- Çalıştırılabilir giriş noktası: %s\n"
            "- Otonom adım sayısı: %s\n"
            "- Ek not: %s\n"
            % (
                durum,
                slug,
                kanitlar.get("giris_noktasi") or "(doğrulanamadı)",
                kanitlar.get("adim_sayisi"),
                kanitlar.get("not") or "-",
            )
        )

        cikti = {}
        try:
            cikti = evil_groq_client.chat(
                [
                    {"role": "system", "content": KAPANIS_SISTEM},
                    {"role": "user", "content": kullanici},
                ],
                temperature=0.4,
                max_tokens=evil_config.get_evil_stage_max_tokens(),
                stage="kapanis",
            ) or {}
        except Exception as e:
            cikti = {"success": False, "error": str(e)}

        zaman = time.strftime("%Y-%m-%dT%H:%M:%S")
        baslik = (
            "# Kapanış Değerlendirmesi — %s\n\n"
            "- Tarih: %s\n- Durum: %s\n- Giriş noktası: %s\n- Adım sayısı: %s\n"
            % (slug, zaman, durum, kanitlar.get("giris_noktasi") or "(yok)", kanitlar.get("adim_sayisi"))
        )

        if cikti.get("success"):
            metin = str(cikti.get("metin") or "").rstrip()
            blok = _json_blok(metin) or {}
            sonuc = str(blok.get("sonuc") or ("basarili" if durum == "tamamlandi" else "basarisiz"))
            belge = baslik + "- BILDIRIM: gonderildi (Groq)\n\n" + metin + "\n"
            _kapanis_yaz(klasor, belge)
            evil_state.indeksi_guncelle(
                slug,
                {
                    "sonuc": "tamamlandi" if durum == "tamamlandi" else "basarisiz",
                    "kapanis_sonuc": sonuc,
                    "kapanis_zamani": zaman,
                    "yeni_dongu_onerisi": str(blok.get("yeni_dongu_onerisi") or "")[:300],
                },
            )
            return {"success": True, "bildirim": "gonderildi", "sonuc": sonuc, "hata": ""}

        hata = str(cikti.get("error") or "bilinmeyen hata")
        belge = (
            baslik
            + "- BILDIRIM: bekliyor — Groq'a ulaşılamadı (%s)\n\n" % hata
            + _yerel_kapanis_metni(kanitlar)
        )
        _kapanis_yaz(klasor, belge)
        evil_state.indeksi_guncelle(
            slug,
            {
                "sonuc": "tamamlandi" if durum == "tamamlandi" else "basarisiz",
                "kapanis_bildirim": "bekliyor",
                "kapanis_zamani": zaman,
            },
        )
        return {"success": False, "bildirim": "bekliyor", "sonuc": "", "hata": hata}
    except Exception as e:
        logger.warning("kapanis_cagrisi hatası: %s", e)
        return {"success": False, "bildirim": "bekliyor", "sonuc": "", "hata": str(e)}


def _kapanis_yaz(klasor, belge):
    try:
        with open(os.path.join(str(klasor), KAPANIS_DOSYA), "w", encoding="utf-8") as f:
            f.write(belge)
        return True
    except Exception as e:
        logger.warning("60-kapanis.md yazılamadı: %s", e)
        return False


def proje_tamamlandi_isle(klasor, kanitlar=None):
    """TASK_COMPLETE islemi: durum gecisi + Groq kapanis bildirimi."""
    try:
        evil_state.gec(evil_state.TAMAMLANDI)
    except Exception as e:
        logger.warning("tamamlandi gecisi hatası: %s", e)
    kanitlar = dict(kanitlar or {})
    kanitlar.setdefault("durum", "tamamlandi")
    return kapanis_cagrisi(klasor, kanitlar)


def proje_basarisiz_isle(klasor, hata=""):
    """Basarisiz/basarisiz biten proje: durum gecisi + Groq kapanis bildirimi."""
    try:
        evil_state.hata_kaydet(str(hata or ""))
        evil_state.gec(evil_state.HATALI)
    except Exception as e:
        logger.warning("hatali gecisi hatası: %s", e)
    return kapanis_cagrisi(klasor, {"durum": "basarisiz", "not": str(hata or "")})


# ---------------------------------------------------------------------------
# Offline self-test (ag'a/gercek API'ye GITMEZ): python -m backend.evil.evil_engine
# ---------------------------------------------------------------------------


def _self_test():
    import shutil as _shutil
    import tempfile

    failures = 0
    tmp = tempfile.mkdtemp(prefix="evil_engine_test_")
    orig_root = evil_config.get_evil_projects_root
    orig_chat = evil_groq_client.chat

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print(f"[evil_engine] FAIL: {label}")

    try:
        evil_config.get_evil_projects_root = lambda: tmp

        # 1) TUI izleyici: TUI izi + sessizlik penceresi + hata deseni.
        saat = {"t": 0.0}
        izleyici = TuiHazirlikIzleyici(sessizlik_sn=1.5, simdi=lambda: saat["t"])
        check("baslangicta hazir degil", not izleyici.hazir_mi())
        izleyici.besle("C:\\proje> opencode\r\n")
        check("cmd ciktisi TUI degil", not izleyici.tui_bulundu)
        saat["t"] = 1.0
        izleyici.besle("┌───── opencode ─────┐\n│ > prompt            │\n└─────────────────────┘")
        check("TUI izi bulundu", izleyici.tui_bulundu)
        check("sessizlik dolmadan hazir degil", not izleyici.hazir_mi())
        saat["t"] = 3.0
        check("sessizlik dolunca hazir", izleyici.hazir_mi())

        izleyici2 = TuiHazirlikIzleyici(simdi=lambda: saat["t"])
        izleyici2.besle("'opencode' is not recognized as an internal command")
        check("hata deseni tespiti", bool(izleyici2.hata_bulundu))

        # 2) opencode_bekle: hazir olma / timeout / hata (sahte saat+uyku).
        saat["t"] = 0.0
        izleyici3 = TuiHazirlikIzleyici(sessizlik_sn=1.0, simdi=lambda: saat["t"])

        def _uyu(adim):
            saat["t"] += adim

        sonuc = opencode_bekle(izleyici3, timeout_sn=5.0, sessizlik_sn=1.0, uyu=_uyu, simdi=lambda: saat["t"])
        check("timeout -> hazir degil", sonuc["hazir"] is False and "zaman aşımı" in sonuc["hata"])

        saat["t"] = 0.0
        izleyici4 = TuiHazirlikIzleyici(sessizlik_sn=1.0, simdi=lambda: saat["t"])
        izleyici4.besle("┌──┐ │ └┘")

        def _uyu2(adim):
            saat["t"] += adim

        sonuc = opencode_bekle(izleyici4, timeout_sn=5.0, sessizlik_sn=1.0, uyu=_uyu2, simdi=lambda: saat["t"])
        check("bekleme hazirlik bulur", sonuc["hazir"] is True)

        saat["t"] = 0.0
        izleyici5 = TuiHazirlikIzleyici(simdi=lambda: saat["t"])
        izleyici5.besle("command not found: opencode")
        sonuc = opencode_bekle(izleyici5, timeout_sn=5.0, uyu=_uyu2, simdi=lambda: saat["t"])
        check("acik hata -> hemen don", sonuc["hazir"] is False and "çalıştırılamadı" in sonuc["hata"])

        # 3) Payload dogrulama.
        check("bos klasor hatasi", bool(teslim_payload_kontrol("", "yeterince uzun bir prompt " * 5)))
        check("kisa prompt hatasi", bool(teslim_payload_kontrol(tmp, "az")))
        check("gecerli payload", teslim_payload_kontrol(tmp, "yeterince uzun bir baslangic promptu " * 3) == "")

        # 4) Durum gecisleri: prompt_hazir -> teslim_bekliyor -> gelistirme.
        evil_state.gec(evil_state.FIKIR_ARIYOR)
        evil_state.gec(evil_state.ARASTIRMA)
        evil_state.gec(evil_state.TASARIM)
        evil_state.gec(evil_state.PROMPT_HAZIR)
        check("teslim_kaydet", teslim_kaydet(tmp) is True)
        check("durum teslim_bekliyor", evil_state.durumu_yukle()["durum"] == evil_state.TESLIM_BEKLIYOR)
        check("gelistirme_kaydet", gelistirme_kaydet() is True)
        check("durum gelistirme", evil_state.durumu_yukle()["durum"] == evil_state.GELISTIRME)

        # 5) Kapanis cagrisi BASARILI (mock): 60-kapanis.md + indeks + gonderildi.
        klasor = os.path.join(tmp, "projeler", "001-ornek")
        os.makedirs(klasor, exist_ok=True)
        evil_state.indekse_ekle({"slug": "001-ornek", "imza": {}, "sonuc": "uretildi", "klasor": klasor})

        def _chat_ok(messages, **kw):
            return {
                "success": True,
                "text": "## SONUÇ\nBaşarılı.\n## DEĞERLENDİRME\nGiriş noktası doğrulandı.\n## DERSLER\n- dikkat\n\n"
                '```json\n{"sonuc": "basarili", "dersler": "dikkat", "yeni_dongu_onerisi": "benzer fikirden kacin"}\n```',
                "usage": {},
                "skipped": False,
            }

        evil_groq_client.chat = _chat_ok
        sonuc = proje_tamamlandi_isle(klasor, {"giris_noktasi": "index.html", "adim_sayisi": 7})
        check("kapanis gonderildi", sonuc.get("success") is True and sonuc.get("bildirim") == "gonderildi")
        check("kapanis sonuc", sonuc.get("sonuc") == "basarili")
        check("60-kapanis.md yazildi", os.path.exists(os.path.join(klasor, "60-kapanis.md")))
        kayit = [k for k in evil_state.indeksi_yukle() if k.get("slug") == "001-ornek"][-1]
        check("indeks kapanis sonuc", kayit.get("kapanis_sonuc") == "basarili" and kayit.get("sonuc") == "tamamlandi")
        check("durum tamamlandi", evil_state.durumu_yukle()["durum"] == evil_state.TAMAMLANDI)
        with open(os.path.join(klasor, "60-kapanis.md"), "r", encoding="utf-8") as f:
            icerik = f.read()
        check("belgede bildirim gonderildi", "BILDIRIM: gonderildi" in icerik)

        # 6) Kapanis cagrisi BASARISIZ (Groq kapali): yerel kayit + bekliyor.
        evil_state.gec(evil_state.FIKIR_ARIYOR)
        evil_state.gec(evil_state.ARASTIRMA)
        evil_state.gec(evil_state.TASARIM)
        evil_state.gec(evil_state.PROMPT_HAZIR)
        evil_state.gec(evil_state.TESLIM_BEKLIYOR)
        evil_state.gec(evil_state.GELISTIRME)

        def _chat_kota(messages, **kw):
            return {"success": False, "error": "Groq rate limit (429)", "skipped": True, "usage": {}}

        evil_groq_client.chat = _chat_kota
        sonuc = proje_basarisiz_isle(klasor, "OpenCode görevi süre aşımı")
        check("groq kapali -> bekliyor", sonuc.get("success") is False and sonuc.get("bildirim") == "bekliyor")
        with open(os.path.join(klasor, "60-kapanis.md"), "r", encoding="utf-8") as f:
            icerik = f.read()
        check("yerel belge bekliyor", "BILDIRIM: bekliyor" in icerik and "süre aşımı" in icerik)
        kayit = [k for k in evil_state.indeksi_yukle() if k.get("slug") == "001-ornek"][-1]
        check("indeks bekliyor", kayit.get("kapanis_bildirim") == "bekliyor")
        check("durum hatali", evil_state.durumu_yukle()["durum"] == evil_state.HATALI)

        # 7) Hicbir yolda istisna firlamamali (chat patlarsa bile).
        def _chat_boom(messages, **kw):
            raise RuntimeError("beklenmeyen")

        evil_groq_client.chat = _chat_boom
        sonuc = kapanis_cagrisi(klasor, {"durum": "tamamlandi"})
        check("chat patlamasi yutuldu", sonuc.get("bildirim") == "bekliyor")

        # ---------- Faz 6: dongu politikalari ----------

        # 8) dongu_karari: tamamlandi -> cooldown + devam; basarisiz -> durur.
        orig_cooldown = evil_config.get_evil_cycle_cooldown_sn
        try:
            evil_config.get_evil_cycle_cooldown_sn = lambda: 30
            karar = dongu_karari(True, False, "tamamlandi")
            check("tamamlandi -> devam", karar["eylem"] == "devam")
            check("tamamlandi -> cooldown 30", karar["bekle_sn"] == 30)
            karar = dongu_karari(True, False, "basarisiz")
            check("basarisiz -> durur", karar["eylem"] == "durdur")
            # ATLA: durmus dongu yeniden baslatilinca devam eder.
            karar = dongu_karari(True, False, "basladi")
            check("ATLA -> devam", karar["eylem"] == "devam")
            karar = dongu_karari(False, False, "tamamlandi")
            check("dongu kapali -> durur", karar["eylem"] == "durdur")
            karar = dongu_karari(True, True, "tamamlandi")
            check("durdurma istegi -> durur", karar["eylem"] == "durdur")

            # 9) Kota: ustel geri cekilme + limitte durus; gunluk limit -> durur.
            karar = dongu_karari(True, False, "kota", kota_deneme=0)
            check("kota 1 -> bekle 60", karar["eylem"] == "devam" and karar["bekle_sn"] == 60 and karar["kota_deneme"] == 1)
            # FIX-1: Groq'un istedigi sure backoff'tan kisa olamaz.
            karar = dongu_karari(True, False, "kota", kota_deneme=0, retry_after_sn=150)
            check("kota + groq suresi -> 150", karar["bekle_sn"] == 150.0)
            karar = dongu_karari(True, False, "kota", kota_deneme=2, retry_after_sn=30)
            check("backoff buyukse backoff gecerli", karar["bekle_sn"] == kota_bekleme_suresi(3))
            # FIX-3 (Bug #7): anahtar eksikligi kota degildir -> bekleme/retry YOK.
            karar = dongu_karari(True, False, "anahtar_yok")
            check("anahtar_yok -> durur", karar["eylem"] == "durdur" and karar["bekle_sn"] == 0)
            check("anahtar_yok mesaj aciklayici", "anahtar" in karar["neden"])
            # FIX-1 (hata-duzeltme-2): devam adimi uretilemezse dongu durur.
            karar = dongu_karari(True, False, "devam_basarisiz")
            check("devam_basarisiz -> durur", karar["eylem"] == "durdur")
            check("devam_basarisiz mesaj", "GELİŞTİRMEYE DEVAM ET" in karar["neden"])
            check("kota sureleri", [kota_bekleme_suresi(n) for n in (1, 2, 3, 4, 5)] == [60, 120, 240, 480, 600])
            karar = dongu_karari(True, False, "kota", kota_deneme=KOTA_DENEYE_LIMITI - 1)
            check("kota limiti -> durur", karar["eylem"] == "durdur")
            karar = dongu_karari(True, False, "limit")
            check("gunluk limit -> durur", karar["eylem"] == "durdur")
            check("gunluk_limit_doldu", gunluk_limit_doldu({"bugun_proje_sayisi": 99}) is True)
            check("gunluk_limit_dolmadi", gunluk_limit_doldu({"bugun_proje_sayisi": 0}) is False)

            # 10) Kill-switch: bekleme diliminde kesme -> False; dilim <= 1 sn.
            saat2 = {"t": 0.0}
            uyku_adimlari = []

            def _uyku3(adim):
                uyku_adimlari.append(adim)
                saat2["t"] += adim
                if len(uyku_adimlari) >= 3:
                    iptal_edildi["v"] = True

            iptal_edildi = {"v": False}
            tamam = bekleme_durumu(
                30.0,
                uyu=_uyku3,
                simdi=lambda: saat2["t"],
                iptal=lambda: iptal_edildi["v"],
            )
            check("kill-switch bekleme kirar", tamam is False)
            check("kill-switch dilimleri <= 1sn", all(a <= 1.0 for a in uyku_adimlari) and len(uyku_adimlari) <= 4)

            saat2["t"] = 0.0
            uyku_adimlari.clear()
            tamam = bekleme_durumu(2.5, uyu=_uyku3, simdi=lambda: saat2["t"], iptal=lambda: False)
            check("bekleme suresi dolunca True", tamam is True and abs(saat2["t"] - 2.5) < 0.01)

            # 11) resume_karari: 3 temel senaryo.
            check("resume kapali", resume_karari({"durum": "tasarim"}, etkin=False)["mod"] == "kapali")
            check("resume izleme", resume_karari({"durum": "gelistirme_uygulamada"}, etkin=True)["mod"] == "izleme")
            check("resume devam", resume_karari({"durum": "tasarim"}, etkin=True)["mod"] == "devam")
            check("resume devam (arastirma)", resume_karari({"durum": "arastirma"}, etkin=True)["mod"] == "devam")
            check("resume kota", resume_karari({"durum": "kota_bekliyor"}, etkin=True)["mod"] == "kota")
            check("resume bekle", resume_karari({"durum": "tamamlandi"}, etkin=True)["mod"] == "bekle")
        finally:
            evil_config.get_evil_cycle_cooldown_sn = orig_cooldown

        # 12) FIX-3: yarim gelistirme tespiti (store enjeksiyonlu, offline).
        class _FakeStore:
            def __init__(self, plans):
                self._plans = plans

            def list_active_plans(self):
                return self._plans

        klasor_yarim = os.path.join(tmp, "projeler", "003-yarim")
        os.makedirs(klasor_yarim, exist_ok=True)
        plan_yarim = {
            "path": klasor_yarim,
            "name": "003-yarim",
            "goal": "test hedef",
            "parts": 3,
            "current_part": 2,
        }
        bulunan = yarim_gelistirme_bul(store=_FakeStore([plan_yarim]))
        check(
            "yarim proje bulundu",
            len(bulunan) == 1 and bulunan[0]["parca"] == "2/3" and bulunan[0]["slug"] == "003-yarim",
        )
        plan_bitmis = dict(plan_yarim, current_part=3)
        check("bitmis plan listelenmez", not yarim_gelistirme_bul(store=_FakeStore([plan_bitmis])))
        plan_kayip = dict(plan_yarim, path=os.path.join(tmp, "projeler", "999-yok"))
        check("kayip klasor atlanir", not yarim_gelistirme_bul(store=_FakeStore([plan_kayip])))
        plan_disi = dict(plan_yarim, path=tmp)  # evil koku disinda
        check("evil kok disi atlanir", not yarim_gelistirme_bul(store=_FakeStore([plan_disi])))

        class _BozukStore:
            def list_active_plans(self):
                raise RuntimeError("bozuk")

        check("bozuk store -> bos", yarim_gelistirme_bul(store=_BozukStore()) == [])
    finally:
        evil_config.get_evil_projects_root = orig_root
        evil_groq_client.chat = orig_chat
        _shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        raise SystemExit("evil_engine self-test FAIL (hata sayisi=%d)" % failures)
    print("[OK] evil_engine self-test gecti.")


if __name__ == "__main__":
    _self_test()

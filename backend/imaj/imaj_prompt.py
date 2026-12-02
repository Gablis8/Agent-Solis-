# -*- coding: utf-8 -*-
"""İmaj Analizi — puanlama kategorileri ve Gemini promptları.

Bu modül, "imaj puanlama / değerlendirme" özelliğinin KATEGORİ listesini ve
Gemini'ye (gemini-3.5-flash-lite) gönderilen system/user promptlarını üretir.
Kategori listesi TEK YERDE tutulur; hem prompta hem de `imaj_scorer`'daki
ayrıştırıcıya (etiket -> anahtar eşlemesi) buradan beslenir. Böylece kategori
eklemek/çıkarmak yalnızca bu dosyayı değiştirir.

Offline self-test: python -m backend.imaj.imaj_prompt
"""

# ---------------------------------------------------------------------------
# 7 puanlama kategorisi (hepsi 10 üzerinden)
# ---------------------------------------------------------------------------

KATEGORILER = (
    {
        "key": "guven",
        "label": "Güven",
        "aciklama": "Kullanıcıda güven/itibar uyandırma (sağlamlık, kurumsal duruş, güvenlik hissi)",
    },
    {
        "key": "ulasilmazlik",
        "label": "Ulaşılmazlık",
        "aciklama": "Markanın seçkin / üst segment / çekici-ama-mesafeli (prestijli) hissettirmesi",
    },
    {
        "key": "erisilebilirlik",
        "label": "Erişilebilirlik",
        "aciklama": "Herkesin kolayca kullanabilmesi (okunabilirlik, kontrast, sezgisel gezinme)",
    },
    {
        "key": "kalite_algisi",
        "label": "Kalite Algısı",
        "aciklama": "Genel kalite ve özen izlenimi (detaylar, geçişler, cilalı his)",
    },
    {
        "key": "modernlik",
        "label": "Modernlik",
        "aciklama": "Güncel/çağdaş tasarım dili (güncel trendler, taze görünüm)",
    },
    {
        "key": "profesyonellik",
        "label": "Profesyonellik",
        "aciklama": "Kurumsal ve profesyonel duruş, ciddiyet ve güvenilirlik izlenimi",
    },
    {
        "key": "tutarlilik",
        "label": "Tutarlılık",
        "aciklama": "Renk, tipografi, boşluk ve bileşenlerin tutarlı kullanımı",
    },
)


def kategori_satirlari():
    """Prompt içine gömülecek 'Kategori — açıklama' satır listesi."""
    return "\n".join("- %s: %s" % (k["label"], k["aciklama"]) for k in KATEGORILER)


def kategori_etiketleri():
    """Virgülle ayrılmış kategori etiket listesi (bilgi/UI için)."""
    return ", ".join(k["label"] for k in KATEGORILER)


def sistem_prompu():
    """Gemini'ye verilen system talimatı (kategori listesi otomatik gömülür)."""
    return (
        "Sen deneyimli bir UI/UX tasarım eleştirmeni ve marka algısı analistisin.\n"
        "Sana bir yazılım projesinin frontend/UI yapısının TEKNİK anlatımı verilir.\n"
        "Görevin, bu anlatıma dayanarak projenin kullanıcıda bıraktığı İMAJI (algıyı)\n"
        "aşağıdaki %d kategoride 10 üzerinden (0=en kötü, 10=en iyi) puanlamaktır.\n\n"
        "Kategoriler:\n%s\n\n"
        "KRİTİK KURALLAR:\n"
        "- Her kategori için 0-10 arasında bir puan ver (tam sayı veya 0.5'li ondalık).\n"
        "- Her kategoriye en fazla 1 cümlelik kısa bir gerekçe (not) ekle.\n"
        "- Kategori ADLARINI birebir kullan; kategori ekleme/çıkarma.\n"
        "- YALNIZCA geçerli bir JSON nesnesi döndür; açıklama, markdown, kod bloğu YAZMA.\n"
        "Şema (tam olarak bu alan adlarıyla):\n"
        '{"kategoriler":[{"ad":"Güven","puan":7,"not":"kısa gerekçe"}, ...]}'
        % (len(KATEGORILER), kategori_satirlari())
    )


def kullanici_prompu(agent_output, project_name=""):
    """Ajanın frontend/UI anlatımını puanlatan user talimatı.

    `project_name` verilirse başa 'Proje: ...' satırı eklenir (opsiyonel bağlam).
    """
    baslik = ("Proje: %s\n\n" % project_name.strip()) if (project_name or "").strip() else ""
    return (
        "{baslik}Aşağıda, ajanın projenin frontend/UI yapısını okumasıyla elde ettiği "
        "teknik anlatım bulunmaktadır. Bu anlatımı dikkate alarak projenin imajını "
        "{n} kategoride 10 üzerinden puanla.\n\n"
        "FRONTEND/UI TEKNİK ANLATIMI:\n---\n{cikti}\n---\n\n"
        "Yalnızca yukarıdaki JSON şemasına uygun TEK bir JSON nesnesi döndür."
    ).format(baslik=baslik, n=len(KATEGORILER), cikti=agent_output)


# ---------------------------------------------------------------------------
# Offline self-test: python -m backend.imaj.imaj_prompt
# ---------------------------------------------------------------------------


def _self_test():
    failures = 0

    def check(label, cond):
        nonlocal failures
        if not cond:
            failures += 1
            print("[imaj_prompt] FAIL: %s" % label)

    check("kategori sayısı 7", len(KATEGORILER) == 7)
    keys = [k["key"] for k in KATEGORILER]
    check("anahtarlar benzersiz", len(keys) == len(set(keys)))
    check(
        "sabit 4 kategori var",
        {"guven", "ulasilmazlik", "erisilebilirlik", "kalite_algisi"}.issubset(set(keys)),
    )
    check(
        "ek 3 kategori var",
        {"modernlik", "profesyonellik", "tutarlilik"}.issubset(set(keys)),
    )

    sistem = sistem_prompu()
    check("sistemde kategori satırları", "Güven" in sistem and "Tutarlılık" in sistem)
    check("sistemde şema", '"ad"' in sistem and '"puan"' in sistem)

    kull = kullanici_prompu("örnek UI anlatımı", "Projem")
    check("kullanıcı promptunda anlatım", "örnek UI anlatımı" in kull)
    check("kullanıcı promptunda proje adı", "Proje: Projem" in kull)
    kull_bos = kullanici_prompu("x", "")
    check("boş proje adında başlık yok", "Proje:" not in kull_bos)

    if failures:
        raise SystemExit("imaj_prompt self-test FAIL (hata sayısı=%d)" % failures)
    print("[OK] imaj_prompt self-test geçti.")


if __name__ == "__main__":
    _self_test()

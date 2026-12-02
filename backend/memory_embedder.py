"""
memory_embedder.py — MEMORY FAZ 3: anlamsal arama için vektör üretimi.

Bu modül, kalıcı hafızadaki anıları Gemini embedding modeliyle vektörleştirir:

- `embed_query(text)`  : bir sorgu metnini vektöre çevirir (hibrit arama için).
- `embed_missing(...)`: vektörü eksik/eski anıları toplu vektörler.
- `schedule_embed_missing(...)`: vektörlemeyi ARKA PLANDA (daemon thread) başlatır.

Tasarım ilkeleri:
- Anlamsal arama **varsayılan KAPALI**dır (`memory_semantic_enabled`); kapalıysa
  bu modül hiçbir iş yapmaz (ağ/kota tüketmez).
- Tüm çağrılar `critical=False`: kota darsa hiç beklemez, zarif biçimde atlar.
- Vektör üretilemezse anı vektörsüz kalır; FTS5/BM25 yine bulur (zarif bozulma).
- Model değişirse `vec_model` uyuşmazlığı anıları yeniden vektörler.
"""

import logging
import threading

from backend import config_manager, gemini_client

logger = logging.getLogger(__name__)

# Aynı anda yalnızca bir arka plan vektörleme işi çalışsın.
_bg_lock = threading.Lock()
_bg_running = False


def _enabled():
    return bool(config_manager.memory_semantic_enabled())


def current_model():
    return config_manager.get_embedding_model()


def embed_query(text, model=None):
    """Sorgu metnini vektöre çevirir; kapalı/başarısızsa None (FTS5-only)."""
    if not _enabled():
        return None
    text = (text or "").strip()
    if not text:
        return None
    result = gemini_client.embed_text(text, model=model or current_model())
    if result.get("success"):
        return result.get("values")
    return None


def embed_missing(store, project_id=None, limit=20):
    """Vektörü eksik/eski anıları vektörler. Dönen: {"embedded": N, "skipped": bool}."""
    if store is None or not _enabled():
        return {"embedded": 0, "skipped": True}
    model = current_model()
    pending = store.pending_embeddings(model, project_id=project_id, limit=limit)
    embedded = 0
    for mid, content in pending:
        result = gemini_client.embed_text(content, model=model)
        if result.get("success"):
            if store.set_embedding(mid, result.get("values"), model):
                embedded += 1
        else:
            # Kota/anahtar yok: daha fazla denemek anlamsız -> zarifçe dur.
            return {"embedded": embedded, "skipped": True}
    return {"embedded": embedded, "skipped": False}


def schedule_embed_missing(store, project_id=None):
    """Vektörlemeyi arka planda başlatır (zaten çalışıyorsa hiçbir şey yapmaz)."""
    global _bg_running
    if store is None or not _enabled():
        return False
    with _bg_lock:
        if _bg_running:
            return False
        _bg_running = True

    def _worker():
        global _bg_running
        try:
            embed_missing(store, project_id=project_id)
        except Exception:
            logger.debug("Arka plan vektörleme hatası", exc_info=True)
        finally:
            with _bg_lock:
                _bg_running = False

    threading.Thread(target=_worker, name="memory-embedder", daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# Offline self-test: python -m backend.memory_embedder
# ---------------------------------------------------------------------------

def _self_test():
    import os
    import tempfile

    from backend import memory_store

    tmp = tempfile.mkdtemp(prefix="Agent Solis_embed_")
    db = os.path.join(tmp, "embed.db")
    proj = os.path.join(tmp, "ProjeE")
    memory_store.reset_for_tests(db)

    # Anlamsal arama kapalıyken hiçbir iş yapılmamalı (ağ çağrısı yok).
    orig_enabled = config_manager.memory_semantic_enabled
    config_manager.memory_semantic_enabled = lambda: False
    try:
        store = memory_store.get_store()
        assert store is not None
        pid = store.ensure_project(proj)
        store.add_fact(pid, "Flappy Bird Pygame ile yazıldı.")
        assert embed_query("kuş oyunu") is None, "kapalıyken sorgu vektörü olmamalı"
        rep = embed_missing(store)
        assert rep == {"embedded": 0, "skipped": True}, rep
        print("[OK] 1) kapalıyken vektörleme yapılmıyor")
    finally:
        config_manager.memory_semantic_enabled = orig_enabled
        memory_store.reset_for_tests()

    # Açıkken sahte embed_text ile vektörleme.
    db2 = os.path.join(tmp, "embed2.db")
    memory_store.reset_for_tests(db2)
    orig_enabled = config_manager.memory_semantic_enabled
    orig_embed = gemini_client.embed_text
    config_manager.memory_semantic_enabled = lambda: True
    try:
        store = memory_store.get_store()
        pid = store.ensure_project(proj)

        def fake_embed(text, model=None, critical=False):
            # Basit deterministik sahte vektör (metin uzunluğuna göre).
            return {"success": True, "values": [1.0, 0.0, float(len(text) % 7)]}

        gemini_client.embed_text = fake_embed
        store.add_fact(pid, "Flappy Bird Pygame ile yazıldı.")
        store.add_reply(pid, "Kota havuzu Lock ile korunuyor.")
        rep = embed_missing(store, project_id=pid)
        assert rep["embedded"] == 2, rep
        assert store.embedding_stats(pid)["embedded"] == 2
        # İkinci tur: vektörlü anı kalmadı -> 0.
        rep2 = embed_missing(store, project_id=pid)
        assert rep2["embedded"] == 0, rep2
        print("[OK] 2) açıkken eksik anılar vektörleniyor")

        # Sorgu vektörü + hibrit arama: parafrazı yakalar (sahte vektörde uzunluk bazlı).
        qv = embed_query("kuş oyunu Pygame")
        assert qv is not None
        print("[OK] 3) sorgu vektörü üretiliyor (açıkken)")

        # Kota (skipped) durumunda zarif duruş.
        gemini_client.embed_text = (
            lambda text, model=None, critical=False: {
                "success": False,
                "skipped": True,
                "error": "quota",
            }
        )
        store.add_reply(pid, "Yeni anı vektörsüz kaldı.")
        rep3 = embed_missing(store, project_id=pid)
        assert rep3["skipped"] is True and rep3["embedded"] == 0, rep3
        print("[OK] 4) kota durumunda vektörleme zarifçe atlanıyor")
    finally:
        config_manager.memory_semantic_enabled = orig_enabled
        gemini_client.embed_text = orig_embed
        memory_store.reset_for_tests()

    print("[OK] memory_embedder self-test geçti.")


if __name__ == "__main__":
    _self_test()

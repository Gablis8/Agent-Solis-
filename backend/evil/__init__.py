# -*- coding: utf-8 -*-
"""Evil Mode — ozgun urun fikri kesif ve Agent Solis'e otomatik proje teslim sistemi.

Bu paket Agent Solis'in mevcut Gemini/OpenCode akisina BAGIMSIZDIR: kendi
Groq (GPT-OSS-120B) API katmanina, arastirmasina, durum makinesine ve
kullanim kaydina sahiptir. Mevcut modulleri import etmez (yalnizca
`config_manager`'in config okuma/yazma temelini kullanir).

Moduller (bkz. plan/evil-mode/):
  - evil_config      : `evil_*` config anahtarlari (Faz 1)
  - evil_groq_client : Groq / GPT-OSS-120B istemcisi (Faz 1)
  - evil_research    : web arastirmasi (Faz 2)
  - evil_state       : durum makinesi + checkpoint (Faz 3)
  - evil_stages      : asamali uretim S1-S5 (Faz 3)
  - evil_prompt      : Agent Solis baslangic promptu (Faz 3)
  - evil_engine      : otonom dongu (Faz 4-6)
"""

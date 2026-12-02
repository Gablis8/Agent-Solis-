# -*- coding: utf-8 -*-
"""İmaj Analizi — projenin kullanıcıda bıraktığı imajın (algının) otonom puanlanması.

Bu paket, Agent Solis'in mevcut chat -> Gemini -> OpenCode -> AGENT_TASK_DONE
zincirinden BAĞIMSIZ bir yan modüldür: mevcut kodlama akışına dokunmaz. Yalnızca
(1) kayıtlı Gemini anahtarı üzerinden `gemini_client.generate_chat_response`'u ve
(2) `config_manager`'in model okumasını kullanır.

Modüller (bkz. plan/imaj-analizi/):
  - imaj_prompt : 7 puanlama kategorisi + Gemini system/user promptları (Faz 1)
  - imaj_scorer : ajan çıktısını puanlayan servis (Faz 1)
  - imaj_kopru  : analiz cmd'sine prompt yazan + AGENT_TASK_DONE dinleyen köprü (Faz 2)

Desktop/UI tarafı (bkz. plan/imaj-analizi/):
  - desktop/analyze_window : ayrı OS penceresi + AnalyzeBridge (Faz 3, 5)
  - frontend/analyze.html + analyze.js + analyze.css : analiz arayüzü (Faz 4)
"""

import json
import logging
from backend import groq_client
logger=logging.getLogger(__name__)
SYSTEM_PROMPT="Sen sadece analiz yap."
def analyze_goal(goal: str):
    g=(goal or "").strip()
    if not g: return {"success":False,"error":"Hedef bos"}
    if not groq_client.get_groq_api_key(): return {"success":False,"error":"Groq API key not configured"}
    return {"success":False,"error":"not implemented"}
def format_report(analysis: dict):
    return "Proje Analizi (Groq)"

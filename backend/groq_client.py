import json,logging,urllib.error,urllib.request
from backend import config_manager
logger=logging.getLogger(__name__)
GROQ_BASE_URL='https://api.groq.com/openai/v1/chat/completions'
TEST_PROMPT="Respond with 'OK'."
def _build_messages(messages):
    out=[]
    for m in messages or []:
        if isinstance(m,dict):
            role=m.get('role','user'); content=m.get('content','')
        else:
            role='user'; content=str(m)
        if role not in ('user','assistant','system'): role='user'
        out.append({'role':role,'content':content or ''})
    return out
def get_groq_api_key():
    return config_manager.get_groq_api_key()
def get_groq_model():
    m=config_manager.get_groq_model()
    return (m or '').strip() or 'openai/gpt-oss-120b'
def test_connection(api_key=None,model=None):
    key=(api_key or get_groq_api_key()).strip()
    if not key: return {'success':False,'error':'Groq API key is empty'}
    mdl=(model or get_groq_model()).strip() or 'openai/gpt-oss-120b'
    body={'model':mdl,'messages':[{'role':'user','content':TEST_PROMPT}],'temperature':0.1,'max_tokens':16}
    req=urllib.request.Request(GROQ_BASE_URL,data=json.dumps(body).encode('utf-8'),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'application/json'},method='POST')
    try:
        with urllib.request.urlopen(req,timeout=30) as resp:
            raw=resp.read().decode('utf-8','replace')
        data=json.loads(raw)
        try: text=data['choices'][0]['message']['content']
        except Exception: text=raw
        return {'success':bool(text),'text':text,'model':mdl}
    except Exception as e:
        logger.warning('Groq test failed: %s',e)
        return {'success':False,'error':str(e)}
def generate_chat_completion(messages,model=None,temperature=0.2,max_tokens=800):
    key=get_groq_api_key().strip()
    if not key: return {'success':False,'error':'Groq API key is not configured.'}
    mdl=(model or get_groq_model()).strip() or 'openai/gpt-oss-120b'
    body={'model':mdl,'messages':_build_messages(messages),'temperature':temperature,'max_tokens':max_tokens}
    req=urllib.request.Request(GROQ_BASE_URL,data=json.dumps(body).encode('utf-8'),headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','Accept':'application/json'},method='POST')
    try:
        with urllib.request.urlopen(req,timeout=120) as resp:
            raw=resp.read().decode('utf-8','replace')
        data=json.loads(raw)
        try: text=(data['choices'][0]['message']['content'] or '')
        except Exception: text=''
        if not text: return {'success':False,'error':'Groq returned empty response'}
        return {'success':True,'text':text,'model':mdl}
    except Exception as e:
        logger.warning('Groq request failed: %s',e)
        return {'success':False,'error':str(e)}


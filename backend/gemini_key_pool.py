import logging
import time
from backend import config_manager
logger=logging.getLogger(__name__)
class GeminiKeyPool:
    def __init__(self):
        self._index=0; self._cooldown_until={}
    def _keys(self):
        keys=config_manager.get_gemini_api_keys()
        res=[]
        for k in keys or []:
            if not k: continue
            sk=str(k).strip()
            if sk: res.append(sk)
        return res
    def keys_count(self):
        return len(self._keys())
    def get_next_key(self):
        keys=self._keys()
        if not keys:
            s=config_manager.get_gemini_api_key()
            return s.strip() if s and s.strip() else None
        now=time.time()
        for _ in range(len(keys)):
            k=keys[self._index%len(keys)]; self._index=(self._index+1)%len(keys)
            until=self._cooldown_until.get(k)
            if until and until>now: continue
            return k
        k=keys[self._index%len(keys)]; self._index=(self._index+1)%len(keys)
        return k
    def mark_rate_limited(self,key,seconds=90):
        if not key: return
        sk=str(key).strip()
        if not sk: return
        self._cooldown_until[sk]=time.time()+max(15,int(seconds))
    def mark_ok(self,key):
        if not key: return
        sk=str(key).strip()
        if not sk: return
        self._cooldown_until.pop(sk,None)
    def clear_cooldown(self):
        self._cooldown_until.clear()
_pool=GeminiKeyPool()
def get_pool(): return _pool

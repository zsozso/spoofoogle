"""Read-only, credential-scoped model catalog for the authenticated dashboard."""
import asyncio,hashlib,logging,threading,time
from ai_backend_settings import credentials,config,api_provider,validate_base_url,verify_local_endpoint,DEFAULT_LOCAL_BASE_URL

_models_lock=threading.Lock()
_models_cache={}

def _record(item):
 if isinstance(item,dict):return item
 if callable(getattr(item,'model_dump',None)):return item.model_dump()
 return getattr(item,'__dict__',{})
def _candidate(item,provider='openai'):
 import re
 data=_record(item)
 if not isinstance(data,dict):return None
 name=data.get('id')
 pattern=r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,149}' if provider=='local' else r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}'
 if not isinstance(name,str) or not re.fullmatch(pattern,name) or '..' in name or name.endswith('/'):return None
 inputs=data.get('input_modalities');outputs=data.get('output_modalities')
 if isinstance(inputs,list) and 'text' not in inputs or isinstance(outputs,list) and 'text' not in outputs:return None
 confirmed=isinstance(inputs,list) and 'text' in inputs and isinstance(outputs,list) and 'text' in outputs
 # Exclude known non-text tasks, not particular model generations or price tiers.
 blocked=r'(?:^|[-_:])(?:whisper|tts|audio|realtime|transcribe|transcription|embedding|embeddings|moderation|image|dall|sora|search|deep-research)(?:[-_:]|$)'
 if not confirmed and re.search(blocked,name,re.I):return None
 return name

def available_models(root,key=None,provider=None,base_url=None):
 provider=provider or api_provider(config(root)['backend'])
 if provider not in ('openai','deepseek','local'):raise ValueError('Nieprawidłowy dostawca API.')
 resolved_url=None;saved_local_url=None
 if provider=='local':
  resolved_url=verify_local_endpoint(base_url or config(root,'local').get('base_url',DEFAULT_LOCAL_BASE_URL))
  saved_local_url=validate_base_url(config(root,'local').get('base_url',DEFAULT_LOCAL_BASE_URL))
  key=key if key is not None and key!='' else credentials(root,provider,base_url=resolved_url)
  if key and (not isinstance(key,str) or len(key)>2048 or any(ord(c)<33 for c in key)):raise ValueError('Podaj poprawny klucz API wybranego dostawcy.')
 else:
  key=key if key is not None and key!='' else credentials(root,provider)
  if not isinstance(key,str) or not key.startswith('sk-') or len(key)<20 or len(key)>2048 or any(ord(c)<33 for c in key):raise ValueError('Podaj poprawny klucz API wybranego dostawcy.')
 identity=hashlib.sha256((provider+'|'+(resolved_url or '')+'|'+key).encode()).hexdigest()
 with _models_lock:
  cached=_models_cache.get(identity)
  if cached and time.monotonic()-cached[0]<300:return {'models':cached[1]}
 async def fetch():
  from openai import AsyncOpenAI
  import httpx
  for name in ('httpx','httpcore'):logging.getLogger(name).setLevel(logging.CRITICAL)
  extra={'base_url':'https://api.deepseek.com'} if provider=='deepseek' else {'base_url':resolved_url} if provider=='local' else {}
  async with AsyncOpenAI(api_key=key or ('local' if provider=='local' else ''),**extra,max_retries=0,timeout=10,http_client=httpx.AsyncClient(trust_env=False)) as client:
   page=await client.models.list();names=set();pages=0
   while True:
    pages+=1
    if pages>20:raise ValueError('Model catalog exceeds pagination limit')
    for item in page.data:
     name=_candidate(item,provider)
     if name and (provider!='deepseek' or name.startswith('deepseek-')):names.add(name)
    if not callable(getattr(page,'has_next_page',None)) or not page.has_next_page():break
    page=await page.get_next_page()
  return sorted(names)

 try:
  names=asyncio.run(fetch())
  from api_provider_errors import record
  if key==credentials(root,provider) and (provider!='local' or resolved_url==saved_local_url):record(root,provider,expected_key=key)
 except Exception as error:
  from api_provider_errors import classify,message,record
  if key==credentials(root,provider) and (provider!='local' or resolved_url==saved_local_url):record(root,provider,classify(error,provider),expected_key=key)
  if classify(error,provider)['error_code']!='api_error':raise ValueError(message(error,provider)) from None
  if type(error).__name__=='AuthenticationError':raise ValueError('Klucz API wybranego dostawcy został odrzucony.') from None
  raise ValueError('Nie udało się pobrać listy modeli wybranego dostawcy API.') from None
 with _models_lock:
  expired=[key for key,(checked,_) in _models_cache.items() if time.monotonic()-checked>=300]
  for key in expired:_models_cache.pop(key,None)
  if len(_models_cache)>=32:_models_cache.pop(min(_models_cache,key=lambda key:_models_cache[key][0]))
  _models_cache[identity]=(time.monotonic(),names)
 return {'models':names}

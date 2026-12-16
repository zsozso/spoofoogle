"""Read-only provider balance/quota snapshots. Never returns credentials or raw RPC data."""
import copy,datetime,hashlib,json,math,queue,subprocess,threading,time
from decimal import Decimal,InvalidOperation
from pathlib import Path
from ai_backend_settings import credentials

_lock=threading.Lock();_cache={}

def _decimal(value):
 if not isinstance(value,str) or len(value)>64:raise ValueError('Invalid balance')
 try:number=Decimal(value)
 except InvalidOperation:raise ValueError('Invalid balance') from None
 if not number.is_finite() or abs(number.adjusted())>20:raise ValueError('Invalid balance')
 return format(number,'f')

def deepseek_balance(key):
 import httpx
 with httpx.Client(timeout=8,trust_env=False,follow_redirects=False) as client:
  response=client.get('https://api.deepseek.com/user/balance',headers={'Authorization':'Bearer '+key});response.raise_for_status()
  if len(response.content)>65536:raise ValueError('Oversize balance response')
  value=response.json()
 if type(value.get('is_available')) is not bool:raise ValueError('Invalid balance status')
 balances=[]
 for item in value.get('balance_infos',[])[:8]:
  if item.get('currency') not in ('USD','CNY'):continue
  balances.append({'currency':item['currency'],**{name:_decimal(item[name]) for name in ('total_balance','granted_balance','topped_up_balance')}})
 if not balances:raise ValueError('Balance unavailable')
 return {'available':value['is_available'],'balances':balances}

def _number(value):return type(value) in (int,float) and math.isfinite(value)

def normalize_codex(limits,usage):
 buckets=limits.get('rateLimitsByLimitId')
 if not isinstance(buckets,dict) or not buckets:buckets={'codex':limits.get('rateLimits')}
 windows=[]
 for bucket_id,bucket in list(buckets.items())[:16]:
  if not isinstance(bucket,dict):continue
  for kind in ('primary','secondary'):
   window=bucket.get(kind)
   if not isinstance(window,dict):continue
   percent=window.get('usedPercent');minutes=window.get('windowDurationMins');reset=window.get('resetsAt')
   if not _number(percent) or not 0<=percent<=100 or type(minutes) is not int or not 0<minutes<=525600:continue
   if reset is not None and (not _number(reset) or not 0<reset<32503680000):reset=None
   windows.append({'bucket':str(bucket_id)[:80],'used_percent':percent,'window_minutes':minutes,'resets_at':reset})
 daily=[]
 for item in (usage.get('dailyUsageBuckets') or [])[:400]:
  if not isinstance(item,dict) or type(item.get('tokens')) is not int or item['tokens']<0:continue
  try:datetime.date.fromisoformat(item.get('startDate',''))
  except (TypeError,ValueError):continue
  daily.append({'date':item['startDate'],'tokens':item['tokens']})
 daily.sort(key=lambda item:item['date'])
 return {'windows':windows,'daily':daily,'daily_available':isinstance(usage.get('dailyUsageBuckets'),list)}

def codex_usage():
 from codex_backend import executable
 from codex_auth import environment
 process=subprocess.Popen([executable(),'app-server','--stdio','-c','forced_login_method="chatgpt"'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=environment(),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
 messages=queue.Queue(maxsize=256);deadline=time.monotonic()+18
 def read():
  try:
   for line in process.stdout:
    if len(line)>1_000_000:continue
    try:value=json.loads(line)
    except ValueError:continue
    try:messages.put_nowait(value)
    except queue.Full:break
  finally:
   try:messages.put_nowait(None)
   except queue.Full:pass
 threading.Thread(target=read,daemon=True).start()
 def send(value):process.stdin.write((json.dumps(value)+'\n').encode());process.stdin.flush()
 def rpc(identifier,method):
  send({'id':identifier,'method':method,'params':{'clientInfo':{'name':'spoofoogle_usage','version':'1'}} if method=='initialize' else {}})
  while True:
   remaining=deadline-time.monotonic()
   if remaining<=0:raise TimeoutError()
   message=messages.get(timeout=remaining)
   if message is None:raise RuntimeError('Codex stopped')
   if isinstance(message,dict) and message.get('id')==identifier:
    if 'error' in message:raise ValueError('Unsupported Codex account method')
    value=message.get('result',{})
    if not isinstance(value,dict):raise ValueError('Invalid Codex result')
    return value
 try:
  rpc(1,'initialize');send({'method':'initialized','params':{}})
  limits=rpc(2,'account/rateLimits/read')
  try:usage=rpc(3,'account/usage/read')
  except (ValueError,queue.Empty,TimeoutError):usage={}
  value=normalize_codex(limits,usage)
  if not value['windows'] and not value['daily_available']:raise ValueError('Codex usage unavailable')
  return value
 finally:
  if process.poll() is None:
   process.terminate()
   try:process.wait(timeout=2)
   except subprocess.TimeoutExpired:process.kill();process.wait(timeout=2)
  for stream in (process.stdin,process.stdout):
   if stream:stream.close()

def snapshot(root,provider):
 if provider not in ('codex','openai','deepseek','local'):raise ValueError('Nieprawidłowy dostawca AI.')
 if provider in ('openai','local'):return {'provider':provider,'status':'unsupported','checked_at':time.time()}
 if provider=='deepseek':
  key=credentials(root,'deepseek')
  if not key:return {'provider':provider,'status':'missing_key'}
  identity=hashlib.sha256(('deepseek|'+key).encode()).hexdigest()
 else:
  from codex_auth import auth_home,generation
  home=auth_home();path=home/'auth.json'
  try:stamp=(path.stat().st_mtime_ns,path.stat().st_size)
  except OSError:stamp=None
  identity=hashlib.sha256(json.dumps([str(home),generation(root),stamp]).encode()).hexdigest()
 with _lock:
  cached=_cache.get(identity)
  if cached and time.monotonic()-cached[0]<60:return copy.deepcopy(cached[1])
  try:value={'provider':provider,'status':'ok',**(deepseek_balance(key) if provider=='deepseek' else codex_usage())}
  except Exception as error:
   from api_provider_errors import classify
   value={'provider':provider,'status':'unavailable',**(classify(error,provider) if provider=='deepseek' else {})}
  value['checked_at']=time.time();_cache.clear();_cache[identity]=(time.monotonic(),value)
  return copy.deepcopy(value)

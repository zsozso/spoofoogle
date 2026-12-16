"""Shared AI provider configuration; credentials never appear in dashboard state."""
import hashlib,importlib.util,ipaddress,json,os,re,socket,tomllib,uuid
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_MODEL='gpt-6.2-sol'
DEFAULT_LOCAL_BASE_URL='http://127.0.0.1:11434/v1'
DEFAULT_LOCAL_MODEL='qwen3:4b'

def shared_root(root):
 root=Path(root);path=root/'assistant_backend.json'
 return path.resolve().parent if path.exists() else root

def _read(path,default):
 try:return json.loads(Path(path).read_text(encoding='utf-8-sig'))
 except (OSError,ValueError):return default

def secret_path(root):return shared_root(root).parent/'runtime/openai_credentials.json'

def secret(root):
 value=_read(secret_path(root),{})
 return value if isinstance(value,dict) else {}

API_DEFAULTS={'openai':{'model':DEFAULT_MODEL,'web_search':True},'deepseek':{'model':'deepseek-flash','web_search':False},'local':{'model':DEFAULT_LOCAL_MODEL,'base_url':DEFAULT_LOCAL_BASE_URL,'web_search':False}}

def api_provider(backend):return backend if backend in API_DEFAULTS else 'openai'

def credential_name(backend):
 provider=api_provider(backend)
 return 'deepseek_api_key' if provider=='deepseek' else 'local_api_key' if provider=='local' else 'api_key'

def _is_local_ip(ip):
 return ip.is_loopback or ip.is_private or ip.is_link_local

def _is_local_hostname(hostname):
 host=hostname.strip().rstrip('.').lower()
 if not host:return False
 try:ip=ipaddress.ip_address(host.split('%',1)[0])
 except ValueError:
  return host=='localhost' or host.endswith('.local')
 return _is_local_ip(ip)

def validate_base_url(value):
 if not isinstance(value,str) or not 1<=len(value)<=2048 or value!=value.strip() or any(ord(c)<32 or c.isspace() for c in value):raise ValueError('Nieprawidłowy adres lokalnego serwera LLM.')
 try:
  parsed=urlsplit(value)
  port=parsed.port
 except ValueError:raise ValueError('Nieprawidłowy adres lokalnego serwera LLM.') from None
 if parsed.scheme not in ('http','https') or not parsed.hostname or '@' in parsed.netloc or parsed.netloc.endswith(':') or parsed.username or parsed.password or parsed.query or parsed.fragment:raise ValueError('Podaj poprawny adres HTTP(S) lokalnego serwera LLM.')
 if port is not None and not 1<=port<=65535:raise ValueError('Nieprawidłowy adres lokalnego serwera LLM.')
 if not _is_local_hostname(parsed.hostname):raise ValueError('Lokalny serwer LLM musi działać w sieci lokalnej lub na localhost.')
 return value.rstrip('/')

def verify_local_endpoint(value):
 normalized=validate_base_url(value)
 host=urlsplit(normalized).hostname.strip().rstrip('.').lower()
 try:
  if _is_local_ip(ipaddress.ip_address(host.split('%',1)[0])):return normalized
 except ValueError:
  pass
 try:infos=socket.getaddrinfo(host,None)
 except OSError:return normalized
 for info in infos:
  try:ip=ipaddress.ip_address(info[4][0].split('%',1)[0])
  except ValueError:raise ValueError('Lokalny serwer LLM musi działać w sieci lokalnej lub na localhost.') from None
  if not _is_local_ip(ip):raise ValueError('Lokalny serwer LLM musi działać w sieci lokalnej lub na localhost.')
 return normalized

def _env_local_base_url():
 raw=os.environ.get('LOCAL_LLM_BASE_URL',DEFAULT_LOCAL_BASE_URL)
 try:return validate_base_url(raw)
 except ValueError:return ''

def credentials(root,backend=None,base_url=None):
 backend=backend or config(root)['backend'];provider=api_provider(backend)
 stored=secret(root)
 if provider=='local':
  configured_url=config(root,'local').get('base_url',DEFAULT_LOCAL_BASE_URL)
  target_url=base_url or configured_url
  try:normalized_target=validate_base_url(target_url)
  except ValueError:return ''
  saved_key=stored.get(credential_name(provider),'')
  saved_url=stored.get('local_api_key_base_url','')
  if saved_key and saved_url==normalized_target:return saved_key
  env_key=os.environ.get('LOCAL_LLM_API_KEY','')
  if env_key and normalized_target==_env_local_base_url():return env_key
  return ''
 env_name='DEEPSEEK_API_KEY' if provider=='deepseek' else 'OPENAI_API_KEY'
 return stored.get(credential_name(provider)) or os.environ.get(env_name,'')

def config(root,backend=None):
 value=_read(shared_root(root)/'assistant_backend.json',{});backend=backend or value.get('backend','codex');provider=api_provider(backend);options=value.get(provider,{})
 result={'backend':backend,'model':options.get('model',API_DEFAULTS[provider]['model']),'web_search':options.get('web_search',API_DEFAULTS[provider]['web_search']) if provider=='openai' else False}
 if provider=='local':result['base_url']=options.get('base_url',DEFAULT_LOCAL_BASE_URL)
 return result

def check_path(root,backend):return shared_root(root).parent/('runtime/'+api_provider(backend)+'_connection_check.json')

def connection_check_fingerprint(options,key,connection):
 provider=api_provider(options.get('backend'))
 payload=[options['model'],options.get('base_url',DEFAULT_LOCAL_BASE_URL),key,connection] if provider=='local' else [options['model'],key,connection]
 return _fingerprint(payload)

def connection_check(root,options,key,connection):
 check=_read(check_path(root,options['backend']),{})
 if check.get('fingerprint')!=connection_check_fingerprint(options,key,connection):return {'ok':False,'stale':bool(check),'checked_at':check.get('checked_at')}
 return check


def mcp_connection(root,secrets=None):
 value=secret(root) if secrets is None else secrets
 if value.get('mcp_url'):
  headers={'Authorization':'Bearer '+value['mcp_token']} if value.get('mcp_token') else {}
  return {'url':value['mcp_url'],'headers':headers,'source':'panel'}
 path=Path.home()/'.codex/config.toml'
 try:item=tomllib.loads(path.read_text(encoding='utf-8')).get('mcp_servers',{}).get('home-assistant',{})
 except (OSError,ValueError):item={}
 if not item.get('url') or item.get('enabled') is False:raise ValueError('Uzupełnij adres serwera MCP Home Assistanta.')
 headers=dict(item.get('http_headers',{}))
 for name,variable in item.get('env_http_headers',{}).items():
  if os.environ.get(variable):headers[name]=os.environ[variable]
 if item.get('bearer_token_env_var'):
  token=os.environ.get(item['bearer_token_env_var'])
  if token:headers['Authorization']='Bearer '+token
 return {'url':item['url'],'headers':headers,'source':'existing_configuration'}

def optional_mcp_connection(root,secrets=None):
 if _read(Path(root)/'voice_device.json',{}).get('standalone') is True:return None
 try:return mcp_connection(root,secrets)
 except ValueError:return None

def _fingerprint(value):return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def cli_model(root):
 value=_read(shared_root(root)/'assistant_backend.json',{}).get('codex',{})
 if 'model' in value:return value['model']
 from agent_preferences import load
 return load(shared_root(root)).get('cli_model','')

def public_state(root):
 options=config(root);stored=secret(root)
 try:connection=mcp_connection(root);mcp_ready=True;source=connection['source']
 except ValueError:connection={};mcp_ready=False;source=None
 dependencies=all(importlib.util.find_spec(name) is not None for name in ('openai','mcp','httpx'))
 profiles={};environment_keys={}
 for provider in API_DEFAULTS:
  profile=config(root,provider);key=credentials(root,provider);environment_keys[provider]=key
  from api_provider_errors import last_error
  saved_for_provider=bool(stored.get(credential_name(provider)))
  if provider=='local' and saved_for_provider:
   try:saved_for_provider=stored.get('local_api_key_base_url')==validate_base_url(profile.get('base_url',DEFAULT_LOCAL_BASE_URL))
   except ValueError:saved_for_provider=False
  profiles[provider]={**profile,'last_error':last_error(root,provider),'api_key_saved':saved_for_provider,'api_key_configured':bool(key),'api_key_source':'file' if saved_for_provider else 'environment' if key else None,'connection_check':connection_check(root,profile,key,connection)}
 revision=_fingerprint({'config':options,'providers':{k:config(root,k) for k in API_DEFAULTS},'secret':stored,'environment_keys':environment_keys,'connection':connection,'cli_model':cli_model(root)})
 active=profiles[api_provider(options['backend'])]
 mcp_check=_read(shared_root(root).parent/'runtime/mcp_connection_check.json',{})
 if not mcp_ready or mcp_check.get('fingerprint')!=_fingerprint(connection):mcp_check={}
 mcp_check={k:mcp_check[k] for k in ('ok','checked_at') if k in mcp_check}
 return {**options,'cli_model':cli_model(root),'providers':profiles,'mcp_connection_check':mcp_check,'revision':revision,'api_key_configured':active['api_key_configured'],'api_key_source':active['api_key_source'],
  'mcp_configured':mcp_ready,'mcp_source':source,'dependencies_ready':dependencies,'connection_check':active['connection_check']}


def _write(path,value,private=False):
 path=Path(path);path.parent.mkdir(parents=True,exist_ok=True);pending=path.with_name(path.name+'.pending-'+uuid.uuid4().hex)
 try:
  fd=os.open(str(pending),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
  with os.fdopen(fd,'w',encoding='utf-8') as output:json.dump(value,output,ensure_ascii=True,indent=2);output.write('\n')
  os.replace(pending,path)
  if private:os.chmod(path,0o600)
 finally:pending.unlink(missing_ok=True)

def save(root,data):
 from speaker_settings import config_lock
 if not isinstance(data,dict) or set(data)-{'expected_revision','backend','api_provider','cli_model','model','base_url','web_search','api_key','clear_api_key','mcp_url','mcp_token'}:raise ValueError('Nieprawidłowe ustawienia backendu AI.')
 expected=data.get('expected_revision')
 if not isinstance(expected,str):raise ValueError('Odśwież ustawienia AI przed zapisem.')
 for field in ('web_search','clear_api_key'):
  if field in data and type(data[field]) is not bool:raise ValueError('Nieprawidłowy przełącznik AI.')
 for field in ('api_key','base_url','mcp_url','mcp_token'):
  if field in data and (not isinstance(data[field],str) or len(data[field])>2048 or any(ord(c)<32 for c in data[field])):raise ValueError('Nieprawidłowy sekret lub adres MCP.')
 with config_lock(shared_root(root)):
  current=public_state(root)
  if current['revision']!=expected:raise ValueError('Ustawienia AI zmieniły się. Odśwież panel przed zapisem.')
  backend=data.get('backend',config(root)['backend'])
  if backend not in ('codex','openai','deepseek','local'):raise ValueError('Wybierz Codex CLI, OpenAI API, DeepSeek API lub lokalny LLM.')
  if 'cli_model' in data:
   from agent_preferences import validate
   if backend!='codex':raise ValueError('Model Codex CLI dotyczy połączenia Codex CLI.')
   validate({'cli_model':data['cli_model']})
  provider=data.get('api_provider',api_provider(backend))
  if not isinstance(provider,str) or provider not in API_DEFAULTS or backend!='codex' and provider!=backend:raise ValueError('Nieprawidłowy dostawca API.')
  proposed={**config(root,provider),'backend':backend};stored=secret(root)
  for field in ('model','web_search','base_url'):
   if field in data:proposed[field]=data[field]
  model_pattern=r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,149}' if provider=='local' else r'[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}'
  if not isinstance(proposed['model'],str) or not re.fullmatch(model_pattern,proposed['model']) or '..' in proposed['model'] or proposed['model'].endswith('/'):raise ValueError('Nieprawidłowa nazwa modelu API.')
  if provider=='deepseek':
   if not proposed['model'].startswith('deepseek-'):raise ValueError('Wybierz model DeepSeek z listy modeli tego dostawcy.')
   proposed['web_search']=False
  elif provider=='local':
   proposed['base_url']=validate_base_url(proposed.get('base_url',DEFAULT_LOCAL_BASE_URL))
   proposed['web_search']=False
  name=credential_name(provider)
  if data.get('clear_api_key'):
   stored.pop(name,None)
   if provider=='local':stored.pop('local_api_key_base_url',None);stored.pop('local_api_key_origin',None)
  if provider=='local':
   target_url=proposed['base_url']
   if data.get('api_key'):
    stored[name]=data['api_key'];stored['local_api_key_base_url']=target_url;stored.pop('local_api_key_origin',None)
   elif stored.get('local_api_key_base_url')!=target_url:
    stored.pop(name,None);stored.pop('local_api_key_base_url',None);stored.pop('local_api_key_origin',None)
  elif data.get('api_key'):
   if not data['api_key'].startswith('sk-') or len(data['api_key'])<20:raise ValueError('Nieprawidłowy format klucza API.')
   stored[name]=data['api_key']
  if data.get('mcp_url'):
   try:url=urlsplit(data['mcp_url'])
   except ValueError:raise ValueError('Nieprawidłowy adres MCP.') from None
   if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.fragment:raise ValueError('Nieprawidłowy adres HTTP serwera MCP.')
   stored['mcp_url']=data['mcp_url'];stored['mcp_token']=data.get('mcp_token','')
  elif data.get('mcp_token'):
   if not stored.get('mcp_url'):raise ValueError('Podaj adres MCP razem z tokenem.')
   stored['mcp_token']=data['mcp_token']
  if provider=='local':
   target_url=proposed['base_url']
   env_key=os.environ.get('LOCAL_LLM_API_KEY','')
   key=stored.get(name,'') if stored.get('local_api_key_base_url')==target_url else (env_key if env_key and target_url==_env_local_base_url() else '')
  else:
   env_name='DEEPSEEK_API_KEY' if provider=='deepseek' else 'OPENAI_API_KEY'
   key=stored.get(name) or os.environ.get(env_name,'')
 checked=None
 if backend in API_DEFAULTS:
  if backend!='local' and not key:raise ValueError('Najpierw podaj klucz API wybranego dostawcy.')
  if not current['dependencies_ready']:raise ValueError('Zainstaluj biblioteki API i MCP na serwerze.')
  from openai_api_backend import check_connection
  checked=check_connection(root,options=proposed,key=key,connection=optional_mcp_connection(root,stored))
 with config_lock(shared_root(root)):
  if public_state(root)['revision']!=expected:raise ValueError('Ustawienia AI zmieniły się podczas sprawdzania. Odśwież panel.')
  path=shared_root(root)/'assistant_backend.json';raw=_read(path,{})
  raw.update(backend=backend);fields=('model','base_url','web_search') if provider=='local' else ('model','web_search')
  raw[provider]={k:proposed[k] for k in fields}
  if 'cli_model' in data:raw['codex']={**raw.get('codex',{}),'model':data['cli_model']}
  _write(secret_path(root),stored,private=True);_write(path,raw)
  if checked:_write(check_path(root,provider),checked)
 return public_state(root)


def check(root):
 from openai_api_backend import check_connection
 result=check_connection(root)
 _write(check_path(root,config(root)['backend']),result)
 return public_state(root)


def delete_key(root,data):
 from speaker_settings import config_lock
 if not isinstance(data,dict) or set(data)!={'provider','expected_revision'} or data.get('provider') not in ('openai','deepseek','local'):raise ValueError('Nieprawidłowe żądanie usunięcia klucza API.')
 with config_lock(shared_root(root)):
  if public_state(root)['revision']!=data['expected_revision']:raise ValueError('Ustawienia AI zmieniły się. Odśwież panel przed zapisem.')
  stored=secret(root);name=credential_name(data['provider'])
  if not stored.get(name):raise ValueError('Brak zapisanego klucza API do usunięcia.')
  stored.pop(name)
  if data['provider']=='local':stored.pop('local_api_key_base_url',None);stored.pop('local_api_key_origin',None)
  _write(secret_path(root),stored,private=True)
  check_path(root,data['provider']).unlink(missing_ok=True)
 return public_state(root)

"""Responses API agent with local MCP execution and no action replay/fallback."""
from assistant_presentation import local_time,clock_context
import asyncio,concurrent.futures,datetime,hashlib,json,logging,queue,re,threading,time
from contextlib import AsyncExitStack
from pathlib import Path
from ai_backend_settings import config,credentials,mcp_connection,optional_mcp_connection,api_provider,DEFAULT_LOCAL_BASE_URL,connection_check_fingerprint,validate_base_url,verify_local_endpoint

ROOT=Path(__file__).resolve().parent
CORE_TOOLS=('ha_search','ha_get_state','ha_call_service','ha_list_floors_areas','ha_get_skill_guide')
_lock=threading.RLock();_runtime=None

def client_options(backend,base_url=None):
 provider=api_provider(backend)
 if provider=='deepseek':return {'base_url':'https://api.deepseek.com'}
 if provider=='local':return {'base_url':base_url or DEFAULT_LOCAL_BASE_URL}
 return {}

def strip_thinking(text):
 if not isinstance(text,str):return ''
 cleaned=re.sub(r'<think>.*?</think>','',text,flags=re.I|re.S)
 cleaned=re.sub(r'<think>.*$','',cleaned,flags=re.I|re.S)
 return cleaned.strip()

def chat_function_tool(tool):
 if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',tool.name):raise ValueError('Unsupported MCP tool name')
 return {'type':'function','function':{'name':tool.name,'description':tool.description or tool.name,'parameters':tool.inputSchema}}

DISCOVER_CHAT={'type':'function','function':{'name':'ha_discover_tools','description':'Find additional Home Assistant MCP tools. Use English keywords or an exact tool name; empty query lists names. No device action is executed. Returned matching tools become callable on the next step.',
 'parameters':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False}}}

def response_options(options,preferences):
 if options.get('backend')=='deepseek':
  # Low is the fast voice mode; DeepSeek does not accept a medium effort.
  return {'reasoning':{'effort':{'low':'none','medium':'low','high':'high'}[preferences['reasoning_effort']]}}
 return {'reasoning':{'effort':preferences['reasoning_effort']},'parallel_tool_calls':False,'store':False,'include':['reasoning.encrypted_content']}

def history_messages(history):
 if history is not None and (not isinstance(history,(list,tuple)) or len(history)%2):raise ValueError('History must contain complete pairs')
 result=[]
 for index,item in enumerate(history or []):
  role='user' if index%2==0 else 'assistant'
  if not isinstance(item,dict) or item.get('role')!=role or not isinstance(item.get('content'),str):raise ValueError('Invalid history')
  result.append({'role':role,'content':item['content']})
 return result[-8:]

def prompt(root,question,history):
 from agent_context import effective
 from agent_preferences import load
 context=effective(root,backend='openai');preferences=load(root)
 from ha_entity_catalog import context as entity_context,refresh_in_background,prefetch_states
 connection=optional_mcp_connection(root)
 if connection:refresh_in_background()
 fresh=prefetch_states(question) if connection else None
 instructions=context['system_instructions']
 payload={'local_time':local_time(root).isoformat(),'local_clock':clock_context(root),'current_voice_device':context['current_voice_device'],
  'configured_context':context['configured_context'],'voice_preferences':preferences,
  'known_entity_identities_not_live_states':entity_context(question) if connection else [],'fresh_ha_read_from_this_turn':fresh,'current_user_request':question}
 return instructions,history_messages(history)+[{'role':'user','content':json.dumps(payload,ensure_ascii=False)}],preferences

def function_tool(tool):
 if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',tool.name):raise ValueError('Unsupported MCP tool name')
 return {'type':'function','name':tool.name,'description':tool.description or tool.name,'parameters':tool.inputSchema,'strict':False}

DISCOVER={'type':'function','name':'ha_discover_tools','description':'Find additional Home Assistant MCP tools. Use English keywords or an exact tool name; empty query lists names. No device action is executed. Returned matching tools become callable on the next step.',
 'parameters':{'type':'object','properties':{'query':{'type':'string'}},'required':['query'],'additionalProperties':False},'strict':True}

def discover(tools,query):
 if not isinstance(query,str) or len(query)>300:raise ValueError('Invalid discovery query')
 words=re.findall(r'\w+',query.lower());ranked=[]
 for tool in tools:
  name=tool.name.lower();text=name+' '+(tool.description or '').lower()
  score=sum((10 if word in name else 1) for word in words if word in text)
  if query.lower()==name:score+=100
  if score:ranked.append((score,tool.name,tool))
 return [item[2] for item in sorted(ranked,key=lambda item:(-item[0],item[1]))[:4]]

def tool_text(result):
 data=getattr(result,'structuredContent',None)
 text=json.dumps(data,ensure_ascii=False) if data is not None else '\n'.join(item.text for item in result.content if getattr(item,'type',None)=='text')
 return text[:48000]+('\n[Wynik skrócony. Zawęź zapytanie.]' if len(text)>48000 else '')

def tool_failed(result):
 if result.isError:return True
 data=getattr(result,'structuredContent',None)
 if data is None:
  try:data=json.loads(tool_text(result))
  except (ValueError,TypeError):return False
 return isinstance(data,dict) and data.get('success') is False

async def connect_mcp(stack,connection):
 from datetime import timedelta
 from mcp import ClientSession
 from mcp.client.streamable_http import streamable_http_client
 import httpx
 http=await stack.enter_async_context(httpx.AsyncClient(headers=connection['headers'],timeout=httpx.Timeout(5,read=300),trust_env=False))
 streams=await stack.enter_async_context(streamable_http_client(connection['url'],http_client=http))
 session=await stack.enter_async_context(ClientSession(streams[0],streams[1],read_timeout_seconds=timedelta(seconds=12)))
 await session.initialize();tools=[];cursor=None
 for _ in range(10):
  page=await session.list_tools(cursor=cursor);tools.extend(page.tools);cursor=page.nextCursor
  if not cursor:break
 else:raise RuntimeError('MCP tool pagination exceeded')
 if not tools:raise RuntimeError('No MCP tools available')
 return session,tools

def error_message(error,action_started=False):
 from api_provider_errors import message
 return message(error,action_started=action_started)

def localized_error(root,error,action_started,backend):
 from api_provider_errors import message
 from speech_languages import selected
 return message(error,backend,selected(root),action_started)

async def run_turn(client,session,available,options,instructions,messages,preferences,stats,cancel_check=None):
 def cancelled():
  if cancel_check is not None and cancel_check():
   from voice_agent_budget import VoiceTurnCancelled
   raise VoiceTurnCancelled()
 by_name={tool.name:tool for tool in available};active={name for name in CORE_TOOLS if name in by_name};executed={}
 for _ in range(7):
  cancelled()
  tools=[function_tool(by_name[name]) for name in sorted(active)]+([DISCOVER] if available else [])
  if options['web_search'] and options.get('backend')!='deepseek':tools.append({'type':'web_search'})
  response=await client.responses.create(model=options['model'],instructions=instructions,input=messages,tools=tools,
   max_output_tokens=2048,**response_options(options,preferences))
  stats['api_requests']+=1
  cancelled()
  usage=getattr(response,'usage',None)
  if usage:
   stats['input_tokens']+=usage.input_tokens;stats['output_tokens']+=usage.output_tokens
   details=getattr(usage,'input_tokens_details',None);stats['cached_input_tokens']+=getattr(details,'cached_tokens',0) or 0
  if getattr(response,'status','completed')!='completed':
   from api_provider_errors import ResponseFailure
   if getattr(response,'error',None):raise ResponseFailure(getattr(response.error,'code',None))
   raise RuntimeError('Incomplete API response')
  calls=[item for item in response.output if item.type=='function_call']
  for item in response.output:
   if item.type=='web_search_call':stats['tools'].append({'type':'web_search','status':getattr(item,'status','completed')})
  if not calls:
   text=response.output_text.strip()
   if not text or len(text)>12000:raise RuntimeError('Invalid API answer')
   return text
  messages.extend(response.output)
  for call in calls:
   cancelled()
   stats['tool_calls']+=1
   if stats['tool_calls']>12:raise RuntimeError('Tool budget exceeded')
   args=json.loads(call.arguments)
   if not isinstance(args,dict):raise ValueError('Invalid tool arguments')
   if call.name=='ha_discover_tools':
    found=discover(available,args.get('query',''));active.update(tool.name for tool in found)
    output=json.dumps({'available_tools':[{'name':tool.name,'description':(tool.description or '')[:220]} for tool in available]} if not args.get('query') else {'enabled_tools':[tool.name for tool in found]},ensure_ascii=False)
   else:
    if call.name not in active:raise ValueError('Tool not enabled')
    tool=by_name[call.name]
    from jsonschema import validate
    validate(args,tool.inputSchema)
    read_only=getattr(getattr(tool,'annotations',None),'readOnlyHint',False) is True
    signature=call.name+'|'+json.dumps(args,sort_keys=True,separators=(',',':'))
    if not read_only and signature in executed:output=executed[signature]
    else:
     stats['action_started']=stats['action_started'] or not read_only
     cancelled()
     started=time.monotonic();result=await session.call_tool(call.name,args)
     stats['mcp_seconds']+=time.monotonic()-started
     failed=tool_failed(result)
     stats['tools'].append({'type':'mcp_tool_call','server':'home-assistant','tool':call.name,'status':'failed' if failed else 'completed'})
     if failed:raise RuntimeError('MCP tool reported an error')
     output=tool_text(result)
     if not read_only:executed[signature]=output
   messages.append({'type':'function_call_output','call_id':call.call_id,'output':output})
 raise RuntimeError('API round budget exceeded')

async def run_turn_chat(client,session,available,options,instructions,messages,preferences,stats,cancel_check=None):
 def cancelled():
  if cancel_check is not None and cancel_check():
   from voice_agent_budget import VoiceTurnCancelled
   raise VoiceTurnCancelled()
 by_name={tool.name:tool for tool in available};active={name for name in CORE_TOOLS if name in by_name};executed={}
 chat_messages=[{'role':'system','content':instructions}]+list(messages)
 for _ in range(7):
  cancelled()
  tools=[chat_function_tool(by_name[name]) for name in sorted(active)]+([DISCOVER_CHAT] if available else [])
  kwargs={'model':options['model'],'messages':chat_messages,'max_tokens':1024}
  if tools:kwargs['tools']=tools
  response=await client.chat.completions.create(**kwargs)
  stats['api_requests']+=1
  cancelled()
  usage=getattr(response,'usage',None)
  if usage:
   stats['input_tokens']+=getattr(usage,'prompt_tokens',0) or 0
   stats['output_tokens']+=getattr(usage,'completion_tokens',0) or 0
  choices=getattr(response,'choices',None) or []
  if not choices:raise RuntimeError('Incomplete API response')
  finish_reason=getattr(choices[0],'finish_reason',None)
  if finish_reason=='content_filter':raise RuntimeError('Filtered API response')
  if finish_reason=='length':raise RuntimeError('Incomplete API response')
  message=choices[0].message
  calls=getattr(message,'tool_calls',None) or []
  if not calls:
   text=strip_thinking(getattr(message,'content','') or '')
   if not text or len(text)>12000:raise RuntimeError('Invalid API answer')
   return text
  if stats['tool_calls']+len(calls)>12:raise RuntimeError('Tool budget exceeded')
  parsed_calls=[]
  from jsonschema import validate
  for call in calls:
   args=json.loads(call.function.arguments or '{}')
   if not isinstance(args,dict):raise ValueError('Invalid tool arguments')
   if call.function.name!='ha_discover_tools':
    if call.function.name not in active:raise ValueError('Tool not enabled')
    validate(args,by_name[call.function.name].inputSchema)
   parsed_calls.append((call,args))
  assistant_msg={'role':'assistant','content':getattr(message,'content',None) or '','tool_calls':[
   {'id':call.id,'type':'function','function':{'name':call.function.name,'arguments':call.function.arguments}} for call in calls
  ]}
  chat_messages.append(assistant_msg)
  for call,args in parsed_calls:
   cancelled()
   stats['tool_calls']+=1
   if call.function.name=='ha_discover_tools':
    found=discover(available,args.get('query',''));active.update(tool.name for tool in found)
    output=json.dumps({'available_tools':[{'name':tool.name,'description':(tool.description or '')[:220]} for tool in available]} if not args.get('query') else {'enabled_tools':[tool.name for tool in found]},ensure_ascii=False)
   else:
    tool=by_name[call.function.name]
    read_only=getattr(getattr(tool,'annotations',None),'readOnlyHint',False) is True
    signature=call.function.name+'|'+json.dumps(args,sort_keys=True,separators=(',',':'))
    if not read_only and signature in executed:output=executed[signature]
    else:
     stats['action_started']=stats['action_started'] or not read_only
     cancelled()
     started=time.monotonic();result=await session.call_tool(call.function.name,args)
     stats['mcp_seconds']+=time.monotonic()-started
     failed=tool_failed(result)
     stats['tools'].append({'type':'mcp_tool_call','server':'home-assistant','tool':call.function.name,'status':'failed' if failed else 'completed'})
     if failed:raise RuntimeError('MCP tool reported an error')
     output=tool_text(result)
     if not read_only:executed[signature]=output
   chat_messages.append({'role':'tool','tool_call_id':call.id,'content':output})
 raise RuntimeError('API round budget exceeded')

class Runtime:
 def __init__(self,key,connection,backend='openai',base_url=None):
  self.backend=api_provider(backend);self.key=key;self.base_url=base_url;self.connection=connection;self.requests=None;self.loop=None;self.closed=False;self.last_used=time.monotonic()
  self.ready=threading.Event();self.pending_lock=threading.Lock();self.pending=set()
  self.thread=threading.Thread(target=self._thread,name='openai-mcp-agent',daemon=True);self.thread.start()
 def _thread(self):
  try:asyncio.run(self._serve())
  except (Exception,asyncio.CancelledError):logging.warning('[openai-agent] connection closed; details omitted')
  finally:
   with self.pending_lock:self.closed=True;pending=list(self.pending)
   self.ready.set()
   for future in pending:
    if not future.done():future.set_exception(RuntimeError('API worker closed'))
 async def _serve(self):
  from openai import AsyncOpenAI
  import httpx
  self.loop=asyncio.get_running_loop();self.requests=asyncio.Queue();self.ready.set()
  if self.closed:return
  for name in ('httpx','httpcore','mcp.client.streamable_http'):logging.getLogger(name).setLevel(logging.CRITICAL)
  async with AsyncExitStack() as stack:
   client=await stack.enter_async_context(AsyncOpenAI(api_key=self.key or ('local' if self.backend=='local' else ''),**client_options(self.backend,self.base_url),max_retries=0,timeout=httpx.Timeout(30,connect=5),http_client=httpx.AsyncClient(trust_env=False)))
   session=None;tools=None
   while True:
    request=await self.requests.get()
    if request is None:return
    options,instructions,messages,preferences,stats,future=request
    if future.cancelled():continue
    try:
     async with asyncio.timeout(45):
      if session is None and self.connection:session,tools=await connect_mcp(stack,self.connection)
      if not self.connection:tools=[]
      runner=run_turn_chat if api_provider(options.get('backend'))=='local' else run_turn
      task=asyncio.create_task(runner(client,session,tools,options,instructions,messages,preferences,stats,
       cancel_check=getattr(future,'voice_cancel_check',None)))
      def cancel_task(done,task=task):
       if done.cancelled() and not self.loop.is_closed():
        try:self.loop.call_soon_threadsafe(task.cancel)
        except RuntimeError:pass
      future.add_done_callback(cancel_task)
      result=await task
     if not future.done():future.set_result(result)
    except asyncio.CancelledError:
     self.closed=True
     if not future.done():future.cancel()
     return
    except Exception as error:
     self.closed=True
     if not future.done():future.set_exception(error)
     return
 def ask(self,*args):
  from voice_agent_budget import check_cancelled,current_cancellation,VoiceTurnCancelled
  check_cancelled()
  self.last_used=time.monotonic()
  if not self.ready.wait(5):raise RuntimeError('API worker did not initialize')
  future=concurrent.futures.Future()
  future.voice_cancel_check=current_cancellation()
  with self.pending_lock:
   if self.closed:raise RuntimeError('API worker closed')
   self.pending.add(future)
  def remove(done):
   with self.pending_lock:self.pending.discard(done)
  future.add_done_callback(remove)
  try:self.loop.call_soon_threadsafe(self.requests.put_nowait,(*args,future))
  except RuntimeError:future.set_exception(RuntimeError('API worker closed'))
  deadline=time.monotonic()+55
  try:
   while True:
    check_cancelled()
    remaining=deadline-time.monotonic()
    if remaining<=0:self.close();raise concurrent.futures.TimeoutError()
    try:result=future.result(timeout=min(.05,remaining))
    except concurrent.futures.TimeoutError:
     if future.done():self.close();raise
     continue
    check_cancelled()
    return result
  except VoiceTurnCancelled:
   future.cancel();self.close();raise
 def close(self):
  self.closed=True
  if self.loop and self.requests is not None and not self.loop.is_closed():
   try:self.loop.call_soon_threadsafe(self.requests.put_nowait,None)
   except RuntimeError:pass
  if threading.current_thread() is not self.thread:self.thread.join(timeout=3)

def runtime(root,backend=None):
 global _runtime
 options=config(root,backend);provider=api_provider(options['backend'])
 base_url=validate_base_url(options.get('base_url',DEFAULT_LOCAL_BASE_URL)) if provider=='local' else None
 key=credentials(root,provider,base_url=base_url) if provider=='local' else credentials(root,provider)
 connection=optional_mcp_connection(root)
 if provider!='local' and not key:raise ValueError('Selected provider API key missing')
 identity=hashlib.sha256(json.dumps([provider,base_url,key,connection],sort_keys=True).encode()).hexdigest()
 with _lock:
  if _runtime is None or _runtime[0]!=identity or _runtime[1].closed or time.monotonic()-_runtime[1].last_used>60:
   if _runtime:_runtime[1].close()
   _runtime=(identity,Runtime(key,connection,backend=provider,base_url=base_url))
  return _runtime[1]

def answer(question,history=None,backend=None):
 from voice_agent_budget import check_cancelled,VoiceTurnCancelled
 check_cancelled()
 if not isinstance(question,str) or not question.strip():raise ValueError('Expected nonempty question')
 started=time.monotonic();stats={'api_requests':0,'tool_calls':0,'input_tokens':0,'output_tokens':0,'cached_input_tokens':0,'mcp_seconds':0.0,'tools':[],'action_started':False}
 options=config(ROOT,backend);success=False;engine=None
 try:
  instructions,messages,preferences=prompt(ROOT,question,history)
  engine=runtime(ROOT,backend=options['backend']);result=engine.ask(options,instructions,messages,preferences,stats);success=True
  from api_provider_errors import record
  record(ROOT,api_provider(options['backend']),expected_key=getattr(engine,'key',None));return result
 except VoiceTurnCancelled:raise
 except Exception as error:
  from api_provider_errors import classify,record
  details=classify(error,api_provider(options['backend']));stats.update(details)
  stats['action_unconfirmed']=stats['action_started']
  if engine is not None:record(ROOT,api_provider(options['backend']),details,expected_key=getattr(engine,'key',None))
  logging.warning('[api-agent] request failed provider=%s code=%s http_status=%s action_started=%s',api_provider(options['backend']),details['error_code'],details.get('http_status'),stats['action_started'])
  return localized_error(ROOT,error,stats['action_started'],options['backend'])
 finally:
  from privacy import metric
  transport='chat_completions_local_mcp' if api_provider(options['backend'])=='local' else 'responses_local_mcp'
  metric(ROOT,'codex',{**{k:v for k,v in stats.items() if k!='action_started'},'backend':api_provider(options['backend']),'model':options['model'],'transport':transport,'elapsed_seconds':round(time.monotonic()-started,3),'success':success})

def check_connection(root,options=None,key=None,connection=None):
 options=options or config(root);provider=api_provider(options.get('backend'))
 base_url=verify_local_endpoint(options.get('base_url',DEFAULT_LOCAL_BASE_URL)) if provider=='local' else None
 if key is None:key=credentials(root,provider,base_url=base_url) if provider=='local' else credentials(root,provider)
 connection=connection or optional_mcp_connection(root)
 if provider!='local' and not key:raise ValueError('Podaj klucz API wybranego dostawcy w panelu.')
 saved_local_url=validate_base_url(config(root,'local').get('base_url',DEFAULT_LOCAL_BASE_URL)) if provider=='local' else None
 async def check():
  from openai import AsyncOpenAI
  import httpx
  for name in ('httpx','httpcore','mcp.client.streamable_http'):logging.getLogger(name).setLevel(logging.CRITICAL)
  async with asyncio.timeout(18):
   async with AsyncExitStack() as stack:
    client=await stack.enter_async_context(AsyncOpenAI(api_key=key or ('local' if provider=='local' else ''),**client_options(provider,base_url),max_retries=0,timeout=8,http_client=httpx.AsyncClient(trust_env=False)))
    if provider in ('deepseek','local'):
     page=await client.models.list()
     model_ids={model.id for model in page.data}
     if options['model'] not in model_ids:raise ValueError('Model unavailable')
    else:await client.models.retrieve(options['model'])
    tools=[]
    if connection:_,tools=await connect_mcp(stack,connection)
    normalized_options={**options,'base_url':base_url} if provider=='local' else options
    fingerprint=connection_check_fingerprint(normalized_options,key,connection or {})
    return {'ok':True,'checked_at':time.time(),'model':options['model'],'mcp_tools':len(tools),'read_only_test':True,'provider':provider,'fingerprint':fingerprint}
 try:
  result=asyncio.run(check())
  from api_provider_errors import record
  if provider!='local' or base_url==saved_local_url:
   record(root,provider,expected_key=key)
  return result
 except ImportError:raise ValueError('Brak bibliotek OpenAI API lub MCP na serwerze.') from None
 except (Exception,asyncio.CancelledError) as error:
  from api_provider_errors import message as provider_message,record,classify
  if key==credentials(root,provider) and (provider!='local' or base_url==saved_local_url):record(root,provider,classify(error,provider),expected_key=key)
  message=provider_message(error,provider)
  raise ValueError(message) from None

def close():
 global _runtime
 with _lock:
  if _runtime:_runtime[1].close();_runtime=None

"""User-editable exact local commands, selected by Whisper's configured language.

Profiles contain literal phrases and bounded {duration}/{name} templates, never
regular expressions or executable code. Device scope is speech_preferences.json.
"""
import copy,re
from functools import lru_cache
from conversation_end import normalize

from local_command_catalog import ACTIONS,catalog,language_code

def validate_profiles(value,*,check_defaults=True):
 if not isinstance(value,dict) or len(value)>12:raise ValueError('Nieprawidłowe profile komend głosowych.')
 result={};total=0
 for language,item in value.items():
  if not isinstance(language,str) or not re.fullmatch(r'[a-z]{2,3}|auto',language):raise ValueError('Nieprawidłowy język komend.')
  if not isinstance(item,dict) or set(item)-{'use_defaults','phrases','units','numbers','replace_actions','replace_units','replace_numbers'}:raise ValueError('Nieprawidłowy profil komend.')
  replaced=item.get('replace_actions',[])
  if not isinstance(replaced,list) or len(replaced)>len(ACTIONS) or any(x not in ACTIONS for x in replaced):raise ValueError('Nieprawidłowy wybór zastępowanych komend.')
  replaced_units=item.get('replace_units',[])
  if not isinstance(replaced_units,list) or len(replaced_units)>3 or any(x not in ('seconds','minutes','hours') for x in replaced_units) or type(item.get('replace_numbers',False)) is not bool:raise ValueError('Nieprawidłowy zestaw jednostek lub liczebników.')
  enabled=item.get('use_defaults',True)
  if type(enabled) is not bool:raise ValueError('Nieprawidłowy wybór komend domyślnych.')
  phrases=item.get('phrases',{});units=item.get('units',{});numbers=item.get('numbers',{})
  if not isinstance(phrases,dict) or set(phrases)-set(ACTIONS):raise ValueError('Nieznana czynność komendy.')
  clean={};seen={}
  for action,entries in phrases.items():
   if action=='conversation_end' and isinstance(entries,list) and len(entries)>80:raise ValueError('Too many custom conversation endings (maximum 80).')
   if not isinstance(entries,list) or action!='conversation_end' and len(entries)>40:raise ValueError('Maksymalnie 40 własnych komend dla czynności.')
   clean[action]=[]
   for phrase in entries:
    if not isinstance(phrase,str) or not 1<=len(phrase.strip())<=160 or any(ord(c)<32 for c in phrase):raise ValueError('Nieprawidłowa fraza komendy.')
    phrase=phrase.strip();slots=re.findall(r'\{([^{}]*)\}',phrase)
    allowed={'duration','name'} if action=='timer_create' else {'name'} if action=='timer_cancel' else set()
    if set(slots)-allowed or any(slots.count(s)>1 for s in slots) or re.search(r'[{}]',re.sub(r'\{[^{}]*\}','',phrase)):raise ValueError('Nieprawidłowe pola szablonu komendy.')
    if action=='timer_create' and 'duration' not in slots:raise ValueError('Komenda tworzenia timera wymaga {duration}.')
    if not normalize(phrase.split('{',1)[0]):raise ValueError('Komenda wymaga stałych słów przed polem szablonu.')
    key=normalize(phrase.replace('{duration}',' durationplaceholder ').replace('{name}',' nameplaceholder '))
    if not key:raise ValueError('Pusta komenda po normalizacji.')
    previous=seen.get(key)
    if previous and previous!=action and {previous,action}!={'conversation_end','timer_stop'}:raise ValueError('Ta sama fraza nie może uruchamiać różnych czynności.')
    seen[key]=action
    if phrase not in clean[action]:clean[action].append(phrase)
    total+=len(phrase)
  if not isinstance(units,dict) or set(units)-{'seconds','minutes','hours'}:raise ValueError('Nieprawidłowe jednostki timera.')
  clean_units={}
  for unit,entries in units.items():
   if not isinstance(entries,list) or len(entries)>20 or any(not isinstance(x,str) or not 1<=len(x)<=40 or any(ord(c)<32 for c in x) or len(normalize(x).split())!=1 for x in entries):raise ValueError('Jednostka czasu musi być pojedynczym słowem.')
   clean_units[unit]=list(dict.fromkeys(entries));total+=sum(map(len,entries))
  if not isinstance(numbers,dict) or len(numbers)>80:raise ValueError('Nieprawidłowe własne liczebniki.')
  clean_numbers={}
  for word,number in numbers.items():
   if not isinstance(word,str) or not 1<=len(word)<=40 or any(ord(c)<32 for c in word) or not 1<=len(normalize(word).split())<=4 or type(number) is not int or not 1<=number<=86400:raise ValueError('Liczebnik wymaga słowa lub krótkiej frazy i liczby od 1 do 86400.')
   folded=normalize(word)
   if folded in clean_numbers and clean_numbers[folded]!=number:raise ValueError('Sprzeczne własne liczebniki.')
   clean_numbers[folded]=number;total+=len(word)
  unit_map={}
  for unit,entries in clean_units.items():
   for word in entries:
    key=normalize(word)
    if key in unit_map and unit_map[key]!=unit:raise ValueError('Ta sama jednostka ma różne znaczenia.')
    unit_map[key]=unit
  from mini_timers import UNITS as polish_units,NUMBERS as polish_numbers
  from timer_language_commands import UNITS as other_units,NUMBERS as other_numbers
  built_units={**other_units,**polish_units};built_numbers={**other_numbers,**polish_numbers}
  scales={'seconds':1,'minutes':60,'hours':3600};separators={'i','and','und','et','y','e','en','es'}
  for word,unit in unit_map.items():
   if not word.isalpha() or word in separators or word in clean_numbers or word in built_numbers or word in built_units and built_units[word]!=scales[unit]:raise ValueError('Własna jednostka koliduje z istniejącym znaczeniem.')
  for word,number in clean_numbers.items():
   parts=word.split();known=number_value(parts,built_numbers)
   if not all(part.isalpha() for part in parts) or parts[0] in separators or parts[-1] in separators or any(part in built_units for part in parts) or known is not None and known!=number:raise ValueError('Własny liczebnik koliduje z istniejącym znaczeniem.')
  for action,entries in clean.items():
   for phrase in entries:
    for other,others in clean.items():
     if other==action or {other,action}=={'conversation_end','timer_stop'}:continue
     if any('{' not in x and _template(phrase).fullmatch(normalize(x)) for x in others):raise ValueError('Własne komendy mają nakładające się znaczenia.')
  if enabled and check_defaults:
   defaults_for_language=catalog(language)['phrases']
   for action,entries in clean.items():
    for phrase in entries:
     for other,defaults in defaults_for_language.items():
      if other==action or other in replaced or {other,action}=={'conversation_end','timer_stop'}:continue
      if any('{' not in x and _template(phrase).fullmatch(normalize(x)) for x in defaults):raise ValueError('Własna fraza koliduje z inną komendą domyślną.')
  result[language]={'use_defaults':enabled,'phrases':clean,'units':clean_units,'numbers':clean_numbers,'replace_actions':list(dict.fromkeys(replaced)),'replace_units':list(dict.fromkeys(replaced_units)),'replace_numbers':item.get('replace_numbers',False)}
 if total>24000:raise ValueError('Własne komendy przekraczają limit 24000 znaków.')
 return result


def default_time_data(language):
 value=catalog(language)
 return value['units'],value['numbers']


def profile(settings):
 language=language_code(settings.get('whisper_language','en'))
 pack=catalog(language);base=pack['language']
 selected=copy.deepcopy(settings.get('voice_command_profiles',{}).get(language,{}))
 enabled=selected.get('use_defaults',True);defaults=pack['phrases'];custom=selected.get('phrases',{});replaced=list(selected.get('replace_actions',[]))
 # Existing custom commands take precedence over a newly installed factory catalog.
 effective=copy.deepcopy(defaults)
 for action,rows in effective.items():
  effective[action]=[phrase for phrase in rows if not any(other!=action and {other,action}!={'conversation_end','timer_stop'} and (normalize(phrase)==normalize(own) or '{' not in own and _template(phrase).fullmatch(normalize(own)) or '{' not in phrase and _template(own).fullmatch(normalize(phrase))) for other,entries in custom.items() for own in entries)]
 phrases={key:list(dict.fromkeys((effective[key] if enabled and key not in replaced else [])+custom.get(key,[]))) for key in ACTIONS}
 default_units,default_numbers=pack['units'],pack['numbers']
 own_units={normalize(word):key for key,rows in selected.get('units',{}).items() for word in rows}
 own_numbers={normalize(word) for word in selected.get('numbers',{})}
 units={key:list(dict.fromkeys(([] if key in selected.get('replace_units',[]) else [word for word in rows if own_units.get(normalize(word),key)==key and normalize(word) not in own_numbers])+selected.get('units',{}).get(key,[]))) for key,rows in default_units.items()}
 numbers={**({} if selected.get('replace_numbers') else {word:count for word,count in default_numbers.items() if normalize(word) not in own_units and normalize(word) not in own_numbers}),**selected.get('numbers',{})}
 sources={'phrases':{key:'custom' if key in replaced or custom.get(key) or not enabled else 'catalog' for key in ACTIONS},'units':{key:'custom' if key in selected.get('replace_units',[]) or selected.get('units',{}).get(key) else 'catalog' for key in default_units},'numbers':'custom' if selected.get('replace_numbers') or selected.get('numbers') else 'catalog'}
 return {'sources':sources,'language':language,'base_language':base,'use_defaults':enabled,'custom':custom,'replace_actions':replaced,'units':units,'numbers':numbers,'default_units':default_units,'default_numbers':default_numbers,'phrases':phrases,'defaults':defaults}


def for_root(root):
 from speech_preferences import load
 return profile(load(root))


def matches(root,action,text):
 from conversation_end import matches as full_match
 return full_match(text,for_root(root)['phrases'][action])


@lru_cache(maxsize=512)
def _template(phrase):
 tokens=[]
 for part in re.split(r'(\{duration\}|\{name\})',phrase):
  if part in ('{duration}','{name}'):tokens.append('(?P<'+part[1:-1]+'>.+?)')
  else:tokens.extend(re.escape(word) for word in normalize(part).split())
 return re.compile('^'+' '.join(tokens)+'$')


def timer_alias(text,current):
 text=normalize(text)
 if not text or len(text)>500:return None
 for action in ('timer_cancel_all','timer_list','timer_silence','timer_create','timer_cancel'):
  # Built-in grammar is handled separately; these are literal user additions.
  for phrase in sorted(current['phrases'].get(action,[]),key=lambda value:'{name}' not in value):
   found=_template(phrase).fullmatch(text)
   if found is None:continue
   groups=found.groupdict();name=groups.get('name','')
   if len(name)>60 or action=='timer_cancel' and re.search(r'\b(?:and|then|but|und|nicht|not|dont|pas)\b',name):return None
   if action=='timer_create':
    seconds=duration(groups['duration'],current)
    return ('create',{'seconds':seconds,'name':name}) if seconds else ('invalid',{})
   if action=='timer_cancel':return 'cancel',{'name':name}
   return action.removeprefix('timer_'),{}
 return None



def number_value(words,numbers):
 """Resolve a bounded literal number phrase or tens plus one digit word."""
 if not words:return None
 if len(words)==1 and words[0].isdigit():return int(words[0]) if len(words[0])<=6 else None
 literal=numbers.get(' '.join(words))
 if literal is not None:return literal
 if len(words)==3 and words[1] in ('i','and','und','et','y','e','en','es'):words=[words[0],words[2]]
 if len(words)!=2:return None
 tens,ones=(numbers.get(word) for word in words)
 if type(tens) is int and type(ones) is int and tens>=20 and tens%10==0 and 1<=ones<=9:return tens+ones
 return None

def duration(text,current):
 units={};numbers={normalize(word):count for word,count in current.get('numbers',{}).items()}
 for key,scale in (('seconds',1),('minutes',60),('hours',3600)):
  for word in current.get('units',{}).get(key,[]):units[normalize(word)]=scale
 pending=[];total=0;seen=False
 for word in normalize(text).split():
  if word in ('i','and','und','et','y','e','en','es') and not pending:continue
  if word in units:
   count=number_value(pending,numbers) if pending else 1
   if count is None:return None
   total+=count*units[word];pending=[];seen=True
  else:pending.append(word)
 return total if seen and not pending and 1<=total<=86400 else None

"""Validated factory instruction text; source catalogs never contain user preferences."""
import copy,json,re,string
from functools import lru_cache
from pathlib import Path
FOLDER=Path(__file__).resolve().parent/'voice_agent'
LANGUAGES=('pl','en','de','fr','es','it','nl','hu')
FILES=tuple(name for code in LANGUAGES for name in ('AGENTS.'+code+'.md','instructions.'+code+'.json'))
def template(text,fields):
 if not isinstance(text,str) or not text.strip() or len(text)>12000:raise ValueError('Invalid instruction template')
 for _,field,spec,conversion in string.Formatter().parse(text):
  if field is not None and (field not in fields or spec or conversion):raise ValueError('Unsupported instruction placeholder')
 return text
def validate(value,language):
 if not isinstance(value,dict) or set(value)!={'schema','language','base_file','speech','presentation','api_policy','mcp_warmup','legacy_factory_sha256'}:raise ValueError('Invalid instruction catalog')
 if type(value['schema']) is not int or value['schema']!=1 or value['language']!=language or value['base_file']!='AGENTS.'+language+'.md':raise ValueError('Invalid instruction catalog header')
 marks=value['legacy_factory_sha256']
 if not isinstance(marks,list) or len(marks)>32 or any(not isinstance(mark,str) or not re.fullmatch('[a-f0-9]{64}',mark) for mark in marks):raise ValueError('Invalid factory history')
 template(value['speech'],{'language_name','language_code'});template(value['api_policy'],set());template(value['mcp_warmup'],set())
 p=value['presentation']
 if not isinstance(p,dict) or set(p)!={'header','name','gender','temperature','temperature_labels','conversion','time','permissions'}:raise ValueError('Invalid presentation catalog')
 if not isinstance(p['gender'],dict) or set(p['gender'])!={'neutral','feminine','masculine'} or not isinstance(p['temperature_labels'],dict) or set(p['temperature_labels'])!={'celsius','fahrenheit'}:raise ValueError('Invalid presentation vocabulary')
 for key,fields in (('header',set()),('name',{'assistant_name'}),('temperature',{'unit_label'}),('conversion',set()),('time',{'time_format','timezone'}),('permissions',set())):template(p[key],fields)
 for text in [*p['gender'].values(),*p['temperature_labels'].values()]:template(text,set())
 return value
def unique(pairs):
 value={}
 for key,item in pairs:
  if key in value:raise ValueError('Duplicate instruction key')
  value[key]=item
 return value
@lru_cache(maxsize=16)
def _load(path,modified,size,language):
 if size>65536:raise ValueError('Oversized instruction catalog')
 return validate(json.loads(Path(path).read_text(encoding='utf-8-sig'),object_pairs_hook=unique),language)
def catalog(language):
 code=language.lower().replace('_','-').split('-')[0] if isinstance(language,str) else 'en'
 if not re.fullmatch('[a-z]{2,3}',code):code='en'
 path=FOLDER/('instructions.'+code+'.json')
 if not path.is_file():code='en';path=FOLDER/'instructions.en.json'
 info=path.stat()
 return copy.deepcopy(_load(str(path),info.st_mtime_ns,info.st_size,code))
def base(language):
 value=catalog(language)
 return (FOLDER/value['base_file']).read_text(encoding='utf-8-sig')
def speech_instruction(language,english_name):
 return catalog(language)['speech'].format(language_name=english_name,language_code=language)
def presentation_instruction(preferences,language):
 p=catalog(language)['presentation']
 return '\n'.join([p['header'],p['name'].format(assistant_name=json.dumps(preferences['assistant_name'],ensure_ascii=False)),p['gender'][preferences['grammatical_gender']],p['temperature'].format(unit_label=p['temperature_labels'][preferences['temperature_unit']]),p['conversion'],p['time'].format(time_format=preferences['time_format'],timezone=preferences['timezone']),p['permissions']])

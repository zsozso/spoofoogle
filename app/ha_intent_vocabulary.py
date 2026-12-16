"""Language data for read-only HA context hints; never dispatch device actions."""
import json
from functools import lru_cache
from pathlib import Path
from conversation_end import normalize
FOLDER=Path(__file__).parent/'assets/ha_intents'
LANGUAGES=('pl','en','de','fr','es','it','nl','hu')
@lru_cache(maxsize=8)
def vocabulary(language):
 value=json.loads((FOLDER/(language+'.json')).read_text(encoding='utf-8-sig'))
 if value.get('schema')!=1 or value.get('language')!=language or set(value)-{'schema','language','domains','read_prefixes','control_words','politeness'}:raise ValueError('Invalid HA vocabulary')
 for name in ('read_prefixes','control_words','politeness'):
  if not isinstance(value.get(name),list) or any(not isinstance(x,str) or not x.strip() or len(x)>80 for x in value[name]):raise ValueError('Invalid HA vocabulary')
 if not isinstance(value.get('domains'),dict):raise ValueError('Invalid HA domains')
 return value
def word_match(word,rule):
 return word.startswith(normalize(rule[:-1])) if rule.endswith('*') else word==normalize(rule)
def domains(question):
 words=normalize(question).split()
 return {domain for code in LANGUAGES for domain,rules in vocabulary(code)['domains'].items() if any(word_match(word,rule) for word in words for rule in rules)}
def is_light_state_query(question):
 words=normalize(question).split()
 if 'light' not in domains(question):return False
 packs=[vocabulary(code) for code in LANGUAGES]
 if any(word_match(word,rule) for pack in packs for rule in pack['control_words'] for word in words):return False
 while words and any(words[0]==normalize(rule) for pack in packs for rule in pack['politeness']):words=words[1:]
 return any(words[:len(prefix.split())]==normalize(prefix).split() for pack in packs for prefix in pack['read_prefixes'])
def mentions(question,term,*,stem=False):
 words=normalize(question).split();needle=normalize(term).split()
 if not needle:return False
 return any(words[i:i+len(needle)-1]==needle[:-1] and (words[i+len(needle)-1].startswith(needle[-1]) if stem else words[i+len(needle)-1]==needle[-1]) for i in range(len(words)-len(needle)+1))
@lru_cache(maxsize=1)
def temperature_catalog():
 value=json.loads((FOLDER/'temperature.json').read_text(encoding='utf-8-sig'))
 if value.get('schema')!=1 or not isinstance(value.get('languages'),dict):raise ValueError('Invalid temperature messages')
 return value['languages']
def temperature_messages(language):
 data=temperature_catalog()
 return data.get(language,data['en'])

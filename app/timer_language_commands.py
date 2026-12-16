"""Conservative countdown grammar for the supported speech languages.

Only explicit set/cancel/list commands match. Negated and descriptive requests
never create or cancel timers. Names are returned as data, not instructions.
"""
import re
from conversation_end import normalize

from timer_vocabulary import time_data,extra_numbers
NUMBERS={};UNITS={}
for language in ('en','de','fr','es','it','nl','hu'):
 units,numbers=time_data(language);UNITS.update(units);NUMBERS.update(numbers)
NUMBERS.update(extra_numbers())


def number(words):
 from local_voice_commands import number_value
 return number_value(words,NUMBERS)


def duration(text):
 words=normalize(text).split();pending=[];total=0;seen=False
 for word in words:
  if word in ('and','und','et','y','e','en','es') and not pending:continue
  if word in UNITS:
   count=number(pending) if pending else 1
   if count is None:return None
   total+=count*UNITS[word];pending=[];seen=True
  else:pending.append(word)
 return total if seen and not pending and 1<=total<=86400 else None

PATTERNS=(
 (r'(?:set|start) (?:a |the )?timer(?: for)?(?: (.*))?',r'(?:cancel|stop|delete|turn off) (?:the |a )?timer(?: (.*))?',('cancel all timers','delete all timers'),('list timers','show timers','how much time is left','how much time is left on the timer')),
 (r'(?:stelle|stell|setze|starte) (?:einen |den )?timer(?: auf| fur)?(?: (.*))?',r'(?:stoppe|stop|beende|losche) (?:den |einen )?timer(?: (.*))?',('alle timer loschen','stoppe alle timer','losche alle timer'),('zeige timer','wie viel zeit bleibt','wie lange noch')),
 (r'(?:mets|met|regle|demarre) (?:un |le )?minuteur(?: pour| de)?(?: (.*))?',r'(?:annule|arrete|supprime) (?:le |un )?minuteur(?: (.*))?',('annule tous les minuteurs',),('combien de temps reste t il','liste les minuteurs')),
 (r'(?:pon|configura|inicia) (?:un |el )?temporizador(?: para| de)?(?: (.*))?',r'(?:cancela|deten|para|apaga) (?:el |un )?temporizador(?: (.*))?',('cancela todos los temporizadores',),('cuanto tiempo queda','muestra los temporizadores')),
 (r'(?:imposta|avvia|metti) (?:un |il )?timer(?: per| di)?(?: (.*))?',r'(?:annulla|ferma|spegni) (?:il |un )?timer(?: (.*))?',('annulla tutti i timer',),('quanto tempo rimane','mostra i timer')),
 (r'(?:zet|start|stel) (?:een |de )?(?:timer|afteltimer)(?: voor| op)?(?: (.*))?',r'(?:annuleer|stop|verwijder) (?:de |een )?(?:timer|afteltimer)(?: (.*))?',('annuleer alle timers','stop alle timers'),('hoeveel tijd is er over','toon timers')),
 (r'(?:allits be|indits|tegyel be) (?:egy |az )?(?:idozitot|timer)(?: (.*))?',r'(?:torold|allitsd le|kapcsold ki) (?:az |egy )?(?:idozitot|timer)(?: (.*))?',('torold az osszes idozitot','allitsd le az osszes idozitot'),('mennyi ido van hatra','mennyi ido van hatra az idozitobol','listazd az idozitoket','mutasd az idozitoket')),
)


def parse(text,language=None,duration_parser=None):
 text=normalize(text)
 # Keep generic "stop" in the owner's due-only native path.
 for create,cancel,all_commands,list_commands in (PATTERNS[:1] if language=='en' else PATTERNS[-1:] if language=='hu' else PATTERNS):
  if text in all_commands:return 'cancel_all',{}
  if text in list_commands:return 'list',{}
  match=re.fullmatch(create,text)
  if match:
   tail=match[1] or '';name=''
   for marker in (' named ',' called ',' namens ',' appele ',' llamado ',' chiamato ',' genaamd ',' neven ',' nevvel '):
    if marker in tail:tail,name=tail.split(marker,1);break
   if not name and tail.endswith(' neven'):
    parts=tail[:-6].rsplit(' ',1)
    if len(parts)==2:tail,name=parts
   seconds=(duration_parser or duration)(tail)
   return ('create',{'seconds':seconds,'name':name}) if seconds and len(name)<=60 else ('invalid',{})
  match=re.fullmatch(cancel,text)
  if match:
   name=match[1] or ''
   # Reject trailing procedural/descriptive clauses instead of broad matches.
   if len(name)>60 or re.search(r'\b(?:and|then|but|und|nicht|not|dont|pas)\b',name):return None
   return 'cancel',{'name':name}
 return None

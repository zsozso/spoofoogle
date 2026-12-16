"""Exercise the shipped catalogs through the real runtime parser and settings validation."""
import json,tempfile,unittest
from pathlib import Path
from local_command_catalog import ACTIONS,catalog
from local_voice_commands import profile,validate_profiles,matches
from mini_timers import parse
from panel_data import atomic_json

LANGUAGES=('pl','en','de','fr','es','it','nl','hu')
SAMPLES={
 'de':('stelle einen timer auf fünfundvierzig minuten',2700,'stelle einen timer auf eine stunde und fünf minuten namens tee'),
 'fr':('mets un minuteur pour vingt et une minutes',1260,'mets un minuteur pour une heure et cinq minutes nommé thé'),
 'es':('pon un temporizador de treinta y dos minutos',1920,'pon un temporizador de una hora y cinco minutos llamado té'),
 'it':('imposta un timer per ventitré minuti',1380,'imposta un timer per un ora e cinque minuti chiamato tè'),
 'nl':('zet een timer voor tweeëntwintig minuten',1320,'zet een timer voor een uur en vijf minuten met de naam thee'),
 'hu':('állíts be egy időzítőt huszonöt percre',1500,'állíts be egy időzítőt egy óra és öt perc néven tea'),
}
class MultilingualCommandsTests(unittest.TestCase):
 def setUp(self):
  temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup);self.root=Path(temporary.name)/'app';self.root.mkdir()
 def settings(self,language,own=None):
  value={'whisper_language':language}
  if own is not None:value['voice_command_profiles']={language:own}
  atomic_json(self.root/'speech_preferences.json',value)
 def test_shipped_catalogs_have_all_actions_and_saveable_visible_time_data(self):
  for code in LANGUAGES:
   with self.subTest(code=code):
    pack=catalog(code);self.assertEqual(pack['language'],code);self.assertEqual(set(pack['phrases']),set(ACTIONS))
    self.assertTrue(all(pack['phrases'].values()))
    # The UI may replace the whole number list, so every displayed entry must be saveable.
    validate_profiles({code:{'units':pack['units'],'numbers':pack['numbers'],'replace_numbers':True}})
    self.settings(code)
    for action in ('timer_cancel_all','timer_list','timer_silence','timer_cancel'):
     for phrase in pack['phrases'][action]:
      if '{' in phrase:continue
      expected={'timer_cancel_all':'cancel_all','timer_list':'list','timer_silence':'silence','timer_cancel':'cancel'}[action]
      self.assertEqual(parse(phrase,self.root)[0],expected,(code,phrase))
    for action in ('timer_stop','conversation_end','ha_sync','ha_sync_status'):
     for phrase in pack['phrases'][action]:self.assertTrue(matches(self.root,action,phrase),(code,action,phrase))
 def test_natural_numbers_and_named_compound_durations(self):
  for code,(phrase,seconds,named) in SAMPLES.items():
   with self.subTest(code=code):
    self.settings(code);self.assertEqual(parse(phrase,self.root)[1]['seconds'],seconds)
    value=parse(named,self.root);self.assertEqual(value[0],'create');self.assertEqual(value[1]['seconds'],3900);self.assertTrue(value[1]['name'])
    pack=catalog(code);number_template=next(p for p in pack['phrases']['timer_create'] if '{name}' not in p)
    numeric=number_template.replace('{duration}','5 '+pack['units']['seconds'][0])
    self.assertEqual(parse(numeric,self.root)[1]['seconds'],5)
    for invalid in ('0','999999999'):
     result=parse(number_template.replace('{duration}',invalid+' '+pack['units']['seconds'][0]),self.root)
     self.assertEqual(result[0],'invalid')
    self.assertIsNone(parse('explain '+numeric,self.root))
    self.assertEqual(parse(numeric+' xyz',self.root)[0],'invalid')
 def test_french_hyphenated_numbers(self):
  self.settings('fr');self.assertEqual(parse('mets un minuteur pour dix-sept minutes',self.root)[1]['seconds'],1020)
 def test_new_defaults_preserve_saved_additions_replacements_empty_actions_and_disabled_defaults(self):
  samples=[{'phrases':{'timer_list':['my countdowns']}},
           {'phrases':{'timer_list':['my countdowns']},'replace_actions':['timer_list']},
           {'phrases':{'timer_list':[]},'replace_actions':['timer_list']},
           {'phrases':{'timer_list':['my countdowns']},'use_defaults':False}]
  for own in samples:
   with self.subTest(own=own):
    self.settings('de',own);before=(self.root/'speech_preferences.json').read_bytes()
    current=profile(json.loads(before));self.assertEqual(current['base_language'],'de')
    self.assertEqual(current['custom'],own['phrases'])
    if own.get('use_defaults',True) and 'timer_list' not in own.get('replace_actions',[]):self.assertIn('zeige die timer',current['phrases']['timer_list'])
    else:self.assertNotIn('zeige die timer',current['phrases']['timer_list'])
    parse('my countdowns',self.root);self.assertEqual((self.root/'speech_preferences.json').read_bytes(),before)
 def test_multiword_number_aliases_are_bounded_and_keep_known_meanings(self):
  validate_profiles({'fr':{'numbers':{'vingt et un':21}}})
  for numbers in ({'vingt et un':22},{'one minute':2},{'one two three four five':5},{'and':2}):
   with self.subTest(numbers=numbers),self.assertRaises(ValueError):validate_profiles({'fr':{'numbers':numbers}})
 def test_auto_and_absent_catalog_use_english(self):
  for code in ('auto','sv'):
   self.assertEqual(profile({'whisper_language':code})['base_language'],'en')

"""Exercise native instruction catalogs and language-dependent voice paths together."""
import json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import agent_context as context
import assistant_instruction_catalog as catalogs
from assistant_presentation import format_temperatures
from speech_pipeline import confident_general_question,short_unresolved_action
from music_intents import artist_request,control_request,response,supported_languages
from ha_intent_vocabulary import domains,is_light_state_query,temperature_messages
import api_provider_errors as errors

SAMPLES={
 'pl':('Uruchom Example Artist na tym głośniku','zatrzymaj muzykę','wstrzymaj muzykę','które światła są włączone','wyłącz światło','i','dlaczego niebo jest niebieskie','dlaczego lampa nie świeci'),
 'en':('Play Example Artist on this speaker','stop the music','pause the music','which lights are on','turn off the light','and','why is the sky blue','why is the lamp dark'),
 'de':('Spiele Example Artist auf diesem Lautsprecher','stoppe die Musik','pausiere die Musik','welche Lichter sind an','schalte das Licht aus','und','warum ist der Himmel blau','warum ist die Lampe dunkel'),
 'fr':('joue Example Artist sur cette enceinte','arrête la musique','mets la musique en pause','quelles lumières sont allumées','éteins la lumière','et','pourquoi le ciel est bleu','pourquoi la lampe est sombre'),
 'es':('reproduce Example Artist en este altavoz','detén la música','pausa la música','qué luces están encendidas','apaga la luz','y','por qué el cielo es azul','por qué la lámpara está apagada'),
 'it':('riproduci Example Artist su questo altoparlante','ferma la musica','metti in pausa la musica','quali luci sono accese','spegni la luce','e','perché il cielo è blu','perché la lampada è spenta'),
 'nl':('speel Example Artist op deze luidspreker','stop de muziek','pauzeer de muziek','welke lampen zijn aan','doe het licht uit','en','waarom is de hemel blauw','waarom is de lamp donker'),
 'hu':('játssz Example Artist ezen a hangszórón','állítsd le a zenét','szüneteltesd a zenét','melyik lámpák égnek','kapcsold le a lámpát','és','miért kék az ég','miért nem ég a lámpa'),
}
class MultilingualAssistantTests(unittest.TestCase):
 def setUp(self):
  tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);self.root=Path(tmp.name)/'app';self.root.mkdir();(self.root/'voice_agent').mkdir()
  (self.root/'voice_agent/AGENTS.md').write_text(context.factory_template('en'),encoding='utf-8')
 def language(self,code,whisper='pl'):
  (self.root/'speech_preferences.json').write_text(json.dumps({'speech_language':code,'whisper_language':whisper}),encoding='utf-8')
 def test_all_speech_languages_have_native_complete_instruction_and_preference_catalogs(self):
  for code in SAMPLES:
   with self.subTest(code=code):
    self.language(code);data=catalogs.catalog(code);self.assertEqual(data['language'],code)
    editor=context.instruction_editor(self.root);self.assertEqual(editor['language'],code);self.assertEqual(editor['factory_language'],code)
    self.assertEqual(editor['source'],'factory');self.assertEqual(editor['text'],catalogs.base(code));self.assertTrue(context.factory_text(editor['text']))
    prefs={'assistant_name':'Astra','grammatical_gender':'feminine','temperature_unit':'fahrenheit','time_format':'12h','timezone':'UTC'}
    text=catalogs.presentation_instruction(prefs,code)
    for value in ('Astra','12h','UTC',data['presentation']['temperature_labels']['fahrenheit'],data['presentation']['gender']['feminine']):self.assertIn(value,text)
    for key in ('api_policy','mcp_warmup'):self.assertTrue(data[key])
    for technical in ('current_voice_device.room','configured_context.shared','configured_context.speaker','voice_preferences','ha_get_skill_guide','references/device-control.md'):self.assertIn(technical,editor['text'])
 def test_response_language_not_whisper_selects_context_and_saved_overrides_are_not_rewritten(self):
  original={'shared':'Facts remain in their original language','instruction_overrides':{code:'Custom '+code for code in SAMPLES}}
  path=self.root/'agent_context.json';path.write_text(json.dumps(original),encoding='utf-8');before=path.read_bytes()
  for code in SAMPLES:
   self.language(code,whisper='en');self.assertEqual(context.instructions(self.root),'Custom '+code);self.assertEqual(context.load(self.root)['shared'],original['shared'])
  self.assertEqual(path.read_bytes(),before)
 def test_explicit_restore_and_missing_catalog_fallback_preserve_other_languages(self):
  path=self.root/'agent_context.json';path.write_text(json.dumps({'instruction_overrides':{'de':None,'en':'English custom'}}),encoding='utf-8')
  self.language('de');self.assertEqual(context.instructions(self.root),context.factory_template('de'))
  self.assertEqual(context.load(self.root)['instruction_overrides']['en'],'English custom');self.assertEqual(catalogs.catalog('sv')['language'],'en')
 def test_api_context_preview_uses_native_policy_and_preferences(self):
  (self.root/'assistant_backend.json').write_text('{"backend":"openai"}')
  for code in SAMPLES:
   self.language(code);text=context.effective(self.root)['system_instructions']
   self.assertIn(catalogs.catalog(code)['api_policy'],text);self.assertIn(catalogs.catalog(code)['presentation']['header'],text)
 def test_all_factory_files_are_exported_owned_and_affect_worker_identity(self):
  sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
  from build_source import selected_files
  from release_updates import source_path
  from configuration_contract import build_id
  source=Path(__file__).resolve().parents[1];names={path.as_posix() for path,_ in selected_files(source)}
  for name in catalogs.FILES:
   relative='app/voice_agent/'+name;self.assertIn(relative,names);self.assertTrue(source_path(relative))
  for code in SAMPLES:
   for folder in ('music_intents','ha_intents'):
    relative='app/assets/'+folder+'/'+code+'.json';self.assertIn(relative,names);self.assertTrue(source_path(relative))
  for name in ('api_errors.json','retry.json'):
   relative='app/assets/speech_messages/'+name;self.assertIn(relative,names);self.assertTrue(source_path(relative))
  assets=self.root/'assets/speech_messages';assets.mkdir(parents=True);file=assets/'retry.json';file.write_text('{}');before=build_id(self.root);file.write_text('{"new":true}');self.assertNotEqual(build_id(self.root),before)
 def test_music_play_stop_and_pause_are_available_in_every_language(self):
  self.assertEqual(set(supported_languages()),set(SAMPLES))
  for code,(play,stop,pause,*_) in SAMPLES.items():
   with self.subTest(code=code):
    self.assertEqual(artist_request(play,code),'Example Artist');self.assertEqual(control_request(stop,code),'stop');self.assertEqual(control_request(pause,code),'pause')
    self.assertIsNone(control_request('explain '+stop,code));self.assertIsNone(artist_request(play+' xyz',code))
 def test_music_understands_whisper_language_but_replies_in_piper_language_without_dispatch(self):
  import local_music
  (self.root/'speech_preferences.json').write_text(json.dumps({'whisper_language':'fr','speech_language':'es','piper_voice':'es_ES-davefx-medium','music_language':'auto'}))
  with patch.object(local_music,'device',return_value={}),patch.object(local_music,'Client') as client:
   self.assertEqual(local_music.handle('arrête la musique',self.root),response('es','control_missing'));client.assert_not_called()
 def test_provider_errors_and_uncertain_actions_have_all_native_translations(self):
  data=errors.message_catalog();self.assertEqual(set(data),set(SAMPLES))
  for code in SAMPLES:
   for category in errors.CODES:
    error=errors.ResponseFailure(category)
    with patch.object(errors,'classify',return_value={'error_code':category}):self.assertEqual(errors.message(error,'deepseek',code),data[code][category].format(provider='DeepSeek'))
   self.assertEqual(errors.message(TimeoutError(),'openai',code,True),data[code]['action_uncertain'])
 def test_localized_temperature_conversion_reuses_unit_labels_and_decimal_rules(self):
  (self.root/'agent_preferences.json').write_text('{"temperature_unit":"fahrenheit"}')
  for code in SAMPLES:
   self.language(code);messages=temperature_messages(code);value=format_temperatures('20.5 °C',self.root)
   self.assertEqual(value,'68'+messages['decimal_separator']+'9 '+messages['units']['fahrenheit'])
   self.assertEqual(format_temperatures('20 K',self.root),'20 K')
 def test_ha_hints_and_retry_rules_are_language_aware_and_never_treat_actions_as_read_queries(self):
  for code,(_,_,_,query,action,join,general,home) in SAMPLES.items():
   with self.subTest(code=code):
    self.assertIn('light',domains(query));self.assertTrue(is_light_state_query(query));self.assertFalse(is_light_state_query(query+' '+join+' '+action))
    self.assertTrue(short_unresolved_action(action,code));self.assertFalse(short_unresolved_action(action+' '+join+' '+action,code))
    self.assertTrue(confident_general_question(general,code));self.assertFalse(confident_general_question(home,code))

 def test_legacy_shared_tail_localizes_without_erasing_custom_prefix(self):
  tail=context.factory_template('en').split(context.SHARED_BOUNDARY,1)[-1]
  path=self.root/'voice_agent/AGENTS.md';path.write_text('My own installation rules.\n'+context.SHARED_BOUNDARY+tail,encoding='utf-8');before=path.read_bytes()
  self.language('de');text=context.instructions(self.root)
  self.assertTrue(text.startswith('My own installation rules.'))
  self.assertIn('# Home Assistant: bewährte Vorgehensweisen',text)
  self.assertEqual(path.read_bytes(),before)

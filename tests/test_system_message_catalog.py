"""System speech catalog contracts: language, interpolation and packaged ownership."""
import ast,copy,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
import speech_system_messages as messages

class SystemMessageCatalogTests(unittest.TestCase):
 def test_all_seven_languages_have_the_same_message_identifiers(self):
  data=messages.catalog();self.assertEqual(set(data),{'pl','en','de','fr','es','it','nl','hu'});self.assertEqual(len(data['en']),18)
  for code,rows in data.items():
   self.assertEqual(set(rows),set(data['en']))
   with patch.object(messages,'selected',return_value=code):
    self.assertEqual(messages.message(Path('/unused'),'repeat_unclear'),rows['repeat_unclear'])
    self.assertEqual(messages.message(Path('/unused'),'timers_cancelled',count=3),rows['timers_cancelled'].format(count=3))
 def test_owner_names_and_remaining_prefix_spaces_are_preserved(self):
  owners='Sample room A / 東京'
  for code in messages.catalog():
   with patch.object(messages,'selected',return_value=code):
    self.assertIn(owners,messages.message(Path('/unused'),'timer_other_speaker',owners=owners))
    self.assertTrue(messages.message(Path('/unused'),'timer_remaining_prefix').endswith(' '))
 def test_missing_language_falls_back_to_english_but_unknown_ids_fail(self):
  with patch.object(messages,'selected',return_value='sv'):
   self.assertEqual(messages.message(Path('/unused'),'timers_cancelled',count=2),'Timers cancelled: 2.')
   with self.assertRaises(KeyError):messages.message(Path('/unused'),'unknown_message')
 def test_invalid_structure_missing_translations_and_unsafe_placeholders_are_rejected(self):
  original=json.loads(messages.CATALOG.read_text(encoding='utf-8'));cases=[]
  bad=copy.deepcopy(original);bad['schema']=True;cases.append(bad)
  bad=copy.deepcopy(original);del bad['languages']['fr']['repeat_unclear'];cases.append(bad)
  bad=copy.deepcopy(original);bad['languages']['de']['timers_cancelled']='{owners}';cases.append(bad)
  for text in ('{count.__class__}','{count!r}','{count:05d}',''):
   bad=copy.deepcopy(original);bad['languages']['en']['timers_cancelled']=text;cases.append(bad)
  for bad in cases:
   with self.subTest(bad=bad),self.assertRaises(ValueError):messages.validate_catalog(bad)
  with self.assertRaises(ValueError):json.loads('{"schema":1,"schema":1}',object_pairs_hook=messages.unique_object)
 def test_runtime_callers_use_existing_identifiers_instead_of_spoken_text(self):
  source=Path(__file__).resolve().parents[1]/'app';ids=set(messages.catalog()['en']);seen=set()
  for name in ('native_engine.py','speech_pipeline.py','ha_local_assist.py','mini_timers.py','voice_agent_budget.py'):
   tree=ast.parse((source/name).read_text(encoding='utf-8'))
   for node in ast.walk(tree):
    if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and (node.func.id=='system_message' or name=='voice_agent_budget.py' and node.func.id=='message'):
     self.assertIsInstance(node.args[1],ast.Constant);key=node.args[1].value;self.assertIn(key,ids);seen.add(key)
  self.assertEqual(seen,ids)
 def test_catalog_is_exported_owned_and_changes_worker_build_identity(self):
  source=Path(__file__).resolve().parents[1];sys.path.insert(0,str(source/'tools'))
  from build_source import selected_files
  from release_updates import source_path
  from configuration_contract import build_id
  name='app/assets/speech_messages/system.json';self.assertIn(name,{p.as_posix() for p,_ in selected_files(source)});self.assertTrue(source_path(name))
  with tempfile.TemporaryDirectory() as directory:
   root=Path(directory);target=root/'assets/speech_messages/system.json';target.parent.mkdir(parents=True);target.write_text('{}');before=build_id(root)
   target.write_text('{"changed":true}');self.assertNotEqual(build_id(root),before)

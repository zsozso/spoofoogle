import json,queue,tempfile,threading,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from device_agent_environment import prepare,binding_for
from device_agent_bridge import Agent
from device_test_worker import test_completion_due
from mini_timers import Runtime
from panel_data import turns
class DeviceAgentTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
  self.root=Path(self.tmp.name)/'app';self.root.mkdir()
  (self.root/'assets').mkdir();(self.root.parent/'models').mkdir()
  (self.root/'voice_agent').mkdir();(self.root/'voice_agent/AGENTS.md').write_text('Synthetic voice instructions')
  (self.root/'native_engine.py').write_text('SYNTHETIC = True')
  (self.root/'privacy.json').write_text(json.dumps({'save_recordings':False}))
  (self.root/'speech_preferences.json').write_text('{}')
  (self.root/'ha_local_assist.json').write_text(json.dumps({'enabled':True,'device_id':'a'*32}))
  (self.root/'timer_settings.json').write_text(json.dumps({'enabled':True,'audio_port':8136}))
  (self.root/'registration_response.body.bin').write_bytes(b'PRIVATE_GEN1_BOOTSTRAP')
  self.profile={'id':'synthetic-office','ip':'192.168.50.32','name':'Office','mac':'aa:bb:cc:dd:ee:10'}
  self.binding={'expected_mac':self.profile['mac'],'room':'gabinet','ha_device_id':'b'*32,'cast_entity_id':'media_player.synthetic_office','music_assistant_entity_id':'media_player.synthetic_office_ma','music_assistant_config_entry_id':'synthetic-ma'}
  (self.root/'device_agent_bindings.json').write_text(json.dumps({self.profile['id']:self.binding}))
 def test_device_environment_is_separate_and_models_are_shared(self):
  app=prepare(self.profile,self.root)
  self.assertNotEqual(app,self.root)
  self.assertEqual((app.parent/'models').resolve(),(self.root.parent/'models').resolve())
  self.assertFalse((app/'native_engine.py').is_symlink())
  from speaker_settings import save
  from agent_context import load
  from device_onboarding import key_for,profile_path
  from panel_data import atomic_json
  atomic_json(profile_path(self.root,key_for(self.profile['id'])),{**self.profile,'key':key_for(self.profile['id']),'model':'Google Nest Mini','state':'checked'})
  save(self.root,'all',{'context':{'shared':'House facts'}})
  save(self.root,key_for(self.profile['id']),{'context':{'speaker':'Office facts'}})
  self.assertEqual(load(app),{'shared':'House facts','speaker':'Office facts'})
  self.assertEqual(load(self.root),{'shared':'House facts','speaker':''})
  save(self.root,'all',{'context':{'shared':'Updated house facts'}})
  self.assertEqual(load(app),{'shared':'Updated house facts','speaker':'Office facts'})
  self.assertEqual(json.loads((app/'ha_local_assist.json').read_text())['device_id'],'b'*32)
  self.assertEqual(json.loads((self.root/'ha_local_assist.json').read_text())['device_id'],'a'*32)
  self.assertEqual(json.loads((app/'voice_device.json').read_text())['room'],'gabinet')
  self.assertTrue(json.loads((app/'timer_settings.json').read_text())['native_only'])
  self.assertFalse((app/'registration_response.body.bin').exists())
  self.assertFalse((app.parent/'runtime/timers.sqlite3').exists())
 def test_old_report_cannot_mark_new_agent_ready(self):
  from device_manager import agent_report_ready
  self.assertFalse(agent_report_ready({'mode':'agent','state':'active','started':90},100))
  self.assertTrue(agent_report_ready({'mode':'agent','state':'active','started':101},100))
  self.assertFalse(agent_report_ready({'mode':'test','state':'testing','started':101},100))
 def test_verification_workspace_never_appears_as_live_device_activity(self):
  app=prepare(self.profile,self.root,namespace='device_checks')
  self.assertIn('device_checks',app.parts)
  with self.assertRaises(ValueError):prepare(self.profile,self.root,namespace='../escape')
 def test_binding_rejects_another_device_identity(self):
  with self.assertRaises(ValueError):binding_for({**self.profile,'mac':'aa:bb:cc:dd:ee:12'},self.root)
 def test_native_only_runtime_allocates_no_cast_player(self):
  app=prepare(self.profile,self.root)
  with patch('timer_player.TimerPlayer',side_effect=AssertionError('Cast not permitted')):
   runtime=Runtime(app);runtime.close()
 def test_test_auto_finishes_but_agent_does_not(self):
  self.assertFalse(test_completion_due('test',None,now=100))
  self.assertFalse(test_completion_due('test',104,now=103))
  self.assertTrue(test_completion_due('test',104,now=104))
  self.assertFalse(test_completion_due('agent',104,now=200))
 def test_ipc_preserves_end_and_audio_order(self):
  import base64
  agent=Agent.__new__(Agent);agent.serial=0;agent.closed=False;agent.lock=threading.Lock();agent.messages=queue.Queue();agent._send=Mock()
  for message in [{'type':'end_conversation','request_id':1},{'type':'frame','request_id':1,'data':base64.b64encode(b'frame').decode()},{'type':'complete','request_id':1}]:agent.messages.put(message)
  calls=[];output=Mock();output.end_conversation.side_effect=lambda:calls.append('end');output.sendall.side_effect=lambda data:calls.append(data)
  agent.callback(b'request',output,3,0,continuation=True)
  self.assertEqual(calls,['end',b'frame']);self.assertTrue(agent._send.call_args.args[0]['continuation'])
 def test_panel_merges_separate_device_events_without_crossing_transcripts(self):
  app=prepare(self.profile,self.root)
  now=time.time()
  for root,stream in [(self.root,1),(app,3)]:
   logs=root.parent/'logs';logs.mkdir(exist_ok=True)
   row={'stream':stream,'started':now,'recorded_utc_seconds':now+1,'delivery':'submitted','times_seconds':{}}
   (logs/'native_turns.jsonl').write_text(json.dumps(row)+'\n')
  with patch('panel_data.capture_times',return_value=[]):data=turns(self.root)
  self.assertEqual(len(data),2)
  self.assertEqual(next(row for row in data if row['stream']==3)['device_name'],'Office')
 def test_copied_speaker_worker_receives_localized_factory_instructions(self):
  import shutil,subprocess,sys
  from agent_context import factory_template
  from configuration_contract import build_id
  source=Path(__file__).resolve().parents[1]/'app'
  for name in ('agent_context.py','agent_preferences.py','assistant_presentation.py','assistant_instruction_catalog.py','speech_languages.py','configuration_contract.py'):shutil.copyfile(source/name,self.root/name)
  for language in ('en','pl','de','fr','es','it','nl','hu'):(self.root/('voice_agent/AGENTS.'+language+'.md')).write_bytes((source/('voice_agent/AGENTS.'+language+'.md')).read_bytes())
  for language in ('en','pl','de','fr','es','it','nl','hu'):(self.root/('voice_agent/instructions.'+language+'.json')).write_bytes((source/('voice_agent/instructions.'+language+'.json')).read_bytes())
  (self.root/'voice_agent/AGENTS.md').write_text(factory_template('en'),encoding='utf-8')
  app=prepare(self.profile,self.root)
  for language in ('en','pl','de','fr','es','it','nl','hu'):self.assertEqual((app/('voice_agent/AGENTS.'+language+'.md')).resolve(),(self.root/('voice_agent/AGENTS.'+language+'.md')).resolve())
  script="import json,sys;from pathlib import Path;sys.path.insert(0,sys.argv[1]);from agent_context import effective;from configuration_contract import build_id;c=effective(Path(sys.argv[1]));print(json.dumps({'localized':'Jesteś Spoofoogle' in c['system_instructions'],'english_factory':'You are Spoofoogle' in c['system_instructions'],'build':build_id(Path(sys.argv[1]))}))"
  result=json.loads(subprocess.check_output([sys.executable,'-B','-c',script,str(app)],text=True))
  self.assertTrue(result['localized']);self.assertFalse(result['english_factory']);self.assertEqual(result['build'],build_id(self.root))

if __name__=='__main__':unittest.main()

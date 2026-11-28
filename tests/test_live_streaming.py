import unittest,json
from unittest.mock import Mock
from voiceflow.live_streaming import _Decoder
from voiceflow.live_multilingual import _reject_repetition
from voiceflow.live import LiveError
class StreamingTests(unittest.TestCase):
 def setUp(self):
  self.engine=Mock();self.engine.is_ready.return_value=False
  self.d=_Decoder(self.engine);self.d.voiced=True
 def test_hindi_complete_words_append_without_revision(self):
  self.engine.get_result.return_value='मुझे meeting चा'
  self.assertEqual(json.loads(self.d.PartialResult())['partial'],'मुझे meeting')
  self.engine.get_result.return_value='मुझे meeting चाहिए अभी'
  self.assertEqual(json.loads(self.d.PartialResult())['partial'],'मुझे meeting चाहिए')
 def test_no_text_from_silence(self):
  self.d.voiced=False;self.engine.get_result.return_value='ॐ ॐ'
  self.assertEqual(json.loads(self.d.PartialResult())['partial'],'')
 def test_repeated_hallucination_blocked(self):
  self.engine.get_result.return_value='ॐ '*20
  with self.assertRaises(LiveError):self.d.PartialResult()
 def test_earlier_unicode_is_never_replaced(self):
  self.d.sent='मुझे meeting';self.engine.get_result.return_value='तुम्हें meeting चाहिए'
  self.assertEqual(json.loads(self.d.PartialResult())['partial'],'मुझे meeting')
  with self.assertRaises(LiveError):self.d.FinalResult()
 def test_final_flushes_last_word(self):
  self.engine.get_result.return_value='मुझे meeting चाहिए'
  self.assertEqual(json.loads(self.d.FinalResult())['text'],'मुझे meeting चाहिए')
 def test_legitimate_repetition_kept(self):
  _reject_repetition('नहीं नहीं अभी नहीं')

class AppRoutingTests(unittest.TestCase):
 def test_streaming_routes_to_offline_engine(self):
  from unittest.mock import patch
  from types import SimpleNamespace
  from pathlib import Path
  from voiceflow.app import App
  host=SimpleNamespace(settings={'dictation_mode':'streaming'},store=SimpleNamespace(cache_dir=Path('models')))
  with patch('voiceflow.app.StreamingRecognizer') as factory:
   App._make_live_recognizer(host,on_partial=None)
   self.assertEqual(factory.call_count,1)
   self.assertIn('nemotron',str(factory.call_args.args[0]))
 def test_saved_streaming_mode(self):
  from voiceflow.storage import _settings
  self.assertEqual(_settings({'dictation_mode':'streaming'})['dictation_mode'],'streaming')

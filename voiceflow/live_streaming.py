"""Free local multilingual transducer; emits complete words without erasing Hindi."""
import json
import threading
from pathlib import Path
from .live import LiveRecognizer, LiveError
from .live_multilingual import _reject_repetition
MODEL_NAME='sherpa-onnx-nemotron-3.5-asr-streaming-0.6b-560ms-int8-2026-06-11'
_MODELS={}
_LOCK=threading.Lock()
class _Decoder:
    def __init__(self,engine):
        self.engine=engine
        self.stream=engine.create_stream()
        self.stream.set_option('language','auto')
        self.sent=''
        self.voiced=False
    def AcceptWaveform(self,pcm):
        import numpy as np
        audio=np.frombuffer(pcm,dtype='<i2').astype(np.float32)/32768
        if len(audio) and float(np.sqrt(np.mean(audio*audio)))>=0.004:self.voiced=True
        self.stream.accept_waveform(16000,audio)
        while self.engine.is_ready(self.stream):self.engine.decode_stream(self.stream)
        return False
    def _text(self,final=False):
        text=' '.join(self.engine.get_result(self.stream).split()) if self.voiced else ''
        try:
            _reject_repetition(text)
        except RuntimeError as exc:
            raise LiveError(str(exc)) from exc
        # A transducer may expose an incomplete Unicode word. Hold that word
        # until the following space, then send an append-only cumulative result.
        if not final:text=text.rsplit(' ',1)[0] if ' ' in text else ''
        if not text.startswith(self.sent):
            if final:raise LiveError('Recognition changed earlier words. Existing text was kept; please try again.')
            return self.sent
        self.sent=text
        return text
    def PartialResult(self):return json.dumps({'partial':self._text()})
    def FinalResult(self):
        import numpy as np
        self.stream.accept_waveform(16000,np.zeros(16000,dtype=np.float32))
        self.stream.input_finished()
        while self.engine.is_ready(self.stream):self.engine.decode_stream(self.stream)
        return json.dumps({'text':self._text(True)})
class StreamingRecognizer(LiveRecognizer):
    def ready(self):
        return all((self.model_dir/n).is_file() for n in ('encoder.int8.onnx','decoder.int8.onnx','joiner.int8.onnx','tokens.txt'))
    def _load_model(self):
        if not self.ready():raise LiveError('The offline streaming model is missing. Restore its downloaded model folder.')
        path=self.model_dir.resolve()
        with _LOCK:
            if path not in _MODELS:
                import sherpa_onnx
                _MODELS[path]=sherpa_onnx.OnlineRecognizer.from_transducer(tokens=str(path/'tokens.txt'),encoder=str(path/'encoder.int8.onnx'),decoder=str(path/'decoder.int8.onnx'),joiner=str(path/'joiner.int8.onnx'),num_threads=4)
            return _MODELS[path]
    def _create_decoder(self,model):return _Decoder(model)

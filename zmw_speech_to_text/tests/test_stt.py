import unittest
from unittest.mock import patch, MagicMock

import numpy as np

MODEL = 'sherpa-onnx-nemo-canary-180m-flash-en-es-de-fr-int8'


def fake_recognizer(mock_sherpa, text):
    rec = mock_sherpa.OfflineRecognizer.from_nemo_canary.return_value
    stream = rec.create_stream.return_value
    stream.result.text = text
    return rec, stream


class TestStt(unittest.TestCase):
    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_construct_default_config(self, mock_sherpa, _mock_isdir):
        from stt import Stt
        Stt({})
        kwargs = mock_sherpa.OfflineRecognizer.from_nemo_canary.call_args.kwargs
        self.assertEqual(kwargs['encoder'], f'./stt_model/{MODEL}/encoder.int8.onnx')
        self.assertEqual(kwargs['decoder'], f'./stt_model/{MODEL}/decoder.int8.onnx')
        self.assertEqual(kwargs['tokens'], f'./stt_model/{MODEL}/tokens.txt')
        self.assertEqual(kwargs['src_lang'], 'en')
        self.assertEqual(kwargs['tgt_lang'], 'en')
        self.assertEqual(kwargs['num_threads'], 4)

    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_construct_custom_config(self, mock_sherpa, _mock_isdir):
        from stt import Stt
        Stt({'src_lang': 'es', 'tgt_lang': 'en', 'num_threads': 2})
        kwargs = mock_sherpa.OfflineRecognizer.from_nemo_canary.call_args.kwargs
        self.assertEqual(kwargs['src_lang'], 'es')
        self.assertEqual(kwargs['num_threads'], 2)

    @patch('stt.os.path.isdir', return_value=False)
    @patch('stt.sherpa_onnx')
    def test_missing_model_raises(self, mock_sherpa, _mock_isdir):
        from stt import Stt
        with self.assertRaises(FileNotFoundError) as ctx:
            Stt({})
        self.assertIn(f'stt_model/{MODEL}', str(ctx.exception))
        self.assertIn('make download_model', str(ctx.exception))
        mock_sherpa.OfflineRecognizer.from_nemo_canary.assert_not_called()

    @patch('stt._decode_audio', return_value=np.ones(32000, dtype=np.float32))
    @patch('stt.os.path.isfile', return_value=True)
    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_transcribe_file(self, mock_sherpa, _mock_isdir, _mock_isfile, mock_decode):
        from stt import Stt
        rec, stream = fake_recognizer(mock_sherpa, ' hello world ')
        stt = Stt({})
        text, confidence, timing = stt.transcribe_file('/tmp/test.wav')
        self.assertEqual(text, 'hello world')
        self.assertEqual(timing['audio_s'], 2.0)
        self.assertGreaterEqual(timing['transcribe_s'], 0)
        self.assertEqual(set(confidence), {'language', 'language_prob', 'avg_log_prob', 'no_speech_prob'})
        self.assertTrue(all(v is None for v in confidence.values()))
        mock_decode.assert_called_once_with('/tmp/test.wav')
        self.assertEqual(stream.accept_waveform.call_args.args[0], 16000)
        rec.decode_stream.assert_called_once_with(stream)

    @patch('stt.os.path.isfile', return_value=False)
    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_transcribe_file_not_found(self, mock_sherpa, _mock_isdir, _mock_isfile):
        from stt import Stt
        rec, _ = fake_recognizer(mock_sherpa, 'x')
        stt = Stt({})
        result = stt.transcribe_file('/tmp/nonexistent.wav')
        self.assertIsNone(result)
        rec.decode_stream.assert_not_called()

    @patch('stt._decode_audio', return_value=np.ones(16000, dtype=np.float32))
    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_transcribe_bytes(self, mock_sherpa, _mock_isdir, mock_decode):
        from stt import Stt
        rec, _ = fake_recognizer(mock_sherpa, 'test transcription')
        stt = Stt({})
        text, confidence, _ = stt.transcribe_bytes(b'\x00\x01\x02\x03')
        self.assertEqual(text, 'test transcription')
        self.assertIn('language', confidence)
        self.assertEqual(mock_decode.call_args.args[0].read(), b'\x00\x01\x02\x03')
        rec.decode_stream.assert_called_once()

    @patch('stt._decode_audio', return_value=np.zeros(0, dtype=np.float32))
    @patch('stt.os.path.isfile', return_value=True)
    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_transcribe_empty_audio(self, mock_sherpa, _mock_isdir, _mock_isfile, _mock_decode):
        from stt import Stt
        rec, _ = fake_recognizer(mock_sherpa, 'should not be used')
        stt = Stt({})
        text, confidence, timing = stt.transcribe_file('/tmp/silence.wav')
        self.assertEqual(text, '')
        self.assertEqual(timing['audio_s'], 0)
        self.assertIsNone(confidence['avg_log_prob'])
        rec.decode_stream.assert_not_called()

    @patch('stt._decode_audio', return_value=np.ones(16000, dtype=np.float32))
    @patch('stt.os.path.isfile', return_value=True)
    @patch('stt.os.path.isdir', return_value=True)
    @patch('stt.sherpa_onnx')
    def test_nothing_understood_is_empty(self, mock_sherpa, _mock_isdir, _mock_isfile, _mock_decode):
        from stt import Stt
        _, stream = fake_recognizer(mock_sherpa, '')
        stt = Stt({})
        # What Canary said for wake word recordings it didn't understand
        for said in ['.', ' . ', '?!', '"', 'T ' * 40]:
            stream.result.text = said
            text, _, _ = stt.transcribe_file('/tmp/test.wav')
            self.assertEqual(text, '', repr(said))

    def test_understood_keeps_real_text(self):
        from stt import _understood
        for said in ['Stop music.', 'Hello.', '100%', 'No, no, no, no, no, no, no, no.', 'go go go']:
            self.assertEqual(_understood(said), said)


if __name__ == '__main__':
    unittest.main()

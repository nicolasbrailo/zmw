import unittest

from stt_request import request_tags


class TestRequestTags(unittest.TestCase):
    def test_echoes_source_and_req_id(self):
        self.assertEqual(request_tags({'wav_path': '/x.wav', 'source': 'homeboard/kitchen', 'req_id': 'tmpab12'}),
                         ('homeboard/kitchen', 'tmpab12', None))

    def test_int_req_id(self):
        self.assertEqual(request_tags({'source': 'a', 'req_id': 12}), ('a', 12, None))

    def test_defaults_when_missing(self):
        self.assertEqual(request_tags({'wav_path': '/x.wav'}), ('mqtt', None, None))

    def test_not_a_dict(self):
        self.assertEqual(request_tags(None), ('mqtt', None, None))
        self.assertEqual(request_tags('nope'), ('mqtt', None, None))

    def test_echoes_purpose(self):
        self.assertEqual(request_tags({'transcription_purpose': 'assistant'})[2], 'assistant')

    def test_purpose_is_stripped(self):
        self.assertEqual(request_tags({'transcription_purpose': ' assistant '})[2], 'assistant')

    def test_unusable_purpose(self):
        for bad in (None, '', '   ', 12, True, ['assistant'], {'a': 1}, 'x' * 65):
            self.assertIsNone(request_tags({'transcription_purpose': bad})[2], bad)

    def test_unusable_source(self):
        for bad in (None, '', '   ', 12, ['a'], 'x' * 65):
            self.assertEqual(request_tags({'source': bad})[0], 'mqtt', bad)

    def test_source_is_stripped(self):
        self.assertEqual(request_tags({'source': ' homeboard/a '})[0], 'homeboard/a')

    def test_unusable_req_id(self):
        for bad in (None, '', True, 1.5, {'a': 1}, ['a'], 'x' * 129):
            self.assertIsNone(request_tags({'req_id': bad})[1], bad)


if __name__ == '__main__':
    unittest.main()

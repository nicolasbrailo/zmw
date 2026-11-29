import unittest

from stt_request import request_tags


class TestRequestTags(unittest.TestCase):
    def test_echoes_source_and_req_id(self):
        self.assertEqual(request_tags({'wav_path': '/x.wav', 'source': 'homeboard/kitchen', 'req_id': 'tmpab12'}),
                         ('homeboard/kitchen', 'tmpab12'))

    def test_int_req_id(self):
        self.assertEqual(request_tags({'source': 'a', 'req_id': 12}), ('a', 12))

    def test_defaults_when_missing(self):
        self.assertEqual(request_tags({'wav_path': '/x.wav'}), ('mqtt', None))

    def test_not_a_dict(self):
        self.assertEqual(request_tags(None), ('mqtt', None))
        self.assertEqual(request_tags('nope'), ('mqtt', None))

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

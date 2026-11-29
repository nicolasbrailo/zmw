"""Unit tests for router.py"""
import pytest
from router import MessageRouter


class TestMessageRouter:
    def test_no_filter_goes_to_default(self):
        router = MessageRouter([], 'telegram')
        assert router.route('zmw_heating', 'heating_state') == 'telegram'

    def test_matches_reason(self):
        router = MessageRouter([{'door_motion': 'whatsapp'}], 'telegram')
        assert router.route('zmw_doorman', 'door_motion') == 'whatsapp'
        assert router.route('zmw_doorman', 'doorbell') == 'telegram'

    def test_matches_source(self):
        router = MessageRouter([{'zmw_doorman': 'whatsapp'}], 'telegram')
        assert router.route('zmw_doorman', 'doorbell') == 'whatsapp'
        assert router.route('zmw_heating', 'heating_state') == 'telegram'

    def test_first_match_wins(self):
        router = MessageRouter([{'doorbell': 'telegram'}, {'zmw_doorman': 'whatsapp'}], 'telegram')
        assert router.route('zmw_doorman', 'doorbell') == 'telegram'
        assert router.route('zmw_doorman', 'door_motion') == 'whatsapp'

    def test_missing_source_and_reason_go_to_default(self):
        router = MessageRouter([{'doorbell': 'whatsapp'}], 'telegram')
        assert router.route(None, None) == 'telegram'

    def test_has_filter(self):
        router = MessageRouter([{'door_motion': 'whatsapp'}, {'zmw_heating': 'telegram'}], 'telegram')
        assert router.has_filter('zmw_doorman', 'door_motion')
        assert router.has_filter('zmw_heating', 'heating_state')
        assert not router.has_filter('zmw_doorman', 'doorbell')

    def test_backends(self):
        router = MessageRouter([{'doorbell': 'whatsapp'}], 'telegram')
        assert router.known_backends() == {'whatsapp', 'telegram'}

    def test_unknown_backend_rejected(self):
        with pytest.raises(ValueError, match="unknown backend 'pigeon'"):
            MessageRouter([{'doorbell': 'pigeon'}], 'telegram')
        with pytest.raises(ValueError, match="unknown backend 'pigeon'"):
            MessageRouter([], 'pigeon')

    def test_lists_of_backends_rejected(self):
        with pytest.raises(ValueError, match="unknown backend"):
            MessageRouter([{'doorbell': ['whatsapp', 'telegram']}], 'telegram')
        with pytest.raises(ValueError, match="unknown backend"):
            MessageRouter([], ['telegram'])

    def test_bad_filter_rejected(self):
        with pytest.raises(ValueError, match="single key"):
            MessageRouter([{'doorbell': 'whatsapp', 'door_motion': 'whatsapp'}], 'telegram')
        with pytest.raises(ValueError, match="must be a list"):
            MessageRouter({'doorbell': 'whatsapp'}, 'telegram')

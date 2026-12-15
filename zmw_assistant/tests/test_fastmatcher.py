""" Requests the fast matcher must (or must not) match, against the service descriptions in
svc_descriptions/*_svc_test.json (saved get_mqtt_description replies).

The expected names (lights, scenes, speakers) come from the runtime_state in those descriptions: when a description
is pulled again from a service whose names changed, update the expectations here too.
"""
import glob
import json
import os
import unittest

from fastmatcher import build_commands, match

_DESCRIPTIONS_GLOB = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'svc_descriptions', '*_svc_test.json')


def _load_commands():
    cmds = []
    for path in sorted(glob.glob(_DESCRIPTIONS_GLOB)):
        with open(path, encoding='utf-8') as fp:
            cmds += build_commands(json.load(fp))
    return cmds


_COMMANDS = _load_commands()


def fastmatcher(request):
    """ The service call for a request, or None if it doesn't clearly match one command """
    cmd, args = match(request, _COMMANDS)
    if cmd is None:
        return None
    return {"service": cmd.service, "command": cmd.name, "args": args}


def _call(service, command, **args):
    return {"service": service, "command": command, "args": args}


LIGHTS_ON = ('ZmwLights', 'all_lights_on')
LIGHTS_OFF = ('ZmwLights', 'all_lights_off')
HEATING_ON = ('ZmwHeating', 'boost')
HEATING_OFF = ('ZmwHeating', 'off_now')
NEXT_TRACK = ('ZmwSonosCtrl', 'next_track')
PREV_TRACK = ('ZmwSonosCtrl', 'prev_track')
VOLUME_UP = ('ZmwSonosCtrl', 'volume_up')
VOLUME_DOWN = ('ZmwSonosCtrl', 'volume_down')
STOP_MUSIC = ('ZmwSonosCtrl', 'stop_all')
PLAY_MUSIC = ('ZmwSonosCtrl', 'spotify_hijack')
FEED_CAT = ('ZmwCatSnackDispenser', 'feed_now')
SCENE = ('Baticasa', 'apply_scene')
VACUUM_START = ('ZmwSucks', 'start')
VACUUM_PAUSE = ('ZmwSucks', 'pause')
VACUUM_STOP = ('ZmwSucks', 'stop')
VACUUM_DOCK = ('ZmwSucks', 'dock')
VACUUM_FIND = ('ZmwSucks', 'find')

MATCHES = {
    # Lights: word order, misheard words ('of', 'lites', 'kocina'), single lights, part of a light's name
    "turn the cocina lights on": _call(*LIGHTS_ON, prefix="Cocina"),
    "cocina lights off": _call(*LIGHTS_OFF, prefix="Cocina"),
    "lights off in the cocina": _call(*LIGHTS_OFF, prefix="Cocina"),
    "turn off the lights": _call(*LIGHTS_OFF),
    # 'all' is a filler, not part of a name ('BatioficinaWall' can be said as 'wall')
    "all lights off": _call(*LIGHTS_OFF),
    "turn off all the lights": _call(*LIGHTS_OFF),
    "all lights on": _call(*LIGHTS_ON),
    "turn on the wall": _call(*LIGHTS_ON, prefix="BatioficinaWall"),
    # 'out' means off; STT hears 'off' as 'fall' too
    "cocina lights out": _call(*LIGHTS_OFF, prefix="Cocina"),
    "turn the lights out": _call(*LIGHTS_OFF),
    "cocina lights fall": _call(*LIGHTS_OFF, prefix="Cocina"),
    "turn the lights fall": _call(*LIGHTS_OFF),
    "turn of the lights in tv room": _call(*LIGHTS_OFF, prefix="TVRoom"),
    "turn the lites on in the kocina": _call(*LIGHTS_ON, prefix="Cocina"),
    "switch on tv room snoopy": _call(*LIGHTS_ON, prefix="TVRoomSnoopy"),
    "turn on the cocina ceiling": _call(*LIGHTS_ON, prefix="CocinaCeiling"),
    "kill the lights in emma": _call(*LIGHTS_OFF, prefix="Emma"),
    "turn on emma triangle lamp": _call(*LIGHTS_ON, prefix="EmmaTriangleLamp"),
    "please turn the lights on in olivia": _call(*LIGHTS_ON, prefix="Olivia"),
    "turn on the cocina": _call(*LIGHTS_ON, prefix="Cocina"),
    "turn on the snoopy": _call(*LIGHTS_ON, prefix="TVRoomSnoopy"),

    # Heating: picked by its service keywords, then on/off
    "turn on the heating": _call(*HEATING_ON),
    "boost the heating": _call(*HEATING_ON),
    "warm up the radiators": _call(*HEATING_ON),
    "turn off the heating": _call(*HEATING_OFF),
    "turn the boiler off": _call(*HEATING_OFF),
    "turn off the boiler": _call(*HEATING_OFF),
    "can you turn off the boiler": _call(*HEATING_OFF),
    "heating off now": _call(*HEATING_OFF),
    "heating fall": _call(*HEATING_OFF),

    # Music
    "next track": _call(*NEXT_TRACK),
    "next song": _call(*NEXT_TRACK),
    "skip": _call(*NEXT_TRACK),
    "skip song": _call(*NEXT_TRACK),
    "skip track": _call(*NEXT_TRACK),
    "skip this song": _call(*NEXT_TRACK),
    "skip this track": _call(*NEXT_TRACK),
    "previous track": _call(*PREV_TRACK),
    "previous song": _call(*PREV_TRACK),
    "prev track": _call(*PREV_TRACK),
    "go back": _call(*PREV_TRACK),
    "go back a track": _call(*PREV_TRACK),
    "louder": _call(*VOLUME_UP),
    "volume up": _call(*VOLUME_UP),
    "turn it down": _call(*VOLUME_DOWN),
    "volume down": _call(*VOLUME_DOWN),
    "stop the music": _call(*STOP_MUSIC),
    "silence": _call(*STOP_MUSIC),
    "play music in the tv room": _call(*PLAY_MUSIC, **{"<speaker_name>": "TVRoom"}),
    "spotify hijack tv room": _call(*PLAY_MUSIC, **{"<speaker_name>": "TVRoom"}),

    # Cat: 'cut' is a service keyword, since STT often hears 'cat' as 'cut'
    "feed": _call(*FEED_CAT),
    "feed now": _call(*FEED_CAT),
    "feed the cat": _call(*FEED_CAT),
    "feed the cut": _call(*FEED_CAT),
    "feed the kitty now": _call(*FEED_CAT),
    "please feed the cats": _call(*FEED_CAT),
    "give the cat a snack": _call(*FEED_CAT),
    "give the cat a treat": _call(*FEED_CAT),
    "cat food": _call(*FEED_CAT),

    # Vacuum: the robot's alias is optional (there's only one), or said as part of its name ('kitchen', 'roomba')
    "start the vacuum": _call(*VACUUM_START),
    "start cleaning": _call(*VACUUM_START),
    "resume the vacuum": _call(*VACUUM_START),
    "start the roomba": _call(*VACUUM_START, alias="Roomba kitchen"),
    "start the kitchen roomba": _call(*VACUUM_START, alias="Roomba kitchen"),
    "vacuum the kitchen": _call(*VACUUM_START, alias="Roomba kitchen"),
    "clean the kitchen": _call(*VACUUM_START, alias="Roomba kitchen"),
    "pause the vacuum": _call(*VACUUM_PAUSE),
    "pause the roomba": _call(*VACUUM_PAUSE, alias="Roomba kitchen"),
    "stop the vacuum": _call(*VACUUM_STOP),
    "stop the robot": _call(*VACUUM_STOP),
    "send the vacuum home": _call(*VACUUM_DOCK),
    "send the roomba to the dock": _call(*VACUUM_DOCK, alias="Roomba kitchen"),
    "dock the roomba": _call(*VACUUM_DOCK, alias="Roomba kitchen"),
    "find the roomba": _call(*VACUUM_FIND, alias="Roomba kitchen"),
    "locate the vacuum": _call(*VACUUM_FIND),

    # Scenes: whole names, or a run of words only one scene has. 'scene' alone is enough of an action
    "scene after dinner": _call(*SCENE, scene="TVRoomAfterDinner"),
    "dinner time scene": _call(*SCENE, scene="KitchenDinnerTime"),
    "playstation mode": _call(*SCENE, scene="TVRoomPlaystation"),
    # How STT hears 'set scene' and 'scene'. 'sets' must not be taken for shelly's 'stats', which sounds closer
    "Sets in dinner time.": _call(*SCENE, scene="KitchenDinnerTime"),
    "sim dinner time": _call(*SCENE, scene="KitchenDinnerTime"),
    "dinner time sim": _call(*SCENE, scene="KitchenDinnerTime"),
    "dinner time c": _call(*SCENE, scene="KitchenDinnerTime"),
    "set seen after dinner": _call(*SCENE, scene="TVRoomAfterDinner"),
    "set scene kitchen dinner time": _call(*SCENE, scene="KitchenDinnerTime"),
    "set scene dinner time": _call(*SCENE, scene="KitchenDinnerTime"),
    "set the scene to dinner time": _call(*SCENE, scene="KitchenDinnerTime"),
    "activate scene tv room after dinner": _call(*SCENE, scene="TVRoomAfterDinner"),
    "set scene after dinner": _call(*SCENE, scene="TVRoomAfterDinner"),
    "set scene playstation": _call(*SCENE, scene="TVRoomPlaystation"),
    "start tv room playstation": _call(*SCENE, scene="TVRoomPlaystation"),
    "set scene gezellig": _call(*SCENE, scene="KitchenGezellig"),
    "set scene kitchen gezellig": _call(*SCENE, scene="KitchenGezellig"),
    "set scene sub is too loud": _call(*SCENE, scene="TVRoomSubIsTooLoud"),
    "set scene world off": _call(*SCENE, scene="WorldOff"),
    "apply scene olivia a dormir": _call(*SCENE, scene="OliviaA_Dormir"),
    "apply scene dormir": _call(*SCENE, scene="OliviaA_Dormir"),
}

NO_MATCHES = [
    # Questions are never commands
    "are the cocina lights on",
    "is the heating on",
    # A word nobody knows: refuse instead of guessing (eg never 'turn off every light')
    "turn off the kiten lights",
    "turn off the lights in the living room",
    "turn on the arbolito",
    "set scene breakfast",
    "scene breakfast",
    "cut the lights",
    # Contradictory or ambiguous
    "lights on off",
    "turn on",
    "turn off",
    "track",
    # An action several services have, naming none of them: a guess, even if only one could run without more params
    "stop",
    "pause",
    "start",
    "resume",
    "set scene dinner",
    # Commands the services don't offer (yet): brightness, numbers, required params without values
    "lights in the kitchen at 50%",
    "feed the cat 2 portions",
    "pause the music",
    "resume the music",
]


class TestFastmatcher(unittest.TestCase):
    def test_matches(self):
        for request, expected in MATCHES.items():
            with self.subTest(request=request):
                self.assertEqual(fastmatcher(request), expected)

    def test_no_matches(self):
        for request in NO_MATCHES:
            with self.subTest(request=request):
                self.assertIsNone(fastmatcher(request))


if __name__ == '__main__':
    unittest.main()

# ZmwHomeboard

An integration for my custom [Homeboard](https://nicolasbrailo.github.io/blog/projects_texts/24homeboard.html). Enables remote control of the Homeboard from the ZMW UI.

The Homeboard uses its custom MQTT service, not shared with ZMW. This service acts as a bridge between both. See the dbus-mqtt-bridge project in the homeboard for more details.

## Homeboard topics

`homeboard_mqtt.py` talks to the homeboard broker. Every device (a homeboard,
or a Portal running AstroDock) publishes retained topics under its own prefix,
and this service reads:

| Topic | What |
|-------|------|
| `<prefix>/availability` | online/offline plus host info; also the last will, so it is the liveness signal. A prefix is only known once this arrives: the other topics are ignored for prefixes without it |
| `<prefix>/state` | the device's state record (below) |
| `<prefix>/state/displayed_photo` | metadata of the picture on screen |
| `<prefix>/doctor` | health telemetry from homeboard-doctor (not retained) |
| `<prefix>/on_wakeword/triggered` | the device heard its wake word, with the audio that set it off (not retained, QoS 1; see "Wake word") |
| `<prefix>/on_wakeword/recording` | what was said after it (not retained, QoS 1; see "Wake word") |

Commands go out on `<prefix>/cmd/<service>/<command>`.

A homeboard that goes away leaves its retained records behind. Every night at
03:00 this service deletes them for homeboards that are offline and last
booted over 3 days ago, and for prefixes whose `availability` can't be parsed.

The state record is one JSON object, republished whole whenever something in
it changes:

```json
{
 "occupancy": {"occupied": true, "source": "presence"},
 "slideshow": {"active": true, "shown_in": "home", "night_cover": false,
               "album_filter": {"name": "", "exclude": "", "from_year": 0, "to_year": 0}},
 "screen": {"on": true, "since": 1790704918, "screensaver": false,
            "wanted": null, "wanted_reason": null},
 "errors": [{"source": "immich", "message": "..."}],
 "battery": {"level": 80, "status": "charging", "plugged": "ac", "health": "good",
             "technology": "Li-ion", "temperature_c": 31.0, "voltage_v": 4.1},
 "wifi_rssi": -60,
 "light_lux": 3,
 "app": {"version": "1.0", "version_code": 1, "started_at": 1790705028, "device_booted_at": 1790185365},
 "ts": 1790705031
}
```

Any value may be `null` where the device doesn't know it or it doesn't apply
(a homeboard has no battery), and devices add keys of their own, such as
`occupancy.distance_cm` from the homeboard's mmWave sensor. The UI shows the
ones it doesn't know in the "Device state" section rather than dropping them.
`ts` is when the record last changed, not a heartbeat, so an old one only means
a quiet device; `availability` says whether it's alive.

This service republishes some parts of it on the ZMW bus, for ZmwSensormon,
each under `zmw_homeboard/<prefix>/`:

| Subtopic | Payload |
|----------|---------|
| `occupancy` | the `occupancy` object, without its null values |
| `slideshow_active` | `slideshow.active`, a bool |
| `battery` | the `battery` object, without its null values; never sent by devices without a battery |
| `wifi_rssi` | `wifi_rssi`, a number |
| `light_lux` | `light_lux`, a number |

Each is sent only when that part changed, and not at all while it's null.

## Speaker announcements

Every spoken announcement from ZmwSpeakerAnnounce (`announcement_in_progress`) is shown as text on the
homeboards' overlay: on all of them for an announcement that plays everywhere, or only on the homeboards it
was targeted at (its `speakers`). So an announcement targeted only at Sonos speakers shows on none, and the
Raspberry Pi homeboards, which can't be targeted, only show announcements that play everywhere.

Audio is targeted: ZmwSpeakerAnnounce sends `announce_audio` for each homeboard it should play on. Only
homeboards that can play audio take it, and this service tells ZmwSpeakerAnnounce which ones those are: on
`ls_audio_targets`, and on `audio_targets` whenever the list changes (both a JSON list of homeboard ids). A
homeboard is listed when its `availability` record says `"announce_audio": true` (AstroDock sets it from its
"Play audio announcements" switch). Without the flag, like the Raspberry Pi homeboards, there's no audio.

Devices drop off the broker and reconnect often, so a homeboard that goes offline stays listed until it's been
offline for 10 minutes (`_AUDIO_TARGET_OFFLINE_TTL_SECS`). Nothing is published when it goes away: it's only
dropped the next time the list is needed (an availability record from any homeboard, `ls_audio_targets`, or an
`announce_audio` for it), and only then is `audio_targets` sent. An announcement sent while it's offline is
lost, as any other command would be.

## Wake word

A device with a wake word (AstroDock, whose availability record then says `"voice": true`) sends two
events, tied together by an id it makes as it hears the phrase: a number, one more for each wake word
that device hears. As it hears it, on `<prefix>/on_wakeword/triggered`, with what set it off:

```json
{"id": 12, "ts": 1796290000, "format": "wav", "sample_rate": 16000,
 "ww_score": 0.83, "ww_trigger_audio_b64": "..."}
```

`ww_trigger_audio_b64` is the 2 s just before the device started recording (16 bit mono WAV, base64), and
`ww_score` the score that triggered it. The device then holds the recording back until this service says whether
that really was the wake word, on `<prefix>/cmd/voice/wakeword` (see "Trigger check" below):

```json
{"id": 12, "accept": true, "heard": "Hey Jarvis."}
{"id": 12, "accept": false, "heard": "", "error": "stt_timeout"}
```

The second is a check that couldn't be done: `accept` is false, and `error` (only there then) says why.

Then, if accepted, once it has recorded what was said after it (unless nothing was), on
`<prefix>/on_wakeword/recording`:

```json
{"id": 12, "ts": 1764150003, "format": "wav", "sample_rate": 16000,
 "duration_ms": 2480, "end": "silence", "audio_b64": "...",
 "ww_trigger_audio_b64": "...", "ww_score": 0.83}
```

The audio is 16 bit mono WAV, base64 since the bus only carries JSON, at most 8 seconds (about 350 KB
encoded). `end` is why the recording stopped: `silence` or `too_long`. For debugging misfires, the device also
sends what set the wake word off again: `ww_trigger_audio_b64`, the same 2 s as in `triggered`
(played one after the other they're continuous; about 85 KB more, so a message is at most about 430 KB), and
`ww_score`. Either is null if the device couldn't read it; the recording is used without them. The prefix in the
topic is who asked, and where replies go; the `id` is what they must carry, since the device drops replies to any
request but the one on its screen:

| Topic | Payload |
|-------|---------|
| `<prefix>/cmd/voice/wakeword` | `{"id", "accept", "heard", "error"?}`: whether the trigger was the wake word, and what it was understood as (empty for nothing); `error` if it couldn't be checked |
| `<prefix>/cmd/voice/processing` | `{"id"}`: this service has the recording and is having it transcribed |
| `<prefix>/cmd/voice/transcription` | `{"id", "text"}`: what was understood, shown on the device; empty text for nothing |
| `<prefix>/cmd/voice/result` | `{"id", "msg"}`: what came of it, shown on the device |

The device says "No answer" if neither arrives within 15 seconds of sending.

Retained events, events from prefixes without an `availability` record, and ones without a numeric id are dropped.
Both kinds of event are saved, each to a file with a random name in the config's `wakeword_dir`, in the services'
shared scratch dir (`~/run/baticasa/tmp`), so ZmwSpeechToText can read it by path. The newest 100 are kept, which is
about 50 wake words, as each makes two: its trigger check, and its recording if the check accepted it. Next to each
`<name>.wav` goes a `<name>.json` with the event's fields (all but the audio), `kind` (`trigger` or `recording`;
recordings saved before trigger checks have none), the homeboard it came from (`hb_id`) and when we got it
(`received`, unix time). `wakeword.html` lists them, for debugging: a wake word that was accepted shows twice, as
its trigger check and in its recording, with the same trigger audio.

### Trigger check

The `<name>.wav` of a trigger check is its trigger audio, which is sent to ZmwSpeechToText as below. The wake word is
accepted if what it understood has a word (or a few run together) spelled like "Jarvis" (eg "Sharvis", "Jar vis"),
sounding like "Hey Jarvis" (eg "Hey John Bus"; a looser match passes when the device's `ww_score` is high), or a
known mishearing of it (eg "HRPs"), and rejected otherwise, nothing understood included (`wakeword_check.py`; the
verdict's `reason` says what matched). When it can't be checked, the
verdict is an error instead, with `accept` false: there'd be no point in recording what's said next, as it couldn't
be transcribed either. The error codes:

| `error` | Why |
|---------|-----|
| `no_audio` | the `triggered` had no trigger audio (older devices; those drop the verdict). Not saved |
| `save_failed` | the trigger audio couldn't be saved for ZmwSpeechToText to read. Not saved |
| `stt_unavailable` | ZmwSpeechToText isn't known (not running, or not discovered yet) |
| `stt_timeout` | ZmwSpeechToText didn't answer within 3 s (it normally takes a fraction of a second on 2 s of audio, but transcribes one thing at a time) |
| `stt_failed` | ZmwSpeechToText couldn't transcribe it (`transcription_failed`) |

The verdict goes into the `.json` as `verdict` (`accept`, `heard`, `reason`, `error`, `ts`), and the transcription as
for recordings, below.

### Recordings

A recording's trigger audio goes to `<name>.trigger.wav` (`ww_trigger_file` in the `.json`; null when the device
didn't send it). Each saved recording is sent to ZmwSpeechToText: `transcribe` with its `wav_path`, `source`
`homeboard/<prefix>` (who asked, as ZmwSpeechToText's history and UI show it), `req_id` the file's name without
`.wav`, and `transcription_purpose` `assistant`, so ZmwAssistant acts on what it says (a trigger check's is
`wakeword_check` instead, which ZmwAssistant ignores). Its answer echoes them all, and is only taken if its path,
source and req_id match an event that still exists and the homeboard its `.json` says recorded it. What it understood (`text`, `confidence`, `transcribe_s`) is added to the `.json` as
`transcription`; if it couldn't transcribe it (`transcription_failed`), `transcription` is `{"error"}` instead, and
the device is sent an empty transcription, so it says nothing was understood rather than wait until it gives up.
As it is sent, the homeboard is told on `<prefix>/cmd/voice/processing` (`{"id"}`), so it shows "Transcribing…"
rather than waiting in silence. The text goes back to the homeboard that recorded it, on
`<prefix>/cmd/voice/transcription` with the request's `id` (empty when nothing was understood), as soon as it
arrives. Requests in flight share nothing but ZmwSpeechToText, so several devices can ask at once. Sending
`cmd/voice/result` is still to do.

## WWW UI

`www/app.js` shows every known homeboard and drives it through these endpoints,
which forward to the same commands as the MQTT interface:

| Endpoint | Method | Effect |
|----------|--------|--------|
| `/get_homeboards_state` | GET | everything the UI renders (below) |
| `/thumbnail_immich/<asset id>` | GET | thumbnail of an Immich picture on screen (below) |
| `/wakeword/ls` | GET | the wake word recordings kept, newest first, with their metadata |
| `/wakeword/file/<name>` | GET | download one of them, or its trigger audio (`<name>.trigger.wav`) |
| `/cmd/<hb_id>/next`, `/cmd/<hb_id>/prev` | GET | move the slideshow |
| `/cmd/<hb_id>/force_on`, `/cmd/<hb_id>/force_off` | GET | screen on/off |
| `/cmd/<hb_id>/set_transition_time_secs/<secs>` | GET | seconds per picture, at least 1 |
| `/announce_all` | PUT `{"msg":..., "timeout_secs":...}` | one message on every homeboard; empty `msg` clears it |
| `/set_album_filter_all` | PUT `{"name":..., "exclude":..., "from_year":..., "to_year":...}` | one album filter on every homeboard; an empty object clears it |

`/get_homeboards_state` returns `{"homeboards": [...], "album_filter": ...}`.
Each homeboard has `id`, `state` (`online`/`offline`, from `availability`),
`device_state` (the state record exactly as the device published it, or null
before it publishes one), `displayed_photo`, `host_info` (the whole availability
record) and `doctor`. The top-level `album_filter` is the one this service last
sent, or null; what each device is actually running is in its
`device_state.slideshow.album_filter`.

Thumbnails come from Immich, with this service's own key (config `immich`, required), by asset id: the same
picture has the same URL on every homeboard. Only the asset id in `displayed_photo` (`immich_id`) is taken from the device,
never its `src_url`, so a device can't make us send the key elsewhere. Only pictures on some homeboard's screen
are fetched, so this can't browse Immich; the last few fetched are still served after the boards move on. A
thumbnail is cached by the browser for a day (an asset never changes picture).

Announcements go out with the `announce` command rather than the composed SVG
overlay (`_set_announce`), so they also reach devices with no SVG renderer, such
as a Portal running alauncher.

The album filter is global too: there is one filter for all homeboards, pushed
to each of them, and every field is optional. An absent field means "no
constraint of that kind" rather than "leave it as it was", so the whole filter
is replaced on each command and an empty payload is the only way back to
showing every album. Each homeboard persists the filter itself; this service
only remembers what it last asked for, so a restart here doesn't change what
they're showing.

## Weather panel

The overlay's weather panel reads the Open-Meteo forecast for ZmwMeteoRelay's default location (found via service
discovery); set the location in the relay's `config.json`. If the relay is
down, overlays go out without the panel and a scheduled recompute retries 60s later; overlays are also recomputed
when the relay comes up.

This section sits above `## MQTT` on purpose: `scripts/update_readme_mqtt.py`
regenerates everything from that header to the end of the file.

## MQTT

**Topic:** `zmw_homeboard`

### Commands

#### `next`

Move slideshow to next picture

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |

#### `prev`

Move slideshow to previous picture

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |

#### `force_on`

Force slideshow on

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |

#### `force_off`

Force slideshow off

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |

#### `set_transition_time_secs`

Set slideshow transition time in seconds

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `secs` | Transition time in seconds (non-negative integer) |

#### `set_embed_qr`

Enable or disable embedded QR code on photos

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `enabled` | true/false |

#### `set_target_size`

Set target photo size in pixels

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `width` | Width in pixels (positive integer) |
| `height` | Height in pixels (positive integer) |

#### `announce`

Show an announcement text in the Homeboard overlay (empty msg clears)

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `timeout_secs` | How long to display, in seconds |
| `msg` | Text to display; empty clears the current announce |

#### `announce_audio`

Play an audio file on a homeboard, showing msg while it plays. Only for homeboards that can play audio (see ls_audio_targets); dropped for others

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `uri` | URL of the audio to play |
| `volume?` | Volume 0-100 (default: the device's, 40% on a Portal) |
| `msg?` | Text being spoken, when the audio comes from a TTS request |

#### `list`

List all known homeboards and their state

_No parameters._

Reply on `list_reply`: Response to list

Payload: `[{'id': 'homeboard_id', 'state': '...', 'device_state': '...', 'displayed_photo': '...', 'host_info': '...', 'doctor': '...'}]`

#### `ls_audio_targets`

List the homeboards that can play audio

_No parameters._

Reply on `ls_audio_targets_reply`: Response to ls_audio_targets

Payload: `['homeboard_id', '...']`

#### `doorbell_ring`

Tell a homeboard the doorbell rang (sent to all of them on every ring)

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `rtsp_urls?` | Stream name (main, sub) -> RTSP URL of the door camera |

#### `set_svg_overlay`

Show an svg overlay in the Homeboards

| Param | Description |
|-------|-------------|
| `homeboard_id` | Name of the target homeboard |
| `timeout_secs` | How long it should be displayed (0 means forever) |
| `svg_file_path` | Path to the SVG file in the local filesystem |

#### `set_album_filter`

Pick which albums every homeboard may show pictures from; an empty request clears the filter and brings back all albums

| Param | Description |
|-------|-------------|
| `name` | Comma-separated glob patterns (*, ?) matched against the whole album name, case-insensitive; empty means every album |
| `exclude` | Same syntax as name, for albums to drop; wins over name |
| `from_year` | Only albums holding pictures from this year onwards (0 = no bound) |
| `to_year` | Only albums holding pictures up to this year (0 = no bound) |

#### `update_weather`

Recompute and push the overlay for all homeboards

_No parameters._

### Announcements

#### `audio_targets`

The homeboards that can play audio (announce_audio), sent whenever that changes. A homeboard that goes offline is only dropped once it's been offline for a while, the next time the list is needed

Payload: `['homeboard_id', '...']`

# ZmwDoorman

Doorbell event handler and notification coordinator. Orchestrates door events using signals from contact sensors, doorbell camera information and wifi presence signals. Plays the doorbell and door open chimes, sending photos over SMS, and managing a door-open lighting scene.

![](README_screenshot.png)

## Configuration

| Key | Description |
|-----|-------------|
| `doorbell_announce_volume` | Volume level for speaker announcements on button press |
| `doorbell_announce_sound` | Played on button press (never skipped): like `door_open_chime`, a path in `www/`, a full URL, or `null`. Checked at startup |
| `doorbell_contact_sensor` | Name of the Zigbee contact sensor on the door |
| `door_open_chime` | Played when the door opens: a path in `www/` (eg `/win95.mp3`), a full URL, or `null` for none. Checked at startup |
| `door_chime_volume` | Volume for the door open chime (`"default"`: ZmwSpeakerAnnounce's) |
| `doorbell_cam_alias` | `cam_alias` of the doorbell camera, as configured in ZmwReolinkCams |
| `door_open_scene_thing_to_manage` | List of Zigbee light names to control in the door-open scene |
| `door_open_scene_timeout_secs` | Seconds before the door-open scene auto-expires |
| `latlon` | `[lat, lon]` for sunrise/sunset calculation (door-open scene only activates when dark) |
| `allowed_paths` | Dirs camera snapshots may come from; the last snap is only served from them. Forwarded snaps (eg over SMS) are checked by their receiver |
| `relay_raw_cam_events` | Also send the camera's motion snapshot over SMS (reason `door_motion`: "Motion detected", at most one every 2 minutes) for any motion, person or not: to be notified of all motion, or as a fallback when ZmwVisitorDetect isn't running |
| `visitor_face_wait_secs` | After ZmwVisitorDetect reports a person, wait this long for a face before sending the person picture (see below) |
| `visitor_notify_repeat_secs` | Don't notify the same person again within this time |
| `visitor_notify_injected` | Also notify sessions from test clips injected into ZmwVisitorDetect |
| `presence_correlation_window_secs` | A user's phone joining the network and the door opening within this time are that user coming home (see below) |
| `chime_skip_secs` | "Skip chimes" silences door chimes (and the welcome) for this long, 5s to 10 minutes (doorbell rings still play). ZmwContactmon caps it to its `chime_skip_max_secs`, see below |

## Service Dependencies

- **ZmwSpeakerAnnounce** -- plays the doorbell and door open chimes, and says the welcome
- **ZmwSms** -- sends doorbell, motion and visitor photos over SMS, handles the `/door_snap` SMS command
- **ZmwReolinkCams** -- provides camera snapshots, doorbell button press, and motion events
- **ZmwContactmon** -- provides door contact sensor open/close events; skipping chimes is relayed to it
- **ZmwVisitorDetect** -- people and faces at the door, for the visitor SMS notifications
- **ZmwUnifiClientmon** -- known users' phones joining or leaving the network, to tell who is coming home

## WWW Endpoints

| Path | Method | Description |
|------|--------|-------------|
| `/` | GET | React monitoring UI (served from `www/` directory) |
| `/stats` | GET | JSON: door statistics (press counts, motion counts, event history) |
| `/chimes_state` | GET | JSON: `skipping_chimes`, `skipping_chimes_timeout_secs` (seconds left, or null) |
| `/request_snap` | PUT | Request a new snapshot from the doorbell camera |
| `/skip_chimes` | PUT | Skip chimes for `chime_skip_secs`; returns the chimes state |
| `/enable_chimes` | PUT | Stop skipping chimes; returns the chimes state |
| `/get_last_snap` | GET | Serve the last camera snapshot (doorbell, motion or requested) |
| `/get_cams_svc_url` | GET | JSON: URL of the ZmwReolinkCams web UI |
| `/get_contactmon_svc_url` | GET | JSON: URL of the ZmwContactmon web UI |
| `/get_visitor_detect_svc_url` | GET | JSON: URL of the ZmwVisitorDetect web UI |

## Door chime

All the door's sounds are in `door_chimes.py`. This service plays the door's chime (`door_open_chime`) when it opens, not ZmwContactmon: configure ZmwContactmon with
no `sound_asset_announce`/`tts_announce` for `doorbell_contact_sensor` (its SMS, timeout and curfew actions still
work), or the door chimes twice. Closing the door plays nothing: it closes a few seconds after opening.

## Skipping chimes

The web UI's "Skip chimes" (or `skip_chimes` over MQTT) is the main switch: it silences the door's chimes (and the welcome, below) for `chime_skip_secs`, and relays the
skip (with the same timeout) to ZmwContactmon, which silences its other sensors. Doorbell rings are never skipped.
The relay is one way: skipping chimes from ZmwContactmon's own UI doesn't affect this service. If ZmwContactmon
restarts during a skip, it loses it (its sensors may chime again before the door's skip ends). If `chime_skip_secs` is over ZmwContactmon's `chime_skip_max_secs`,
ZmwContactmon logs an error and skips its sensors' chimes for its maximum, so they may come back before the door's.

## Coming home

`door_presence.py` matches a known user's phone joining the network (ZmwUnifiClientmon's `user_home`) with the door
opening, within `presence_correlation_window_secs` of each other. Phones can take 30+ seconds to join, so either may come
first. If the phone joined first, the door already chimed: nothing else is played. If the door opened first, the user is
welcomed when their phone joins ("Welcome back, <user>", over ZmwSpeakerAnnounce's TTS; skipped while chimes are
skipped). Each phone is matched to one door opening, and each door opening to one phone.

It also keeps the signals to later tell who is coming or going: which users' phones are on the network and since when,
when the doorbell camera last saw a person (ZmwVisitorDetect), and when it last saw each identified person (known
visitors, and `unknown` faces). Camera sightings are forgotten after 10 minutes. On every door opening the signals are
logged ("Door opened, presence signals: ..."), and kept in that door opening's row of the history (the UI shows them,
with links to the ZmwVisitorDetect sessions). Phones not
on the network may still be home: ZmwUnifiClientmon only announces changes, so after a restart a user already home is
unknown until their phone leaves and joins again. Sessions from clips injected for testing are ignored.

## Door-Open Scene

When the door contact sensor reports the door opening and it is dark outside (based on sun position at the configured lat/lon), the service turns on the configured lights that are off (lights already on are left alone). The scene auto-expires after a configurable timeout, and then turns off only the lights it turned on. If another service or user visibly changes one of them while the scene is active (turns it off, or changes its brightness), that light is released: the scene won't turn it off. Turning on a light that's already on can't be detected, so that light is still turned off. Motion events at the door extend the scene timer.

## Visitor notifications

People at the door are sent over SMS (reason `door_visitor`) from ZmwVisitorDetect's events, one message per visit, preferably with a
face (`visitor_notifier.py`). Camera motion alone is only sent with `relay_raw_cam_events`: most of it isn't a person.

- After `on_person_detected`, wait `visitor_face_wait_secs` for a face. The service waits at most this time until
  the visitor detection service can identify a face; if no face arrives on time, a generic "person detected" message
  is sent instead. Includes a picture. Defaults to 5s; experiments show that for a Reolink cam, 5s timeout catches a
  face 70% of the time, whereas 10s only improved that to 80%.
- At night ZmwVisitorDetect only reports people, so the person picture goes out at once.
- One follow-up per visit: a face arriving after the first message (late, a second person, or an unknown face
  identified later).
- The same person isn't notified again within `visitor_notify_repeat_secs`.
- Pictures are large crops ZmwVisitorDetect writes to the services' shared scratch dir (its
  `notification_img_dir`), which must be in ZmwSms's `allowed_paths`. If ZmwVisitorDetect is down, nothing
  is sent (its missing dependency is alerted).

Each message sent is recorded in the door history ("visitor" rows); its link opens that session in ZmwVisitorDetect's
UI (`index.html#session=<id>`), with the visitor's crops and why they were (or weren't) identified.

A newly discovered regular visitor (`on_new_frequent_visitor`) is sent over SMS with its own reason, `door_new_visitor`: "New regular
visitor: Visitor 5, seen in 3 visits on 2 days", with one of their faces, so they can be named in
ZmwVisitorDetect's `visitor_names`.

The doorbell ring is separate: it sends the camera snapshot over SMS ("RING!", reason `doorbell`).

## SMS Integration

SMS go through ZmwSms, with `msg_source` `zmw_doorman`, and one of these `msg_reason`s (route them in
ZmwSms's `service_filter`):

| Reason | Message |
|--------|---------|
| `doorbell` | Doorbell pressed ("RING!", with the camera snapshot) |
| `door_visitor` | Someone at the door, from ZmwVisitorDetect |
| `door_new_visitor` | A newly discovered regular visitor |
| `door_motion` | Camera motion, only with `relay_raw_cam_events` |
| `door_snap` | Reply to `/door_snap`, sent back to the backend that asked |

Registers a `/door_snap` command with ZmwSms (`door_snaps.py`). When invoked, requests a snapshot from the doorbell camera and sends it back over SMS, as a reply to the message that asked, to the backend the command came from. Snap requests that take longer than 5 seconds are discarded.

## MQTT

**Topic:** `zmw_doorman`

### Commands

#### `get_stats`

List of events: doorbell presses, motion, door open, visitors notified. Response on get_stats_reply

_No parameters._

#### `skip_chimes`

Temporarily disable/silence/mute the front door's chimes (and, relayed to ZmwContactmon, other contact sensors' chimes). Doorbell rings still play

| Param | Description |
|-------|-------------|
| `timeout?` | Seconds to skip chimes (5 to 600; out of range values are clamped), defaults to chime_skip_secs |

#### `enable_chimes`

Re-enable chimes immediately

_No parameters._

#### `get_chimes_state`

Are the door chimes being skipped (muted). Response on get_chimes_state_reply

_No parameters._

#### `get_mqtt_description`

Service description

_No parameters._

### Announcements

#### `on_doorbell_ring`

Doorbell button pressed, sent at once; on_doorbell_pressed follows with a snapshot

| Param | Description |
|-------|-------------|
| `rtsp_urls` | Stream name (main, sub) -> RTSP URL with credentials; empty if the camera didn't report any |

#### `on_doorbell_pressed`

Doorbell button pressed, with a snapshot

| Param | Description |
|-------|-------------|
| `snap_path?` | Path to camera snapshot |

#### `on_motion_detected`

Motion detected by door camera

| Param | Description |
|-------|-------------|
| `snap_path?` | Path to camera snapshot |

#### `on_motion_cleared`

No motion at door (vacancy reported or timeout)

#### `on_door_opened`

Door contact sensor reports open

#### `on_door_closed`

Door contact sensor reports closed

#### `get_stats_reply`

Door stats

| Param | Description |
|-------|-------------|
| `doorbell_press_count_today` | int |
| `motion_detection_count_today` | int |
| `visitor_count_today` | int |
| `last_snap` | filename or null |
| `last_snap_time` | epoch or null |
| `history` | list of event records |
| `motion_in_progress` | bool |
| `door_open_in_progress` | bool |

#### `get_chimes_state_reply`

Chimes state

| Param | Description |
|-------|-------------|
| `skipping_chimes` | bool |
| `skipping_chimes_timeout_secs` | Seconds until chimes play again, or null |

#### `get_mqtt_description_reply`

Service interface

| Param | Description |
|-------|-------------|
| `commands` | ... |
| `announcements` | ... |

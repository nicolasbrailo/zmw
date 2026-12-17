# ZmwDoorman

Doorbell event handler and notification coordinator. Orchestrates door events using signals from contact sensors, doorbell camera information and wifi presence signals. Plays the doorbell and door open chimes, sending photos over SMS, and managing a door-open lighting scene.

![](README_screenshot.png)

## Configuration

| Key | Description |
|-----|-------------|
| `doorbell_announce_volume` | Volume level for speaker announcements on button press |
| `doorbell_announce_sound` | Played on button press (never skipped): like `door_open_chime`, a path in `www/`, a full URL, or `null`. Checked at startup |
| `doorbell_contact_sensor` | Name of the Zigbee contact sensor on the door |
| `door_open_chime` | Played when the door opens and it's not clear who is coming or going (see "Coming and going"): a path in `www/` (eg `/win95.mp3`), a full URL, or `null` for none. Checked at startup |
| `door_arriving_chime` | As `door_open_chime`, when people are coming in |
| `door_leaving_chime` | As `door_open_chime`, when someone is leaving |
| `door_chime_volume` | Volume for the door's chimes (`"default"`: ZmwSpeakerAnnounce's) |
| `doorbell_cam_alias` | `cam_alias` of the doorbell camera, as configured in ZmwReolinkCams |
| `door_open_scene_thing_to_manage` | List of Zigbee light names to control in the door-open scene |
| `door_open_scene_timeout_secs` | Seconds before the door-open scene auto-expires |
| `latlon` | `[lat, lon]` for sunrise/sunset calculation (door-open scene only activates when dark) |
| `allowed_paths` | Dirs camera snapshots may come from; the last snap is only served from them. Forwarded snaps (eg over SMS) are checked by their receiver |
| `relay_raw_cam_events` | Also send the camera's motion snapshot over SMS (reason `door_motion`: "Motion detected", at most one every 2 minutes) for any motion, person or not: to be notified of all motion, or as a fallback when ZmwVisitorDetect isn't running |
| `visitor_face_wait_secs` | After ZmwVisitorDetect reports a person, wait this long for a face before sending the person picture (see below) |
| `visitor_notify_repeat_secs` | Don't send the same known visitor's picture again within this time (eg 30 minutes) |
| `visitor_notify_unknown_repeat_secs` | As `visitor_notify_repeat_secs`, for unknown visitors: shorter, since they may be different people each time |
| `visitor_notify_injected` | Also notify sessions from test clips injected into ZmwVisitorDetect |
| `presence_correlation_window_secs` | Signals within this time before the door opens decide who is coming or going (see below) |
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

All the door's sounds are in `door_chimes.py`. This service plays the door's chime when it opens (arriving, leaving or the generic one, see below), not ZmwContactmon: configure ZmwContactmon with
no `sound_asset_announce`/`tts_announce` for `doorbell_contact_sensor` (its SMS, timeout and curfew actions still
work), or the door chimes twice. Closing the door plays nothing: it closes a few seconds after opening.

## Skipping chimes

The web UI's "Skip chimes" (or `skip_chimes` over MQTT) is the main switch: it silences the door's chimes (and the welcomes, below) for `chime_skip_secs`, and relays the
skip (with the same timeout) to ZmwContactmon, which silences its other sensors. Doorbell rings are never skipped.
The relay is one way: skipping chimes from ZmwContactmon's own UI doesn't affect this service. If ZmwContactmon
restarts during a skip, it loses it (its sensors may chime again before the door's skip ends). If `chime_skip_secs` is over ZmwContactmon's `chime_skip_max_secs`,
ZmwContactmon logs an error and skips its sensors' chimes for its maximum, so they may come back before the door's.

## Coming and going

`door_presence.py` decides what each door opening is, from the signals within `presence_correlation_window_secs`
before it:
- **Faces** at the door (ZmwVisitorDetect): known visitors by name, others as `unknown`. A face counts from when it
  was last seen: ZmwVisitorDetect's `on_people_still_present` says who is still at the door, so someone who waits
  outside for minutes is still seen when the door opens.
- **Phones** joining the network (ZmwUnifiClientmon's `user_home`): user names must match the visitors' names in
  ZmwVisitorDetect, or the same person is welcomed twice.
- **Doorbell rings.**
- **People seen** by the camera without a face (noisy: passers-by).

| Decision | When | Chime | Welcome | SMS (`door_arrival`) |
|----------|------|-------|---------|----------------------|
| `answering_door` | The doorbell rang | arriving if known people come in, else the generic one | known people (once every 30 minutes) | no |
| `arriving` | A face (known or not), a phone joined, or a person seen in the last 10 seconds | arriving | known people (once every 30 minutes) | if faces were seen: "X is home" |
| `unknown` | At night (no faces), a person seen earlier | generic | no | no |
| `likely_leaving` | By day, a person seen earlier, but no face | leaving | no | no |
| `leaving` | Nothing seen | leaving | no | no |

The welcome is "Welcome back, X, Y" (ZmwSpeakerAnnounce's TTS); unknown people aren't welcomed. The arrival SMS has the
face's crop for one person, else the camera's first motion snapshot before the door opened. If all their faces were
already sent within their repeat time (eg "X is at the door" a minute before), it goes without a picture. The visitor SMS (below) is
sent as before, whether the door opens or not. Skipping chimes skips the chimes and the welcome, not the SMS.

The decision is made the moment the door opens, with what was seen until then: the chime's main job is telling people
at home that the door opened, so it can't wait. A door opening uses up the signals that explain it (its camera sessions,
phones and ring), so opening the door again a minute later isn't explained by them again.

What arrives later (within the window) doesn't change the decision or the chime, but still welcomes known people:
- A face reported after the door opened, from a camera session that started before it (faces are reported a moment
  after they're seen). Sessions starting within 30 seconds after the door opened are someone walking out: ignored.
- A phone joining the network (phones can take 30+ seconds).

Each known person is welcomed at most once every 30 minutes, however they're seen (faces, phones): later arrivals still
play the arriving chime, without the welcome. Signals are forgotten after 10 minutes, and sessions from clips injected
for testing are ignored. Phones not on the network may still be home: ZmwUnifiClientmon only announces changes, so
after a restart a user already home is unknown until their phone leaves and joins again.

Each decision is logged ("Door opened: ...") and kept in that door opening's row of the history, with the chime played
and the signals that decided it (the UI shows them, with links to the ZmwVisitorDetect sessions).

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
- A known visitor isn't sent again within `visitor_notify_repeat_secs` (we already have their picture, and know if
  they were misidentified), nor after the arrival SMS sent them. Unknown visitors may be different people each time,
  so they use the shorter `visitor_notify_unknown_repeat_secs`.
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
| `door_arrival` | People came in through the door ("X is home"), when their faces were seen |
| `door_motion` | Camera motion, only with `relay_raw_cam_events` |
| `door_snap` | Reply to `/door_snap`, sent back to the backend that asked |

Registers a `/door_snap` command with ZmwSms (`door_snaps.py`). When invoked, requests a snapshot from the doorbell camera and sends it back over SMS, as a reply to the message that asked, to the backend the command came from. Snap requests that take longer than 5 seconds are discarded.

## MQTT

**Topic:** `zmw_doorman`

### Commands

#### `get_stats`

List of events: doorbell presses, motion, door open, visitors notified

_No parameters._

Reply on `get_stats_reply`: Door stats

| Field | Description |
|-------|-------------|
| `doorbell_press_count_today` | int |
| `motion_detection_count_today` | int |
| `visitor_count_today` | int |
| `last_snap` | filename or null |
| `last_snap_time` | epoch or null |
| `history` | list of event records |
| `motion_in_progress` | bool |
| `door_open_in_progress` | bool |

#### `skip_chimes`

Temporarily disable/silence/mute the front door's chimes (and, relayed to ZmwContactmon, other contact sensors' chimes). Doorbell rings still play

| Param | Description |
|-------|-------------|
| `timeout?` | Seconds to skip chimes (5 to 600; out of range values are clamped), defaults to chime_skip_secs |

#### `enable_chimes`

Re-enable chimes immediately

_No parameters._

#### `get_chimes_state`

Are the door chimes being skipped (muted)

_No parameters._

Reply on `get_chimes_state_reply`: Chimes state

| Field | Description |
|-------|-------------|
| `skipping_chimes` | bool |
| `skipping_chimes_timeout_secs` | Seconds until chimes play again, or null |

### Announcements

#### `on_doorbell_ring`

Doorbell button pressed, sent at once; on_doorbell_pressed follows with a snapshot

| Field | Description |
|-------|-------------|
| `rtsp_urls` | Stream name (main, sub) -> RTSP URL with credentials; empty if the camera didn't report any |

#### `on_doorbell_pressed`

Doorbell button pressed, with a snapshot

| Field | Description |
|-------|-------------|
| `snap_path?` | Path to camera snapshot |

#### `on_motion_detected`

Motion detected by door camera

| Field | Description |
|-------|-------------|
| `snap_path?` | Path to camera snapshot |

#### `on_motion_cleared`

No motion at door (vacancy reported or timeout)

#### `on_door_opened`

Door contact sensor reports open

#### `on_door_closed`

Door contact sensor reports closed

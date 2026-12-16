# ZmwVisitorDetect

Detects people at the doorbell and identifies them, discovering frequent visitors on its own (no enrolment).
A motion or ring event from ZmwReolinkCams opens a session on the camera's RTSP main stream; the session
publishes at most one event per person, and stops when the scene is idle or still. All inference is local, on
the CPU (onnxruntime) or the Intel GPU (OpenVINO).

Models, thresholds and the evidence behind them were chosen in a separate sandbox (`~/src/visitordetect`, see
its `ARCH.md` and `CLAUDE.md`).

## Pipeline

Per frame (4 fps, newest frame wins), cheapest checks first:

1. Day/night: IR night frames are greyscale. Night only ever reports people: IR faces never matched reliably.
2. Motion delta on a 160x120 thumbnail (day only): skips the face detector when nothing changed since the last
   analysed frame, and the person detector when nothing changed since its last run.
3. Person detector (YOLOX-m + YOLO11m, merged) every 2 s by day, 4 s by night -> `on_person_detected`. Boxes
   shorter than `person_min_height_px` (background passers-by) are ignored. With `person_detection: "first"`
   (default) it stops once a person was reported; `"always"` keeps checking (a still person keeps the session
   open); `"off"` never runs it (people are then only reported through their faces, so never at night).
4. Face stage (day): SCRFD on the full frame -> face tracker -> quality gate (confidence, size, frontal) ->
   ArcFace on faces that pass the gate. Once a track has 2 good faces it is decided: same person as earlier
   in the session (nothing), a known visitor (`on_face_identified`) or unknown (`on_face_detected`). While
   their faces are still seen, `on_people_still_present` says who is still there (no pictures), at most every
   `presence_every_s` (10 s): ZmwDoorman uses it to tell who opens the door after waiting outside.

After a session, unknown faces are clustered; a face seen in 3 visits on 2 different days becomes "Visitor N"
(`on_new_frequent_visitor`). Name visitors in the UI (Visitors tab, Rename); names are kept in the identity
store, with the faces.

## Configuration

| Key | Description |
|-----|-------------|
| `cam_aliases` | Cameras (`cam_alias` in ZmwReolinkCams) to watch, default `["doorbell"]` |
| `models_dir` | ONNX models, default `./models` (`make download_models`) |
| `data_dir` | Identity store (SQLite + face crops) and session decision logs, default `./visitor_data` |
| `person_detection` | `"always"`, `"first"` (default) or `"off"`: when to run the person detector (see Pipeline) |
| `face_gate` | Quality gate limits, eg `{"max_yaw": 0.3}` (others keep their defaults, see `face_gate.py`) |
| `inference` | `"cpu"` (default, onnxruntime) or `"gpu"` (OpenVINO on the Intel GPU, ~2.5x faster, same results). No fallback: if the chosen backend can't run, the service refuses to start. GPU setup: `make setup_gpu`, `make check_gpu` |
| `hw_decode` | `"vaapi"` (default: GPU video decoding, CPU fallback) or `"off"`. The Status page shows which is in use and why. Set the GPU up with `make setup_gpu`, restart, verify with `make check_gpu` |
| `person_min_height_px` | Ignore person boxes shorter than this, default 300 (on the 1920px tall main stream) |
| `allowed_paths` | Dirs with recordings: `inject_clip` only plays clips from them, and faces are only saved next to recordings in them |
| `notification_img_dir` | Where each event's large notification image goes (`notify_img_path` in the event; up to 720px tall). Notifiers read it by path, so use the services' shared scratch dir (`~/run/baticasa/tmp/...`). Only the newest 100 are kept. Required; `null`: no notification images |
| `faces_next_to_recordings` | Default true: once a session ends, each person's best face (large crop) is saved next to the camera's recording of the visit, as `<recording>.mp4.face.<name>.jpg` (`unknown`, `unknown_2`... for people not identified). The NVR shows them; the recorder's retention cleanup deletes them with the recording. Not for injected clips |

Every threshold can be overridden too (`visitor_config.py` has the list and the defaults); changing one never
requires discarding stored data. Notifications are left to consumers of the events (ZmwDoorman sends them to
WhatsApp).

## WWW

- `/`: UI. Sessions (timeline and decision log: why each session flagged or didn't), Visitors (faces; split,
  merge, rename, remove a face, delete), Unknown faces (groups waiting for promotion; reset a group), Status.
  `index.html#session=<id>` opens that session's decision log on top of the list (ZmwDoorman's history links here).
- `/status`, `/sessions`, `/session/<id>`, `/visitors`, `/unknown`: JSON. `PUT /admin/<op>`: admin actions.
- `/data/<path>`: face crops and session crops.

## Testing with a recorded clip

`make inject_clip` plays a recorded clip as the doorbell's live stream, in real time (the `inject_clip` command;
also a form in the UI's Status tab). It's a real session: it fires events and feeds the identity store. The clip
must be inside one of the config's `allowed_paths` (eg the recordings dir), which is required.
Events from it have `trigger: "injected"`; consumers may ignore them (ZmwDoorman does, unless its `visitor_notify_injected` is set).

## MQTT

**Topic:** `zmw_visitor_detect`

### Commands

#### `inject_clip`

Test the pipeline end to end: play a recorded clip as if it were the camera's live stream. It's a real session: it fires events and feeds the identity store

| Param | Description |
|-------|-------------|
| `cam_alias` | Camera to impersonate |
| `path` | Absolute path to a clip on the server |

Reply on `inject_clip_reply`: Response to inject_clip

| Field | Description |
|-------|-------------|
| `session_id` | Session started, or null |
| `error` | Why it wasn't started, or null |

### Announcements

#### `on_person_detected`

First person seen in a session (from the person detector, or from a face if that came first). Once per session: faceless people can't be told apart

| Field | Description |
|-------|-------------|
| `event` | on_person_detected |
| `cam_alias` | Camera |
| `session_id` | Session id |
| `trigger` | motion, ring or injected (a test clip, see inject_clip) |
| `timestamp` | float epoch |
| `t` | Seconds into the session |
| `day_night` | day or night |
| `via` | person_detector or face |
| `conf` | Person confidence (null if via face) |
| `person_count` | People in that frame |
| `crop_path` | Person crop (local path) |
| `notify_img_path` | Large person crop (or face, if via face) in notification_img_dir, for notifications; null if not configured |

#### `on_face_detected`

A face good enough to identify, of someone not known (yet). Once per person per session

| Field | Description |
|-------|-------------|
| `event` | on_face_detected |
| `cam_alias` | Camera |
| `session_id` | Session id |
| `trigger` | motion, ring or injected |
| `timestamp` | float epoch |
| `t` | Seconds into the session |
| `day_night` | day |
| `track_id` | Face track in the session |
| `gated_faces` | Faces used |
| `closest` | Closest known visitor id or null |
| `closest_sim` | Its similarity |
| `face_crop_path` | Aligned 112px face |
| `context_crop_path` | Crop around the face |
| `notify_img_path` | Large crop around the face in notification_img_dir, or null |

#### `on_face_identified`

A known visitor's face. Once per visitor per session

| Field | Description |
|-------|-------------|
| `event` | on_face_identified |
| `cam_alias` | Camera |
| `session_id` | Session id |
| `trigger` | motion, ring or injected |
| `timestamp` | float epoch |
| `t` | Seconds into the session |
| `day_night` | day |
| `visitor_id` | Stable id, eg visitor_3 |
| `name` | Display name (set in the UI; Visitor N until named) |
| `sim` | Similarity |
| `upgraded` | True if first reported as on_face_detected |
| `track_id` | Face track in the session |
| `gated_faces` | Faces used |
| `face_crop_path` | Aligned 112px face |
| `context_crop_path` | Crop around the face |
| `notify_img_path` | Large crop around the face in notification_img_dir, or null |

#### `on_people_still_present`

Faces of people already reported in this session (on_face_identified or on_face_detected) are still seen: who was seen since the last of those events. At most every presence_every_s (10 s), day only (faces), no pictures

| Field | Description |
|-------|-------------|
| `event` | on_people_still_present |
| `cam_alias` | Camera |
| `session_id` | Session id |
| `trigger` | motion, ring or injected |
| `timestamp` | float epoch |
| `t` | Seconds into the session |
| `day_night` | day |
| `known` | [{'visitor_id': 'Stable id, eg visitor_3', 'name': 'Display name'}] |
| `unknown` | True if someone reported as unknown was seen too |

#### `on_new_frequent_visitor`

Discovery promoted a recurring unknown face to a visitor (after a session ends)

| Field | Description |
|-------|-------------|
| `event` | on_new_frequent_visitor |
| `cam_alias` | Camera |
| `session_id` | Session id |
| `trigger` | motion, ring or injected |
| `timestamp` | float epoch |
| `visitor_id` | Stable id, eg visitor_3 |
| `name` | Display name |
| `visits` | Visits seen in |
| `days` | Days seen on |
| `face_crop_paths` | A few crops of this visitor |
| `notify_img_path` | One of them, copied to notification_img_dir, or null |

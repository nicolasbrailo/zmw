# ZmwSms

Sends SMS for other services, over Telegram, WhatsApp and Delta Chat. Services don't pick a backend: they send an SMS
tagged with who sends it (`msg_source`) and why (`msg_reason`), and this service decides which backend delivers it. SMS
commands and voice messages users send are relayed back over this service's topic.

## Configuration

| Key | Description |
|-----|-------------|
| `default_service` | Backend for SMS that match no `service_filter` entry |
| `service_filter` | List of `{reason_or_source: backend}`; see Routing |
| `msg_history_len` | Number of sent, and received, SMS to keep in history |
| `allowed_paths` | Dirs `send_photo` may upload files from (eg cam snapshots); paths elsewhere are rejected |
| `telegram` | Telegram backend config (see below), `null` to disable it |
| `whatsapp` | WhatsApp backend config (see below), `null` to disable it |
| `deltachat` | Delta Chat backend config (see below), `null` to disable it |

Routing an SMS to a disabled backend is a startup error.

### Telegram

| Key | Description |
|-----|-------------|
| `tok` | Telegram bot API token |
| `bot_name` | Display name for the bot |
| `bcast_chat_id` | Chat ID SMS go to |
| `accepted_chat_ids` | List of chat IDs the bot will respond to |
| `reason_map_chat` | Map of `msg_reason` to chat ID, for SMS that go to another chat |
| `short_poll_interval_secs` | Polling interval when active |
| `long_poll_interval_secs` | Polling interval when idle |
| `voice_download_path` | Directory for downloaded voice/audio files, in the shared scratch dir |

### WhatsApp

| Key | Description |
|-----|-------------|
| `tok` | WhatsApp Business API permanent access token |
| `from_number` | Origin phone number ID (from the Facebook developer dashboard) |
| `notify_targets` | List of target phone numbers to send SMS to |

WhatsApp only sends photos, as template messages (`sample_purchase_feedback` by default): the API doesn't allow
standalone images to users who haven't recently interacted with the bot. Text isn't implemented, and is dropped with a
warning. It takes considerable setup on the Facebook developer dashboard: see `whatsapp.py`.

### Delta Chat

| Key | Description |
|-----|-------------|
| `addr` | The bot's address (see Setup) |
| `password` | The bot's password on its relay |
| `private_key_b64` | The bot's private key: base64 of the binary key, as Delta Chat stores it |
| `bot_name` | Display name for the bot |
| `bcast_chat_id` | Chat ID SMS go to (eg a family group) |
| `accepted_addrs` | Addresses the bot takes commands and voice messages from; everyone else is ignored |
| `reason_map_chat` | Map of `msg_reason` to chat ID, for SMS that go to another chat |
| `voice_download_path` | Directory voice messages are copied to, in the shared scratch dir |

The bot runs the Delta Chat core, `deltachat-rpc-server` (a Rust binary from PyPI, pinned with its hash in
`Pipfile.lock`), as a child process, talking JSON-RPC over its stdin/stdout. The core keeps its state (message
history, contacts, chats, and a copy of the key) in `deltachat_accounts/`, in the run dir. That dir is disposable: if
it's missing, the service makes the account again from `config.json`. Losing it loses the bot's history, and changes
its chat ids: update `bcast_chat_id` (and `reason_map_chat`) once the group is back. The core shares this service's
sandbox, so it can read the Telegram and WhatsApp tokens too.

Setup: make the bot's profile in the Delta Chat app, and hand its credentials to this service:
1. In Delta Chat on a phone, add a new profile for the bot (not your own: the bot's messages would come from you, so
   they wouldn't notify you). Set its name, create the family group, and invite everyone to it.
2. Export the profile's backup (Settings, Chats and media, Export backup; no passphrase), and copy it to this host.
3. `make print_dchat_creds DCHAT_BACKUP=<file>` prints its `addr`, `password` and `private_key_b64`: put them in the
   `deltachat` section of `config.json`. Then delete the backup, and remove the bot's profile from the phone, so only
   this service uses the account.
4. Start zmw_sms: it sets up the account, and logs its invite link (to add people later).
5. Post something in the group: the service logs the message's sender and chat id. The chat id goes in
   `bcast_chat_id`, the family's addresses in `accepted_addrs`.

## Routing

Each SMS goes to one backend: the first `service_filter` entry whose key is its `msg_reason` or its `msg_source` picks
it; with no match, `default_service` does. For example:

```json
"default_service": "telegram",
"service_filter": [
  {"doorbell": "telegram"},
  {"zmw_doorman": "whatsapp"}
]
```

sends the doorbell to Telegram, everything else from ZmwDoorman to WhatsApp, and anything else to Telegram. Put the
most specific entries first.

Every SMS this service relays (`on_command/<cmd>`, `on_voice`) gets a `msg_id`. An SMS sent with `in_reply_to` set to
one skips routing, and goes back to the backend that SMS came from. Only the latest SMS are remembered: a reply to an
unknown (or too old) `msg_id` is routed as usual.

### Reasons

| Source | Reason | Message |
|--------|--------|---------|
| `zmw_doorman` | `doorbell` | Doorbell pressed, with the camera snapshot |
| `zmw_doorman` | `door_visitor` | Someone at the door, from ZmwVisitorDetect |
| `zmw_doorman` | `door_new_visitor` | A newly discovered regular visitor |
| `zmw_doorman` | `door_motion` | Camera motion (only with its `relay_raw_cam_events`) |
| `zmw_doorman` | `door_snap` | Reply to `/door_snap` (sent with `in_reply_to`) |
| `zmw_contactmon` | `contact_<event>` | A sensor's `sms` action (eg `contact_open`); a sensor can set its own `msg_reason` |
| `zmw_cat_snack_dispenser` | `cat_snack_dispensed`, `cat_snack_error`, `cat_snack_summary` | Dispense events and daily summary |
| `zmw_heating` | `heating_state` | Boiler turned on or off |
| `zmw_unifi_clientmon` | `unknown_device` | Unknown device joined the network |
| `zmw_unifi_clientmon` | `nettrust_reply` | Reply to `/nettrust` (sent with `in_reply_to`) |
| `zmw_speaker_announce` | `shout_reply` | Replies to the `/bot_shout*` commands (sent with `in_reply_to`) |
| `zmw_cronenbergs` | `low_battery`, `vacation_mode` | Weekly battery check, vacation mode |
| `zmw_sucks` | `roomba_mission` | Roomba schedule and mission problems |
| `zmw_servicemon` | `system error` | Errors logged by services |
| `zmw_assistant` | `assistant_reply` | Assistant replies to voice commands |

## Senders

Every `msg_source`, and every `msg_reason` of each, that sent an SMS is kept (with counts and first and last seen
times) across restarts, in the service's run state cache. The UI lists them with where each one is routed now, and
flags the ones with no `service_filter` entry: a way to find reasons to write filters for, and to see which services
send SMS.

## Rate Limiting

Each backend sends at most 3 SMS per 60 seconds. If the limit is exceeded, further SMS are dropped and the cooldown
resets with each attempt (i.e. the window only expires after 60 seconds of silence). Sent SMS record whether their
backend actually sent them.

Telegram's incoming messages over 2048 chars or 500 words are dropped. This overrides pytelegrambot's own, much lower,
limits (150 chars / 20 words), so bots can send long commands (eg `/bot_shout` with a daily report).

## Commands and voice messages

`register_command` registers an SMS command in every backend that supports commands (Telegram, Delta Chat). When a
user invokes one, it's announced as `on_command/<cmd>`, with its `msg_id`. Delta Chat has no command menu: a message
starting with `/` is a command, and `/help` lists them.

Telegram and Delta Chat voice and audio messages are downloaded and transcoded to WAV (PCM 16-bit, 16kHz mono) for STT, and announced
as `on_voice`, also with its `msg_id`:
- Messages longer than 60 seconds are dropped
- Transcoded WAV files larger than 5MB are discarded
- At most 30 voice files are kept on disk; oldest are cleaned up automatically
- Supported input formats: OGG, MP3, M4A, WAV, FLAC, AAC

Built-in Telegram and Delta Chat commands:
- `/ping` - Replies with PONG, or echoes back arguments
- `/stfu <minutes>` - Suppresses all outgoing SMS of that backend for N minutes (default 10)
- `/help` - Lists commands (Delta Chat only: Telegram shows its command menu)

## WWW

- `/` - Monitoring UI: senders, routes, sent and received SMS
- `/senders` - JSON: every source and reason seen, with counts and current routes
- `/routes` - JSON: the routing table
- `/sent` - JSON: the latest sent SMS
- `/received` - JSON: the latest received SMS (commands, voice messages)

## MQTT

**Topic:** `zmw_sms`

### Commands

#### `register_command`

Register an SMS command in every backend that supports commands, relayed over on_command/<cmd> when invoked

| Param | Description |
|-------|-------------|
| `cmd` | Command name (without /) |
| `descr` | Description |

#### `send_photo`

Send photo

| Param | Description |
|-------|-------------|
| `path` | Local file path to the image |
| `msg?` | Caption |
| `msg_source` | Service sending this message (eg zmw_doorman) |
| `msg_reason` | Why it's sent (eg doorbell); picks the backend, with msg_source |
| `in_reply_to?` | msg_id of the SMS this answers: goes back to its backend, not routed |

#### `send_text`

Send text

| Param | Description |
|-------|-------------|
| `msg` | Text |
| `msg_source` | Service sending this message (eg zmw_doorman) |
| `msg_reason` | Why it's sent (eg doorbell); picks the backend, with msg_source |
| `in_reply_to?` | msg_id of the SMS this answers: goes back to its backend, not routed |

#### `get_history`

Sent SMS history. Response on get_history_reply

_No parameters._

### Announcements

#### `on_command/<cmd>`

User invoked <cmd> over SMS

| Param | Description |
|-------|-------------|
| `cmd` | Command name |
| `cmd_args` | User args |
| `from` | Sender |
| `chat` | Chat info |
| `msg_id` | Id of this SMS, to answer it with in_reply_to |

#### `on_voice`

Voice message received over SMS (max 60s)

| Param | Description |
|-------|-------------|
| `path` | Original audio file path |
| `wav_path` | Transcoded WAV path (null if failed) |
| `from_id` | Sender ID |
| `from_name` | Sender name |
| `chat_id` | Chat ID |
| `duration` | Duration (seconds) |
| `original_mime_type` | original audio MIME |
| `msg_id` | Id of this SMS, to answer it with in_reply_to |

#### `get_history_reply`

Sent SMS, latest last

Payload: `[{'time': 'ISO timestamp', 'type': 'text|photo', 'msg_source': 'Sender', 'msg_reason': 'Reason', 'backend': 'Where it was routed', 'sent': "False if the backend didn't send it (eg rate limited)", 'msg': 'Text or caption', 'path?': 'Photo'}]`

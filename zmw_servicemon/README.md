# ZmwServicemon

Monitors all other running z2m services, tracks their status (up/down), and monitors systemd journal for errors. Provides a dashboard view of system health.

![](README_screenshot.png)

This service will let you know the health of your ZMW services at a glance. It will

* Display the list of running services (or when a service was last seen, if it's not running).
* Let you read detailed logs of each service.
* Provide a quick link to each service.
* Display the systemd status of a service (a systemd service may be running, but not registered as a ZMW service. A ZMW service may also be running, but not registered to systemd).
* Display a list of errors: ZmwServicemon will tail the journal for each ZMW service, and will capture errors and warnings. These will be displayed in ZmwServicemon www. journald stores whatever a service prints to stdout/stderr as INFO, so services that can't log with real levels (eg docker compose stacks, which relay their containers' output) look error-free; list them in `recover_log_level` (config) to read the level from the text of each line instead (`ERROR ...`, `[WRN]`, `"level":"warn"`...).
* Remote units: other hosts can upload their journal here (`systemd-journal-upload` there, `systemd-journal-remote` here). List the units to monitor in `remote_units` (config), by hostname; their errors are captured like local ones, as service `hostname/unit`.
* Optional SMS integration: integrates with ZmwSms to send you an SMS when the system encounters an error (`msg_reason` `system error`). Errors from services listed in `telegram_ignore_services` (config) are still captured and displayed, but never sent over SMS; useful for noisy services.


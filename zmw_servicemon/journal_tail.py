"""Tail the systemd journal of a set of units, local and remote, and hand each new entry to a callback."""
import os
import signal
import subprocess
import threading
from datetime import datetime, timedelta

from systemd import id128, journal

from zzmw_lib.logs import build_logger

log = build_logger("JournalTail")

def _systemd_svc_exists(service_name):
    result = subprocess.run(['systemctl', 'list-unit-files', f'{service_name}.service'],
                            capture_output=True, text=True, check=False)
    return service_name in result.stdout

def entry_service_name(entry, machine_id):
    """Name of the unit that logged a journal entry: "foo" for this host's foo.service, "hostname/foo" for a remote
    host's (machine_id is this host's). systemd's own messages about a unit (from init.scope, with the unit in UNIT=)
    are named after that unit"""
    unit = entry.get('_SYSTEMD_UNIT', 'unknown')
    if unit == 'init.scope' and 'UNIT' in entry:
        unit = entry['UNIT']
    service = unit.replace('.service', '')
    entry_machine_id = entry.get('_MACHINE_ID')
    if entry_machine_id is not None and entry_machine_id != machine_id:
        service = f"{entry.get('_HOSTNAME', 'unknown')}/{service}"
    return service

class JournalTail:
    """Follows the journal of the units it's asked to monitor, calling on_entry(service, entry) for each new entry,
    with service named as entry_service_name does"""

    def __init__(self, on_entry, unit_events=(), replay_mins=0):
        """
        Args:
            unit_events: MESSAGE_IDs (uuid.UUID). If set, follow what systemd logs about the units with one of these
                         (eg "Scheduled restart job"), instead of what the units log themselves.
            replay_mins: Start this many minutes back, instead of at the end of the journal. Every restart of the tail
                         (eg after adding a unit) replays them again, so on_entry must ignore entries it already saw.
        """
        self._on_entry = on_entry
        self._unit_events = unit_events
        self._replay_mins = replay_mins
        self._journal_thread = None
        self._journal_stop_event = threading.Event()
        self._monitored_services = set()  # Services currently being monitored by journal thread
        self._journal_restart_timer = None  # Timer for delayed restart
        self._monitored_remote_services = {} # Units from other hosts
        self._machine_id = id128.get_machine()

    def monitor_unit(self, service_name):
        """
        Schedule adding a service to monitoring. If the service is already being monitored,
        this is a no-op. Otherwise, schedules a journal monitor restart after a delay.
        """
        if service_name is None:
            raise ValueError("Requested to monitor service with no systemd name (not a systemd service?)")

        if service_name in self._monitored_services:
            # Already monitoring
            return

        if not _systemd_svc_exists(service_name):
            log.error("Asked to monitor unit %s, but service doesn't exist. "
                      "Will add it to monitor list, but it probably won't work.", service_name)

        self._monitored_services.add(service_name)
        self._schedule_tail_restart(service_name)

    def monitor_remote_unit(self, hostname, service_name):
        """
        Schedule monitoring a remote unit. Its journal must be uploaded with systemd-journal-upload/systemd-journal-remote.
        Its entries will be coming from service "hostname/service_name".
        """
        service_name = service_name.removesuffix('.service')
        services = self._monitored_remote_services.setdefault(hostname, set())
        if service_name in services:
            return
        services.add(service_name)
        self._schedule_tail_restart(f"{hostname}/{service_name}")

    def _schedule_tail_restart(self, service_name):
        # Cancel any existing pending restart
        if self._journal_restart_timer is not None:
            self._journal_restart_timer.cancel()
            log.debug("Cancelled pending journal monitor restart, rescheduling...")

        restart_delay_secs = 3
        self._journal_restart_timer = threading.Timer(restart_delay_secs, self._restart_monitor)
        self._journal_restart_timer.daemon = True
        self._journal_restart_timer.start()
        log.info("Service %s up, journal monitor will restart in %d seconds...", service_name, restart_delay_secs)

    def _restart_monitor(self):
        # Stop existing thread if running
        if self._journal_thread and self._journal_thread.is_alive():
            log.info("Journal monitor is restarting...")
            self._journal_stop_event.set()
            self._journal_thread.join(timeout=5) # Timeout must be higher than wait time in journal loop
            if self._journal_thread.is_alive():
                log.critical("Journal monitor thread did not stop within timeout. Killing process to restart service.")
                os.kill(os.getpid(), signal.SIGTERM)
                return

        # Update the set of monitored services
        self._journal_stop_event.clear()
        self._journal_thread = threading.Thread(target=self._monitor_journal_loop, daemon=True)
        self._journal_thread.start()
        log.info("Started journal monitoring for %d services: %s",
                    len(self._monitored_services), ', '.join(self._monitored_services))
        for hostname, services in self._monitored_remote_services.items():
            log.info("Started journal monitoring for %s: %s", hostname, ', '.join(services))

    def stop(self):
        """
        Stop the journal monitor thread gracefully.
        """
        log.info("Stopping journal monitor...")

        if self._journal_restart_timer is not None:
            self._journal_restart_timer.cancel()
            self._journal_restart_timer = None

        if self._journal_thread and self._journal_thread.is_alive():
            self._journal_stop_event.set()
            self._journal_thread.join(timeout=5)
            if self._journal_thread.is_alive():
                log.warning("Journal monitor thread did not stop gracefully")


    def _monitor_journal_loop(self):
        """Main loop that follows the systemd journal of the monitored units"""
        try:
            if len(self._monitored_services) == 0 and len(self._monitored_remote_services) == 0:
                log.info("No service to monitor yet, journal monitor exiting")
                return

            try:
                # flags=0: every journal, including the ones systemd-journal-remote writes for other hosts. No
                # this_boot(): it would match this host's boot id only; seek_tail() below skips old entries anyway
                j = journal.Reader(flags=0)
                # No log_level() filter: INFO lines of recover_log_level services may really be errors (see
                # log_level.effective_priority), so on_entry filters
            except (OSError, RuntimeError):
                log.error(
                    "Failed to initialize journal reader. Check permissions and systemd-journal installation.",
                    exc_info=True
                )
                return

            # Add filters for each service: per host, its machine AND one of its units; hosts OR. For unit_events,
            # the unit is the one systemd (init.scope) logs about, in UNIT=
            hosts = [(None, self._monitored_services)] + list(self._monitored_remote_services.items())
            first_group = True
            for hostname, services in hosts:
                if not services:
                    continue
                if not first_group:
                    j.add_disjunction()
                first_group = False
                if hostname is None:
                    j.this_machine()
                else:
                    j.add_match(_HOSTNAME=hostname)
                if self._unit_events:
                    j.add_match(_SYSTEMD_UNIT='init.scope')
                    for msg_id in self._unit_events:
                        j.add_match(MESSAGE_ID=msg_id.hex)
                for service_name in services:
                    if self._unit_events:
                        j.add_match(UNIT=f"{service_name}.service")
                    else:
                        j.add_match(_SYSTEMD_UNIT=f"{service_name}.service")
                    log.info("Monitoring journal for %s", service_name if hostname is None
                                                           else f"{hostname}/{service_name}")

            if self._replay_mins:
                j.seek_realtime(datetime.now() - timedelta(minutes=self._replay_mins))
                # Already in the journal: wait() below only wakes up for new entries
                for entry in j:
                    self._on_entry(entry_service_name(entry, self._machine_id), entry)
            else:
                j.seek_tail()
                j.get_previous()  # Skip to end, only monitor new entries

            log.info("Now monitoring Journal")
            # Use wait() with timeout to allow checking stop event
            while not self._journal_stop_event.is_set():
                if j.wait(4):  # Wait up to 4 seconds for new entries
                    for entry in j:
                        self._on_entry(entry_service_name(entry, self._machine_id), entry)

            log.info("Journal monitor stopped")
        except BaseException: # pylint: disable=broad-exception-caught
            # This may be a bug (eg journal package changed interface?) so we odn't want to restart
            # the thread (or the service) here, as it may lead to a crash loop
            log.critical("Journal monitoring thread crashed, won't restart", exc_info=True)

"""Service monitoring and status tracking."""

import pathlib
import os
import json
import subprocess
import urllib.error
import threading
from collections import deque
from datetime import datetime, timedelta

from ansi2html import Ansi2HTMLConverter
from flask import abort, request

from zzmw_lib.zmw_mqtt_mon import ZmwMqttServiceMonitor
from zzmw_lib.service_runner import service_runner
from zzmw_lib.logs import build_logger

import beszel
from error_log import ErrorLog
from journal_tail import JournalTail
from log_level import LogLevels
from restart_loop_detector import RestartLoopDetector
from systemd_runs import get_last_runs

log = build_logger("ZmwServicemon")


def _timer_status(name, last_run):
    """ A timer is healthy if its last run succeeded or is still running; unknown if the journal has no run """
    return {
        'name': name,
        'timer': True,
        'last_run': last_run,
        'running': None if last_run is None else last_run['result'] in ('success', 'running'),
        'status': 'timer',
    }


class ZmwServicemon(ZmwMqttServiceMonitor):
    """ Monitor other z2m2w services running on this host """

    def __init__(self, cfg, www, sched):
        # Errors in the journal of monitored services (own service's are kept, not reported, to prevent error loops)
        self._error_log = ErrorLog(
            max_errors=cfg['error_history_len'],
            rate_limit_window_mins=cfg['rate_limit_window_mins'],
            on_error_logged=self._on_service_logged_err,
            own_service_name="zmw_servicemon",
            log_levels=LogLevels(cfg.get('recover_log_level', [])),
        )
        self._journal_tail = JournalTail(on_entry=self._error_log.handle)
        # Units that systemd keeps restarting. Apart from the error log: a loop's errors can get it rate limited
        self._restart_loops = RestartLoopDetector(restarts=cfg['restart_loop']['restarts'],
                                                  window_mins=cfg['restart_loop']['window_mins'],
                                                  on_loop=self._on_restart_loop)

        # Store list of systemd services to monitor from config. A unit listed as foo.timer is monitored as
        # foo.service, and shown with its last run instead of its state
        self._systemd_services = [svc.removesuffix('.timer') for svc in cfg.get('systemd_services', [])]
        self._timers = {svc.removesuffix('.timer') for svc in cfg.get('systemd_services', []) if svc.endswith('.timer')}

        # Services whose errors are still captured and shown in www, but never sent over SMS
        self._telegram_ignore_services = {
            svc.removesuffix('.service') for svc in cfg.get('telegram_ignore_services', [])}

        # Track recently sent error messages for deduplication (message_key, timestamp)
        self._recent_messages = deque(maxlen=100)

        # Batch error messages with a 5-second delay
        self._pending_errors = []
        self._error_timer = None
        self._error_lock = threading.Lock()

        # Add configured systemd services to journal monitor
        for service_name in self._systemd_services:
            log.info("Adding configured systemd service '%s' to journal monitor", service_name)
            self._journal_tail.monitor_unit(service_name)
            self._restart_loops.monitor_unit(service_name)

        # Units of other hosts, whose journals are uploaded here with systemd-journal-remote
        self._remote_units = {hostname: [unit.removesuffix('.timer') for unit in units]
                              for hostname, units in cfg.get('remote_units', {}).items()}
        self._timers |= {f"{hostname}/{unit.removesuffix('.timer')}"
                         for hostname, units in cfg.get('remote_units', {}).items()
                         for unit in units if unit.endswith('.timer')}
        for hostname, service_names in self._remote_units.items():
            for service_name in service_names:
                log.info("Adding remote unit '%s/%s' to journal monitor", hostname, service_name)
                self._journal_tail.monitor_remote_unit(hostname, service_name)
                self._restart_loops.monitor_remote_unit(hostname, service_name)

        # Beszel hub, for the hardware of the machines it monitors (None to disable)
        self._beszel_url = cfg['beszel_url']

        super().__init__(cfg, sched)

        www.register_www_dir(os.path.join(pathlib.Path(__file__).parent.resolve(), 'www'))
        www.serve_url('/ls', lambda: json.dumps(dict(sorted(self.get_known_services().items())), default=str))
        www.serve_url('/system_uptime', self.system_uptime)
        www.serve_url('/systemd_status', self.systemd_status)
        www.serve_url('/systemd_services_status', self.systemd_services_status)
        www.serve_url('/systemd_logs', self.systemd_logs)
        www.serve_url('/homelab', self.homelab)
        www.serve_url('/recent_errors', lambda: json.dumps(self._error_log.get_recent(), default=str))
        www.serve_url('/recent_errors_clear', self._error_log.clear)
        def _log_error():
            log.error("Hola!")
            try:
                raise ValueError(42)
            except ValueError:
                log.error("Exception", exc_info=True)
            return ""
        www.serve_url('/recent_errors_test_new', _log_error)

    def _is_stale(self, last_seen):
        """Check if a service is stale (not seen in the last 5 minutes)."""
        if not last_seen:
            return True
        try:
            # last_seen format: "YYYY-MM-DD HH:mm:ss.microsec"
            last = datetime.fromisoformat(str(last_seen).replace(" ", "T"))
            diff_minutes = (datetime.now() - last).total_seconds() / 60
            return diff_minutes > 5
        except (ValueError, TypeError):
            return True

    def get_service_alerts(self):
        alerts = []
        for svc_name, svc_meta in self.get_known_services().items():
            if self._is_stale(svc_meta.get('last_seen')):
                alerts.append(f"{svc_name} seems down")
        return alerts + self._restart_loops.alerts()

    def system_uptime(self):
        return subprocess.run("uptime", stdout=subprocess.PIPE, text=True, check=True).stdout

    def systemd_status(self):
        """Execute services_status.sh script and return HTML-formatted systemd status."""
        status_script = pathlib.Path(__file__).parent.resolve() / 'services_status.sh'
        if not status_script.is_file():
            return abort(500, description=f"Can't find status script at {status_script}")
        syslogcmd = subprocess.run(['bash', str(status_script)], stdout=subprocess.PIPE, text=True, check=True)
        conv = Ansi2HTMLConverter(inline=True, scheme='ansi2html')
        return conv.convert(syslogcmd.stdout, full=False)

    def systemd_services_status(self):
        """Get status of configured systemd services. Timers get their last run from the journal instead."""
        timer_units = [(None, svc) for svc in self._systemd_services if svc in self._timers]
        timer_units += [(hostname, svc) for hostname, svcs in self._remote_units.items() for svc in svcs
                        if f"{hostname}/{svc}" in self._timers]
        last_runs = get_last_runs(timer_units) if timer_units else {}

        services = []
        for service_name in self._systemd_services:
            if service_name in self._timers:
                services.append(_timer_status(service_name, last_runs[(None, service_name)]))
                continue
            result = subprocess.run(
                ['systemctl', 'is-active', f'{service_name}.service'],
                capture_output=True, text=True, check=False
            )
            is_running = result.stdout.strip() == 'active'
            services.append({
                'name': service_name,
                'running': is_running,
                'status': result.stdout.strip()
            })
        # We can't systemctl other hosts: list remote units without a state (except timers), after the local ones
        for hostname, service_names in self._remote_units.items():
            for service_name in service_names:
                name = f"{hostname}/{service_name}"
                if name in self._timers:
                    srv = _timer_status(name, last_runs[(hostname, service_name)])
                else:
                    srv = {'name': name, 'running': None, 'status': 'remote'}
                services.append({**srv, 'remote': True, 'host': hostname})
        return json.dumps(services)

    def homelab(self):
        """Machines Beszel monitors, with their stats and failed units."""
        if self._beszel_url is None:
            return json.dumps({'systems': []})
        try:
            return json.dumps({'hub_url': self._beszel_url, 'systems': beszel.get_systems(self._beszel_url)})
        except (urllib.error.URLError, OSError, ValueError, KeyError) as ex:
            log.warning("Can't read Beszel hub at %s: %s", self._beszel_url, ex)
            return json.dumps({'error': f"Can't read Beszel hub at {self._beszel_url}: {ex}"})

    def systemd_logs(self):
        """Get journalctl logs for a specific service."""
        service_name = request.args.get('service')
        if not service_name:
            return abort(400, description="Missing 'service' parameter")

        # Validate service name is in our monitored list for security
        remote_units = {f"{hostname}/{unit}": (hostname, unit)
                        for hostname, units in self._remote_units.items() for unit in units}
        if service_name in self._systemd_services:
            journal_filter = ['-u', f'{service_name}.service']
        elif service_name in remote_units:
            # Remote units are in the journals systemd-journal-remote writes here: -m merges them in
            hostname, unit = remote_units[service_name]
            journal_filter = ['-m', f'_HOSTNAME={hostname}', '-u', f'{unit}.service']
        else:
            return abort(403, description=f"Service '{service_name}' is not in the monitored list")

        num_lines = request.args.get('n', '200')

        result = subprocess.run(
            ['journalctl', *journal_filter, '-n', num_lines, '--no-pager', '-r'],
            capture_output=True, text=True, check=False
        )
        conv = Ansi2HTMLConverter(inline=True, scheme='ansi2html')
        log_content = conv.convert(result.stdout, full=False)
        return f'''<!DOCTYPE html>
<html>
<head>
    <title>Logs: {service_name}</title>
    <link rel="stylesheet" href="/zmw.css">
</head>
<body>
    <h1>{service_name} logs</h1>
    <pre>{log_content}</pre>
</body>
</html>'''

    def on_new_svc_discovered(self, svc_name, svc_meta):
        """ Called by ZmwMqttServiceMonitor when a new service is discovered. Not guaranteed that service is alive. """
        journal_name = svc_meta.get('systemd_name', svc_name)
        log.info("New service '%s' with journal '%s' discovered", svc_name, journal_name)
        self._journal_tail.monitor_unit(journal_name)
        self._restart_loops.monitor_unit(journal_name)

    def _on_service_logged_err(self, err):
        if err.get('service') in self._telegram_ignore_services:
            return

        msg_key = (err.get('service'), err.get('message'))
        now = datetime.now()

        # Check if this message was sent in the last 7 days
        cutoff = now - timedelta(days=7)
        for i, (sent_key, sent_time) in enumerate(self._recent_messages):
            if sent_key == msg_key and sent_time > cutoff:
                # Message is a duplicate within the last 7 days
                # Refresh timestamp so it will be ignored for another 7 days
                del self._recent_messages[i]
                self._recent_messages.append((msg_key, now))
                return

        self._recent_messages.append((msg_key, now))
        msg = f"{err.get('service')} {err.get('priority_name')}: {err.get('message')}"

        # Batch errors with a 5-second delay, resetting timer on each new error
        with self._error_lock:
            self._pending_errors.append(msg)
            if self._error_timer is not None:
                self._error_timer.cancel()
            self._error_timer = threading.Timer(5.0, self._flush_pending_errors)
            self._error_timer.start()

    def _on_restart_loop(self, service, msg):
        # Our own errors don't go to the error log's SMS (nor would we want its rate limiting and dedupe): send it
        log.error(msg)
        if service not in self._telegram_ignore_services:
            self._send_text(msg, 'restart loop')

    def _flush_pending_errors(self):
        """Send all pending error messages combined with newlines."""
        with self._error_lock:
            if not self._pending_errors:
                return
            combined_msg = '\n'.join(self._pending_errors)
            self._pending_errors = []
            self._error_timer = None
        self._send_text(combined_msg, 'system error')

    def _send_text(self, msg, reason):
        # Bypass service discovery. Because we monitor other services, we don't keep a map of service=>mqtt_topics.
        # I should fix this, but for now this hack will do.
        self.broadcast("zmw_sms/send_text", {'msg': msg, 'msg_source': 'zmw_servicemon', 'msg_reason': reason})

    def stop(self):
        """Stop the service and journal monitor"""
        with self._error_lock:
            if self._error_timer is not None:
                self._error_timer.cancel()
                self._error_timer = None
        self._journal_tail.stop()
        self._restart_loops.stop()
        self._error_log.stop()
        super().stop()

service_runner(ZmwServicemon)

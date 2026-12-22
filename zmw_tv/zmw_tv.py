"""MQTT service to control LG webOS TVs."""
import os
import pathlib
import threading
from datetime import datetime

from zzmw_lib.service_runner import service_runner
from zzmw_lib.zmw_mqtt_service import ZmwMqttService
from zzmw_lib.logs import build_logger

from tv import Tv

log = build_logger("ZmwTv")

# How often to check whether each TV is on
POWER_CHECK_SECS = 10

class ZmwTv(ZmwMqttService):
    """ Service to control LG WebOS TVs, each known by an alias """

    def __init__(self, cfg, www, sched):
        super().__init__(cfg, svc_topic="zmw_tv", scheduler=sched)
        self._tvs = {}
        for tv_cfg in cfg['tvs']:
            alias = tv_cfg['alias']
            if alias in self._tvs:
                raise ValueError(f"Duplicate TV alias '{alias}' in config")
            self._tvs[alias] = Tv(alias, tv_cfg['mac'], tv_cfg.get('app_shortcuts'))

        # Keep each TV's power state current, for the UI. First check right away, so the UI knows soon after startup
        for tv in self._tvs.values():
            sched.add_job(tv.check_power, 'interval', seconds=POWER_CHECK_SECS, next_run_time=datetime.now())

        www_path = os.path.join(pathlib.Path(__file__).parent.resolve(), 'www')
        self._public_url_base = www.register_www_dir(www_path)
        www.serve_url('/ls_tvs', lambda: list(self._tvs))
        www.serve_url('/state', lambda: {alias: tv.get_state() for alias, tv in self._tvs.items()})
        www.serve_url('/enroll/<alias>', lambda alias: self._www_cmd(alias, self.enroll), methods=['PUT'])
        www.serve_url('/power_on/<alias>', lambda alias: self._www_cmd(alias, self.power_on), methods=['PUT'])
        www.serve_url('/power_off/<alias>', lambda alias: self._www_cmd(alias, self.power_off), methods=['PUT'])
        # Blocks until the input is switched, which can take a while if the TV needs to be powered on first
        www.serve_url('/select_input/<alias>/<input_name>',
                      lambda alias, input_name: self._www_cmd(alias, self.select_input, input_name),
                      methods=['PUT'])
        # Same as select_input: blocks while the TV is powered on, if it's off
        www.serve_url('/launch_app/<alias>/<package>',
                      lambda alias, package: self._www_cmd(alias, self.launch_app, package),
                      methods=['PUT'])

    def get_runtime_state(self):
        return {'tvs': list(self._tvs)}

    def _www_cmd(self, alias, cmd, *args):
        """Run a UI command on TV `alias`. Replies with the TV's state plus the command's error (None on success), so
        eg a deauth shows right away."""
        if alias not in self._tvs:
            return {'error': f"Unknown TV '{alias}'"}, 404
        error = cmd(alias, *args, source="web UI")
        return {**self._tvs[alias].get_state(), "error": error}

    def enroll(self, alias, source):
        """Pair with the TV, in the background. Poll the TV's state for the result."""
        log.info("Pairing with TV %s, requested via %s", alias, source)
        self._tvs[alias].enroll()

    def power_on(self, alias, source):
        """Power on the TV. Fire and forget: there's no confirmation the TV woke up."""
        log.info("Powering on TV %s, requested via %s", alias, source)
        self._tvs[alias].power_on()

    def power_off(self, alias, source):
        """Power off the TV. Returns None on success, else an error message."""
        log.info("Powering off TV %s, requested via %s", alias, source)
        return self._tvs[alias].power_off()

    def select_input(self, alias, input_name, source):
        """Switch the TV input, powering it on first if it's off. Returns None on success, else an error message."""
        log.info("Selecting TV %s input %s, requested via %s", alias, input_name, source)
        return self._tvs[alias].select_input(input_name)

    def launch_app(self, alias, package, source):
        """Launch an app in the TV, powering it on first if it's off. Returns None on success, else an error message."""
        log.info("Launching app %s in TV %s, requested via %s", package, alias, source)
        return self._tvs[alias].launch_app(package)

    def ls_apps(self, alias, source):
        """Log the apps installed in the TV, with the ids to launch them. For setup and debugging: there's no reply."""
        log.info("Listing TV %s apps, requested via %s", alias, source)
        apps, error = self._tvs[alias].list_apps()
        if error is not None:
            return
        lines = [f"  {app['id']}: {app['title']}" for app in sorted(apps, key=lambda a: str(a['title']).lower())]
        log.info("TV %s has %d apps (id: title):\n%s", alias, len(apps), "\n".join(lines))

    def _run_bg(self, fn, *args, **kwargs):
        """Run fn in a background thread, to keep slow TV requests off the MQTT thread. Errors are logged by fn."""
        threading.Thread(target=fn, args=args, kwargs=kwargs, daemon=True).start()

    def _mqtt_tv_alias(self, subtopic, payload):
        """The alias of the TV an MQTT command is for, or None (logged) if it's missing or unknown."""
        alias = payload.get('tv') if isinstance(payload, dict) else None
        if alias not in self._tvs:
            log.warn("%s: missing or unknown 'tv' in payload '%s', known TVs: %s", subtopic, payload, list(self._tvs))
            return None
        return alias

    def on_service_received_message(self, subtopic, payload):
        """Handle incoming service messages."""
        # Commands have no reply: errors are only logged
        match subtopic:
            case "power_on":
                alias = self._mqtt_tv_alias(subtopic, payload)
                if alias is not None:
                    self.power_on(alias, source="MQTT")
            case "power_off":
                alias = self._mqtt_tv_alias(subtopic, payload)
                if alias is not None:
                    self._run_bg(self.power_off, alias, source="MQTT")
            case "select_input":
                alias = self._mqtt_tv_alias(subtopic, payload)
                if alias is None:
                    return
                if 'input' not in payload:
                    log.warn("select_input: missing 'input' in payload: '%s'", payload)
                    return
                self._run_bg(self.select_input, alias, payload['input'], source="MQTT")
            case "ls_apps":
                alias = self._mqtt_tv_alias(subtopic, payload)
                if alias is not None:
                    self._run_bg(self.ls_apps, alias, source="MQTT")
            case _:
                # Ignore unknown subtopics
                pass

    def on_dep_published_message(self, svc_name, subtopic, payload):
        """Handle messages from dependencies (unexpected)."""
        log.error("Unexpected dep %s message %s %s", svc_name, subtopic, payload)


service_runner(ZmwTv)

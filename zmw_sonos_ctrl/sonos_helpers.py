from zzmw_lib.logs import build_logger

from concurrent.futures import ThreadPoolExecutor, wait
from soco.plugins.sharelink import ShareLinkPlugin
import errno
import os
import socket
import soco
import threading
import time
import traceback
import requests

log = build_logger("ZmwSonosHelpers")

# Set timeout for all SoCo HTTP requests to speakers (default is None/no timeout)
soco.config.REQUEST_TIMEOUT = 5
SOCO_DISCOVER_TIMEOUT = 3
# get_all_sonos_state() serves its cache for this long, then refreshes it in the background while still serving the
# old copy. Past SONOS_STATE_MAX_STALE_SECS the cache is too old to show, and callers wait for a fresh read.
SONOS_STATE_CACHE_TTL_SECS = 30
SONOS_STATE_MAX_STALE_SECS = 10 * 60

# How long a speaker stays in the alert list after it last failed to answer
SPEAKER_UNREACHABLE_ALERT_SECS = 60

# How long to wait for a batch of speakers to answer a query before giving up on the stragglers
SPEAKER_QUERY_TIMEOUT_SECS = 5

# Alert key for a network-wide discovery failure. Empty so it sorts above any speaker name.
_DISCOVERY_ALERT_KEY = ''

_sonos_state_cache = None
_sonos_state_cache_time = 0
# Guards the two above. _sonos_state_refresh is held while a refresh is in progress, so only one runs at a time.
_sonos_state_lock = threading.Lock()
_sonos_state_refresh = threading.Lock()

# alert key -> (last_failure_timestamp, message). Written from the discovery thread pools.
_recent_alerts = {}
_recent_alerts_lock = threading.Lock()

# A speaker that is off, unplugged or moved to a different IP by DHCP shows up as one of these. There is nothing
# this service can do about it, so they get a one line warning instead of a full urllib3/requests/soco stacktrace.
_UNREACHABLE_ERRNOS = {errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ECONNREFUSED, errno.ETIMEDOUT,
                       errno.EHOSTDOWN, errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE}

def _is_speaker_unreachable(ex):
    """True if ex (or anything it was raised from) is a timeout or a dead-host network error."""
    seen = set()
    while ex is not None and id(ex) not in seen:
        seen.add(id(ex))
        if isinstance(ex, (requests.exceptions.ConnectionError, requests.exceptions.Timeout, socket.timeout)):
            return True
        if isinstance(ex, OSError) and ex.errno in _UNREACHABLE_ERRNOS:
            return True
        ex = ex.__cause__ or ex.__context__
    return False

def _root_cause(ex):
    """Innermost exception in the chain: the one that says what actually went wrong."""
    seen = set()
    while ex.__cause__ is not None or ex.__context__ is not None:
        if id(ex) in seen:
            break
        seen.add(id(ex))
        ex = ex.__cause__ or ex.__context__
    return ex

def _app_stack(ex):
    """Only the traceback frames from this service, dropping the library ones."""
    app_dir = os.path.dirname(os.path.abspath(__file__))
    frames = [f for f in traceback.extract_tb(ex.__traceback__) if os.path.dirname(os.path.abspath(f.filename)) == app_dir]
    if not frames:
        return ''
    return ' at ' + ', '.join(f'{os.path.basename(f.filename)}:{f.lineno} in {f.name}()' for f in frames)

def _note_alert(key, message):
    with _recent_alerts_lock:
        _recent_alerts[key] = (time.time(), message)

def _note_speaker_unreachable(speaker_name, reason):
    _note_alert(speaker_name, f"Speaker {speaker_name} is unreachable ({reason})")

def get_unreachable_speaker_alerts():
    """Alerts for speakers that failed to answer within the last SPEAKER_UNREACHABLE_ALERT_SECS."""
    alerts = []
    now = time.time()
    with _recent_alerts_lock:
        for key in [k for k, (at, _) in _recent_alerts.items() if now - at >= SPEAKER_UNREACHABLE_ALERT_SECS]:
            del _recent_alerts[key]
        for _, (failed_at, message) in sorted(_recent_alerts.items()):
            alerts.append(f"{message}, last failed {int(now - failed_at)} seconds ago")
    return alerts

def log_speaker_query_failure(action, speaker_name, ex):
    """Log a failed speaker query or command. `action` is a verb phrase, eg 'get volume'.

    Unreachable speakers are expected (a speaker may be off or gone from the LAN), so they get a one line
    warning with our own frames only, and raise a service alert. Anything else keeps the full stacktrace.
    """
    if not _is_speaker_unreachable(ex):
        log.warning("Failed to %s for %s", action, speaker_name, exc_info=True)
        return

    cause = _root_cause(ex)
    reason = f'{type(cause).__name__}: {cause}'
    _note_speaker_unreachable(speaker_name, reason)
    log.warning("Failed to %s for %s, speaker unreachable: %s%s", action, speaker_name, reason, _app_stack(ex))

def _discover_speakers():
    """soco.discover(), but returns [] instead of throwing (or None) when the Sonos network is unreachable."""
    try:
        return list(soco.discover(timeout=SOCO_DISCOVER_TIMEOUT) or [])
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        if _is_speaker_unreachable(ex):
            cause = _root_cause(ex)
            _note_alert(_DISCOVERY_ALERT_KEY, 'Sonos network unreachable, no speakers can be discovered')
            log.warning("Failed to discover Sonos speakers, network unreachable: %s: %s%s",
                        type(cause).__name__, cause, _app_stack(ex))
        else:
            log.warning("Failed to get Sonos network data, can't discover speakers", exc_info=True)
        return []

def _shutdown_without_waiting(executor):
    """Shut an executor down without joining workers that are still running.

    `with ThreadPoolExecutor(...)` calls shutdown(wait=True) on exit, which blocks until every worker
    returns - so a wait(timeout=...) above it bounds nothing at all when a speaker accepts the connection
    and then goes silent. Every speaker call is capped by soco.config.REQUEST_TIMEOUT, so an abandoned
    worker cleans itself up shortly after we stop caring about it.
    """
    executor.shutdown(wait=False, cancel_futures=True)

def query_speakers_parallel(spks, query_fn, action, timeout_secs=SPEAKER_QUERY_TIMEOUT_SECS):
    """Run query_fn(spk) against every speaker in parallel, giving up after timeout_secs.

    Returns [(spk, result)] for the speakers that answered. A speaker that throws or never answers is
    logged and alerted, but never blocks the caller past timeout_secs: these run behind www endpoints
    whose callers time out, so one dead speaker must not hold up the rest.
    """
    if not spks:
        return []

    results = []
    executor = ThreadPoolExecutor(max_workers=len(spks))
    try:
        futures = {executor.submit(query_fn, spk): spk for spk in spks}
        done, not_done = wait(futures, timeout=timeout_secs)

        for future in not_done:
            future.cancel()
            spk = futures[future]
            _note_speaker_unreachable(spk.ip_address, f'no reply in {timeout_secs}s')
            log.warning("Timed out trying to %s for speaker %s", action, spk.ip_address)

        for future in done:
            spk = futures[future]
            try:
                results.append((spk, future.result()))
            except Exception as ex:
                # ip_address is a local attribute, so it is safe to read from a speaker that just failed
                log_speaker_query_failure(action, spk.ip_address, ex)
    finally:
        _shutdown_without_waiting(executor)
    return results

def ls_speakers():
    """Discover all Sonos speakers on the network.

    Never throws: speakers that don't answer in time are left out of the result and alerted on.
    """
    named = query_speakers_parallel(_discover_speakers(), lambda spk: spk.player_name, 'get player name')
    return {name: spk for spk, name in named}

def ls_speaker_filter(names):
    """Get SoCo speaker objects by their names."""
    all_speakers = ls_speakers()

    found = {}
    missing = []
    for name in names:
        if name in all_speakers:
            found[name] = all_speakers[name]
        else:
            missing.append(name)
    return found, missing

def get_all_sonos_playing_uris():
    """ Return all of the URIs being played by all Sonos devices in the network.

    Never throws: speakers that don't answer in time are left out of the result and alerted on.
    """
    def _name_and_uri(spk):
        return spk.player_name, spk.get_current_track_info()['uri']

    found = query_speakers_parallel(_discover_speakers(), _name_and_uri, 'get playing URI')
    return {name: uri for _, (name, uri) in found}

def _get_speaker_groups_zones(spk, speaker_name, ip_to_name):
    """Fetch groups and zones for a speaker.

    Returns (groups_list, zones_list). Runs with its own timeout so it doesn't
    block speaker data collection. Uses ip_to_name lookup to avoid network calls
    for player names.
    """
    speaker_groups = []
    speaker_zones = []
    try:
        for grp in spk.all_groups:
            if grp.coordinator is None:
                continue
            coord_ip = grp.coordinator.ip_address
            coord_name = ip_to_name.get(coord_ip)
            if coord_name is None:
                log.info("Speaker %s has coordinator %s, but this speaker doesn't exist.", speaker_name, coord_ip)
                continue
            members = []
            for m in grp.members:
                member_ip = m.ip_address
                member_name = ip_to_name.get(member_ip)
                if member_name is None:
                    log.info("Speaker %s says %s is in its group, but this speaker doesn't exist.", speaker_name, member_ip)
                    continue
                members.append(member_name)
            speaker_groups.append((coord_name, sorted(members)))
        for zone in spk.all_zones:
            zone_ip = zone.ip_address
            zone_name = ip_to_name.get(zone_ip)
            if zone_name is None:
                log.info("Speaker %s knows zone %s but no speaker is associated with it.", speaker_name, zone_ip)
                continue
            speaker_zones.append(zone_name)
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        log_speaker_query_failure('get groups or zones', speaker_name, ex)

    return speaker_groups, speaker_zones


def _get_single_speaker_state(spk):
    """Fetch basic state for a single speaker with timeout/exception handling.

    Returns (spk, speaker_data) or (spk, None) on failure.
    Operations that query the device (network calls) can timeout, so each is wrapped
    in exception handling.
    """
    speaker_data = {}
    speaker_data['ip_address'] = spk.ip_address

    # Get player name first - needed for logging and as the key
    try:
        speaker_data['name'] = spk.player_name
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        log_speaker_query_failure('get player name', speaker_data['ip_address'], ex)
        return spk, None

    log.info("Discovered '%s'", speaker_data['name'])

    # get_current_track_info() - queries device
    # Also derive is_playing_line_in/radio/tv from URI to avoid 3 extra network calls
    try:
        track_info = spk.get_current_track_info()
        uri = track_info.get('uri') or ''
        speaker_data['uri'] = uri
        speaker_data['is_playing_line_in'] = uri.startswith('x-rincon-stream:')
        speaker_data['is_playing_radio'] = uri.startswith((
            'x-sonosapi-stream:', 'x-sonosapi-radio:', 'x-rincon-mp3radio:', 'hls-radio:'
        ))
        speaker_data['is_playing_tv'] = uri.startswith('x-sonos-htastream:')
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        speaker_data['uri'] = None
        speaker_data['is_playing_line_in'] = None
        speaker_data['is_playing_radio'] = None
        speaker_data['is_playing_tv'] = None
        log_speaker_query_failure('get track info', speaker_data['name'], ex)

    # get_current_transport_info() - queries device
    try:
        speaker_data['transport_state'] = spk.get_current_transport_info().get('current_transport_state')
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        speaker_data['transport_state'] = None
        log_speaker_query_failure('get transport info', speaker_data['name'], ex)

    # get_current_media_info() - queries device
    try:
        speaker_data['current_media_info'] = spk.get_current_media_info()
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        speaker_data['current_media_info'] = {}
        log_speaker_query_failure('get media info', speaker_data['name'], ex)

    # volume property - queries device
    try:
        speaker_data['volume'] = spk.volume
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        speaker_data['volume'] = None
        log_speaker_query_failure('get volume', speaker_data['name'], ex)

    # is_coordinator property - queries device
    try:
        speaker_data['is_coordinator'] = spk.is_coordinator
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        speaker_data['is_coordinator'] = None
        log_speaker_query_failure('get coordinator status', speaker_data['name'], ex)

    # get_speaker_info() - queries device
    try:
        # Unlike every other call here, get_speaker_info() is a plain HTTP GET rather than a UPnP/SOAP
        # call, so soco.config.REQUEST_TIMEOUT does not apply and its own default is "block forever".
        speaker_data['speaker_info'] = spk.get_speaker_info(timeout=soco.config.REQUEST_TIMEOUT)
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        speaker_data['speaker_info'] = {}
        log_speaker_query_failure('get speaker info', speaker_data['name'], ex)

    return spk, speaker_data


def _read_sonos_state(speaker_timeout_secs, groups_zones_timeout_secs):
    """Query every speaker for its state. Slow (see get_all_sonos_state): only call it through the cache."""
    speakers = []
    speakers_by_name = {}
    groups = {}
    zones = set()
    log.info("Discovering all Sonos speakers...")

    discovered = _discover_speakers()
    if not discovered:
        # This empty result is cached too: without that, every request pays the full discovery timeout for as
        # long as the Sonos network is down, which is the case the cache is most needed for.
        return {'speakers': [], 'groups': {}, 'zones': []}

    executor = ThreadPoolExecutor(max_workers=len(discovered))
    try:
        futures = {executor.submit(_get_single_speaker_state, spk): spk for spk in discovered}
        log.info("Discovering speakers details...")
        done, not_done = wait(futures, timeout=speaker_timeout_secs)
        log.info("Discovered %s speakers, %s failed", len(done), len(not_done))

        for future in not_done:
            future.cancel()
            spk = futures[future]
            _note_speaker_unreachable(spk.ip_address, f'no reply in {speaker_timeout_secs}s')
            log.warning("Timed out waiting for speaker state: %s", spk.ip_address)

        for future in done:
            try:
                spk, speaker_data = future.result()
                if speaker_data is None:
                    continue
                speakers.append(speaker_data)
                speakers_by_name[speaker_data['name']] = spk
            except Exception:
                log.warning("Exception getting speaker state", exc_info=True)
    finally:
        _shutdown_without_waiting(executor)

    if not speakers_by_name:
        # This empty result is cached too: without that, every request pays the full discovery timeout for as
        # long as the Sonos network is down, which is the case the cache is most needed for.
        return {'speakers': [], 'groups': {}, 'zones': []}

    log.info("Discovering Sonos zones and groups...")

    # Phase 2: Fetch groups/zones in parallel (this will query devices that are part of the group, so even if fetching
    # info for a speaker worked, fetching its coord/group status may fail)
    ip_to_name = {s['ip_address']: s['name'] for s in speakers}
    executor = ThreadPoolExecutor(max_workers=len(speakers_by_name))
    try:
        futures = {
            executor.submit(_get_speaker_groups_zones, spk, name, ip_to_name): name
            for name, spk in speakers_by_name.items()
        }
        done, not_done = wait(futures, timeout=groups_zones_timeout_secs)

        for future in not_done:
            future.cancel()
            name = futures[future]
            _note_speaker_unreachable(name, f'no groups/zones reply in {groups_zones_timeout_secs}s')
            log.warning("Timed out fetching groups/zones for %s", name)

        for future in done:
            try:
                speaker_groups, speaker_zones = future.result()
                for coord_name, members in speaker_groups:
                    groups[coord_name] = members
                for zone_name in speaker_zones:
                    zones.add(zone_name)
            except Exception:
                log.warning("Exception getting groups/zones", exc_info=True)
    finally:
        _shutdown_without_waiting(executor)

    return {
        'speakers': sorted(speakers, key=lambda s: s['name']),
        'groups': dict(sorted(groups.items())),
        'zones': sorted(zones),
    }


def _cached_sonos_state():
    """(state, age_secs) of the cache, or (None, None) if there is none."""
    with _sonos_state_lock:
        if _sonos_state_cache is None:
            return None, None
        return _sonos_state_cache, time.time() - _sonos_state_cache_time


def _refresh_sonos_state(speaker_timeout_secs, groups_zones_timeout_secs):
    """Read the state into the cache. If another refresh is already running, wait for it and use its result."""
    if not _sonos_state_refresh.acquire(blocking=False):
        with _sonos_state_refresh:
            pass
        return _cached_sonos_state()[0]

    try:
        state = _read_sonos_state(speaker_timeout_secs, groups_zones_timeout_secs)
        global _sonos_state_cache, _sonos_state_cache_time
        with _sonos_state_lock:
            _sonos_state_cache = state
            _sonos_state_cache_time = time.time()
        return state
    finally:
        _sonos_state_refresh.release()


def get_all_sonos_state(speaker_timeout_secs=5, groups_zones_timeout_secs=5):
    """Discover all Sonos speakers and return their state.

    Queries all speakers in parallel in two phases:
    1. Fetch basic speaker state (with speaker_timeout_secs timeout)
    2. Fetch groups/zones (with groups_zones_timeout_secs timeout)

    If groups/zones fetching fails or times out, speakers are still returned.

    On a LAN a speaker that hasn't answered in 5 seconds is dead, so both phases give up at that point.
    Worst case is SOCO_DISCOVER_TIMEOUT (3) + one REQUEST_TIMEOUT (5, because soco.discover() returns
    zone.all_zones, ie it makes a SOAP call to the first responder after its own timeout window elapses)
    + both phase timeouts (5 + 5) = 18s. That is over the 15s timeout callers like the dashboard use when
    proxying /get_runtime_state, so the phase timeouts must not grow, and callers rely on the cache below to
    keep the common case fast.

    The cache is stale-while-revalidate: up to SONOS_STATE_CACHE_TTL_SECS it is returned as is; after that it is
    still returned straight away, while a background thread refreshes it, until it's SONOS_STATE_MAX_STALE_SECS
    old. Only the first call after startup or after a long idle period waits for the speakers. The cache holds
    plain data, never SoCo objects: commands look speakers up again, so a stale cache can show an old volume or a
    speaker that just went offline, but it can't send a command to the wrong IP. The reply has 'age_secs', so a
    caller that got a stale copy knows to ask again in a few seconds.
    """
    state, age = _cached_sonos_state()
    if state is None or age >= SONOS_STATE_MAX_STALE_SECS:
        log.info("Sonos state cache %s, reading speakers", "is empty" if state is None else f"too old ({age:.0f}s)")
        state, age = _refresh_sonos_state(speaker_timeout_secs, groups_zones_timeout_secs), 0
        if state is None:
            # We waited on another caller's refresh, and it failed
            state = {'speakers': [], 'groups': {}, 'zones': []}
    elif age >= SONOS_STATE_CACHE_TTL_SECS and not _sonos_state_refresh.locked():
        log.info("Sonos state cache is %.0fs old, refreshing in the background", age)
        threading.Thread(target=_refresh_sonos_state,
                         args=(speaker_timeout_secs, groups_zones_timeout_secs), daemon=True).start()
    return {**state, 'age_secs': round(age, 1)}


def _patch_cached_speakers(names, **fields):
    """Update speakers in the cache after we changed them, so the next get_all_sonos_state() shows the change
    without waiting for a refresh. The cached dicts are replaced, never edited, as callers may hold the old ones."""
    global _sonos_state_cache
    with _sonos_state_lock:
        if _sonos_state_cache is None:
            return
        speakers = [{**spk, **fields} if spk['name'] in names else spk for spk in _sonos_state_cache['speakers']]
        _sonos_state_cache = {**_sonos_state_cache, 'speakers': speakers}


def sonos_debug_state(spk, log_fn):
    try:
        actions = spk.avTransport.GetCurrentTransportActions([('InstanceID', 0)])
    except:
        log.warning("Can't retrieve speaker %s actions", spk.player_name, exc_info=True)
        actions = None
    try:
        transport_state = spk.get_current_transport_info()['current_transport_state']
    except:
        log.warning("Can't retrieve speaker %s transport_state", spk.player_name, exc_info=True)
        transport_state = None
    try:
        playing_uri = spk.get_current_track_info()['uri']
    except:
        log.warning("Can't retrieve speaker %s playing_uri", spk.player_name, exc_info=True)
        playing_uri = None

    log_fn(f"State for {spk.player_name}: transport={transport_state} actions={actions} playing={playing_uri}")

def sonos_reset_state(spk, log_fn):
    """ Stops any playback and clears the queue of all speakers in the list. Ignores failures (if a speaker isn't
    playing media, it will throw when trying to stop). Will also remove this speaker from any groups. """
    log_fn(f"Reset config for {spk.player_name}")
    # Attempt to unjoin any speaker groups
    try:
        log_fn(f"Unjoining {spk.player_name} from groups")
        spk.unjoin()
    except soco.exceptions.SoCoException as ex:
        log_fn(f"Failed unjoining {spk.player_name} from groups: {str(ex)}")
        log.warning("Failed unjoining %s from groups", spk.player_name, exc_info=True)
    except requests.exceptions.Timeout:
        log_fn(f"Failed unjoining {spk.player_name} from groups, timeout communicating with speaker")
        log.warning("Failed unjoining %s from groups, timeout", spk.player_name, exc_info=True)
    except requests.exceptions.RequestException:
        log_fn(f"Failed unjoining {spk.player_name} from groups, error communicating with speaker")
        log.warning("Failed unjoining %s from groups, error communicating with speaker", spk.player_name, exc_info=True)

    try:
        spk.stop()
    except:
        pass
    try:
        spk.clear_queue()
    except:
        pass
    try:
        spk.clear_sonos_queue()
    except:
        pass

def sonos_reset_state_all(speakers, log_fn):
    """Reset state for all speakers in parallel."""
    with ThreadPoolExecutor(max_workers=len(speakers)) as executor:
        list(executor.map(lambda spk: sonos_reset_state(spk, log_fn), speakers))

def sonos_set_volume(spk, spk_name, volume):
    """Set a speaker's volume. Logs (rather than throws) if the speaker is gone."""
    try:
        spk.volume = volume
        log.info("Set %s volume to %s", spk_name, volume)
        _patch_cached_speakers({spk_name}, volume=volume)
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        log_speaker_query_failure('set volume', spk_name, ex)

def sonos_adjust_volume(spk, pct):
    """Adjust volume for a speaker. direction: 5 for up %5, -8 for down 8%."""
    try:
        transport_state = spk.get_current_transport_info().get('current_transport_state')
        if transport_state != 'PLAYING':
            return
        current_vol = spk.volume
        direction = 1 if pct > 0 else -1
        min_delta = 2 # The minimum step in volume change, otherwise it will be zero when the volume is low
        delta = max(min_delta, int(current_vol * abs(pct)/100.0)) * direction
        new_vol = max(0, min(100, current_vol + delta))
        spk.volume = new_vol
        log.info("Volume %s %s: %s -> %s", "up" if direction > 0 else "down", spk.player_name, current_vol, new_vol)
    except Exception:
        log.warning("Failed to adjust volume for %s", spk.player_name, exc_info=True)

def sonos_adjust_volume_all(speakers, pct):
    """Adjust volume for all speakers. direction: 5 for up %5, -8 for down 8%."""
    with ThreadPoolExecutor(max_workers=len(speakers)) as executor:
        list(executor.map(lambda spk: sonos_adjust_volume(spk, pct), speakers))

def _get_coordinator(spk):
    group = spk.group
    return group.coordinator if group is not None else spk

def _sonos_pause_if_playing(coord):
    """Pausing a speaker that isn't playing throws (UPnP error 701), so check its state first."""
    if coord.get_current_transport_info().get('current_transport_state') != 'PLAYING':
        return False
    coord.pause()
    return True

def _sonos_stop_if_playing(coord):
    """Stopping a speaker that isn't playing throws (UPnP error 701), so check its state first."""
    if coord.get_current_transport_info().get('current_transport_state') != 'PLAYING':
        return False
    coord.stop()
    return True

def sonos_stop_all():
    """Stop every group that is playing, keeping groups and queues as they are. Never throws.

    Only a group coordinator can stop, and a standalone speaker is its own coordinator, so this stops each
    coordinator once. Satellites of a home theater set (sub, surrounds) follow their soundbar.
    """
    coords = query_speakers_parallel(_discover_speakers(), _get_coordinator, 'get group coordinator')
    unique_coords = {coord.ip_address: coord for _, coord in coords}
    stopped = query_speakers_parallel(list(unique_coords.values()), _sonos_stop_if_playing, 'stop playback')
    for coord, was_playing in stopped:
        if was_playing:
            log.info("Stopped group coordinated by %s", coord.ip_address)
    if not any(was_playing for _, was_playing in stopped):
        log.info("Stop-all: no Sonos group is playing")

def sonos_toggle_play(name):
    """Pause the group the named speaker is in if it's playing, resume it if it's paused. Never throws.

    Returns the group's new transport state, or None if the speaker can't be reached. Only a group coordinator
    can play or pause, so this toggles every speaker grouped with the named one.
    """
    spk = ls_speakers().get(name)
    if spk is None:
        log.warning("Can't toggle playback on %s, speaker not found", name)
        return None

    try:
        coord = _get_coordinator(spk)
        if coord.get_current_transport_info().get('current_transport_state') == 'PLAYING':
            coord.pause()
            new_state = 'PAUSED_PLAYBACK'
        else:
            # Throws (UPnP error 701) if there's nothing to resume, eg a stopped speaker with an empty queue
            coord.play()
            new_state = 'PLAYING'
    except (requests.exceptions.Timeout, requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
        log_speaker_query_failure('toggle playback', name, ex)
        return None

    log.info("Toggled playback on group of %s: %s", name, new_state)
    # Group members from the cache: asking each speaker for its name would be one more network call per speaker
    state, _ = _cached_sonos_state()
    groups = (state or {}).get('groups', {}).values()
    members = next((set(m) for m in groups if name in m), {name})
    _patch_cached_speakers(members, transport_state=new_state)
    return new_state

def sonos_pause(names):
    """Pause playback on the named speakers. Never throws.

    Only a group coordinator can pause, so this pauses the group each speaker belongs to: speakers grouped
    with one of the named ones will also be paused, even if they weren't named.
    """
    speakers, missing = ls_speaker_filter(names)
    for name in missing:
        log.warning("Can't pause %s, speaker not found", name)

    coords = query_speakers_parallel(list(speakers.values()), _get_coordinator, 'get group coordinator')
    # Several named speakers may share a group: pause each coordinator only once
    unique_coords = {coord.ip_address: coord for _, coord in coords}
    paused = query_speakers_parallel(list(unique_coords.values()), _sonos_pause_if_playing, 'pause playback')
    for coord, was_playing in paused:
        if was_playing:
            log.info("Paused group coordinated by %s", coord.ip_address)
        else:
            log.info("Group coordinated by %s isn't playing, nothing to pause", coord.ip_address)

def sonos_reset_and_make_group(speakers_cfg, log_fn):
    """ Receives a map of `speaker_name=>{vol: ##}` (vol optional). Will look for all speakers with the right name, reset their
    state, and create a group with all the speakers it can.
    Returns a tuple of (coordinator, all_speakers_found, names_of_missing_speakers) """

    search_names = ", ".join(speakers_cfg.keys())
    log_fn(f"Will search LAN for speakers: {search_names}")
    speakers, missing = ls_speaker_filter(speakers_cfg.keys())
    if len(speakers) == 0:
        log_fn("Can't find any speakers, nothing to do")
        return None, None, missing

    # We have at least one speaker
    if missing:
        log_fn(f"Warning! Missing speakers {missing}. Will continue configuring: {speakers.keys()}")
        log.warning("Missing speakers from the network: %s", missing)
    else:
        found_names = ", ".join(speakers.keys())
        log_fn(f"Found: {found_names}")

    sonos_reset_state_all(speakers.values(), log_fn)

    for spk_name, spk in speakers.items():
        vol = speakers_cfg[spk_name].get("vol")
        if vol is None:
            # Optional: keep the speaker's volume
            continue
        try:
            spk.volume = vol
            log_fn(f"Set {spk_name} volume to {vol}")
        except (requests.exceptions.RequestException, soco.exceptions.SoCoException) as ex:
            log_fn(f"Failed to set {spk_name} volume: {str(ex)}")
            log.warning("Failed to set %s volume", spk_name, exc_info=True)

    speaker_list = list(speakers.values())
    coord = speaker_list[0]
    log_fn(f"Ready to create speaker group. {coord.player_name} will arbitrarily be the coordinator")
    for spk in speaker_list[1:]:
        try:
            spk.join(coord)
            log_fn(f"{spk.player_name} has joined {coord.player_name}'s party")
        except soco.exceptions.SoCoException as ex:
            log_fn(f"{spk.player_name} failed to join {coord.player_name}'s party: {str(ex)}")
            log.warning("%s failed to join coordinator", spk.player_name, exc_info=True)

    # If there's a single speaker, it will just be the coord, and speakers=[coord]
    return coord, speakers, missing

def sonos_fix_spotify_uris(spotify_uri, sonos_magic_uri, log_fn):
    if spotify_uri is None or len(spotify_uri) == 0:
        log_fn("No Spotify URI, are you playing something? NOTE: tracks don't have a URI, only playlists or discs.")
        return None, None
    else:
        log_fn(f"Received Spotify URI '{spotify_uri}'")

    # spotify:playlist:0nACysarxt7GPofO5tiIiq → https://open.spotify.com/playlist/0nACysarxt7GPofO5tiIiq
    soco_sharelink_uri_parts = spotify_uri.split(':')
    if len(soco_sharelink_uri_parts) == 3:
        soco_sharelink_uri = f"https://open.spotify.com/{soco_sharelink_uri_parts[1]}/{soco_sharelink_uri_parts[2]}"
        log_fn(f"Built soco sharelink uri {soco_sharelink_uri}")
    else:
        soco_sharelink_uri = None
        log_fn("Don't know how to build a soco share link for this URI, things may break")

    # Spotify URIs need to be in the x-sonos-spotify format. Convert spotify:playlist:xxx to the Sonos format
    if spotify_uri.startswith("spotify:"):
        # Format: x-sonos-spotify:spotify:playlist:xxx?sid=X&flags=Y&sn=Z
        # The sid/flags/sn values depend on the Sonos account setup
        alt_spotify_uri = f"x-sonos-spotify:{spotify_uri}?{sonos_magic_uri}"
        log_fn(f"Built alt Spotify URI '{alt_spotify_uri}'")
    else:
        log_fn(f"Warning! The URI is NOT in the expected format, can't build alt-uri")
        alt_spotify_uri = None

    # Sonos needs a set of magic URI params like `?sid=9&flags=8232&sn=6` to work. If the ones the user supplied don't work, then
    # they need to:
    # 1. Play a playlist from the Sonos app (NOT from Spotify, must be a Spotify playlist but from the SONOS app)
    # 2. Use this service to dump all of the URIs of all known devices
    # 3. Hope one of the URIs matches and has the magic numbers.
    log_fn(f"Built Sonos-compatible URIs. Using hardcoded `{sonos_magic_uri}`; if these don't work, start a playlist using the Sonos app, and check all the URIs using this service.")
    return soco_sharelink_uri, alt_spotify_uri

def sonos_sharelink_play(spk, soco_sharelink_uri, track_num, log_fn):
    try:
        sharelink = ShareLinkPlugin(spk)
        sharelink.add_share_link_to_queue(soco_sharelink_uri)
        if track_num is None:
            track_num = 0
        if track_num > 1:
            # Sonos/soco uses 0-based track index
            track_num -= 1
        spk.play_from_queue(track_num)
        log_fn(f"ShareLink play request accepted, starting from track {track_num}")
    except soco.exceptions.SoCoException as ex:
        log_fn(f"ShareLink play request failed: {str(ex)}")
        log.error("Failed to ShareLink play Spotify URI", exc_info=True)

def sonos_wait_transport(spk, timeout, log_fn):
    while timeout > 0:
        timeout = timeout - 1
        try:
            sonos_debug_state(spk, log_fn)
            transport_state = spk.get_current_transport_info()['current_transport_state']
            if transport_state != 'TRANSITIONING':
                break
        except soco.exceptions.SoCoException as ex:
            transport_state = None
            log_fn(f"ShareLink play request failed: {str(ex)}")
            log.error("Failed to ShareLink play Spotify URI", exc_info=True)
        time.sleep(1)
    return transport_state

def sonos_hijack_spotify(speakers_cfg, spotify_uri, track_num, sonos_magic_uri, log_fn):
    soco_sharelink_uri, alt_spotify_uri = sonos_fix_spotify_uris(spotify_uri, sonos_magic_uri, log_fn)
    if not soco_sharelink_uri and not alt_spotify_uri:
        log_fn("No Sonos compatible URIs found, can't continue")
        return None

    coord, speakers, missing = sonos_reset_and_make_group(speakers_cfg, log_fn)
    if not coord:
        log_fn("No leader speaker found, can't continue")
        return None

    def _try_apply(cb):
        cb()
        state = sonos_wait_transport(coord, timeout=5, log_fn=log_fn)
        if state == 'PLAYING':
            log_fn("Sonos reports success")
            return True
        else:
            log_fn(f"Sonos report state={state}, not PLAYING.")
            return False

    def _maybe_apply_track(spk):
        if track_num is not None and track_num > 1:
            try:
                # Sonos/soco uses 0-based track index
                spk.seek(track=track_num-1)
            except soco.exceptions.SoCoException as ex:
                log_fn(f"Can't jump to track {track_num}: {ex}")
                log.error("Failed to jump to track", exc_info=True)

    sonos_debug_state(coord, log_fn)

    if soco_sharelink_uri is not None:
        log_fn(f"Trying to play Sharelink({soco_sharelink_uri})...")
        if _try_apply(lambda: sonos_sharelink_play(coord, soco_sharelink_uri, track_num, log_fn)):
            return coord

    if alt_spotify_uri is not None:
        log_fn(f"Trying alternate play with direct url {alt_spotify_uri}")
        if _try_apply(lambda: coord.play_uri(alt_spotify_uri)):
            _maybe_apply_track(coord)
            return coord

    if soco_sharelink_uri is not None:
        log_fn(f"Trying altalternate play with direct sharelink url {soco_sharelink_uri}")
        if _try_apply(lambda: coord.play_uri(soco_sharelink_uri)):
            _maybe_apply_track(coord)
            return coord

    log_fn("Ran out of things to try: can't hijack Spotify, sorry")
    return None

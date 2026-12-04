class DoorMan extends React.Component {
  static buildProps(api_base_path = '') {
    return {
      key: 'DoorMan',
      api_base_path: api_base_path,
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      stats: null,
      snapLoading: false,
      snapKey: 0,
      skipChimesRemaining: null,
    };
    this.skipChimesInterval = null;
    this.fetchStats = this.fetchStats.bind(this);
    this.requestSnap = this.requestSnap.bind(this);
    this.openCamsService = this.openCamsService.bind(this);
    this.openContactmonService = this.openContactmonService.bind(this);
    this.skipChimes = this.skipChimes.bind(this);
    this.enableChimes = this.enableChimes.bind(this);
    this.fetchChimesState = this.fetchChimesState.bind(this);
    this.handleChimesState = this.handleChimesState.bind(this);
  }

  async componentDidMount() {
    this.fetchStats();
    this.fetchChimesState();
  }

  componentWillUnmount() {
    if (this.skipChimesInterval) {
      clearInterval(this.skipChimesInterval);
    }
  }

  on_app_became_visible() {
    this.fetchStats();
    this.fetchChimesState();
  }

  fetchStats() {
    mJsonGet(`${this.props.api_base_path}/stats`, (res) => {
      this.setState({ stats: res });
    });
  }

  requestSnap() {
    this.setState({ snapLoading: true, snapKey: this.state.snapKey + 1 });
    mFetch(`${this.props.api_base_path}/request_snap`, { method: 'PUT' });
    setTimeout(() => {
      this.setState({ snapLoading: false, snapKey: this.state.snapKey + 1 });
      this.fetchStats();
    }, 1500);
  }

  openLinkedService(url_cb) {
    mJsonGet(`${this.props.api_base_path}${url_cb}`, (res) => {
      if (res.url) {
        window.open(res.url, '_blank');
      } else {
        showGlobalError("Service has no known URL");
      }
    });
  }

  openCamsService() { this.openLinkedService('/get_cams_svc_url'); }
  openContactmonService() { this.openLinkedService('/get_contactmon_svc_url'); }

  // The visitor detection UI opens the session named in its URL's #session=<id>
  openVisitorSession(sessionId) {
    mJsonGet(`${this.props.api_base_path}/get_visitor_detect_svc_url`, (res) => {
      if (res.url) {
        window.open(`${res.url.replace(/\/$/, '')}/index.html#session=${encodeURIComponent(sessionId)}`, '_blank');
      } else {
        showGlobalError("Visitor detection service has no known URL");
      }
    });
  }

  visitorSessionLink(sessionId, text) {
    if (!sessionId) return text;
    return <a href="#" onClick={(ev) => { ev.preventDefault(); this.openVisitorSession(sessionId); }}>{text}</a>;
  }

  // What a door opening was (DoorPresence's decision), the chime played, and the signals that decided it
  renderDoorDecision(d) {
    const ev = d.evidence;
    const people = d.people.length ? `: ${d.people.join(', ')}` : '';
    const faces = ev.faces.map((f, i) => (
      <span key={i}>{i > 0 && ', '}{this.visitorSessionLink(f.session_id, `${f.name || f.who} ${f.secs_before}s before`)}</span>
    ));
    const phones = ev.phones_joined.map(ph => `${ph.user} joined ${ph.secs_before}s before`).join(', ');
    const person = ev.person &&
      this.visitorSessionLink(ev.person.session_id, `${ev.person.secs_before}s before (${ev.person.day_night})`);
    return (
      <span>
        <b>{d.event}{people}</b> (chime: {d.chime || 'none'}).
        {faces.length > 0 && <> Faces: {faces}.</>}
        {phones && <> Phones: {phones}.</>}
        {ev.ring_secs_before !== null && <> Ring {ev.ring_secs_before}s before.</>}
        {person && <> Person: {person}.</>}
        {' '}Phones home: {ev.phones_home.join(', ') || 'none'}.
      </span>
    );
  }

  renderHistoryDetail(e) {
    if (e.event_type === 'visitor') {
      return this.visitorSessionLink(e.session_id, e.msg);
    }
    if (e.event_type === 'door_open') {
      return e.decision ? this.renderDoorDecision(e.decision) : '-';
    }
    return e.snap || '-';
  }

  fetchChimesState() {
    mJsonGet(`${this.props.api_base_path}/chimes_state`, (res) => {
      this.handleChimesState(res);
    });
  }

  handleChimesState(res) {
    if (this.skipChimesInterval) {
      clearInterval(this.skipChimesInterval);
      this.skipChimesInterval = null;
    }

    if (res.skipping_chimes && res.skipping_chimes_timeout_secs) {
      this.setState({ skipChimesRemaining: Math.ceil(res.skipping_chimes_timeout_secs) });
      this.skipChimesInterval = setInterval(() => {
        this.setState((prevState) => {
          const remaining = prevState.skipChimesRemaining - 1;
          if (remaining <= 0) {
            clearInterval(this.skipChimesInterval);
            this.skipChimesInterval = null;
            this.fetchChimesState();
            return { skipChimesRemaining: null };
          }
          return { skipChimesRemaining: remaining };
        });
      }, 1000);
    } else {
      this.setState({ skipChimesRemaining: null });
    }
  }

  skipChimes() {
    mFetch(`${this.props.api_base_path}/skip_chimes`, { method: 'PUT' })
      .then(res => res.json())
      .then(res => {
        if (res.error || !res.skipping_chimes_timeout_secs) {
          showGlobalError("Can't skip chimes");
          return;
        }
        this.handleChimesState(res);
      });
  }

  enableChimes() {
    mFetch(`${this.props.api_base_path}/enable_chimes`, { method: 'PUT' })
      .then(res => res.json())
      .then(this.handleChimesState);
  }

  formatTimestamp(ts) {
    if (!ts) return '?';
    const date = new Date(ts * 1000);
    return date.toLocaleString();
  }

  formatDuration(secs) {
    if (secs === null || secs === undefined) return '?';
    if (secs < 60) return `${secs.toFixed(1)}s`;
    const mins = Math.floor(secs / 60);
    const remainingSecs = secs % 60;
    return `${mins}m ${remainingSecs.toFixed(0)}s`;
  }

  renderHistory(history) {
    if (!history || history.length === 0) {
      return <p>No events recorded</p>;
    }
    return (
      <table>
        <thead>
          <tr><th>Type</th><th>Time</th><th>Duration</th><th>Details</th></tr>
        </thead>
        <tbody>
          {history.map((e, i) => (
            <tr key={i}>
              <td>{e.event_type}</td>
              <td>{this.formatTimestamp(e.time)}</td>
              <td>{e.duration_secs !== undefined ? this.formatDuration(e.duration_secs) : '-'}</td>
              <td>{this.renderHistoryDetail(e)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  render() {
    const { stats } = this.state;

    if (!stats) {
      return <div>Loading...</div>;
    }

    return (
      <div>
        <button onClick={this.requestSnap} disabled={this.state.snapLoading}>
          <img src={`${this.props.api_base_path}/new_snap.ico`} />
          {this.state.snapLoading ? 'Loading...' : 'New Snap'}
        </button>
        <button onClick={this.openCamsService}>
          <img src={`${this.props.api_base_path}/cams.ico`} />Cameras
        </button>
        <button onClick={this.openContactmonService}>
          <img src={`${this.props.api_base_path}/contactmon.ico`} />Contact
        </button>
        <button className={this.state.skipChimesRemaining? "warn" : ""} onClick={this.skipChimes}>
          <img src={`${this.props.api_base_path}/silence.ico`} />
          { this.state.skipChimesRemaining ?
            `Skipping chimes (${this.state.skipChimesRemaining}s)` :
            'Skip chimes' }
        </button>
        {this.state.skipChimesRemaining && (
          <button onClick={this.enableChimes}>Enable chimes</button>
        )}
        {stats.last_snap && (
          <div>
            {!this.state.snapLoading && (
              <a href={`${this.props.api_base_path}/get_last_snap?snap=${encodeURIComponent(stats.last_snap)}`} target="_blank">
                <img key={this.state.snapKey}
                     src={`${this.props.api_base_path}/get_last_snap?snap=${encodeURIComponent(stats.last_snap)}&t=${this.state.snapKey}`}
                     alt="Last snap" style={{maxWidth: '100%', maxHeight: '300px'}} />
              </a>
            )}
          </div>
        )}
        <div className={stats.door_open_in_progress || stats.motion_in_progress? "card warn" : "card hint"}>
          <p>{stats.door_open_in_progress? "Door open" : "Door closed"}
            {stats.motion_in_progress ? ', motion detected' : ''}
          </p>
          <p>Today: Doorbell rang {stats.doorbell_press_count_today} times, {stats.motion_detection_count_today} motion events,
             {' '}{stats.visitor_count_today || 0} visitors notified.
             Snap @ {this.formatTimestamp(stats.last_snap_time)}</p>
        </div>

        <details>
        <summary>History</summary>
        {this.renderHistory(stats.history)}
        </details>
      </div>
    );
  }
}

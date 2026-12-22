const TV_ICON_MORE = (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M6 10a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4zm6 0a2 2 0 1 0 0 4 2 2 0 0 0 0-4z"/>
  </svg>);

class TvCtrl extends React.Component {
  // aliases: optional list of the TVs to show (eg a room's TVs, when embedded in the dashboard); all if unset
  // room: optional, when embedded in a room (eg the dashboard's): each TV is one of the room's rows, named relative to
  // the room, instead of a card
  static buildProps(api_base_path = '', aliases = null, room = null) {
    return {
      key: aliases ? `TvCtrl_${aliases.join('_')}` : 'TvCtrl',
      api_base_path: api_base_path,
      aliases: aliases,
      room: room,
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      // TV alias => its state
      tvs: null,
      // TV alias => true while running a slow command (switching input, launching an app)
      busy: {},
      // TV alias => true while its "more" panel (inputs, apps) is open, in a room
      moreOpen: {},
    };
    this.fetchState = this.fetchState.bind(this);
    this.poller = null;
  }

  async componentDidMount() {
    this.fetchState();
    this.poller = mPoll(this.fetchState, 3000);
  }

  componentWillUnmount() {
    this.poller?.stop();
  }

  fetchState() {
    mJsonGet(`${this.props.api_base_path}/state`, (res) => {
      this.setState({ tvs: res });
    });
  }

  tvUrl(cmd, alias) {
    return `${this.props.api_base_path}/${cmd}/${encodeURIComponent(alias)}`;
  }

  setTvState(alias, tvState) {
    this.setState((s) => ({ tvs: { ...s.tvs, [alias]: tvState } }));
  }

  // Commands reply with the TV's state plus an error. If the TV rejected our key the service forgot it, and the state
  // shows Enroll with why: no need for a popup
  onCmdReply(alias, res) {
    if (res.error && res.enrolled) {
      showGlobalError(res.error);
    }
    this.setTvState(alias, res);
  }

  powerOn(alias) {
    mJsonPut(this.tvUrl('power_on', alias), {}, (res) => this.onCmdReply(alias, res));
  }

  powerOff(alias) {
    mJsonPut(this.tvUrl('power_off', alias), {}, (res) => this.onCmdReply(alias, res));
  }

  // For commands that are slow if the TV is off: the service powers it on and waits for it to come up first
  slowCmd(alias, url) {
    const setBusy = (v) => this.setState((s) => ({ busy: { ...s.busy, [alias]: v } }));
    setBusy(true);
    mJsonPut(url, {}, (res) => {
      this.onCmdReply(alias, res);
      setBusy(false);
    }, () => {
      setBusy(false);
    });
  }

  selectInput(alias, inputName) {
    this.slowCmd(alias, `${this.tvUrl('select_input', alias)}/${inputName}`);
  }

  launchApp(alias, pkg) {
    this.slowCmd(alias, `${this.tvUrl('launch_app', alias)}/${encodeURIComponent(pkg)}`);
  }

  enroll(alias) {
    mJsonPut(this.tvUrl('enroll', alias), {}, (res) => this.setTvState(alias, res));
  }

  renderButton(alias, key, label, onClick, className, disabled = false) {
    return (
      <button key={key} type="button" className={className} disabled={disabled}
              aria-label={`${alias}: ${label}`} onClick={onClick}>
        {label}
      </button>
    );
  }

  // The TV's main controls: power, and pairing until it's paired. `className` styles the buttons (eg as room pills).
  // Only the power button that makes sense for the TV's power state; both while it's unknown (eg while it boots)
  renderMainButtons(alias, tv, className) {
    const btn = (...args) => this.renderButton(alias, ...args);
    const onBtn = tv.power !== 'on' && btn('power_on', 'On', () => this.powerOn(alias), className);
    if (!tv.enrolled) {
      return [onBtn, btn('enroll', 'Enroll', () => this.enroll(alias), className, tv.enrolling)].filter(Boolean);
    }
    const offBtn = tv.power !== 'off' && btn('power_off', 'Off', () => this.powerOff(alias), className);
    return [onBtn, offBtn].filter(Boolean);
  }

  // The rest: inputs and app shortcuts, only once paired
  renderExtraButtons(alias, tv, className) {
    if (!tv.enrolled) return [];
    const busy = this.state.busy[alias];
    const btn = (...args) => this.renderButton(alias, ...args);
    return [
      btn('hdmi-1', 'HDMI 1', () => this.selectInput(alias, 'hdmi-1'), className, busy),
      ...tv.app_shortcuts.map((app) =>
        btn(app.package, app.name, () => this.launchApp(alias, app.package), className, busy)),
    ];
  }

  // What the TV is doing, or why it can't be controlled; null if nothing to say
  statusText(alias, tv) {
    if (this.state.busy[alias]) return 'Working...';
    if (tv.enrolling) return 'Accept the pairing prompt on the TV';
    if (!tv.enrolled) return tv.enroll_error || 'Not paired';
    return null;
  }

  renderTv(alias, tv) {
    const status = this.statusText(alias, tv);
    return (
      <div key={alias} className="card">
        <p><b>{alias}</b></p>
        {this.renderMainButtons(alias, tv)}
        {this.renderExtraButtons(alias, tv)}
        {status && <p className={tv.enroll_error && !tv.enrolled ? 'text-error' : ''}>{status}</p>}
      </div>
    );
  }

  // One of a room's rows, like the room's lights and speakers
  renderTvInRoom(alias, tv) {
    const room = this.props.room;
    const shortName = (alias.startsWith(room) && alias !== room) ? alias.slice(room.length) : alias;
    // CamelCase to words; "Big" reads as a light, so say it's a TV unless the name already does
    const prettyName = shortName.replace(/_/g, ' ').replace(/([a-z0-9])([A-Z])/g, '$1 $2').trim();
    const displayName = /tv$/i.test(prettyName) ? prettyName : `${prettyName} TV`;
    const status = this.statusText(alias, tv);
    const extras = this.renderExtraButtons(alias, tv, 'zl-more');
    const moreOpen = !!this.state.moreOpen[alias] && extras.length > 0;
    const toggleMore = () => this.setState((s) => ({ moreOpen: { ...s.moreOpen, [alias]: !s.moreOpen[alias] } }));
    return (
      <div key={alias} className="zl-row zl-spk">
        <span className="zl-name">
          <img src={`${this.props.api_base_path}/favicon.ico`} alt="" />
          {displayName}{status && <small>{status}</small>}
        </span>
        <span style={{ display: 'inline-flex', gap: '4px' }}>
          {this.renderMainButtons(alias, tv, 'zl-more')}
          {extras.length > 0 && (
            <button type="button" className="zl-more" aria-expanded={moreOpen}
                    aria-label={`${displayName}: inputs and apps`} onClick={toggleMore}>
              {TV_ICON_MORE}
            </button>
          )}
        </span>
        {moreOpen && (
          <div className="zl-panel" style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>{extras}</div>
        )}
      </div>
    );
  }

  render() {
    const inRoom = !!this.props.room;
    if (!this.state.tvs) {
      // In a room, show nothing until there's something to show, like the room's other rows
      return inRoom ? null : (<div className="app-loading">Loading...</div>);
    }

    const aliases = Object.keys(this.state.tvs).filter((a) => !this.props.aliases || this.props.aliases.includes(a));
    if (inRoom) {
      return aliases.map((alias) => this.renderTvInRoom(alias, this.state.tvs[alias]));
    }
    return (
      <div id="TvCtrlContainer">
        {aliases.length === 0 && <p>No TVs configured</p>}
        {aliases.map((alias) => this.renderTv(alias, this.state.tvs[alias]))}
      </div>
    );
  }
}

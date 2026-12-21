class TvCtrl extends React.Component {
  static buildProps(api_base_path = '') {
    return {
      key: 'TvCtrl',
      api_base_path: api_base_path,
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      // TV alias => its state
      tvs: null,
      // TV alias => true while running a slow command (switching input, launching an app)
      busy: {},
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
    mFetch(this.tvUrl('power_on', alias), { method: 'PUT' });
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

  renderTv(alias, tv) {
    return (
      <div key={alias} className="card">
        <p><b>{alias}</b></p>
        <button onClick={() => this.powerOn(alias)}>Power on</button>
        {tv.enrolled && <button onClick={() => this.powerOff(alias)}>Power off</button>}
        {tv.enrolled && (
          <button onClick={() => this.selectInput(alias, 'hdmi-1')} disabled={this.state.busy[alias]}>
            HDMI 1
          </button>
        )}
        {tv.enrolled && tv.app_shortcuts.map((app) => (
          <button key={app.package} onClick={() => this.launchApp(alias, app.package)}
                  disabled={this.state.busy[alias]}>
            {app.name}
          </button>
        ))}
        {!tv.enrolled && (
          <button onClick={() => this.enroll(alias)} disabled={tv.enrolling}>Enroll</button>
        )}
        {tv.enrolling && <p>Accept the pairing prompt on the TV</p>}
        {!tv.enrolled && tv.enroll_error && <p className="text-error">{tv.enroll_error}</p>}
      </div>
    );
  }

  render() {
    if (!this.state.tvs) {
      return (<div className="app-loading">Loading...</div>);
    }

    const aliases = Object.keys(this.state.tvs);
    return (
      <div id="TvCtrlContainer">
        {aliases.length === 0 && <p>No TVs configured</p>}
        {aliases.map((alias) => this.renderTv(alias, this.state.tvs[alias]))}
      </div>
    );
  }
}

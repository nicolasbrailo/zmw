// The Portals running AstroDock, and how each stands with the settings this service sends it. Read only: the
// settings are edited in the service's config.json.
class AstrodockConfig extends React.Component {
  static buildProps() {
    return {
      key: 'AstrodockConfig',
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      data: null,
    };
    this.refresh = this.refresh.bind(this);
    this._poller = null;
  }

  componentDidMount() {
    this.refresh();
    this._poller = mPoll(this.refresh, 10000);
  }

  componentWillUnmount() {
    this._poller?.stop();
  }

  refresh() {
    mJsonGet('/devices', (data) => this.setState({ data }));
  }

  // Up to date is good, not there yet is only a matter of time, the rest needs looking at
  static statusClass(status) {
    switch (status) {
      case 'in_sync': return 'text-ok';
      case 'pending':
      case 'offline':
      case 'unmanaged':
        return undefined;
      default: return 'text-error';
    }
  }

  static showValue(v) {
    if (v === null || v === undefined) return '-';
    return JSON.stringify(v);
  }

  // What the device made of its settings: values it couldn't use are problems; missing and unknown keys are only
  // what a device and this service of different ages look like
  renderReport(report) {
    if (!report || !report.managed) return null;
    const invalid = report.invalid || [];
    const missing = report.missing || [];
    const unknown = report.unknown || [];
    return (
      <div>
        {report.applied_at && (
          <p className="text-small">
            Applied {report.rev} on {new Date(report.applied_at * 1000).toLocaleString()}
          </p>
        )}
        {invalid.length > 0 && (
          <div className="text-error">
            Couldn't use:
            <ul>
              {invalid.map((i) => (<li key={i.key}><code>{i.key}</code>: {i.reason}</li>))}
            </ul>
          </div>
        )}
        {missing.length > 0 && (
          <p className="text-small">Not sent, kept as they were: {missing.map((k) => (<code key={k}>{k} </code>))}</p>
        )}
        {unknown.length > 0 && (
          <p className="text-small">Unknown to this device: {unknown.map((k) => (<code key={k}>{k} </code>))}</p>
        )}
      </div>
    );
  }

  renderOverrides(rows) {
    if (rows.length === 0) {
      return (<p className="text-small">Same as base</p>);
    }
    return (
      <table className="plain-table">
        <thead>
          <tr><th>Setting</th><th>Base</th><th>This device</th></tr>
        </thead>
        <tbody>
          {rows.map((row) => (
            <tr key={row.key}>
              <td><code>{row.key}</code></td>
              {row.unmanaged ? (
                <td colSpan="2">Left to the device</td>
              ) : (
                <>
                  <td>{AstrodockConfig.showValue(row.base)}</td>
                  <td><b>{AstrodockConfig.showValue(row.device)}</b></td>
                </>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  renderDevice(dev) {
    const online = dev.online === null ? 'never seen' : (dev.online ? 'online' : 'offline');
    const problem = AstrodockConfig.statusClass(dev.status) === 'text-error';
    return (
      <div key={dev.id} className={problem ? 'card warn' : 'card'}>
        <h4>{dev.hostname}</h4>
        <p className="text-small">
          <code>{dev.id}</code>, {online}{dev.version && <>, AstroDock {dev.version}</>}
        </p>
        <p className={AstrodockConfig.statusClass(dev.status)}>{dev.status_text}</p>
        {dev.managed && this.renderReport(dev.report)}
        {dev.managed && this.renderOverrides(dev.overrides)}
      </div>
    );
  }

  render() {
    const data = this.state.data;
    if (!data) {
      return (<div className="app-loading">Loading...</div>);
    }
    return (
      <div>
        {!data.broker_connected && (
          <div className="card warn">Not connected to the homeboard broker</div>
        )}
        {data.warnings.length > 0 && (
          <div className="card warn">
            Mistakes in config.json:
            <ul>
              {data.warnings.map((w) => (<li key={w}>{w}</li>))}
            </ul>
          </div>
        )}
        {data.devices.length === 0 ? (
          <p>No AstroDock on the broker, and none in config.json</p>
        ) : (
          <div className="card-grid">
            {data.devices.map((dev) => this.renderDevice(dev))}
          </div>
        )}
      </div>
    );
  }
}

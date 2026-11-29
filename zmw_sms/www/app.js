// Short timestamp ("09:13" today, "Nov 28 09:13" otherwise); the full one goes in the tooltip
function fmtTime(iso) {
  const d = new Date(iso);
  const hm = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const short = (d.toDateString() === new Date().toDateString())
    ? hm : `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} ${hm}`;
  return <span title={d.toLocaleString()}>{short}</span>;
}

// Multi-line messages (eg tracebacks) collapse to their first line
function fmtMsg(text) {
  if (!text) return null;
  const nl = text.indexOf('\n');
  if (nl < 0) return text;
  return <details><summary>{text.slice(0, nl)}</summary><pre>{text.slice(nl + 1)}</pre></details>;
}

// Let long messages and paths wrap anywhere, so they don't squeeze the other columns
const kMsgCellStyle = { overflowWrap: 'anywhere' };

class SmsMonitor extends React.Component {
  static buildProps() {
    return {
      key: 'SmsMonitor',
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      routes: null,
      senders: null,
      sent: null,
      received: null,
    };
    this.fetchHistory = this.fetchHistory.bind(this);
  }

  componentDidMount() {
    mJsonGet('/routes', (res) => {
      this.setState({ routes: res });
    });
    this.fetchHistory();
    this._poller = mPoll(this.fetchHistory, 30000);
  }

  componentWillUnmount() {
    this._poller?.stop();
  }

  fetchHistory() {
    mJsonGet('/senders', (res) => this.setState({ senders: res }));
    mJsonGet('/sent', (res) => this.setState({ sent: res }));
    mJsonGet('/received', (res) => this.setState({ received: res }));
  }

  render() {
    if (!this.state.routes || !this.state.senders || !this.state.sent || !this.state.received) {
      return ( <div className="app-loading">Loading...</div> );
    }

    return (
      <div id="SmsMonitorContainer">
        <h3>SMS senders</h3>
        {this.renderSenders()}
        <h3>Routes</h3>
        {this.renderRoutes()}
        <h3>Sent SMS</h3>
        {this.renderSent()}
        <h3>Received SMS</h3>
        {this.renderReceived()}
      </div>
    )
  }

  renderSenders() {
    const sources = Object.keys(this.state.senders).sort();
    if (sources.length === 0) {
      return <p>No SMS sent yet</p>;
    }
    return (
      <table className="plain-table">
        <thead>
          <tr><th>Source</th><th>Reason</th><th>Count</th><th>Last seen</th><th>Routed to</th></tr>
        </thead>
        <tbody>
          {sources.map((source) => {
            const reasons = this.state.senders[source].reasons;
            return Object.keys(reasons).sort().map((reason) => {
              const r = reasons[reason];
              return (
                <tr key={`${source}/${reason}`}>
                  <td>{source}</td>
                  <td>{reason}</td>
                  <td>{r.count}</td>
                  <td>{fmtTime(r.last_seen)}</td>
                  <td>
                    {r.routed_to}
                    {r.has_filter ? '' : <span className="text-small"> (default, no filter)</span>}
                  </td>
                </tr>
              );
            });
          })}
        </tbody>
      </table>
    );
  }

  renderRoutes() {
    return (
      <table className="plain-table">
        <thead>
          <tr><th>Reason or source</th><th>Backends</th></tr>
        </thead>
        <tbody>
          {this.state.routes.service_filter.map((entry) => {
            const key = Object.keys(entry)[0];
            return <tr key={key}><td>{key}</td><td>{entry[key]}</td></tr>;
          })}
          <tr><td><i>Anything else</i></td><td>{this.state.routes.default_service}</td></tr>
        </tbody>
      </table>
    );
  }

  renderSent() {
    if (this.state.sent.length === 0) {
      return <p>No SMS sent yet</p>;
    }
    return (
      <table className="plain-table">
        <thead>
          <tr><th>Time</th><th>From</th><th>Via</th><th>SMS</th></tr>
        </thead>
        <tbody>
          {this.state.sent.slice().reverse().map((sms, idx) => (
            <tr key={idx}>
              <td>{fmtTime(sms.time)}</td>
              <td style={{ whiteSpace: 'nowrap' }}>
                {sms.msg_source}<br/><span className="text-small text-secondary">{sms.msg_reason}</span>
              </td>
              <td>
                {sms.backend}
                {!sms.sent && <span className="text-error"> (not sent)</span>}
              </td>
              <td style={kMsgCellStyle}>
                {sms.type === 'photo' ? <>📷 {sms.path}{fmtMsg(sms.msg)}</> : fmtMsg(sms.msg)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  renderReceived() {
    if (this.state.received.length === 0) {
      return <p>No SMS received yet</p>;
    }
    return (
      <table className="plain-table">
        <thead>
          <tr><th>Time</th><th>Via</th><th>SMS</th></tr>
        </thead>
        <tbody>
          {this.state.received.slice().reverse().map((sms, idx) => (
            <tr key={idx}>
              <td>{fmtTime(sms.time)}</td>
              <td>{sms.via}</td>
              <td style={kMsgCellStyle}>{sms.type === 'voice' ? `🎤 ${sms.path}` : `/${sms.cmd} ${(sms.cmd_args || []).join(' ')}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }
}

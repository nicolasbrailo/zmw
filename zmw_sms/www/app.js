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
                  <td>{new Date(r.last_seen).toLocaleString()}</td>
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
          <tr><th>Time</th><th>Source</th><th>Reason</th><th>Sent over</th><th>SMS</th></tr>
        </thead>
        <tbody>
          {this.state.sent.slice().reverse().map((sms, idx) => (
            <tr key={idx}>
              <td>{new Date(sms.time).toLocaleString()}</td>
              <td>{sms.msg_source}</td>
              <td>{sms.msg_reason}</td>
              <td>
                {sms.backend}
                {!sms.sent && <span className="text-error"> (not sent)</span>}
              </td>
              <td>{sms.type === 'photo' ? `📷 ${sms.path}${sms.msg ? ` (${sms.msg})` : ''}` : sms.msg}</td>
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
              <td>{new Date(sms.time).toLocaleString()}</td>
              <td>{sms.via}</td>
              <td>{sms.type === 'voice' ? `🎤 ${sms.path}` : `/${sms.cmd} ${(sms.cmd_args || []).join(' ')}`}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }
}

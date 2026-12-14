// Requests may also come from other clients (eg speech to text), so refresh the history now and then
const HISTORY_POLL_MS = 10000;

class Assistant extends React.Component {
  static buildProps(api_base_path = '') {
    return {
      key: 'Assistant',
      api_base_path: api_base_path,
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      text: '',
      pending: false,
      // Newest first: {time, source, request, response}, response being what the request called; source is
      // www or who asked for a transcription (missing in entries older than it)
      history: null,
    };
    this.onSubmit = this.onSubmit.bind(this);
    this.fetchHistory = this.fetchHistory.bind(this);
  }

  componentDidMount() {
    this.fetchHistory();
    this.poller = mPoll(this.fetchHistory, HISTORY_POLL_MS);
  }

  componentWillUnmount() {
    this.poller?.stop();
  }

  fetchHistory() {
    mJsonGet(`${this.props.api_base_path}/history`, (history) => this.setState({ history }));
  }

  onSubmit(e) {
    e.preventDefault();
    const text = this.state.text.trim();
    if (!text) {
      return;
    }
    this.setState({ pending: true });
    mJsonPut(`${this.props.api_base_path}/fastmatch`, { text },
      () => {
        this.setState({ pending: false, text: '' });
        this.fetchHistory();
      },
      () => this.setState({ pending: false }));
  }

  renderAction(res) {
    if (res.no_match) {
      return (<span className="text-error">No match: {res.no_match}</span>);
    }
    // What was published; entries from before requests were executed only have the matched args
    const payload = res.mqtt_payload || res.args;
    const shown = Object.keys(payload).length ? JSON.stringify(payload) : '';
    return (<span className="text-ok"><code>{res.mqtt_topic}</code> {shown}</span>);
  }

  renderHistory() {
    if (this.state.history === null) {
      return (<p>Loading history...</p>);
    }
    if (this.state.history.length === 0) {
      return (<p>No requests yet</p>);
    }
    return (
      <table className="plain-table">
        <thead>
          <tr><th>Time</th><th>From</th><th>Request</th><th>Called</th></tr>
        </thead>
        <tbody>
          {this.state.history.map((entry, idx) => (
            <tr key={idx}>
              <td className="text-small">{new Date(entry.time * 1000).toLocaleString()}</td>
              <td className="text-small">{entry.source || ''}</td>
              <td>{entry.request}</td>
              <td>{this.renderAction(entry.response)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    );
  }

  render() {
    return (
      <section>
        <form onSubmit={this.onSubmit}>
          <input
            type="text"
            value={this.state.text}
            placeholder="eg turn on the heating"
            onChange={(e) => this.setState({ text: e.target.value })}
            autoFocus
          />
          <button type="submit" disabled={this.state.pending}>Send</button>
        </form>
        <p className="text-small">Runs the request, if it matches a command.</p>

        <h2>History</h2>
        {this.renderHistory()}

        <p>
          <a href={`${this.props.api_base_path}/debug_cmds`}>Known commands</a>
          {' | '}
          <a href={`${this.props.api_base_path}/debug_svcs`}>Known services</a>
        </p>
      </section>
    );
  }
}

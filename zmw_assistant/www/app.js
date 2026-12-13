// Max requests kept in the results list
const MAX_RESULTS = 20;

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
      // Newest first: what each request would do (the matcher's reply)
      results: [],
    };
    this.onSubmit = this.onSubmit.bind(this);
  }

  onSubmit(e) {
    e.preventDefault();
    const text = this.state.text.trim();
    if (!text) {
      return;
    }
    this.setState({ pending: true });
    mJsonPut(`${this.props.api_base_path}/fastmatch`, { text },
      (res) => {
        this.setState((prev) => ({
          pending: false,
          text: '',
          results: [res, ...prev.results].slice(0, MAX_RESULTS),
        }));
      },
      () => this.setState({ pending: false }));
  }

  renderAction(res) {
    if (res.no_match) {
      return (<span className="text-error">No match: {res.no_match}</span>);
    }
    const args = Object.keys(res.args).length ? JSON.stringify(res.args) : '';
    return (<span className="text-ok"><code>{res.mqtt_topic}</code> {args}</span>);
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
        <p className="text-small">Shows what the request would do, without doing it.</p>

        {this.state.results.length > 0 && (
          <table className="plain-table">
            <thead>
              <tr><th>Request</th><th>Would call</th></tr>
            </thead>
            <tbody>
              {this.state.results.map((res, idx) => (
                <tr key={idx}>
                  <td>{res.text}</td>
                  <td>{this.renderAction(res)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}

        <p>
          <a href={`${this.props.api_base_path}/debug_cmds`}>Known commands</a>
          {' | '}
          <a href={`${this.props.api_base_path}/debug_svcs`}>Known services</a>
        </p>
      </section>
    );
  }
}

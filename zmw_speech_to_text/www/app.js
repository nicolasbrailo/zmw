class SpeechToText extends React.Component {
  static buildProps() {
    return {
      key: 'SpeechToText',
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      history: null,
    };
    this.fetchHistory = this.fetchHistory.bind(this);
  }

  async componentDidMount() {
    this.fetchHistory();
  }

  on_app_became_visible() {
    this.fetchHistory();
  }

  fetchHistory() {
    mJsonGet('/history', (res) => {
      this.setState({ history: res });
    });
  }

  render() {
    if (!this.state.history) {
      return ( <div className="app-loading">Loading...</div> );
    }

    return (
      <div id="SpeechToTextContainer">
        <h3>
          <img src="/favicon.ico" alt="Speech to text service" />
          Transcription History
        </h3>
        {this.state.history.length === 0 ? (
          <p>No transcriptions yet</p>
        ) : (
          <ul>
            {this.state.history.map((entry, idx) => (
              <li key={idx}>
                <div className="entry-head">
                  {/* Who asked: http, sms, or what an MQTT request said (eg homeboard/kitchen) */}
                  <span className="entry-title">
                    {entry.source}
                  </span>
                  {entry.req_id != null && (
                    <span className="entry-meta">
                      request {String(entry.req_id)}
                    </span>
                  )}
                  {entry.transcription_purpose != null && (
                    <span className="entry-meta">
                      for {entry.transcription_purpose}
                    </span>
                  )}
                  {entry.transcribe_s != null && (
                    <span className="entry-meta">
                      {entry.transcribe_s.toFixed(2)}s for {entry.audio_s.toFixed(1)}s of audio
                    </span>
                  )}
                  {entry.file && (
                    <span className="entry-meta" title={entry.file}>
                      {entry.file_downloadable
                        ? <a href={`/audio?path=${encodeURIComponent(entry.file)}`} download>
                            {entry.file_shown || entry.file}
                          </a>
                        : (entry.file_shown || entry.file)}
                    </span>
                  )}
                </div>
                <div className="entry-body">
                  {entry.error
                    ? <span className="text-error">Failed: {entry.error}</span>
                    : (entry.text || <em className="text-secondary">(empty)</em>)}
                </div>
              </li>
            ))}
          </ul>
        )}
      </div>
    )
  }
}

z2mStartReactApp('#app_root', SpeechToText);

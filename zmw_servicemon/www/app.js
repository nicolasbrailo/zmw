function _formatDate(timestamp) {
  const d = new Date(timestamp);
  return `${d.getDate()}/${d.getMonth()+1} ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}:${String(d.getSeconds()).padStart(2,'0')}`;
}

function _timeAgo(timestamp) {
  const mins = Math.round((Date.now() - new Date(timestamp)) / 60000);
  if (mins < 60) return `${mins}m ago`;
  if (mins < 48 * 60) return `${Math.round(mins / 60)}h ago`;
  return `${Math.round(mins / 60 / 24)} days ago`;
}

// lastRun is {time, result} (result: success, running, or why it failed), or null if the journal has no run
function timerStatus(lastRun) {
  if (!lastRun) return 'Timer - no run in the journal';
  const when = `${_formatDate(lastRun.time)} (${_timeAgo(lastRun.time)})`;
  if (lastRun.result === 'running') return `Timer - running since ${when}`;
  if (lastRun.result === 'success') return `Timer - last run ${when}`;
  return `Timer - failed ${when}: ${lastRun.result}`;
}

function _formatBytesPerSec(bytes) {
  if (bytes < 1024) return `${bytes} B/s`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB/s`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB/s`;
}

function _formatUptime(secs) {
  const hours = Math.floor(secs / 3600);
  if (hours < 48) return `${hours}h`;
  return `${Math.floor(hours / 24)} days`;
}

// Usage over 90% is critical, like Beszel's default
function _pctCell(pct) {
  return <span className={pct >= 90 ? 'text-error' : ''}>{Math.round(pct)}%</span>;
}

class ServiceMonitor extends React.Component {
  static buildProps() {
    return {
      key: "ServiceMonitor",
    };
  }

  constructor(props) {
    super(props);
    this.state = {
      services: null,
      systemdServicesStdout: null,
      monitoredSystemdServices: null,
      homelab: null,
      uptimeStdout: null,
      recentErrors: null,
    };
  }

  componentDidMount() {
    this.on_app_became_visible();
  }

  on_app_became_visible() {
    mJsonGet('/ls', (data) => {
      this.setState({ services: data });
    });
    mJsonGet('/recent_errors', (data) => {
      this.setState({ recentErrors: data });
    });
    mJsonGet('/systemd_services_status', (data) => {
      this.setState({ monitoredSystemdServices: data });
    });
    mJsonGet('/homelab', (data) => {
      this.setState({ homelab: data });
    });
    mTextGet('/systemd_status',
      (stdout) => { this.setState({ systemdServicesStdout: stdout }); });
    mTextGet('/system_uptime',
      (stdout) => { this.setState({ uptimeStdout: stdout }); });
  }

  isStale(lastSeen) {
    if (!lastSeen) return true;
    // Convert "YYYY-MM-DD HH:mm:ss.microsec" → timestamp
    const last = new Date(lastSeen.replace(" ", "T"));
    const now = new Date();
    const diffMs = now - last;
    const diffMinutes = diffMs / 1000 / 60;
    return diffMinutes > 5;
  }

  formatServiceName(srv) {
    let name = srv.name;
    if (name.startsWith('Zmw')) {
      name = name.slice(3);
    }
    if (srv.www) {
      try {
        const url = new URL(srv.www);
        const port = url.port || (url.protocol === 'https:' ? '443' : '80');
        name = `${name}:${port}`;
      } catch (e) {}
    }
    return name;
  }

  renderServices() {
    if (!this.state.services) return <div>Loading services...</div>;

    const services = Object.values(this.state.services);
    const total = services.length;
    const running = services.filter(srv => !this.isStale(srv.last_seen)).length;
    const unhealthy = total - running;
    let statusSummary = `${running} out of ${total} services up and running`;
    if (unhealthy > 0) {
      statusSummary += `, ${unhealthy} service${unhealthy > 1 ? 's' : ''} unhealthy`;
    }

    return <section id="zmw_services" className="card">
      <h3>ZMW Services</h3>
        <p>{statusSummary}</p>
        <div className="card-grid">
        {services.map((srv) => (
          <div key={srv.name} className="card">
            <h4>
            {srv.www ? (
              <a href={srv.www} target="_blank" rel="noopener noreferrer">
                <img src={`${srv.www}/favicon.ico`} className="icon-large" />
                {this.formatServiceName(srv)}
              </a>
            ) : (
              <strong>{this.formatServiceName(srv)}</strong>
            )}
            </h4>

            {this.isStale(srv.last_seen) ? (
              <div className="text-small text-error">Not running</div>
            ) : (
              <div className="text-small text-ok">Running</div>
            )}

            {(srv.methods && (srv.methods.length > 0) && (
            <div className="text-small text-secondary">
              <em>Methods:</em> {srv.methods.join(", ")}
            </div>
            ))}

            {srv.www && (
              <a href={`${srv.www}/svc_logs.html`} target="_blank" rel="noopener noreferrer"
                 className="card-corner">
                📜 Logs
              </a>
            )}
          </div>
        ))}
        </div>
      </section>
  }

  renderMonitoredSystemdServices() {
    if (!this.state.monitoredSystemdServices) return null;
    if (this.state.monitoredSystemdServices.length === 0) return null;

    // Remote units have no state yet: list them after the local ones, by host, out of the summary
    const all = this.state.monitoredSystemdServices;
    const local = all.filter(srv => !srv.remote).sort((a, b) => a.name.localeCompare(b.name));
    const remoteByHost = {};
    for (const srv of all.filter(srv => srv.remote)) {
      (remoteByHost[srv.host] = remoteByHost[srv.host] || []).push(srv);
    }
    const total = local.length;
    const running = local.filter(srv => srv.running).length;
    // A timer with no run in the journal isn't known to be unhealthy
    const unhealthy = local.filter(srv => srv.running === false).length;
    let statusSummary = `${running} out of ${total} services up and running`;
    if (unhealthy > 0) {
      statusSummary += `, ${unhealthy} service${unhealthy > 1 ? 's' : ''} unhealthy`;
    }

    return <section id="monitored_systemd_services" className="card">
      <h3>Monitored Systemd non-ZMW Services</h3>
        <p>{statusSummary}</p>
        {this.renderSystemdServiceCards(local)}
        {Object.entries(remoteByHost).map(([host, services]) => (
          <React.Fragment key={host}>
            <hr/>
            <h3>Remote services for {host}</h3>
            {this.renderSystemdServiceCards(services)}
          </React.Fragment>
        ))}
      </section>
  }

  renderSystemdServiceCards(services) {
    return <div className="card-grid">
        {services.map((srv) => (
          <div key={srv.name} className="card">
            <h4>
              <strong>{srv.remote ? srv.name.slice(srv.host.length + 1) : srv.name}</strong>
            </h4>

            <div className={srv.running === null ? 'text-small' : (srv.running ? 'text-small text-ok' : 'text-small text-error')}>
              {srv.timer ? timerStatus(srv.last_run) : srv.status}
            </div>

            <a href={`/systemd_logs?service=${encodeURIComponent(srv.name)}`} target="_blank" rel="noopener noreferrer"
               className="card-corner">
              Logs
            </a>
          </div>
        ))}
        </div>
  }

  renderHomelab() {
    if (!this.state.homelab) return null;
    if (this.state.homelab.error) {
      return <section id="homelab" className="card">
        <h3>Homelab</h3>
        <p className="text-error">{this.state.homelab.error}</p>
      </section>;
    }
    const systems = this.state.homelab.systems;
    if (systems.length === 0) return null;

    const problems = systems.flatMap(sys => [
      ...(sys.failed_units || []).map(unit => `${sys.name}: unit ${unit} failed`),
      ...(sys.unhealthy_pools || []).map(pool => `${sys.name}: pool ${pool.name} is ${pool.health}` +
                                         (pool.bad_devices.length ? `, bad devices: ${pool.bad_devices.join(', ')}` : '')),
      ...(sys.unhealthy_containers || []).map(name => `${sys.name}: container ${name} is unhealthy`),
    ]);
    return <section id="homelab" className="card">
      <h3>Homelab</h3>
      <table className="plain-table">
        <thead>
          <tr>
            <th>System</th><th>Memory</th><th>Disk</th><th>SMART</th><th>Load Avg</th><th>Net</th><th>Temp</th>
            <th>Services</th><th>Updates</th><th>Uptime</th>
          </tr>
        </thead>
        <tbody>
          {systems.map(sys => this.renderHomelabSystem(sys, this.state.homelab.hub_url))}
        </tbody>
      </table>
      {problems.length > 0 && (
        <div>
          <p className="text-error">Problems:</p>
          <ul>{problems.map(problem => <li key={problem}>{problem}</li>)}</ul>
        </div>
      )}
    </section>;
  }

  renderHomelabSystem(sys, hubUrl) {
    const name = <a href={`${hubUrl}/system/${sys.id}`} target="_blank" rel="noopener noreferrer">{sys.name}</a>;
    if (sys.status !== 'up') {
      // Beszel's timestamps are "YYYY-MM-DD HH:mm:ss.sssZ"
      const updated = sys.updated.replace(' ', 'T');
      return <tr key={sys.name}>
        <td>{name}</td>
        <td colSpan={9} className="text-error">{sys.status}, last report {_formatDate(updated)} ({_timeAgo(updated)})</td>
      </tr>;
    }

    const load = sys.load_avg || [];
    // A load over 90% of the threads is critical, like Beszel's default
    const loadCrit = sys.threads && Math.max(...load) / sys.threads >= 0.9;
    const [numServices, numFailed] = sys.services || [];
    const [numUpdates, numSecurity] = sys.updates || [];
    const badDisks = sys.disks.filter(disk => disk.state !== 'PASSED');
    const diskTemps = sys.disks.map(disk => disk.temp).filter(temp => temp);
    return <tr key={sys.name}>
      <td className="text-ok">{name}</td>
      <td>{sys.mem_pct != null && _pctCell(sys.mem_pct)}</td>
      <td>
        {sys.disk_pct != null && <div className="text-small">Root: {_pctCell(sys.disk_pct)}</div>}
        {Object.entries(sys.extra_fs_pct).map(([fs, pct]) => (
          <div key={fs} className="text-small">{fs}: {_pctCell(pct)}</div>
        ))}
      </td>
      <td>
        {sys.disks.length > 0 && badDisks.length === 0 && (
          <div className="text-small">
            {sys.disks.length} OK{diskTemps.length > 0 && `, max ${Math.max(...diskTemps)}°C`}
          </div>
        )}
        {badDisks.map(disk => (
          <div key={disk.name} className="text-small text-error">{disk.name} ({disk.model}): {disk.state || 'unknown'}</div>
        ))}
      </td>
      <td className={loadCrit ? 'text-error' : ''}>{load.map(la => la.toFixed(2)).join(' ')}</td>
      <td>{sys.net_bytes_per_sec != null && _formatBytesPerSec(sys.net_bytes_per_sec)}</td>
      <td>{sys.temp ? `${Math.round(sys.temp)}°C` : ''}</td>
      <td>
        {numServices}
        {numFailed > 0 && <span className="text-error">, {numFailed} failed</span>}
      </td>
      <td>
        {numUpdates || ''}
        {numSecurity > 0 && <span className="text-error"> ({numSecurity} security)</span>}
      </td>
      <td>{sys.uptime_secs != null && _formatUptime(sys.uptime_secs)}</td>
    </tr>;
  }

  renderSystemdStatus() {
    let statusSummary = null;
    if (this.state.systemdServicesStdout) {
      const lines = this.state.systemdServicesStdout.split('\n').filter(line => line.trim());
      const total = lines.length;
      const running = lines.filter(line => line.includes('active') && line.includes('running')).length;
      const unhealthy = total - running;
      statusSummary = `${running} out of ${total} services up and running`;
      if (unhealthy > 0) {
        statusSummary += `, ${unhealthy} service${unhealthy > 1 ? 's' : ''} unhealthy`;
      }
    }

    return <section id="systemd_status" className="card">
      <h3>Systemd services status</h3>
      {!this.state.systemdServicesStdout ? (
        <div className="app-loading">Loading systemd status...</div>
      ):(
        <div>
          <p>{statusSummary}</p>
          { this.state.uptimeStdout && <p>{this.state.uptimeStdout}</p> }
          <pre dangerouslySetInnerHTML={{__html: this.state.systemdServicesStdout}}></pre>
        </div>
      )}
    </section>
  }

  clearRecentErrors() {
    mJsonGet('/recent_errors_clear', () => {
      mJsonGet('/recent_errors', (data) => {
        this.setState({ recentErrors: data });
      });
    });
  }

  simulateError() {
    mJsonGet('/recent_errors_test_new', () => {
      mJsonGet('/recent_errors', (data) => {
        this.setState({ recentErrors: data });
      });
    });
  }

  renderRecentErrors() {
    if (!this.state.recentErrors) return <div>Loading errors...</div>;

    const errors = this.state.recentErrors;
    if (errors.length === 0) {
      return <section id="journal_errors" className="card">
        <h3>Recent Errors ({errors.length})</h3>
        <button onClick={() => this.simulateError()}>Simulate error</button>
        <p>No errors detected! All services running cleanly.</p>
      </section>;
    }

    return (
      <section id="journal_errors" className="card">
      <h3>Recent Errors ({errors.length})</h3>
      <button onClick={() => this.clearRecentErrors()}>Clear</button>
      <button onClick={() => this.simulateError()}>Simulate error</button>
      <table>
        <tbody>
          {errors.slice().reverse().map((err, idx) => {
            const priorityColors = {
              'EMERG': '#ff0000',
              'ALERT': '#ff3300',
              'CRIT': '#ff6600',
              'ERR': '#ff9900',
              'WARNING': '#ffcc00'
            };
            const priorityText = {
              'EMERG': 'EMRG',
              'ALERT': 'ALRT',
              'CRIT': 'CRIT',
              'ERR': 'ERRR',
              'WARNING': 'WARN',
            };
            return (
              <tr key={idx}>
                <td>{_formatDate(err.timestamp)}</td>
                <td>{err.service}</td>
                <td style={{ color: priorityColors[err.priority_name] || '#999' }}>
                  {priorityText[err.priority_name] || err.priority_name}
                </td>
                <td className="journal-entry">{err.message}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>);
  }

  render() {
    return (
      <div id="ServiceMonitorContainer">
        {this.renderServices()}
        {this.renderSystemdStatus()}
        {this.renderMonitoredSystemdServices()}
        {this.renderHomelab()}
        {this.renderRecentErrors()}
      </div>
    );
  }
};

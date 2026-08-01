/* AI Test Automation Platform - browser client */
(function () {
  'use strict';

  var $ = function (id) { return document.getElementById(id); };
  var form = $('runForm');
  var runBtn = $('runBtn');
  var consoleEl = $('console');
  var stagesEl = $('stages');
  var barFill = $('barFill');
  var runState = $('runState');
  var results = $('results');
  var source = null;

  // ---------------------------------------------------------------- health
  function chip(text, cls) {
    return '<span class="chip ' + (cls || '') + '">' + text + '</span>';
  }

  fetch('/api/health').then(function (r) { return r.json(); }).then(function (h) {
    var out = '';
    out += chip(
      (h.llm_available ? '● ' : '○ ') + h.provider + (h.model ? ' · ' + h.model : ''),
      h.llm_available ? 'ok' : 'warn'
    );
    out += chip(h.node ? '● Node' : '○ Node missing', h.node ? 'ok' : 'bad');
    out += chip(
      h.playwright_deps ? '● Playwright' : '○ Playwright installs on first run',
      h.playwright_deps ? 'ok' : 'warn'
    );
    out += chip(
      h.browsers ? '● ' + h.browser : '○ browser downloads on first run',
      h.browsers ? 'ok' : 'warn'
    );
    $('health').innerHTML = out;
    if (!h.llm_available) {
      log('No LLM reachable (' + h.provider + '). Runs will use the built-in deterministic parser.', 'err');
      log('Set LLM_PROVIDER / model in .env, or start Ollama, to enable AI generation.', '');
    }
  }).catch(function () {
    $('health').innerHTML = chip('backend unreachable', 'bad');
  });

  // ------------------------------------------------------------ file drop
  var drop = $('drop'), excel = $('excel'), dropText = $('dropText');
  drop.addEventListener('click', function () { excel.click(); });
  ['dragenter', 'dragover'].forEach(function (e) {
    drop.addEventListener(e, function (ev) { ev.preventDefault(); drop.classList.add('over'); });
  });
  ['dragleave', 'drop'].forEach(function (e) {
    drop.addEventListener(e, function (ev) { ev.preventDefault(); drop.classList.remove('over'); });
  });
  drop.addEventListener('drop', function (ev) {
    if (ev.dataTransfer.files.length) { excel.files = ev.dataTransfer.files; showFile(); }
  });
  excel.addEventListener('change', showFile);
  function showFile() {
    if (excel.files && excel.files[0]) {
      dropText.innerHTML = '📄 <b>' + excel.files[0].name + '</b><br><small>click to replace</small>';
      drop.classList.add('filled');
    }
  }

  // ---------------------------------------------------------------- logging
  function log(message, cls) {
    if (consoleEl.dataset.fresh !== '1') { consoleEl.textContent = ''; consoleEl.dataset.fresh = '1'; }
    var line = document.createElement('span');
    if (cls) line.className = cls;
    line.textContent = message + '\n';
    consoleEl.appendChild(line);
    consoleEl.scrollTop = consoleEl.scrollHeight;
  }

  function setStage(stage, progress) {
    var items = stagesEl.querySelectorAll('li');
    var hit = false;
    items.forEach(function (li) {
      if (li.dataset.stage === stage) { li.className = 'active'; hit = true; }
      else if (!hit) { li.className = 'done'; }
      else { li.className = ''; }
    });
    barFill.style.width = Math.max(progress || 0, 4) + '%';
  }

  function reset() {
    consoleEl.dataset.fresh = '';
    consoleEl.textContent = '';
    results.hidden = true;
    barFill.style.width = '0';
    stagesEl.querySelectorAll('li').forEach(function (li) { li.className = ''; });
  }

  // ------------------------------------------------------------------ run
  form.addEventListener('submit', function (ev) {
    ev.preventDefault();
    if (source) source.close();
    reset();

    var data = new FormData(form);
    data.set('headless', form.headless.checked ? 'true' : 'false');
    data.set('dry_run', form.dry_run.checked ? 'true' : 'false');
    if (!excel.files || !excel.files.length) data.delete('excel');

    runBtn.disabled = true;
    runBtn.textContent = 'Running…';
    runState.textContent = 'starting';
    runState.className = 'chip warn';
    log('Submitting run…', 'stage');

    fetch('/api/runs', { method: 'POST', body: data })
      .then(function (r) {
        if (!r.ok) return r.json().then(function (e) { throw new Error(e.detail || r.statusText); });
        return r.json();
      })
      .then(function (res) { listen(res.run_id); })
      .catch(function (err) {
        log('Failed to start: ' + err.message, 'err');
        finish('error');
      });
  });

  function listen(runId) {
    runState.textContent = 'running · ' + runId;
    source = new EventSource('/api/runs/' + runId + '/events');
    source.onmessage = function (ev) {
      var e = JSON.parse(ev.data);
      if (e.type === 'stage') { setStage(e.stage, e.progress); log('▸ ' + e.message, 'stage'); }
      else if (e.type === 'log') {
        var cls = /error|failed|✗/i.test(e.message) ? 'err' : (/passed|✓|ready/i.test(e.message) ? 'ok' : '');
        log(e.message, cls);
      } else if (e.type === 'done') {
        source.close();
        showSummary(runId, e.summary);
        finish(e.status);
      }
    };
    source.onerror = function () {
      if (source.readyState === EventSource.CLOSED) return;
      log('Lost the event stream - polling for the final result…', 'err');
      source.close();
      fetch('/api/runs/' + runId).then(function (r) { return r.json(); }).then(function (s) {
        if (s.status) { showSummary(runId, s); finish(s.status); }
      });
    };
  }

  function finish(status) {
    runBtn.disabled = false;
    runBtn.textContent = 'Run tests';
    runState.textContent = status;
    runState.className = 'chip ' + (status === 'passed' ? 'ok' : (status === 'failed' || status === 'error' ? 'bad' : ''));
    barFill.style.width = '100%';
    stagesEl.querySelectorAll('li').forEach(function (li) { if (li.className === 'active') li.className = 'done'; });
    loadHistory();
  }

  function showSummary(runId, s) {
    if (!s || !s.total) {
      if (s && s.error) log(s.error, 'err');
      if (!s || !s.report_path) return;
    }
    $('sTotal').textContent = s.total || 0;
    $('sPass').textContent = s.passed || 0;
    $('sFail').textContent = s.failed || 0;
    $('sTime').textContent = ((s.duration_ms || 0) / 1000).toFixed(1) + 's';
    $('linkReport').href = '/api/runs/' + runId + '/report';
    $('linkExcel').href = '/api/runs/' + runId + '/excel';
    $('linkSpec').href = '/api/runs/' + runId + '/spec';
    $('preview').src = '/runs/' + runId + '/report.html';
    results.hidden = false;
  }

  // -------------------------------------------------------------- history
  function loadHistory() {
    fetch('/api/runs?limit=15').then(function (r) { return r.json(); }).then(function (rows) {
      var tbody = document.querySelector('#historyTable tbody');
      if (!rows.length) { tbody.innerHTML = '<tr><td colspan="6" class="muted">No runs yet.</td></tr>'; return; }
      tbody.innerHTML = rows.map(function (r) {
        var status = r.status || 'error';
        return '<tr>' +
          '<td><code>' + r.run_id + '</code></td>' +
          '<td class="muted">' + (r.base_url || '') + '</td>' +
          '<td class="muted">' + (r.started_at || '') + '</td>' +
          '<td><span class="tag ' + status + '">' + status.toUpperCase() + '</span> ' +
            '<span class="muted">' + (r.passed || 0) + '/' + (r.total || 0) + '</span></td>' +
          '<td class="muted">' + ((r.duration_ms || 0) / 1000).toFixed(1) + 's</td>' +
          '<td><a class="btn" href="/api/runs/' + r.run_id + '/report" target="_blank" rel="noopener">Report</a></td>' +
          '</tr>';
      }).join('');
    });
  }

  loadHistory();
})();

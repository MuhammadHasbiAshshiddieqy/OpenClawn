// ── T3 Code Thinking Block, Collapsible Tool Timeline, Checklists, Q&A Options & Inspector ──
const _activeThinkTimers = new Set();

function clearAllThinkingTimers() {
    _activeThinkTimers.forEach(function (id) { clearInterval(id); });
    _activeThinkTimers.clear();
}

function _formatDurMs(ms) {
    const n = Number(ms || 0);
    if (!Number.isFinite(n) || n <= 0) return '0ms';
    if (n >= 1000) return (n / 1000).toFixed(1) + 's';
    return Math.round(n) + 'ms';
}

function _renderDiffHtml(text) {
    const lines = String(text || '').split('\n');
    return lines.map(function (ln) {
        if (ln.indexOf('+') === 0 && ln.indexOf('+++') !== 0) {
            return '<span class="diff-line diff-add">' + escapeHtml(ln) + '</span>';
        }
        if (ln.indexOf('-') === 0 && ln.indexOf('---') !== 0) {
            return '<span class="diff-line diff-del">' + escapeHtml(ln) + '</span>';
        }
        if (ln.indexOf('@@') === 0) {
            return '<span class="diff-line diff-hunk">' + escapeHtml(ln) + '</span>';
        }
        return '<span class="diff-line">' + escapeHtml(ln) + '</span>';
    }).join('');
}

function _thinkSummaryLabel(ms) {
    const sec = Math.max(0.1, Number(ms || 0) / 1000).toFixed(1);
    const tpl = (T.thoughtFor || 'Thought for __D__s').replace('{sec}', '__D__');
    return fillT(tpl, sec);
}

function _startThinkingTimer(det) {
    if (!det) return;
    if (det._thinkTimer) {
        clearInterval(det._thinkTimer);
        _activeThinkTimers.delete(det._thinkTimer);
        det._thinkTimer = null;
    }
    const timerEl = det.querySelector('.think-timer');
    const timerId = setInterval(function () {
        if (!det.isConnected || !det.classList.contains('is-live')) {
            clearInterval(timerId);
            _activeThinkTimers.delete(timerId);
            return;
        }
        const accum = Number(det.dataset.accumMs || 0);
        const hopStart = Number(det.dataset.hopStartedAt || Date.now());
        if (timerEl) timerEl.textContent = ((accum + Math.max(0, Date.now() - hopStart)) / 1000).toFixed(1) + 's';
    }, 100);
    det._thinkTimer = timerId;
    _activeThinkTimers.add(timerId);
}

// Overrides thinking block rendering with T3 Code hairline + shimmer + live timer
function appendThinking(bodyEl, piece) {
    if (!bodyEl || !bodyEl.parentElement) return;
    const wrap = bodyEl.parentElement;
    let det = wrap.querySelector('.think-block');
    if (!det) {
        det = document.createElement('details');
        det.className = 'think-block is-live';
        det.open = true;
        det.dataset.raw = '';
        det.dataset.accumMs = '0';
        det.dataset.hopStartedAt = String(Date.now());
        det.innerHTML =
            '<summary>' +
            '<span class="think-spin"></span>' +
            '<span class="think-label">' + escapeHtml(T.thinkingLabel || 'Thinking…') + '</span>' +
            '<span class="think-timer">0.0s</span>' +
            '</summary>' +
            '<div class="think-body"></div>';
        wrap.insertBefore(det, bodyEl);
        _startThinkingTimer(det);
    } else if (det.classList.contains('done')) {
        det.classList.remove('done');
        det.classList.add('is-live');
        det.open = true;
        det.dataset.hopStartedAt = String(Date.now());
        const label = det.querySelector('.think-label');
        const timerEl = det.querySelector('.think-timer');
        if (label) label.textContent = T.thinkingLabel || 'Thinking…';
        if (timerEl) timerEl.textContent = (Number(det.dataset.accumMs || 0) / 1000).toFixed(1) + 's';
        if (det.dataset.raw) det.dataset.raw += '\n\n';
        _startThinkingTimer(det);
    }
    det.dataset.raw += piece;
    const body = det.querySelector('.think-body');
    if (body) {
        body.innerHTML = renderMarkdown(det.dataset.raw);
        body.scrollTop = body.scrollHeight;
    }
    smartScroll();
}

function collapseThinking(bodyEl, overrideMs) {
    if (!bodyEl || !bodyEl.parentElement) return;
    const det = bodyEl.parentElement.querySelector('.think-block');
    if (!det) return;
    if (det._thinkTimer) {
        clearInterval(det._thinkTimer);
        _activeThinkTimers.delete(det._thinkTimer);
        det._thinkTimer = null;
    }
    if (!det.classList.contains('done')) {
        let totalMs;
        if (overrideMs != null) {
            totalMs = Number(overrideMs);
            det.dataset.accumMs = String(Math.max(0, totalMs));
        } else {
            const accum = Number(det.dataset.accumMs || 0);
            const hopStart = Number(det.dataset.hopStartedAt || Date.now());
            totalMs = accum + Math.max(0, Date.now() - hopStart);
            det.dataset.accumMs = String(totalMs);
        }
        const displayMs = Math.max(100, totalMs);
        det.open = false;
        det.classList.remove('is-live');
        det.classList.add('done');
        const label = det.querySelector('.think-label');
        const timer = det.querySelector('.think-timer');
        if (label) label.textContent = _thinkSummaryLabel(displayMs);
        if (timer) timer.textContent = '';
    }
}

function renderHistoricalThinking(wrapEl, thinkingMs, preview) {
    if (!wrapEl || (!thinkingMs && !preview)) return;
    const bodyEl = wrapEl.querySelector('.msg-body');
    const det = document.createElement('details');
    det.className = 'think-block done';
    det.open = false;
    det.innerHTML =
        '<summary>' +
        '<span class="think-label">' + escapeHtml(_thinkSummaryLabel(thinkingMs || 100)) + '</span>' +
        '</summary>' +
        '<div class="think-body">' + (preview ? renderMarkdown(preview) : '') + '</div>';
    wrapEl.insertBefore(det, bodyEl || null);
}

// ── Inspector state (Files, Trace, Session) ──────────────────────────────
const _inspectorState = {
    files: new Map(), // path -> { path, kind, isDiff, preview }
    trace: [],        // [{ tool, verb, target, ok, summary, duration_ms }]
    todos: [],        // [{ content, status }]
};

const inspectorDrawer = document.getElementById('inspector-drawer');
const inspectorToggleBtn = document.getElementById('inspector-toggle-btn');
const inspectorCloseBtn = document.getElementById('inspector-close-btn');
const inspectorCountEl = document.getElementById('inspector-count');
const inspectorFilesEl = document.getElementById('inspector-files-pane');
const inspectorTraceEl = document.getElementById('inspector-trace-pane');
const inspectorSessionEl = document.getElementById('inspector-session-pane');

function _updateInspectorBadge() {
    if (!inspectorCountEl) return;
    const n = _inspectorState.files.size + _inspectorState.trace.length;
    inspectorCountEl.textContent = n > 0 ? String(n) : '';
    inspectorCountEl.hidden = n === 0;
}

function renderInspector() {
    _updateInspectorBadge();
    if (inspectorFilesEl) {
        if (!_inspectorState.files.size) {
            inspectorFilesEl.innerHTML = '<div class="muted inspector-empty">' +
                escapeHtml(T.inspectorEmptyFiles || 'No files touched in this session yet.') + '</div>';
        } else {
            inspectorFilesEl.innerHTML = '';
            _inspectorState.files.forEach(function (f) {
                const det = document.createElement('details');
                det.className = 'inspector-file-item';
                const dlUrl = '/workspace/download?path=' + encodeURIComponent(f.path) +
                    '&session_id=' + encodeURIComponent(form.session_id.value || '');
                det.innerHTML =
                    '<summary>' +
                    '<span class="insp-kind insp-' + escapeHtml(f.kind) + '">' + escapeHtml(f.kind) + '</span>' +
                    '<code class="insp-path">' + escapeHtml(f.path) + '</code>' +
                    (f.kind === 'created' || f.kind === 'edited'
                        ? '<a href="' + dlUrl + '" download class="insp-dl" title="Download">↓</a>'
                        : '') +
                    '</summary>' +
                    (f.preview
                        ? '<pre class="insp-preview' + (f.isDiff ? ' diff-block' : '') + '">' +
                          (f.isDiff ? _renderDiffHtml(f.preview) : escapeHtml(f.preview)) + '</pre>'
                        : '');
                inspectorFilesEl.appendChild(det);
            });
        }
    }
    if (inspectorTraceEl) {
        if (!_inspectorState.trace.length) {
            inspectorTraceEl.innerHTML = '<div class="muted inspector-empty">' +
                escapeHtml(T.inspectorEmptyTrace || 'No tool calls yet in this session.') + '</div>';
        } else {
            inspectorTraceEl.innerHTML = '';
            _inspectorState.trace.slice(-40).forEach(function (tr) {
                const row = document.createElement('div');
                row.className = 'inspector-trace-item ' + (tr.ok ? 'is-ok' : 'is-err');
                row.innerHTML =
                    '<span class="tool-dot"></span>' +
                    '<strong>' + escapeHtml(tr.verb || tr.tool) + '</strong>' +
                    '<code class="insp-path">' + escapeHtml(tr.target || '') + '</code>' +
                    '<span class="insp-dur">' + escapeHtml(_formatDurMs(tr.duration_ms)) + '</span>';
                inspectorTraceEl.appendChild(row);
            });
        }
    }
    if (inspectorSessionEl) {
        const sid = (form && form.session_id && form.session_id.value) || '—';
        const todoHtml = _inspectorState.todos.length
            ? _buildChecklistInnerHtml(_inspectorState.todos)
            : '<div class="muted inspector-empty">—</div>';
        inspectorSessionEl.innerHTML =
            '<div class="insp-kv"><span>Role</span><code>' + escapeHtml(activeRole || '') + '</code></div>' +
            '<div class="insp-kv"><span>Session</span><code class="insp-path">' + escapeHtml(sid) + '</code></div>' +
            '<div class="insp-kv"><span>Mode</span><code>' + escapeHtml(window.openclawnPlanMode ? 'plan' : (modeSelect ? modeSelect.value : 'single')) + '</code></div>' +
            '<div class="insp-section-title">' + escapeHtml(T.checklistTitle || 'Plan Checklist') + '</div>' +
            todoHtml;
    }
}

function resetInspector() {
    _inspectorState.files.clear();
    _inspectorState.trace = [];
    _inspectorState.todos = [];
    renderInspector();
}

function recordInspectorFile(path, kind, preview, isDiff) {
    if (!path) return;
    _inspectorState.files.set(path, {
        path: String(path),
        kind: kind || 'read',
        preview: preview ? String(preview).slice(0, 2000) : '',
        isDiff: !!isDiff,
    });
    renderInspector();
}

function setInspectorOpen(open) {
    if (!inspectorDrawer) return;
    inspectorDrawer.hidden = !open;
    document.body.classList.toggle('inspector-open', !!open);
    if (inspectorToggleBtn) inspectorToggleBtn.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) renderInspector();
}

if (inspectorToggleBtn) {
    inspectorToggleBtn.addEventListener('click', function () {
        setInspectorOpen(inspectorDrawer ? inspectorDrawer.hidden : false);
    });
}
if (inspectorCloseBtn) {
    inspectorCloseBtn.addEventListener('click', function () { setInspectorOpen(false); });
}
document.querySelectorAll('.inspector-tab').forEach(function (tab) {
    tab.addEventListener('click', function () {
        const target = tab.dataset.tab;
        document.querySelectorAll('.inspector-tab').forEach(function (t) {
            const act = t === tab;
            t.classList.toggle('active', act);
            t.setAttribute('aria-selected', act ? 'true' : 'false');
        });
        if (inspectorFilesEl) inspectorFilesEl.hidden = target !== 'files';
        if (inspectorTraceEl) inspectorTraceEl.hidden = target !== 'trace';
        if (inspectorSessionEl) inspectorSessionEl.hidden = target !== 'session';
    });
});

// ── T3 Code Collapsible Tool Timeline & Work Grouping ────────────────────
function _updateWorkGroupSummary(groupEl) {
    if (!groupEl) return;
    const rows = groupEl.querySelectorAll('.tool-row');
    let totalMs = 0;
    let running = 0;
    let failed = 0;
    rows.forEach(function (r) {
        totalMs += Number(r.dataset.durationMs || 0);
        if (r.classList.contains('is-running')) running += 1;
        if (r.classList.contains('is-error')) failed += 1;
    });
    groupEl.classList.toggle('is-running', running > 0);
    groupEl.classList.toggle('is-error', failed > 0);
    groupEl.classList.toggle('is-done', running === 0 && failed === 0 && rows.length > 0);
    const tpl = (T.exploredCount || 'Explored __D__ action(s)').replace('{n}', '__D__');
    const lbl = groupEl.querySelector('.wg-label');
    const dur = groupEl.querySelector('.wg-dur');
    if (lbl) lbl.textContent = fillT(tpl, String(rows.length));
    if (dur) dur.textContent = running > 0 ? (T.toolRunning || 'running') : _formatDurMs(totalMs);
}

function _buildToolRowEl(ev) {
    const row = document.createElement('details');
    row.className = 'tool-row is-running';
    if (ev.call_id) row.dataset.callId = String(ev.call_id);
    row.dataset.tool = String(ev.tool || '');
    row.dataset.category = String(ev.category || 'other');
    row.dataset.durationMs = '0';
    const verb = ev.verb || ev.tool || 'Tool';
    const target = ev.target || '';
    row.innerHTML =
        '<summary class="tr-head">' +
        '<span class="tool-dot"></span>' +
        '<span class="tr-verb">' + escapeHtml(verb) + '</span>' +
        (target ? '<code class="tr-target">' + escapeHtml(target) + '</code>' : '') +
        (ev.trusted ? '<span class="tr-chip tr-trusted">trusted</span>' : '') +
        (ev.replayed ? '<span class="tr-chip">replayed</span>' : '') +
        '<span class="tr-summary muted">' + escapeHtml(T.toolRunning || 'running') + '</span>' +
        '<span class="tr-dur"></span>' +
        '</summary>' +
        '<div class="tr-body"></div>';
    return row;
}

function handleToolStart(ev, wrapEl) {
    if (!ev || !wrapEl) return;
    const bodyEl = wrapEl.querySelector('.msg-body');
    const insertBefore = bodyEl || null;
    const cat = String(ev.category || 'other');
    const row = _buildToolRowEl(ev);
    if (cat === 'read' || cat === 'search') {
        const prev = insertBefore ? insertBefore.previousElementSibling : wrapEl.lastElementChild;
        let group = prev && prev.classList && prev.classList.contains('work-group') ? prev : null;
        if (!group) {
            group = document.createElement('details');
            group.className = 'work-group is-running';
            group.open = false;
            group.innerHTML =
                '<summary class="wg-head">' +
                '<span class="tool-dot"></span>' +
                '<span class="wg-label"></span>' +
                '<span class="wg-dur muted"></span>' +
                '</summary>' +
                '<div class="wg-list"></div>';
            wrapEl.insertBefore(group, insertBefore);
        }
        group.querySelector('.wg-list').appendChild(row);
        _updateWorkGroupSummary(group);
    } else {
        wrapEl.insertBefore(row, insertBefore);
    }
    smartScroll();
    return row;
}

function handleToolDone(ev, wrapEl) {
    if (!ev || !wrapEl) return;
    let row = null;
    const rows = wrapEl.querySelectorAll('.tool-row');
    if (ev.call_id) {
        for (let i = rows.length - 1; i >= 0; i--) {
            if (rows[i].dataset.callId === String(ev.call_id)) { row = rows[i]; break; }
        }
    } else if (ev.tool) {
        for (let i = rows.length - 1; i >= 0; i--) {
            if (rows[i].classList.contains('is-running') && rows[i].dataset.tool === String(ev.tool)) {
                row = rows[i];
                break;
            }
        }
    }
    if (!row) {
        row = handleToolStart(ev, wrapEl);
    }
    if (!row) return;
    const ok = ev.ok !== false;
    row.classList.remove('is-running');
    row.classList.toggle('is-done', ok);
    row.classList.toggle('is-error', !ok);
    const durMs = Number(ev.duration_ms || 0);
    row.dataset.durationMs = String(durMs);

    const sumEl = row.querySelector('.tr-summary');
    const durEl = row.querySelector('.tr-dur');
    if (sumEl) {
        const bits = [];
        if (ev.exit_code !== null && ev.exit_code !== undefined) bits.push('exit ' + ev.exit_code);
        else if (ev.summary) bits.push(String(ev.summary));
        else bits.push(ok ? 'ok' : (T.toolFailed || 'failed'));
        sumEl.textContent = bits.join(' · ');
    }
    if (durEl) durEl.textContent = _formatDurMs(durMs);

    const body = row.querySelector('.tr-body');
    if (body) {
        if (ev.preview) {
            if (ev.is_diff) {
                body.innerHTML = '<pre class="terminal-out diff-block">' + _renderDiffHtml(ev.preview) + '</pre>';
            } else {
                body.innerHTML = '<pre class="terminal-out">' + escapeHtml(ev.preview) + '</pre>';
            }
        } else {
            body.innerHTML = '<div class="muted">' + escapeHtml(ev.summary || (ok ? 'ok' : 'failed')) + '</div>';
        }
    }
    const group = row.closest('.work-group');
    if (!ok) {
        row.open = true;
        if (group) group.open = true;
    }
    if (group) _updateWorkGroupSummary(group);

    _inspectorState.trace.push({
        tool: ev.tool || '',
        verb: ev.verb || ev.tool || '',
        target: ev.target || '',
        ok,
        summary: ev.summary || '',
        duration_ms: durMs,
    });
    if (ev.file_path) {
        recordInspectorFile(ev.file_path, 'edited', ev.preview || '', !!ev.is_diff);
    } else if (ev.category === 'read' && ev.target) {
        recordInspectorFile(ev.target, 'read', ev.preview || '', false);
    } else {
        renderInspector();
    }
    smartScroll();
}

function finalizeRunningTimeline(wrapEl) {
    if (!wrapEl) return;
    wrapEl.querySelectorAll('.tool-row.is-running').forEach(function (row) {
        row.classList.remove('is-running');
        row.classList.add('is-error');
        const sumEl = row.querySelector('.tr-summary');
        if (sumEl) sumEl.textContent = T.convoStopped || 'stopped';
        const grp = row.closest('.work-group');
        if (grp) _updateWorkGroupSummary(grp);
    });
    wrapEl.querySelectorAll('.subagent-card.is-running').forEach(function (card) {
        card.classList.remove('is-running');
        card.classList.add('is-done');
    });
}

function renderHistoricalTools(wrapEl, tools) {
    if (!wrapEl || !Array.isArray(tools) || !tools.length) return;
    const bodyEl = wrapEl.querySelector('.msg-body');
    const group = document.createElement('details');
    group.className = 'work-group';
    group.open = false;
    group.innerHTML =
        '<summary class="wg-head">' +
        '<span class="tool-dot"></span>' +
        '<span class="wg-label"></span>' +
        '<span class="wg-dur muted"></span>' +
        '</summary>' +
        '<div class="wg-list"></div>';
    const list = group.querySelector('.wg-list');
    tools.forEach(function (t) {
        const row = document.createElement('details');
        const ok = t.ok !== false;
        row.className = 'tool-row ' + (ok ? 'is-done' : 'is-error');
        row.dataset.durationMs = String(Number(t.duration_ms || 0));
        row.innerHTML =
            '<summary class="tr-head">' +
            '<span class="tool-dot"></span>' +
            '<span class="tr-verb">' + escapeHtml(t.verb || t.tool || 'Tool') + '</span>' +
            (t.target ? '<code class="tr-target">' + escapeHtml(t.target) + '</code>' : '') +
            '<span class="tr-summary muted">' + escapeHtml(t.summary || '') + '</span>' +
            '<span class="tr-dur">' + escapeHtml(_formatDurMs(t.duration_ms || 0)) + '</span>' +
            '</summary>';
        list.appendChild(row);
        _inspectorState.trace.push({
            tool: t.tool || '',
            verb: t.verb || t.tool || '',
            target: t.target || '',
            ok,
            summary: t.summary || '',
            duration_ms: Number(t.duration_ms || 0),
        });
    });
    _updateWorkGroupSummary(group);
    wrapEl.insertBefore(group, bodyEl || null);
    renderInspector();
}

// ── Live `todo_write` Checklist Card ─────────────────────────────────────
function _buildChecklistInnerHtml(items) {
    const arr = Array.isArray(items) ? items : [];
    const total = arr.length;
    const done = arr.filter(function (i) { return i.status === 'completed'; }).length;
    const pct = total ? Math.round((done / total) * 100) : 0;
    const rows = arr.map(function (it) {
        const st = it.status === 'completed' ? 'done' : (it.status === 'in_progress' ? 'active' : 'pending');
        const icon = st === 'done' ? '✓' : (st === 'active' ? '◔' : '○');
        return '<div class="chk-row chk-' + st + '">' +
            '<span class="chk-ico">' + icon + '</span>' +
            '<span class="chk-text">' + escapeHtml(it.content || '') + '</span>' +
            '</div>';
    }).join('');
    return '<div class="chk-head">' +
        '<strong>' + escapeHtml(T.checklistTitle || 'Plan Checklist') + '</strong>' +
        '<span class="chk-count">' + done + '/' + total + '</span>' +
        '</div>' +
        '<div class="chk-bar"><div class="chk-fill" style="width:' + pct + '%"></div></div>' +
        '<div class="chk-items">' + rows + '</div>';
}

function handleTodoUpdate(ev, wrapEl) {
    const items = (ev && Array.isArray(ev.items)) ? ev.items : [];
    if (!items.length || !wrapEl) return;
    _inspectorState.todos = items;
    let card = wrapEl.querySelector('.plan-checklist');
    if (!card) {
        card = document.createElement('div');
        card.className = 'plan-checklist';
        wrapEl.insertBefore(card, wrapEl.querySelector('.msg-body') || null);
    }
    card.innerHTML = _buildChecklistInnerHtml(items);
    renderInspector();
    smartScroll();
}

// ── Interactive `ask_user` Option Buttons ────────────────────────────────
function renderQuestionOptions(options, wrapEl) {
    if (!Array.isArray(options) || !options.length || !wrapEl) return;
    const box = document.createElement('div');
    box.className = 'question-options';
    options.forEach(function (opt) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'question-opt-btn';
        btn.textContent = String(opt);
        btn.addEventListener('click', async function () {
            const val = String(opt);
            const allBtns = box.querySelectorAll('button');
            allBtns.forEach(function (b) { b.disabled = true; });
            btn.classList.add('is-picked');
            const fd = new URLSearchParams({ session_id: form.session_id.value, answer: val });
            try {
                const resp = await fetch('/answer', {
                    method: 'POST',
                    headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
                    body: fd,
                });
                const data = await resp.json().catch(function () { return {}; });
                if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
                if (typeof userBubble === 'function') userBubble(val);
                if (typeof endAnswerMode === 'function') endAnswerMode();
                if (typeof showStatus === 'function' && T.statusContinuing) {
                    showStatus('<span class="status-tag think">' + (T.statusWait || 'WAIT') + '</span> ' + T.statusContinuing);
                }
            } catch (err) {
                allBtns.forEach(function (b) { b.disabled = false; });
                btn.classList.remove('is-picked');
                if (typeof toast === 'function') toast(err.message || T.errorDisconnected || 'Failed to send answer', 'error');
            }
        });
        box.appendChild(btn);
    });
    wrapEl.insertBefore(box, wrapEl.querySelector('.msg-body') || null);
    smartScroll();
}

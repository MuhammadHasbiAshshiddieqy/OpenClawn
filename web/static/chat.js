// OpenCLAWN Chat Client — single-agent & multi-agent SSE streaming, history,
// interactive HITL approvals, file drag-drop, and offline-safe markdown rendering.
const { T, SINGLE_ROLE, SINGLE_TITLE, ROLES_META_BE, ROLES_COLORS_BE = {}, CSRF_TOKEN = '', fillT } = window.OPENCLAWN_DATA;
const BUILTIN_ROLE_SET = new Set(['pm', 'dev', 'qa', 'data', 'security']);
const HEX_COLOR_RE = /^#[0-9a-f]{6}$/i;
function customRoleColor(role) {
    if (!role || BUILTIN_ROLE_SET.has(role)) return '';
    const c = ROLES_COLORS_BE[role];
    return typeof c === 'string' && HEX_COLOR_RE.test(c) ? c : '';
}

const form = document.getElementById('chat-form');
const chatBox = document.getElementById('chat-box');
const statusLine = document.getElementById('status-line');
const textarea = form.querySelector('textarea');
const sendBtn = form.querySelector('button[type="submit"]');
const stopBtn = document.getElementById('stop-btn');
const emptyState = document.getElementById('empty');
const budgetMeter = document.getElementById('budget-meter');
const budgetFill = document.getElementById('budget-fill');
const budgetLabel = document.getElementById('budget-label');
const pendingBar = document.getElementById('pending-approvals-bar');
const pendingCount = document.getElementById('pending-approvals-count');
const pendingList = document.getElementById('pending-approvals-list');

// Working directory adaptif per-sesi (divalidasi server-side, fail-closed).
const workdirInput = document.getElementById('workdir-input');
const workdirHidden = document.getElementById('workdir-hidden');
const workdirPick = workdirInput ? workdirInput.closest('.workdir-pick') : null;
let workdirTimer = null;

async function checkWorkdir() {
    if (!workdirPick) return;
    const val = workdirInput.value.trim();
    workdirPick.classList.remove('valid', 'invalid', 'checking');
    if (!val) { workdirInput.title = ''; return; }
    workdirPick.classList.add('checking');
    try {
        const resp = await fetch('/workdir/check?path=' + encodeURIComponent(val));
        const data = await resp.json();
        workdirPick.classList.remove('checking');
        if (data.ok && data.resolved) {
            workdirPick.classList.add('valid');
            workdirInput.title = '✓ ' + data.resolved;
        } else if (!data.ok) {
            workdirPick.classList.add('invalid');
            workdirInput.title = data.error || '';
        }
    } catch (_) {
        workdirPick.classList.remove('checking');
    }
}

if (workdirInput && workdirHidden) {
    workdirInput.addEventListener('input', () => {
        workdirHidden.value = workdirInput.value;
        clearTimeout(workdirTimer);
        workdirTimer = setTimeout(checkWorkdir, 350);
    });
}
function currentWorkdir() { return (workdirInput && workdirInput.value.trim()) || ''; }

// Trust mode (per-sesi, tidak dipersist antar reload).
const trustToggle = document.getElementById('trust-toggle');
function currentTrustMode() { return !!(trustToggle && trustToggle.checked); }

// Token budget meter (§1.4).
function updateBudget(u) {
    if (!u || !u.max_context_tokens) return;
    const used = u.context_tokens != null ? u.context_tokens : (u.peak_context_tokens || 0);
    if (!used) return;
    const max = u.max_context_tokens;
    const pct = Math.min(100, Math.round((used / max) * 100));
    budgetFill.style.width = pct + '%';
    budgetFill.className = 'budget-fill' + (pct >= 90 ? ' crit' : (pct >= 70 ? ' warn' : ''));
    const k = (n) => (n / 1000).toFixed(1) + 'K';
    budgetLabel.textContent = k(used) + ' / ' + k(max) + ' token (' + pct + '%)';
    budgetMeter.hidden = false;
}

const STALL_MS = 25000;

function escapeHtml(s) {
    return String(s == null ? '' : s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;')
        .replace(/\n/g, '<br>');
}

// Guard marked + DOMPurify so offline mode without CDN never throws ReferenceError.
if (typeof marked !== 'undefined') {
    marked.setOptions({ breaks: true, gfm: true });
}
function renderMarkdown(raw) {
    try {
        if (typeof marked !== 'undefined' && typeof DOMPurify !== 'undefined') {
            return DOMPurify.sanitize(marked.parse(raw));
        }
    } catch (_) { /* fall through to escaped text */ }
    return escapeHtml(raw);
}

function statusLabel(text, detail) {
    const safeDetail = escapeHtml(detail || '');
    switch (text) {
        case 'routing':      return '<span class="status-tag route">' + T.statusRoute + '</span> ' + fillT(T.statusRouting, safeDetail);
        case 'thinking':     return '<span class="status-tag think">' + T.statusThink + '</span> ' + T.statusThinking;
        case 'tool':         return '<span class="status-tag tool">' + T.statusTool + '</span> ' + safeDetail;
        case 'tool_trusted': return '<span class="status-tag trusted">' + T.statusTrusted + '</span> ' + safeDetail;
        case 'approval':     return '<span class="status-tag approval">' + T.statusApproval + '</span> ' + safeDetail;
        case 'question':     return '<span class="status-tag ask">' + T.statusAsk + '</span> ' + safeDetail;
        case 'fallback':         return '<span class="status-tag fall">' + T.statusFall + '</span> ' + fillT(T.statusFallbackTo, safeDetail);
        case 'budget_warning':   return '<span class="status-tag fall">' + (T.statusBudget || 'Budget') + '</span> ' + fillT(T.statusBudgetWarn || 'Budget alert: __D__', safeDetail);
        case 'budget_downgrade': return '<span class="status-tag fall">' + (T.statusBudget || 'Budget') + '</span> ' + fillT(T.statusBudgetDowngrade || 'Model downgraded for budget: __D__', safeDetail);
        case 'kill_switch':      return '<span class="status-tag stop">' + (T.statusKillSwitch || T.statusStop) + '</span> ' + fillT(T.statusKillSwitchMsg || 'Execution halted: __D__', safeDetail || 'global kill-switch');
        case 'aborted':          return '<span class="status-tag stop">' + (T.statusAborted || T.statusStop) + '</span> ' + fillT(T.statusAbortedMsg || 'Run aborted (__D__)', safeDetail);
        case 'loop_stopped':     return '<span class="status-tag stop">' + T.statusStop + '</span> ' + fillT(T.statusLoopStopped, safeDetail);
        default:             return '<span class="status-tag">' + T.statusInfo + '</span> ' + (detail ? escapeHtml(text) + ' ' + safeDetail : escapeHtml(text));
    }
}

function usageSummary(u) {
    if (!u || !u.turns) return '';
    const tok = (u.tokens_in || 0) + (u.tokens_out || 0);
    const secs = ((u.latency_ms || 0) / 1000).toFixed(1);
    let s = ' · ' + u.turns + ' ' + T.tokenTurns + ' · ' + tok + ' ' + T.tokenLabel + ' · ' + secs + 's';
    if (u.cost_usd && u.cost_usd > 0) s += ' · $' + u.cost_usd.toFixed(4);
    return '<span class="usage-note">' + s + '</span>';
}

const MASCOT_IMG = '<img class="mascot" src="/static/logo.png" alt="">';
function showStatus(html, kind) {
    statusLine.className = 'status-line' + (kind ? ' ' + kind : '');
    statusLine.innerHTML = MASCOT_IMG + html;
    statusLine.hidden = false;
}
function hideStatus() {
    statusLine.hidden = true;
    statusLine.innerHTML = '';
}

function _turnInsertionPoint(wrapOrNull) {
    if (wrapOrNull && wrapOrNull.classList && wrapOrNull.classList.contains('msg')) {
        const bodyEl = wrapOrNull.querySelector('.msg-body');
        if (bodyEl) return { parent: wrapOrNull, before: bodyEl };
    }
    return { parent: chatBox, before: wrapOrNull };
}

function appendAction(html, kind, beforeEl) {
    const el = document.createElement('div');
    el.className = 'action' + (kind ? ' ' + kind : '');
    el.innerHTML = html;
    const { parent, before } = _turnInsertionPoint(beforeEl);
    parent.insertBefore(el, before);
    return el;
}

function autoGrow() {
    textarea.style.height = 'auto';
    textarea.style.height = Math.min(textarea.scrollHeight, 180) + 'px';
}
textarea.addEventListener('input', autoGrow);

const modeSelect = document.getElementById('mode');
const convoHint = document.getElementById('convo-hint');
let activeConvo = null;
let activeSingle = null;
let awaitingAnswer = false;

// ── Multi-agent configuration ────────────────────────────────────────────
const convoConfig = document.getElementById('convo-config');
const participantsBox = document.getElementById('participants');
const participantsLabel = document.getElementById('participants-label');
const roundsRow = document.getElementById('rounds-row');
const leadHintRow = document.getElementById('lead-hint-row');
const roundsVal = document.getElementById('rounds-val');
const chips = Array.from(participantsBox.querySelectorAll('.role-chip'));
let rounds = 2;

const topbarTitle = document.getElementById('topbar-title');
const topbarSub = document.getElementById('topbar-sub');
const rolePill = document.getElementById('role-pill');
const MODE_TITLE = {
    pipeline:     ['Pipeline', T.pipelineDesc],
    debate:       ['Debate', T.debateDesc],
    orchestrator: ['Orchestrator', T.orchestratorDesc],
};

function activeRoles() {
    return chips.filter(c => c.classList.contains('active')).map(c => c.dataset.role);
}
function leadRole() {
    const a = activeRoles();
    return a.length ? a[0] : null;
}

function refreshLeadMarker() {
    const isOrch = modeSelect.value === 'orchestrator';
    const lead = leadRole();
    chips.forEach(c => {
        const star = c.querySelector('.lead-star');
        star.style.display = (isOrch && c.dataset.role === lead && c.classList.contains('active'))
            ? 'inline' : 'none';
    });
}

function singleAgentHeading(name) {
    const s = String(name || 'Agent').trim();
    return /\bagent$/i.test(s) ? s : (s + ' ' + T.agentSuffix);
}

function syncModeUI() {
    const mode = modeSelect.value;
    const isConvo = mode !== 'single';
    convoHint.hidden = !isConvo;
    convoConfig.hidden = !isConvo;
    roundsRow.hidden = (mode !== 'debate');
    leadHintRow.hidden = (mode !== 'orchestrator');
    participantsLabel.textContent =
        mode === 'pipeline' ? T.orderLabel :
        mode === 'orchestrator' ? T.leadWorkersLabel : T.participantsLabel;
    document.body.classList.toggle('mode-convo', isConvo);
    if (topbarTitle) {
        topbarTitle.textContent = isConvo ? MODE_TITLE[mode][0] : singleAgentHeading(SINGLE_TITLE[0]);
        topbarSub.textContent   = isConvo ? MODE_TITLE[mode][1] : SINGLE_TITLE[1];
        rolePill.textContent    = isConvo ? mode.toUpperCase() : SINGLE_ROLE.toUpperCase();
        rolePill.className      = isConvo ? 'role-pill is-convo' : ('role-pill role-' + SINGLE_ROLE);
    }
    refreshLeadMarker();
}

modeSelect.addEventListener('change', syncModeUI);

chips.forEach(chip => {
    chip.addEventListener('click', () => {
        const mode = modeSelect.value;
        const isActive = chip.classList.contains('active');

        if (mode === 'orchestrator') {
            if (!isActive) {
                chip.classList.add('active');
            } else if (chip.dataset.role === leadRole()) {
                if (activeRoles().length > 1) chip.classList.remove('active');
            } else {
                participantsBox.insertBefore(chip, participantsBox.firstChild);
            }
        } else {
            chip.classList.toggle('active');
        }
        chips.sort((a, b) =>
            Array.prototype.indexOf.call(participantsBox.children, a) -
            Array.prototype.indexOf.call(participantsBox.children, b));
        refreshLeadMarker();
    });
});

document.querySelectorAll('.round-btn').forEach(b => {
    b.addEventListener('click', () => {
        rounds = Math.min(5, Math.max(1, rounds + parseInt(b.dataset.delta, 10)));
        roundsVal.textContent = rounds;
    });
});

syncModeUI();

const ROLE_LABEL = { pm: 'PM', dev: 'Dev', qa: 'QA', data: 'Data', security: 'Sec' };
const ROLE_META = {};
Object.keys(ROLES_META_BE).forEach(r => {
    ROLE_META[r] = {
        label: ROLE_LABEL[r] || r.toUpperCase(),
        desc: (ROLES_META_BE[r] && ROLES_META_BE[r][0]) || 'Agent',
    };
});

function userBubble(message) {
    const el = document.createElement('div');
    el.className = 'msg user';
    el.textContent = message;
    chatBox.appendChild(el);
    smartScroll();
}

function newAssistantBubble(role) {
    const wrap = document.createElement('div');
    wrap.className = 'msg assistant md' + (role ? ' role-' + role + ' has-role' : '');

    if (role) {
        const meta = ROLE_META[role] || { label: role.toUpperCase(), desc: 'Agent' };
        const header = document.createElement('div');
        header.className = 'msg-header';
        const customColor = customRoleColor(role);
        const dotStyle = customColor ? ' style="background:' + customColor + ';"' : '';
        header.innerHTML =
            '<span class="role-dot"' + dotStyle + '></span>' +
            '<span class="role-name">' + escapeHtml(meta.label) + '</span>' +
            '<span class="role-desc">— ' + escapeHtml(meta.desc) + '</span>';
        wrap.appendChild(header);
    }

    const body = document.createElement('div');
    body.className = 'msg-body';
    wrap.appendChild(body);

    chatBox.appendChild(wrap);
    smartScroll();
    return body;
}

function appendThinking(bodyEl, piece) {
    const wrap = bodyEl.parentElement;
    let det = wrap.querySelector('.think-block');
    if (!det) {
        det = document.createElement('details');
        det.className = 'think-block';
        det.open = true;
        det.innerHTML = '<summary><span class="think-spin"></span> ' + escapeHtml(T.thinkingLabel) + '</summary>'
                      + '<div class="think-body"></div>';
        wrap.insertBefore(det, bodyEl);
        det.dataset.raw = '';
    }
    det.dataset.raw += piece;
    det.querySelector('.think-body').innerHTML = renderMarkdown(det.dataset.raw);
    smartScroll();
}

function collapseThinking(bodyEl) {
    const det = bodyEl.parentElement.querySelector('.think-block');
    if (det && det.open) {
        det.open = false;
        det.classList.add('done');
        const sum = det.querySelector('summary');
        if (sum) sum.textContent = T.thinkingDone;
    }
}

function handleStatus(s, beforeEl) {
    if (s.text === 'question') {
        appendAction(statusLabel(s.text, s.detail), 'ask', beforeEl);
        beginAnswerMode(s.detail);
        return;
    }
    if (s.text === 'thinking') {
        showStatus(statusLabel(s.text, s.detail));
    } else if (s.text === 'tool') {
        const input = s.input || {};
        appendToolCard(s.detail, input, s.approval || '', beforeEl);
        showStatus(statusLabel(s.text, s.detail));
    } else if (s.text === 'tool_trusted') {
        appendToolCard(s.detail, {}, 'trusted', beforeEl);
        showStatus(statusLabel(s.text, s.detail));
    } else if (s.text === 'approval') {
        appendApprovalCard(s.detail, s.approval_id, beforeEl, s.preview);
        showStatus(statusLabel(s.text, s.detail));
    } else {
        const kind = (s.text === 'fallback' || s.text === 'budget_warning' || s.text === 'budget_downgrade') ? 'fallback'
                   : (s.text === 'loop_stopped' || s.text === 'kill_switch' || s.text === 'aborted') ? 'error' : '';
        appendAction(statusLabel(s.text, s.detail), kind, beforeEl);
    }
}

function beginAnswerMode(question) {
    awaitingAnswer = true;
    textarea.placeholder = T.answerPlaceholder;
    textarea.focus();
    showStatus(statusLabel('question', question));
}
function endAnswerMode() {
    awaitingAnswer = false;
    textarea.placeholder = T.composerPlaceholder;
}

// ── Mode SINGLE: 1 agent (endpoint /chat/stream) ──────────────────────────
// ── rAF-coalesced markdown rendering (60fps streaming) ───────────────────
const _rafPending = new WeakMap();
function scheduleMarkdownRender(bodyEl, rawText) {
    if (!bodyEl) return;
    bodyEl.dataset.raw = rawText;
    if (_rafPending.has(bodyEl)) return;
    const id = requestAnimationFrame(function () {
        _rafPending.delete(bodyEl);
        bodyEl.innerHTML = renderMarkdown(bodyEl.dataset.raw || '');
        smartScroll();
    });
    _rafPending.set(bodyEl, id);
}
function flushMarkdownRender(bodyEl) {
    if (!bodyEl) return;
    const id = _rafPending.get(bodyEl);
    if (id !== undefined) {
        cancelAnimationFrame(id);
        _rafPending.delete(bodyEl);
    }
    if (bodyEl.dataset.raw !== undefined) {
        bodyEl.innerHTML = renderMarkdown(bodyEl.dataset.raw);
    }
}

async function runSingle(message) {
    userBubble(message);
    showStatus('<span class="status-tag think">' + T.statusWait + '</span> ' + T.statusSending);
    const params = new URLSearchParams({
        message,
        role: form.role.value,
        session_id: form.session_id.value,
        workdir: currentWorkdir(),
        trust_mode: currentTrustMode(),
    });

    const controller = new AbortController();
    activeSingle = controller;
    if (stopBtn) stopBtn.hidden = false;
    sendBtn.hidden = true;

    const bodyEl = newAssistantBubble(form.role.value);
    const wrapEl = bodyEl.parentElement;
    let raw = '';
    let watchdog;
    const arm = () => {
        clearTimeout(watchdog);
        watchdog = setTimeout(
            () => showStatus('<span class="status-tag think">' + T.statusWait + '</span> ' + T.statusNoResponse),
            STALL_MS
        );
    };

    try {
        arm();
        const resp = await fetch('/chat/stream', { method: 'POST', body: params, signal: controller.signal });
        if (!resp.ok || !resp.body) {
            showStatus(T.errorHttp + ' ' + resp.status, 'error');
            wrapEl.remove();
            return;
        }
        await readSSE(resp, (evType, data) => {
            arm();
            if (evType === 'thinking') {
                let piece = data; try { piece = JSON.parse(data); } catch (_) {}
                appendThinking(bodyEl, piece);
                showStatus('<span class="status-tag think">' + T.statusThink + '</span> ' + T.statusReasoning);
            } else if (evType === 'token') {
                let piece = data; try { piece = JSON.parse(data); } catch (_) {}
                if (!raw) collapseThinking(bodyEl);
                raw += piece;
                scheduleMarkdownRender(bodyEl, raw);
                showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + T.statusWriting);
            } else if (evType === 'status') {
                try { handleStatus(JSON.parse(data), wrapEl); } catch (_) {}
            } else if (evType === 'subagent') {
                try { handleSubagentEvent(JSON.parse(data), wrapEl); } catch (_) {}
            } else if (evType === 'usage') {
                try {
                    const u = JSON.parse(data);
                    if (u && u.event_id != null) bodyEl.dataset.eventId = String(u.event_id);
                    updateBudget(u);
                } catch (_) {}
            } else if (evType === 'error') {
                let txt = data; try { txt = JSON.parse(data).text; } catch (_) {}
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + escapeHtml(txt), 'error', wrapEl);
                showStatus(escapeHtml(txt), 'error');
            } else if (evType === 'file_created') {
                let path = data; try { path = JSON.parse(data); } catch (_) {}
                appendFileDownload(path, wrapEl);
            }
        });
        clearTimeout(watchdog);
        flushMarkdownRender(bodyEl);
        if (!bodyEl.innerHTML.trim()) {
            wrapEl.remove();
            if (statusLine.className.indexOf('error') === -1) {
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorNoAnswer, 'error', null);
            }
        } else {
            finalizeBody(bodyEl);
        }
        if (statusLine.className.indexOf('error') === -1) hideStatus();
    } catch (err) {
        clearTimeout(watchdog);
        if (err.name === 'AbortError') {
            if (bodyEl.innerHTML.trim()) finalizeBody(bodyEl);
            else wrapEl.remove();
            appendAction('<span class="status-tag stop">' + T.statusHalt + '</span> ' + T.convoStopped, 'error', null);
        } else {
            appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorDisconnected, 'error', wrapEl);
            if (!bodyEl.innerHTML.trim()) wrapEl.remove();
        }
        hideStatus();
    } finally {
        activeSingle = null;
        if (stopBtn) stopBtn.hidden = true;
        sendBtn.hidden = false;
        document.dispatchEvent(new CustomEvent('openclawn:turn-complete'));
    }
}

function appendFileDownload(path, beforeEl) {
    const url = '/workspace/download?path=' + encodeURIComponent(path) +
        '&session_id=' + encodeURIComponent(form.session_id.value);
    const html =
        '<span class="status-tag file">' + T.statusFile + '</span> ' +
        '<code>' + escapeHtml(path) + '</code> ' +
        '<a href="' + url + '" download class="file-download-link">' + T.downloadFile + '</a>';
    appendAction(html, 'file', beforeEl);
}

// ── Mode CONVERSATION: multi-agent (endpoint /converse/stream) ────────────
async function runConversation(message, pattern) {
    userBubble(message);
    showStatus('<span class="status-tag route">' + T.statusStart + '</span> ' + T.statusStartingConvo);
    const body = new URLSearchParams({
        message, pattern,
        session_id: form.session_id.value,
        participants: activeRoles().join(','),
        rounds: String(rounds),
        workdir: currentWorkdir(),
        trust_mode: String(currentTrustMode()),
    });

    const controller = new AbortController();
    activeConvo = controller;
    if (stopBtn) stopBtn.hidden = false;
    sendBtn.hidden = true;

    let currentBody = null, currentWrap = null, currentRaw = '';
    try {
        const resp = await fetch('/converse/stream', { method: 'POST', body, signal: controller.signal });
        if (!resp.ok || !resp.body) { showStatus(T.errorHttp + ' ' + resp.status, 'error'); return; }
        await readSSE(resp, (evType, data) => {
            let d = {}; try { d = JSON.parse(data); } catch (_) {}
            if (evType === 'turn') {
                flushMarkdownRender(currentBody);
                finalizeBody(currentBody);
                currentBody = newAssistantBubble(d.role);
                currentWrap = currentBody.parentElement;
                currentRaw = '';
                showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + fillT(T.statusAnswering, (d.label || d.role).toUpperCase()));
            } else if (evType === 'thinking') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentWrap = currentBody.parentElement; }
                appendThinking(currentBody, d.text || '');
            } else if (evType === 'token') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentWrap = currentBody.parentElement; }
                if (!currentRaw) collapseThinking(currentBody);
                currentRaw += (d.text || '');
                scheduleMarkdownRender(currentBody, currentRaw);
            } else if (evType === 'status') {
                handleStatus(d, currentWrap);
            } else if (evType === 'subagent') {
                handleSubagentEvent(d, currentWrap);
            } else if (evType === 'conversation_end') {
                const map = {
                    stopped:       ['stop',  T.convoStopped],
                    max_turns:     ['fall',  T.convoMaxTurns],
                    strategy_done: ['route', T.convoStrategyDone],
                };
                const [cls, label] = map[d.reason] || ['', fillT(T.convoDoneGeneric, d.reason)];
                appendAction('<span class="status-tag ' + cls + '">' + label + '</span>' + usageSummary(d.usage), d.reason === 'stopped' ? 'error' : '', null);
                updateBudget(d.usage);
            } else if (evType === 'error') {
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + escapeHtml(d.text || data), 'error', null);
            } else if (evType === 'file_created') {
                appendFileDownload(d.text, currentWrap);
            }
            smartScroll();
        });
        flushMarkdownRender(currentBody);
        hideStatus();
    } catch (err) {
        if (err.name === 'AbortError') {
            appendAction('<span class="status-tag stop">' + T.statusHalt + '</span> ' + T.convoStopped, 'error', null);
        } else {
            appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorDisconnected, 'error', null);
        }
        hideStatus();
    } finally {
        finalizeBody(currentBody);
        activeConvo = null;
        if (stopBtn) stopBtn.hidden = true;
        sendBtn.hidden = false;
    }
}

async function readSSE(resp, onFrame) {
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '', done = false;
    while (!done) {
        const chunk = await reader.read();
        done = chunk.done;
        buffer += decoder.decode(chunk.value || new Uint8Array(), { stream: !done });
        let idx;
        while ((idx = buffer.indexOf('\n\n')) !== -1) {
            const frame = buffer.slice(0, idx);
            buffer = buffer.slice(idx + 2);
            if (frame.startsWith(':')) { onFrame('ping', ''); continue; }
            let evType = 'message', data = '';
            for (const line of frame.split('\n')) {
                if (line.startsWith('event: ')) evType = line.slice(7);
                else if (line.startsWith('data: ')) data = line.slice(6);
            }
            if (evType === 'done') { done = true; break; }
            onFrame(evType, data);
        }
    }
}

async function sendMessage() {
    const message = textarea.value.trim();
    if (!message) return;

    if (awaitingAnswer) {
        if (emptyState) emptyState.remove();
        textarea.value = ''; autoGrow();
        userBubble(message);
        endAnswerMode();
        const body = new URLSearchParams({ session_id: form.session_id.value, answer: message });
        fetch('/answer', { method: 'POST', body }).catch(() => {});
        showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + T.statusContinuing);
        return;
    }

    if (activeConvo) {
        if (emptyState) emptyState.remove();
        textarea.value = ''; autoGrow();
        userBubble(message);
        const body = new URLSearchParams({ session_id: form.session_id.value, message });
        fetch('/converse/interject', { method: 'POST', body }).catch(() => {});
        showStatus('<span class="status-tag fall">' + T.statusSela + '</span> ' + T.statusInterjecting);
        return;
    }

    const mode = modeSelect.value;
    if (mode !== 'single') {
        const n = activeRoles().length;
        if (mode === 'debate' && n < 2) {
            showStatus('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errDebateMin, 'error');
            return;
        }
        if (mode === 'orchestrator' && n < 2) {
            showStatus('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errOrchestratorMin, 'error');
            return;
        }
        if (mode === 'pipeline' && n < 1) {
            showStatus('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errPipelineMin, 'error');
            return;
        }
    }

    if (emptyState) emptyState.remove();
    textarea.value = ''; autoGrow();
    sendBtn.disabled = true;
    smartScroll();
    try {
        if (mode === 'single') await runSingle(message);
        else await runConversation(message, mode);
    } finally {
        sendBtn.disabled = false;
        textarea.focus();
    }
}

if (stopBtn) {
    stopBtn.addEventListener('click', function () {
        if (activeConvo) {
            const body = new URLSearchParams({ session_id: form.session_id.value });
            fetch('/converse/stop', { method: 'POST', body }).catch(() => {});
            activeConvo.abort();
        } else if (activeSingle) {
            activeSingle.abort();
        }
    });
}

form.addEventListener('submit', function (e) {
    e.preventDefault();
    sendMessage();
});

textarea.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
    }
});

document.querySelectorAll('.suggest button').forEach(function (b) {
    b.addEventListener('click', function () {
        textarea.value = b.dataset.q;
        autoGrow();
        sendMessage();
    });
});

// Null-safe legacy sidebar-toggle guard (drawer handled by ui.js).
const sidebarToggle = document.getElementById('sidebar-toggle');
if (sidebarToggle) {
    sidebarToggle.addEventListener('click', function () {
        document.body.classList.toggle('sidebar-collapsed');
        sidebarToggle.textContent = document.body.classList.contains('sidebar-collapsed') ? '▶' : '☰';
    });
}

// ── Smart auto-scroll ────────────────────────────────────────────────────
let userScrolledUp = false;
chatBox.parentElement.addEventListener('scroll', function () {
    const s = chatBox.parentElement;
    userScrolledUp = s.scrollTop + s.clientHeight < s.scrollHeight - 60;
});
function smartScroll() {
    if (!userScrolledUp) {
        chatBox.parentElement.scrollTop = chatBox.parentElement.scrollHeight;
    }
}

// ── Copy buttons for code blocks & assistant responses ───────────────────
function injectCopyButtons(el) {
    el.querySelectorAll('pre').forEach(function (pre) {
        if (pre.parentElement.classList.contains('code-block-wrap')) return;
        const wrap = document.createElement('div');
        wrap.className = 'code-block-wrap';
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'copy-btn';
        btn.textContent = T.copyLabel;
        btn.addEventListener('click', function () {
            const code = pre.textContent || '';
            navigator.clipboard.writeText(code).then(function () {
                btn.textContent = T.copiedLabel; btn.classList.add('copied');
                setTimeout(function () { btn.textContent = T.copyLabel; btn.classList.remove('copied'); }, 1800);
            }).catch(function () {
                btn.textContent = T.copyFailed;
            });
        });
        pre.parentNode.insertBefore(wrap, pre);
        wrap.appendChild(pre);
        wrap.appendChild(btn);
    });
}

function finalizeBody(bodyEl) {
    if (!bodyEl) return;
    injectCopyButtons(bodyEl);
    if (typeof hljs !== 'undefined') {
        bodyEl.querySelectorAll('pre code').forEach(function (b) {
            try { hljs.highlightElement(b); } catch (_) {}
        });
    }
    const wrap = bodyEl.parentElement;
    if (wrap && bodyEl.textContent.trim() && !wrap.querySelector('.msg-actions')) {
        const actions = document.createElement('div');
        actions.className = 'msg-actions';
        const copyBtn = document.createElement('button');
        copyBtn.type = 'button';
        copyBtn.className = 'msg-copy-btn';
        copyBtn.textContent = T.copyResponse || T.copyLabel;
        copyBtn.addEventListener('click', function () {
            const text = bodyEl.dataset.raw || bodyEl.innerText || '';
            navigator.clipboard.writeText(text).then(function () {
                copyBtn.textContent = T.copiedLabel;
                copyBtn.classList.add('copied');
                setTimeout(function () {
                    copyBtn.textContent = T.copyResponse || T.copyLabel;
                    copyBtn.classList.remove('copied');
                }, 1800);
            }).catch(function () {
                copyBtn.textContent = T.copyFailed;
            });
        });
        actions.appendChild(copyBtn);

        const eventId = bodyEl.dataset.eventId;
        if (eventId) {
            const evBtn = document.createElement('button');
            evBtn.type = 'button';
            evBtn.className = 'msg-evidence-btn';
            evBtn.textContent = T.evidenceLabel || 'Evidence';
            evBtn.setAttribute('aria-expanded', 'false');

            const drawer = document.createElement('div');
            drawer.className = 'evidence-drawer';
            drawer.hidden = true;
            let loaded = false;

            evBtn.addEventListener('click', async function () {
                const opening = drawer.hidden;
                drawer.hidden = !opening;
                evBtn.setAttribute('aria-expanded', opening ? 'true' : 'false');
                if (!opening || loaded) return;
                drawer.innerHTML = '<div class="muted">' + escapeHtml(T.evidenceLoading || 'Loading evidence…') + '</div>';
                try {
                    const r = await fetch('/evidence/' + encodeURIComponent(eventId));
                    if (!r.ok) throw new Error('HTTP ' + r.status);
                    const data = await r.json();
                    const ev = data.evidence;
                    if (!ev) {
                        drawer.innerHTML = '<div class="muted">' + escapeHtml(T.evidenceEmpty || 'No evidence recorded for this turn.') + '</div>';
                    } else {
                        const pol = ev.policy || {};
                        const gr = ev.guardrail || {};
                        const mem = Array.isArray(ev.memory) ? ev.memory : [];
                        const modelStr = [pol.provider, pol.model].filter(Boolean).join(':') || '—';
                        const skillsStr = mem.length ? mem.join(', ') : '—';
                        const grStr = (gr.status || 'clean') + (gr.detail ? ' (' + gr.detail + ')' : '');
                        drawer.innerHTML =
                            '<div class="ev-grid">' +
                            '<div class="ev-row"><span class="ev-k">' + escapeHtml(T.evidenceModel || 'Model') + '</span><span class="ev-v"><code>' + escapeHtml(modelStr) + '</code></span></div>' +
                            '<div class="ev-row"><span class="ev-k">' + escapeHtml(T.evidenceComplexity || 'Complexity') + '</span><span class="ev-v">' + escapeHtml(pol.complexity || '—') + '</span></div>' +
                            '<div class="ev-row"><span class="ev-k">' + escapeHtml(T.evidenceReason || 'Reason') + '</span><span class="ev-v">' + escapeHtml(pol.reason || '—') + '</span></div>' +
                            '<div class="ev-row"><span class="ev-k">' + escapeHtml(T.evidenceSkills || 'Skills') + '</span><span class="ev-v">' + escapeHtml(skillsStr) + '</span></div>' +
                            '<div class="ev-row"><span class="ev-k">' + escapeHtml(T.evidenceGuardrail || 'Guardrail') + '</span><span class="ev-v">' + escapeHtml(grStr) + '</span></div>' +
                            '</div>';
                    }
                    loaded = true;
                } catch (err) {
                    drawer.innerHTML = '<div class="ev-err">' + escapeHtml((T.evidenceError || 'Failed to load evidence') + ': ' + err.message) + '</div>';
                }
            });
            actions.appendChild(evBtn);

            const rateWrap = document.createElement('div');
            rateWrap.className = 'msg-rating';
            rateWrap.setAttribute('aria-label', T.rateLabel || 'Rate response');
            const starBtns = [];
            for (let n = 1; n <= 5; n++) {
                const sb = document.createElement('button');
                sb.type = 'button';
                sb.className = 'star-btn';
                sb.textContent = '★';
                sb.title = n + '/5';
                sb.setAttribute('aria-label', n + '/5');
                sb.addEventListener('click', async function () {
                    const fd = new FormData();
                    fd.append('rating', String(n));
                    if (window.OPENCLAWN_DATA && window.OPENCLAWN_DATA.CSRF_TOKEN) {
                        fd.append('csrf_token', window.OPENCLAWN_DATA.CSRF_TOKEN);
                    }
                    starBtns.forEach(function (b) { b.disabled = true; });
                    try {
                        const r = await fetch('/feedback/' + encodeURIComponent(eventId), {
                            method: 'POST',
                            body: fd,
                        });
                        if (!r.ok) throw new Error('HTTP ' + r.status);
                        starBtns.forEach(function (b, idx) {
                            b.classList.toggle('is-selected', idx < n);
                        });
                        if (typeof toast === 'function') {
                            toast(T.rateSaved || 'Rating saved', 'success');
                        }
                    } catch (_) {
                        if (typeof toast === 'function') {
                            toast(T.rateFailed || 'Failed to save rating', 'error');
                        }
                    } finally {
                        starBtns.forEach(function (b) { b.disabled = false; });
                    }
                });
                starBtns.push(sb);
                rateWrap.appendChild(sb);
            }
            actions.appendChild(rateWrap);
            wrap.appendChild(actions);
            wrap.appendChild(drawer);
            return;
        }
        wrap.appendChild(actions);
    }
}

// ── Tool call & approval cards ───────────────────────────────────────────
function appendToolCard(name, input, status, beforeEl) {
    const card = document.createElement('div');
    card.className = 'tool-card';
    let inputStr = '';
    const hasInput = input && typeof input === 'object' && Object.keys(input).length > 0;
    if (hasInput) {
        try { inputStr = JSON.stringify(input, null, 2); } catch (_) { inputStr = String(input); }
        if (inputStr.length > 300) inputStr = inputStr.slice(0, 300) + '…';
    }
    card.innerHTML =
        '<div class="tc-head">' +
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2"><rect x="2" y="2" width="4" height="4" rx="1"/><rect x="10" y="2" width="4" height="4" rx="1"/><path d="M4 6v3h2v4h4V9h2V6"/></svg>' +
        '<span class="tc-name">' + escapeHtml(name) + '</span>' +
        (status ? '<span class="tc-approval ' + escapeHtml(status) + '">' + escapeHtml(status) + '</span>' : '') +
        '</div>' +
        (hasInput ? '<div class="tc-body">' + escapeHtml(inputStr) + '</div>' : '');
    const { parent, before } = _turnInsertionPoint(beforeEl);
    parent.insertBefore(card, before);
    smartScroll();
    return card;
}

function renderApprovalPreview(preview) {
    if (!preview) return '';
    if (preview.indexOf('--- DIFF PREVIEW ---') === 0) {
        const lines = preview.split('\n');
        const htmlLines = lines.map(function (ln) {
            if (ln.indexOf('+') === 0 && ln.indexOf('+++') !== 0) return '<span class="diff-line diff-add">' + escapeHtml(ln) + '</span>';
            if (ln.indexOf('-') === 0 && ln.indexOf('---') !== 0) return '<span class="diff-line diff-del">' + escapeHtml(ln) + '</span>';
            if (ln.indexOf('@@') === 0) return '<span class="diff-line diff-hunk">' + escapeHtml(ln) + '</span>';
            return '<span class="diff-line">' + escapeHtml(ln) + '</span>';
        });
        return '<pre class="tc-body approval-preview diff-block">' + htmlLines.join('') + '</pre>';
    }
    return '<pre class="tc-body approval-preview">' + escapeHtml(preview) + '</pre>';
}

function appendApprovalCard(detail, approvalId, beforeEl, preview) {
    const card = document.createElement('div');
    card.className = 'tool-card approval-pending';
    card.dataset.approvalId = approvalId;
    const m = /^([\w.]+)\((.*)\)$/s.exec(detail || '');
    const toolName = m ? m[1] : (detail || '');
    const param = m ? m[2] : '';
    card.innerHTML =
        '<div class="tc-head">' +
        '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2"><path d="M8 1.5l6 3v4c0 3.5-2.5 5.5-6 6.5-3.5-1-6-3-6-6.5v-4l6-3z"/><path d="M6 8l1.5 1.5L10.5 6"/></svg>' +
        '<span class="tc-name">' + escapeHtml(toolName) + '</span>' +
        '<span class="tc-approval">' + escapeHtml(T.statusApproval) + '</span>' +
        '</div>' +
        (preview
            ? renderApprovalPreview(preview)
            : (param ? '<div class="tc-body approval-param">' + escapeHtml(param) + '</div>' : '')) +
        '<div class="tc-approval-actions">' +
        '<button type="button" class="btn-approve" data-decision="approve">' + escapeHtml(T.approve) + '</button>' +
        '<button type="button" class="btn-reject" data-decision="reject">' + escapeHtml(T.reject) + '</button>' +
        '</div>';
    const { parent, before } = _turnInsertionPoint(beforeEl);
    parent.insertBefore(card, before);
    smartScroll();

    card.querySelectorAll('button[data-decision]').forEach(function (btn) {
        btn.addEventListener('click', async function () {
            const decision = btn.dataset.decision;
            card.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
            try {
                const resp = await fetch('/approve', {
                    method: 'POST',
                    body: new URLSearchParams({ approval_id: approvalId, decision }),
                });
                const data = await resp.json();
                if (data.ok) {
                    card.classList.remove('approval-pending');
                    card.classList.add(decision === 'approve' ? 'approval-approved' : 'approval-rejected');
                    card.querySelector('.tc-approval-actions').innerHTML =
                        '<span class="tc-approval ' + (decision === 'approve' ? 'approved' : 'rejected') + '">' +
                        escapeHtml(decision === 'approve' ? T.approved : T.rejected) + '</span>';
                    loadPendingApprovals();
                } else {
                    toast(T.approvalFailed, 'error');
                    card.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
                }
            } catch (_) {
                toast(T.approvalFailed, 'error');
                card.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
            }
        });
    });
    return card;
}

// ── Pending / orphan approvals banner (GET /approvals) ───────────────────
async function loadPendingApprovals() {
    if (!pendingBar || !pendingList) return;
    try {
        const resp = await fetch('/approvals');
        if (!resp.ok) return;
        const data = await resp.json();
        const items = data.pending || [];
        pendingList.innerHTML = '';
        if (!items.length) {
            pendingBar.hidden = true;
            return;
        }
        if (pendingCount) pendingCount.textContent = String(items.length);
        items.forEach(function (item) {
            const row = document.createElement('div');
            row.className = 'pending-approval-item';
            let inputPreview = '';
            try { inputPreview = JSON.stringify(item.tool_input || {}); } catch (_) {}
            row.innerHTML =
                '<div class="pending-approval-meta">' +
                '<code>' + escapeHtml(item.tool_name) + '</code>' +
                (item.orphan ? '<span class="tag status-draft">' + escapeHtml(T.pendingOrphan || 'After restart') + '</span>' : '') +
                '<span class="pending-approval-preview" title="' + escapeHtml(inputPreview) + '">' + escapeHtml(inputPreview) + '</span>' +
                '</div>' +
                '<div class="pending-approval-btns">' +
                '<button type="button" class="btn-approve btn-sm" data-decision="approve">' + escapeHtml(T.approve) + '</button>' +
                '<button type="button" class="btn-reject btn-sm" data-decision="reject">' + escapeHtml(T.reject) + '</button>' +
                '</div>';
            row.querySelectorAll('button[data-decision]').forEach(function (btn) {
                btn.addEventListener('click', async function () {
                    const decision = btn.dataset.decision;
                    row.querySelectorAll('button').forEach(function (b) { b.disabled = true; });
                    try {
                        const r = await fetch('/approve', {
                            method: 'POST',
                            body: new URLSearchParams({ approval_id: item.approval_id, decision }),
                        });
                        const res = await r.json();
                        if (res.ok) {
                            toast(decision === 'approve' ? T.approved : T.rejected, 'success');
                            row.remove();
                            const remaining = pendingList.children.length;
                            if (pendingCount) pendingCount.textContent = String(remaining);
                            if (!remaining) pendingBar.hidden = true;
                        } else {
                            toast(res.error || T.approvalFailed, 'error');
                            row.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
                        }
                    } catch (_) {
                        toast(T.approvalFailed, 'error');
                        row.querySelectorAll('button').forEach(function (b) { b.disabled = false; });
                    }
                });
            });
            pendingList.appendChild(row);
        });
        pendingBar.hidden = false;
    } catch (_) { /* optional banner — never disrupt chat */ }
}

// ── Toast notifications ──────────────────────────────────────────────────
let toastContainer = document.getElementById('toast-container');
if (!toastContainer) {
    toastContainer = document.createElement('div');
    toastContainer.className = 'toast-container';
    toastContainer.id = 'toast-container';
    document.body.appendChild(toastContainer);
}
function toast(msg, kind) {
    const el = document.createElement('div');
    el.className = 'toast ' + (kind || '');
    el.textContent = msg;
    toastContainer.appendChild(el);
    setTimeout(function () {
        el.classList.add('removing');
        setTimeout(function () { el.remove(); }, 200);
    }, 2800);
}

// ── Collapsible subagent trace cards ─────────────────────────────────────
function handleSubagentEvent(ev, wrapEl) {
    if (!wrapEl) return;
    const bodyEl = wrapEl.querySelector('.msg-body');
    const insertBefore = bodyEl || null;
    if (ev.text === 'start') {
        const card = document.createElement('details');
        card.className = 'subagent-card is-running';
        card.open = true;
        card.dataset.subLabel = ev.detail || 'subagent';
        card.innerHTML =
            '<summary class="subagent-head">' +
            '<span class="subagent-dot"></span>' +
            '<strong>' + escapeHtml(ev.detail || 'subagent') + '</strong>' +
            '<span class="subagent-state">' + escapeHtml(T.subagentRunning || 'Running subagent…') + '</span>' +
            '</summary>' +
            '<div class="subagent-body muted"><pre>' + escapeHtml(ev.preview || '') + '</pre></div>';
        wrapEl.insertBefore(card, insertBefore);
        smartScroll();
        return;
    }
    if (ev.text === 'done') {
        const running = wrapEl.querySelectorAll('.subagent-card.is-running');
        const targetCard = running.length ? running[running.length - 1] : null;
        const data = ev.data || {};
        const items = Array.isArray(data.subagents) ? data.subagents : [];
        const hasErr = Boolean(data.error) || items.some(function (s) { return s.status !== 'done'; });
        const stateText = hasErr ? (T.subagentError || 'Failed') : (T.subagentDone || 'Completed');
        const card = targetCard || document.createElement('details');
        card.className = 'subagent-card ' + (hasErr ? 'is-error' : 'is-done');
        card.open = false;

        let metaChips = '';
        if (items.length) {
            const totalMs = items.reduce(function (a, s) { return a + (s.latency_ms || 0); }, 0);
            const totalTools = items.reduce(function (a, s) { return a + (s.tool_calls || 0); }, 0);
            metaChips =
                '<span class="subagent-chip">' + items.length + '×</span>' +
                '<span class="subagent-chip">' + totalTools + ' ' + escapeHtml(T.subagentTools || 'tools') + '</span>' +
                '<span class="subagent-chip">' + totalMs + 'ms</span>';
        }
        card.innerHTML =
            '<summary class="subagent-head">' +
            '<span class="subagent-dot"></span>' +
            '<strong>' + escapeHtml(ev.detail || 'subagent') + '</strong>' +
            '<span class="subagent-state">' + escapeHtml(stateText) + '</span>' +
            metaChips +
            '</summary>' +
            '<div class="subagent-body"></div>';
        const body = card.querySelector('.subagent-body');
        if (items.length) {
            items.forEach(function (s) {
                const row = document.createElement('div');
                row.className = 'subagent-item';
                const tokens = (s.tokens_in || 0) + (s.tokens_out || 0);
                row.innerHTML =
                    '<div class="subagent-item-head">' +
                    '<span class="role-dot role-' + escapeHtml(s.role || '') + '"></span>' +
                    '<strong>' + escapeHtml((s.role || '').toUpperCase()) + '</strong>' +
                    '<span class="muted">' + escapeHtml(s.label || '') + '</span>' +
                    '<span class="subagent-chip">' + escapeHtml(s.status || '') + '</span>' +
                    '<span class="subagent-chip">' + escapeHtml(s.model || '—') + '</span>' +
                    '<span class="subagent-chip">' + tokens + ' tok</span>' +
                    '<span class="subagent-chip">' + (s.latency_ms || 0) + 'ms</span>' +
                    '</div>' +
                    '<div class="subagent-item-summary">' + escapeHtml(s.summary || s.error || '') + '</div>';
                body.appendChild(row);
            });
        } else {
            body.textContent = data.error || data.summary || '';
        }
        if (!targetCard) wrapEl.insertBefore(card, insertBefore);
        smartScroll();
    }
}

// ── Keyboard shortcuts (⌘K owned globally by ui.js Command Palette) ──────
document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && document.activeElement === textarea) {
        textarea.blur();
    }
});

// ── Drag & drop text file into composer ──────────────────────────────────
const DROP_MAX_BYTES = 256 * 1024;
const dropIndicator = document.createElement('div');
dropIndicator.className = 'drop-indicator';
dropIndicator.innerHTML = '<div>' + escapeHtml(T.dropHint) + '</div>';
document.body.appendChild(dropIndicator);

function dragHasFiles(e) {
    const t = e.dataTransfer;
    return t && t.types && Array.prototype.indexOf.call(t.types, 'Files') !== -1;
}
let dragCounter = 0;
document.addEventListener('dragenter', function (e) {
    if (!dragHasFiles(e)) return;
    e.preventDefault(); dragCounter++; dropIndicator.classList.add('show');
});
document.addEventListener('dragleave', function (e) {
    if (!dragHasFiles(e)) return;
    e.preventDefault(); dragCounter--;
    if (dragCounter <= 0) { dragCounter = 0; dropIndicator.classList.remove('show'); }
});
document.addEventListener('dragover', function (e) { if (dragHasFiles(e)) e.preventDefault(); });
document.addEventListener('drop', function (e) {
    if (!dragHasFiles(e)) return;
    e.preventDefault();
    dragCounter = 0;
    dropIndicator.classList.remove('show');
    const file = e.dataTransfer.files[0];
    if (!file) return;
    if (file.size > DROP_MAX_BYTES) {
        toast(fillT(T.fileTooLarge, DROP_MAX_BYTES / 1024), 'error');
        return;
    }
    const reader = new FileReader();
    reader.onload = function () {
        const content = String(reader.result || '');
        const sep = textarea.value.trim() ? '\n\n' : '';
        textarea.value += sep + T.fileContentLabel + ' `' + file.name + '`:\n\n```\n' + content + '\n```\n';
        autoGrow();
        textarea.focus();
        toast(fillT(T.fileInserted, file.name), 'success');
    };
    reader.onerror = function () { toast(T.fileReadFailed, 'error'); };
    reader.readAsText(file);
});

// ── Chat history & per-role active session persistence ───────────────────
const LS_SESSION_KEY = 'openclawn_active_session_' + SINGLE_ROLE;
const historyListEl = document.getElementById('chat-history-list');
const newChatBtn = document.getElementById('new-chat-btn');

function currentSessionId() { return form.session_id.value; }
function setSessionId(id) {
    form.session_id.value = id;
    try { localStorage.setItem(LS_SESSION_KEY, id); } catch (_) { /* incognito: no-op */ }
}

function generateClientSessionId() {
    return 'sess-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}
function startNewChat() {
    setSessionId(generateClientSessionId());
    location.reload();
}
if (newChatBtn) newChatBtn.addEventListener('click', startNewChat);

async function loadChatSession(sessionId, opts) {
    const silent = !!(opts && opts.silent);
    const turnRole = (opts && opts.role) || SINGLE_ROLE;
    let resp, data;
    try {
        resp = await fetch('/chat-sessions/' + encodeURIComponent(sessionId) + '/turns');
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        data = await resp.json();
    } catch (_) {
        if (silent) {
            setSessionId(generateClientSessionId());
        } else {
            toast(T.errorDisconnected, 'error');
        }
        return false;
    }
    const turns = data.turns || [];
    if (!turns.length) {
        if (silent) return false;
        setSessionId(sessionId);
        highlightActiveHistoryItem();
        return true;
    }
    if (emptyState && emptyState.parentElement) emptyState.remove();
    chatBox.querySelectorAll('.msg, .action, .tool-card').forEach(function (el) { el.remove(); });
    turns.forEach(function (turn) {
        if (turn.role === 'user') {
            userBubble(turn.content);
        } else {
            const body = newAssistantBubble(turnRole);
            body.dataset.raw = turn.content || '';
            body.innerHTML = renderMarkdown(turn.content || '');
            finalizeBody(body);
        }
    });
    setSessionId(sessionId);
    highlightActiveHistoryItem();
    smartScroll();
    return true;
}

async function deleteChatSession(sessionId, itemEl) {
    if (!confirm(T.historyDeleteConfirm)) return;
    try {
        const resp = await fetch('/chat-sessions/' + encodeURIComponent(sessionId), {
            method: 'DELETE',
            headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
        });
        if (!resp.ok) throw new Error('HTTP ' + resp.status);
        const data = await resp.json();
        if (!data.ok) throw new Error('delete failed');
    } catch (_) {
        toast(T.errorDisconnected, 'error');
        return;
    }
    if (itemEl) itemEl.remove();
    if (sessionId === currentSessionId()) startNewChat();
}

function highlightActiveHistoryItem() {
    if (!historyListEl) return;
    const active = currentSessionId();
    historyListEl.querySelectorAll('.history-item').forEach(function (el) {
        el.classList.toggle('active', el.dataset.sessionId === active);
    });
}

const BUCKET_LABELS = { today: 'bucketToday', yesterday: 'bucketYesterday', '7d': 'bucket7d', '30d': 'bucket30d', older: 'bucketOlder' };
const BUCKET_ORDER = ['today', 'yesterday', '7d', '30d', 'older'];

function renderChatHistory(sessions) {
    if (!historyListEl) return;
    const render = function (list) {
        historyListEl.innerHTML = '';
        if (!list.length) {
            const empty = document.createElement('div');
            empty.className = 'history-empty';
            empty.textContent = T.historyEmpty;
            historyListEl.appendChild(empty);
            return;
        }
        const byBucket = {};
        list.forEach(function (s) { (byBucket[s.bucket] = byBucket[s.bucket] || []).push(s); });
        BUCKET_ORDER.forEach(function (bucket) {
            const items = byBucket[bucket];
            if (!items || !items.length) return;
            const heading = document.createElement('div');
            heading.className = 'history-bucket-label';
            heading.textContent = T[BUCKET_LABELS[bucket]];
            historyListEl.appendChild(heading);
            items.forEach(function (s) {
                const item = document.createElement('div');
                item.className = 'history-item' + (s.session_id === currentSessionId() ? ' active' : '');
                item.dataset.sessionId = s.session_id;
                item.classList.add('role-' + s.role);
                const histColor = customRoleColor(s.role);
                const histDotStyle = histColor ? ' style="background:' + histColor + ';"' : '';
                item.innerHTML =
                    '<span class="history-role-dot"' + histDotStyle + ' title="' + escapeHtml(s.role.toUpperCase()) + '"></span>' +
                    '<span class="history-title">' + escapeHtml(s.title) + '</span>' +
                    '<button type="button" class="history-delete" title="' + escapeHtml(T.historyDelete) + '" aria-label="' + escapeHtml(T.historyDelete) + '">' +
                    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 4.5h10M6.5 4.5V3a1 1 0 011-1h1a1 1 0 011 1v1.5M4.5 4.5l.6 8.4a1 1 0 001 .9h3.8a1 1 0 001-.9l.6-8.4"/></svg>' +
                    '</button>';
                item.addEventListener('click', function (e) {
                    if (e.target.closest('.history-delete')) return;
                    loadChatSession(s.session_id, { role: s.role });
                });
                item.querySelector('.history-delete').addEventListener('click', function (e) {
                    e.stopPropagation();
                    deleteChatSession(s.session_id, item);
                });
                historyListEl.appendChild(item);
            });
        });
    };
    if (sessions) { render(sessions); return; }
    fetch('/chat-sessions').then(function (r) { return r.json(); }).then(function (data) {
        render(data.sessions || []);
    }).catch(function () { /* optional history sidebar */ });
}

// Restore active session for the current role and load its turns if present.
(function restoreActiveSession() {
    let saved = null;
    try {
        saved = localStorage.getItem(LS_SESSION_KEY);
        if (!saved) localStorage.setItem(LS_SESSION_KEY, form.session_id.value);
    } catch (_) { /* incognito: keep server uuid */ }
    if (saved) {
        form.session_id.value = saved;
        loadChatSession(saved, { role: SINGLE_ROLE, silent: true });
    }
})();

renderChatHistory();
loadPendingApprovals();
document.addEventListener('openclawn:turn-complete', function () {
    renderChatHistory();
    loadPendingApprovals();
});

// OpenCLAWN Chat Client — single-agent & multi-agent SSE streaming, history,
// interactive HITL approvals, file drag-drop, and offline-safe markdown rendering.
const { T, SINGLE_ROLE, SINGLE_TITLE, ROLES_META_BE, ROLES_COLORS_BE = {}, CSRF_TOKEN = '', fillT } = window.OPENCLAWN_DATA;
let activeRole = SINGLE_ROLE;
let activeTitle = Array.isArray(SINGLE_TITLE) ? SINGLE_TITLE.slice() : [SINGLE_ROLE.toUpperCase(), ''];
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

function setActiveRole(nextRole) {
    if (!nextRole) return;
    activeRole = nextRole;
    const meta = (ROLES_META_BE && ROLES_META_BE[nextRole]) || [nextRole.toUpperCase(), ''];
    activeTitle = [meta[0] || nextRole.toUpperCase(), meta[1] || ''];
    form.role.value = nextRole;
    if (typeof syncModeUI === 'function') syncModeUI();
    document.querySelectorAll('.role-link').forEach(function (link) {
        link.classList.toggle('active', link.getAttribute('href') === '/?role=' + nextRole);
    });
    try { history.replaceState(null, '', '/?role=' + encodeURIComponent(nextRole)); } catch (_) {}
}

function resetChatToEmpty() {
    if (activeSingle) {
        try { activeSingle.abort(); } catch (_) {}
        activeSingle = null;
    }
    if (activeConvo) {
        try { activeConvo.abort(); } catch (_) {}
        activeConvo = null;
    }
    if (stopBtn) stopBtn.hidden = true;
    if (sendBtn) { sendBtn.hidden = false; sendBtn.disabled = false; }
    chatBox.querySelectorAll('.msg, .action, .tool-card').forEach(function (el) { el.remove(); });
    if (emptyState) emptyState.hidden = false;
    hideStatus();
    if (budgetMeter) budgetMeter.hidden = true;
    userScrolledUp = false;
    if (typeof clearPendingImages === 'function') clearPendingImages();
    endAnswerMode();
    if (textarea) textarea.focus();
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
        topbarTitle.textContent = isConvo ? MODE_TITLE[mode][0] : singleAgentHeading(activeTitle[0]);
        topbarSub.textContent   = isConvo ? MODE_TITLE[mode][1] : activeTitle[1];
        rolePill.textContent    = isConvo ? mode.toUpperCase() : activeRole.toUpperCase();
        rolePill.className      = isConvo ? 'role-pill is-convo' : ('role-pill role-' + activeRole);
        const c = !isConvo ? customRoleColor(activeRole) : '';
        if (c) {
            rolePill.style.color = c;
            rolePill.style.borderColor = c;
        } else {
            rolePill.style.color = '';
            rolePill.style.borderColor = '';
        }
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

function userBubble(message, images) {
    const el = document.createElement('div');
    el.className = 'msg user';
    el.dataset.rawMessage = message || '';
    if (Array.isArray(images) && images.length > 0) {
        const imgRow = document.createElement('div');
        imgRow.className = 'msg-user-images';
        images.forEach(function (img) {
            const node = document.createElement('img');
            node.className = 'msg-user-thumb';
            node.src = 'data:' + img.mime_type + ';base64,' + img.data;
            node.alt = img.name || 'image';
            imgRow.appendChild(node);
        });
        el.appendChild(imgRow);
    }
    if (message) {
        const textSpan = document.createElement('span');
        textSpan.className = 'msg-user-text';
        textSpan.textContent = message;
        el.appendChild(textSpan);
    }
    const editBtn = document.createElement('button');
    editBtn.type = 'button';
    editBtn.className = 'msg-user-edit';
    editBtn.textContent = T.editPrompt || 'Edit';
    editBtn.addEventListener('click', function () {
        textarea.value = el.dataset.rawMessage || message || '';
        autoGrow();
        textarea.focus();
    });
    el.appendChild(editBtn);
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

async function runSingle(message, images) {
    const attached = Array.isArray(images) ? images : [];
    userBubble(message, attached);
    showStatus('<span class="status-tag think">' + T.statusWait + '</span> ' + T.statusSending);
    const params = new URLSearchParams({
        message: message || '',
        role: form.role.value,
        session_id: form.session_id.value,
        workdir: currentWorkdir(),
        trust_mode: currentTrustMode(),
    });
    if (attached.length > 0) {
        params.set('images_json', JSON.stringify(attached));
    }

    const controller = new AbortController();
    activeSingle = controller;
    if (stopBtn) stopBtn.hidden = false;
    sendBtn.hidden = true;

    const mySessionId = form.session_id.value;
    const bodyEl = newAssistantBubble(form.role.value);
    const wrapEl = bodyEl.parentElement;
    let raw = '';
    let guardrailBlocked = false;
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
            } else if (evType === 'guardrail') {
                let g = {}; try { g = JSON.parse(data); } catch (_) {}
                if (g.text === 'blocked') {
                    const msg = g.detail || 'Blocked by guardrail';
                    guardrailBlocked = true;
                    raw = msg;
                    const pendingId = _rafPending.get(bodyEl);
                    if (pendingId !== undefined) { cancelAnimationFrame(pendingId); _rafPending.delete(bodyEl); }
                    bodyEl.dataset.raw = msg;
                    bodyEl.textContent = msg;
                    appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + escapeHtml(msg), 'error', wrapEl);
                    showStatus(escapeHtml(msg), 'error');
                } else if (g.text === 'redacted') {
                    appendAction('<span class="status-tag fall">' + T.statusSela + '</span> ' + escapeHtml(g.detail || 'Redacted by guardrail'), 'fallback', wrapEl);
                }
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
        if (!guardrailBlocked) flushMarkdownRender(bodyEl);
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
            const pendingId = _rafPending.get(bodyEl);
            if (pendingId !== undefined) { cancelAnimationFrame(pendingId); _rafPending.delete(bodyEl); }
            if (form.session_id.value === mySessionId) {
                if (bodyEl.innerHTML.trim()) finalizeBody(bodyEl);
                else wrapEl.remove();
                appendAction('<span class="status-tag stop">' + T.statusHalt + '</span> ' + T.convoStopped, 'error', null);
            }
        } else {
            appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorDisconnected, 'error', wrapEl);
            if (!bodyEl.innerHTML.trim()) wrapEl.remove();
        }
        hideStatus();
    } finally {
        endAnswerMode();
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

    const mySessionId = form.session_id.value;
    let currentBody = null, currentWrap = null, currentRaw = '';
    let guardrailBlocked = false;
    try {
        const resp = await fetch('/converse/stream', { method: 'POST', body, signal: controller.signal });
        if (!resp.ok || !resp.body) { showStatus(T.errorHttp + ' ' + resp.status, 'error'); return; }
        await readSSE(resp, (evType, data) => {
            let d = {}; try { d = JSON.parse(data); } catch (_) {}
            if (evType === 'turn') {
                if (!guardrailBlocked) flushMarkdownRender(currentBody);
                finalizeBody(currentBody);
                currentBody = newAssistantBubble(d.role);
                currentWrap = currentBody.parentElement;
                currentRaw = '';
                guardrailBlocked = false;
                showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + fillT(T.statusAnswering, escapeHtml((d.label || d.role || '').toUpperCase())));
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
            } else if (evType === 'guardrail') {
                if (d.text === 'blocked') {
                    const msg = d.detail || 'Blocked by guardrail';
                    guardrailBlocked = true;
                    if (!currentBody) { currentBody = newAssistantBubble(d.role); currentWrap = currentBody.parentElement; }
                    currentRaw = msg;
                    const pendingId = _rafPending.get(currentBody);
                    if (pendingId !== undefined) { cancelAnimationFrame(pendingId); _rafPending.delete(currentBody); }
                    currentBody.dataset.raw = msg;
                    currentBody.textContent = msg;
                    appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + escapeHtml(msg), 'error', currentWrap);
                    showStatus(escapeHtml(msg), 'error');
                } else if (d.text === 'redacted') {
                    appendAction('<span class="status-tag fall">' + T.statusSela + '</span> ' + escapeHtml(d.detail || 'Redacted by guardrail'), 'fallback', currentWrap);
                }
            } else if (evType === 'conversation_end') {
                const map = {
                    stopped:       ['stop',  T.convoStopped],
                    max_turns:     ['fall',  T.convoMaxTurns],
                    strategy_done: ['route', T.convoStrategyDone],
                };
                const [cls, label] = map[d.reason] || ['', fillT(T.convoDoneGeneric, escapeHtml(d.reason || ''))];
                appendAction('<span class="status-tag ' + cls + '">' + label + '</span>' + usageSummary(d.usage), d.reason === 'stopped' ? 'error' : '', null);
                updateBudget(d.usage);
            } else if (evType === 'error') {
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + escapeHtml(d.text || data), 'error', null);
            } else if (evType === 'file_created') {
                appendFileDownload(d.text, currentWrap);
            }
            smartScroll();
        });
        if (!guardrailBlocked) flushMarkdownRender(currentBody);
        hideStatus();
    } catch (err) {
        if (err.name === 'AbortError') {
            if (currentBody) {
                const pendingId = _rafPending.get(currentBody);
                if (pendingId !== undefined) { cancelAnimationFrame(pendingId); _rafPending.delete(currentBody); }
            }
            if (form.session_id.value === mySessionId) {
                appendAction('<span class="status-tag stop">' + T.statusHalt + '</span> ' + T.convoStopped, 'error', null);
            }
        } else {
            appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorDisconnected, 'error', null);
        }
        hideStatus();
    } finally {
        if (form.session_id.value === mySessionId) finalizeBody(currentBody);
        endAnswerMode();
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
    const mode = modeSelect.value;
    const hasImages = mode === 'single' && pendingImages.length > 0;
    if (!message && !hasImages) return;

    if (awaitingAnswer) {
        if (!message) return;
        if (emptyState) emptyState.hidden = true;
        textarea.value = ''; autoGrow();
        userBubble(message);
        endAnswerMode();
        const body = new URLSearchParams({ session_id: form.session_id.value, answer: message });
        fetch('/answer', { method: 'POST', body }).catch(() => {});
        showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + T.statusContinuing);
        return;
    }

    if (activeConvo) {
        if (!message) return;
        if (emptyState) emptyState.hidden = true;
        textarea.value = ''; autoGrow();
        userBubble(message);
        const body = new URLSearchParams({ session_id: form.session_id.value, message });
        fetch('/converse/interject', { method: 'POST', body }).catch(() => {});
        showStatus('<span class="status-tag fall">' + T.statusSela + '</span> ' + T.statusInterjecting);
        return;
    }
    if (activeSingle) return;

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

    const imagesSnapshot = hasImages ? pendingImages.slice() : [];
    if (hasImages) clearPendingImages();
    if (emptyState) emptyState.hidden = true;
    textarea.value = ''; autoGrow();
    sendBtn.disabled = true;
    smartScroll();
    try {
        if (mode === 'single') await runSingle(message, imagesSnapshot);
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
    if (slashMenu && !slashMenu.hidden) {
        if (e.key === 'ArrowDown') { e.preventDefault(); moveSlashSelection(1); return; }
        if (e.key === 'ArrowUp') { e.preventDefault(); moveSlashSelection(-1); return; }
        if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); runSlashItem(slashIdx); return; }
        if (e.key === 'Escape') { e.preventDefault(); hideSlashMenu(); return; }
    }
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

// ── Provider health onboarding strip (non-blocking) ──────────────────────
const providerBanner = document.getElementById('provider-setup-banner');
const providerDismiss = document.getElementById('provider-setup-dismiss');
if (providerDismiss && providerBanner) {
    providerDismiss.addEventListener('click', function () {
        providerBanner.hidden = true;
        try { sessionStorage.setItem('openclawn_provider_banner_dismissed', '1'); } catch (_) {}
    });
}
fetch('/health')
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (h) {
        if (!h) return;
        const keys = h.cloud_keys || {};
        const hasProvider = h.ollama === 'up' || !!keys.anthropic || !!keys.gemini;
        const pulse = document.querySelector('.model-card .pulse');
        if (pulse) pulse.classList.toggle('is-warn', !hasProvider);
        if (!hasProvider && providerBanner) {
            let dismissed = false;
            try { dismissed = sessionStorage.getItem('openclawn_provider_banner_dismissed') === '1'; } catch (_) {}
            if (!dismissed) providerBanner.hidden = false;
        }
    })
    .catch(function () {});

// ── Smart auto-scroll + Jump-to-bottom button ────────────────────────────
let userScrolledUp = false;
const scrollBottomBtn = document.getElementById('scroll-bottom-btn');
function syncScrollBottomBtn() {
    if (scrollBottomBtn) scrollBottomBtn.hidden = !userScrolledUp;
}
chatBox.parentElement.addEventListener('scroll', function () {
    const s = chatBox.parentElement;
    userScrolledUp = s.scrollTop + s.clientHeight < s.scrollHeight - 60;
    syncScrollBottomBtn();
});
function smartScroll() {
    if (!userScrolledUp) {
        chatBox.parentElement.scrollTop = chatBox.parentElement.scrollHeight;
    }
    syncScrollBottomBtn();
}
if (scrollBottomBtn) {
    scrollBottomBtn.addEventListener('click', function () {
        userScrolledUp = false;
        chatBox.parentElement.scrollTo({ top: chatBox.parentElement.scrollHeight, behavior: 'smooth' });
        syncScrollBottomBtn();
    });
}

// ── Composer slash commands (/new, /role, /mode, /trust, /bots, /approvals)
const slashMenu = document.getElementById('slash-menu');
let slashItems = [];
let slashIdx = 0;

let savedPrompts = [];
fetch('/prompts/list')
    .then(function (r) { return r.ok ? r.json() : null; })
    .then(function (d) { if (d && Array.isArray(d.prompts)) savedPrompts = d.prompts; })
    .catch(function () {});

// Prefill composer when arriving from /prompts?prompt=...
(function prefillFromUrl() {
    try {
        const params = new URLSearchParams(window.location.search);
        const pre = params.get('prompt');
        if (pre) {
            textarea.value = pre;
            autoGrow();
            textarea.focus();
            params.delete('prompt');
            const qs = params.toString();
            history.replaceState(null, '', window.location.pathname + (qs ? '?' + qs : ''));
        }
    } catch (_) {}
})();

function buildSlashCommands() {
    const items = [
        { cmd: '/new', desc: T.slashNew || 'Start a fresh chat session', run: function () { if (typeof startNewChat === 'function') startNewChat(); else resetChatToEmpty(); } },
        { cmd: '/trust', desc: T.slashTrust || 'Toggle session Trust Mode', run: function () { if (trustToggle) { trustToggle.checked = !trustToggle.checked; toast('Trust mode: ' + (trustToggle.checked ? 'ON' : 'OFF'), 'info'); } } },
        { cmd: '/mode single', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'single'; syncModeUI(); } },
        { cmd: '/mode pipeline', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'pipeline'; syncModeUI(); } },
        { cmd: '/mode debate', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'debate'; syncModeUI(); } },
        { cmd: '/mode orchestrator', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'orchestrator'; syncModeUI(); } },
        { cmd: '/bots', desc: 'Open Bot Builder', run: function () { window.location.href = '/bots'; } },
        { cmd: '/prompts', desc: 'Open Prompt Library', run: function () { window.location.href = '/prompts'; } },
        { cmd: '/approvals', desc: 'Open Approvals Center', run: function () { window.location.href = '/approvals/center'; } },
    ];
    savedPrompts.forEach(function (p) {
        items.push({
            cmd: '/prompt ' + p.slug,
            desc: (T.slashPrompt || 'Saved prompt') + ' — ' + p.title,
            run: function () {
                if (p.role) {
                    modeSelect.value = 'single';
                    setActiveRole(p.role);
                }
                textarea.value = p.content || '';
                autoGrow();
                textarea.focus();
            },
        });
    });
    Object.keys(ROLES_META_BE || {}).forEach(function (slug) {
        items.push({
            cmd: '/role ' + slug,
            desc: (T.slashRole || 'Switch role') + ' — ' + ((ROLES_META_BE[slug] && ROLES_META_BE[slug][0]) || slug),
            run: function () {
                modeSelect.value = 'single';
                setActiveRole(slug);
            },
        });
    });
    return items;
}

function hideSlashMenu() {
    if (slashMenu) slashMenu.hidden = true;
    slashItems = [];
    slashIdx = 0;
}

function moveSlashSelection(delta) {
    if (!slashItems.length || !slashMenu) return;
    slashIdx = (slashIdx + delta + slashItems.length) % slashItems.length;
    slashMenu.querySelectorAll('.slash-item').forEach(function (el, i) {
        el.classList.toggle('active', i === slashIdx);
        if (i === slashIdx && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    });
}

function runSlashItem(idx) {
    const it = slashItems[idx];
    hideSlashMenu();
    textarea.value = '';
    autoGrow();
    if (it && typeof it.run === 'function') it.run();
}

function updateSlashMenu() {
    if (!slashMenu) return;
    const val = textarea.value;
    if (!val.startsWith('/') || val.includes('\n')) { hideSlashMenu(); return; }
    const q = val.trim().toLowerCase();
    const all = buildSlashCommands();
    slashItems = all.filter(function (it) { return it.cmd.toLowerCase().indexOf(q) !== -1; });
    if (!slashItems.length) { hideSlashMenu(); return; }
    slashIdx = 0;
    slashMenu.innerHTML = '';
    slashItems.forEach(function (it, i) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'slash-item' + (i === 0 ? ' active' : '');
        btn.innerHTML = '<code>' + escapeHtml(it.cmd) + '</code><span class="slash-desc">' + escapeHtml(it.desc) + '</span>';
        btn.addEventListener('click', function () { runSlashItem(i); });
        slashMenu.appendChild(btn);
    });
    slashMenu.hidden = false;
}
textarea.addEventListener('input', updateSlashMenu);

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

        let prevUser = wrap.previousElementSibling;
        while (prevUser && !prevUser.classList.contains('user')) prevUser = prevUser.previousElementSibling;
        const hasTextPrompt = !!(prevUser && (prevUser.dataset.rawMessage || '').trim());
        if (hasTextPrompt) {
            const regenBtn = document.createElement('button');
            regenBtn.type = 'button';
            regenBtn.className = 'msg-regen-btn';
            regenBtn.textContent = T.regenerateBtn || 'Regenerate';
            regenBtn.addEventListener('click', function () {
                if (activeSingle || activeConvo || modeSelect.value !== 'single') return;
                const rawPrompt = prevUser.dataset.rawMessage || '';
                if (!rawPrompt) return;
                textarea.value = rawPrompt;
                autoGrow();
                sendMessage();
            });
            actions.appendChild(regenBtn);
        }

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
    if (e.key !== 'Escape') return;
    const cmdOpen = document.getElementById('cmd-palette');
    const confirmOpen = document.getElementById('confirm-modal');
    if ((cmdOpen && !cmdOpen.hidden) || (confirmOpen && !confirmOpen.hidden)) return;
    if (slashMenu && !slashMenu.hidden) { hideSlashMenu(); return; }
    if ((activeSingle || activeConvo) && stopBtn && !stopBtn.hidden) {
        stopBtn.click();
        return;
    }
    if (document.activeElement === textarea) {
        textarea.blur();
    }
});

// ── Drag & drop + button + paste attach text/image files ─────────────────
const DROP_MAX_BYTES = 256 * 1024;
const IMAGE_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif']);
const IMAGE_MAX_BYTES = 4 * 1024 * 1024;
const IMAGE_MAX_COUNT = 4;
let pendingImages = [];
const imagePreviewBar = document.getElementById('image-preview-bar');

const dropIndicator = document.createElement('div');
dropIndicator.className = 'drop-indicator';
dropIndicator.innerHTML = '<div>' + escapeHtml(T.dropHint) + '</div>';
document.body.appendChild(dropIndicator);

function renderImagePreviews() {
    if (!imagePreviewBar) return;
    imagePreviewBar.innerHTML = '';
    if (!pendingImages.length) {
        imagePreviewBar.hidden = true;
        return;
    }
    pendingImages.forEach(function (img, idx) {
        const chip = document.createElement('div');
        chip.className = 'image-preview-chip';
        const thumb = document.createElement('img');
        thumb.src = 'data:' + img.mime_type + ';base64,' + img.data;
        thumb.alt = img.name || 'image';
        const nameEl = document.createElement('span');
        nameEl.className = 'image-preview-name';
        nameEl.textContent = img.name || 'image';
        const rm = document.createElement('button');
        rm.type = 'button';
        rm.className = 'image-preview-remove';
        rm.textContent = '×';
        rm.title = T.imageRemove || 'Remove image';
        rm.setAttribute('aria-label', T.imageRemove || 'Remove image');
        rm.addEventListener('click', function () {
            pendingImages.splice(idx, 1);
            renderImagePreviews();
        });
        chip.appendChild(thumb);
        chip.appendChild(nameEl);
        chip.appendChild(rm);
        imagePreviewBar.appendChild(chip);
    });
    imagePreviewBar.hidden = false;
}

function clearPendingImages() {
    pendingImages = [];
    renderImagePreviews();
}

function addImageAttachment(file) {
    if (!file) return;
    const mime = (file.type || '').toLowerCase();
    if (!IMAGE_MIMES.has(mime)) {
        toast(T.imageUnsupported || 'Unsupported image type', 'error');
        return;
    }
    if (pendingImages.length >= IMAGE_MAX_COUNT) {
        toast(fillT(T.imageLimit || 'Max __D__ images per turn', IMAGE_MAX_COUNT), 'error');
        return;
    }
    if (file.size > IMAGE_MAX_BYTES) {
        toast(fillT(T.imageTooLarge || 'Image too large (max __D__ MB)', IMAGE_MAX_BYTES / (1024 * 1024)), 'error');
        return;
    }
    const reader = new FileReader();
    reader.onload = function () {
        const result = String(reader.result || '');
        const commaIdx = result.indexOf(',');
        const b64 = commaIdx >= 0 ? result.slice(commaIdx + 1) : result;
        if (!b64) { toast(T.fileReadFailed, 'error'); return; }
        if (pendingImages.length >= IMAGE_MAX_COUNT) {
            toast(fillT(T.imageLimit || 'Max __D__ images per turn', IMAGE_MAX_COUNT), 'error');
            return;
        }
        const name = file.name || ('pasted-' + (pendingImages.length + 1) + '.' + (mime.split('/')[1] || 'png'));
        pendingImages.push({ mime_type: mime, data: b64, name: name });
        renderImagePreviews();
        textarea.focus();
        toast(fillT(T.imageAttached || 'Image "__D__" attached', name), 'success');
    };
    reader.onerror = function () { toast(T.fileReadFailed, 'error'); };
    reader.readAsDataURL(file);
}

function insertTextFile(file) {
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
}

function handleSelectedFiles(fileList) {
    if (!fileList || !fileList.length) return;
    Array.from(fileList).forEach(function (file) {
        if (file && file.type && IMAGE_MIMES.has(file.type.toLowerCase())) {
            addImageAttachment(file);
        } else {
            insertTextFile(file);
        }
    });
}

const attachBtn = document.getElementById('attach-file-btn');
const attachInput = document.getElementById('attach-file-input');
if (attachBtn && attachInput) {
    attachBtn.addEventListener('click', function () { attachInput.click(); });
    attachInput.addEventListener('change', function () {
        handleSelectedFiles(attachInput.files);
        attachInput.value = '';
    });
}

textarea.addEventListener('paste', function (e) {
    const items = e.clipboardData && e.clipboardData.items;
    if (!items) return;
    let handledImage = false;
    Array.from(items).forEach(function (item) {
        if (item.kind === 'file' && item.type && IMAGE_MIMES.has(item.type.toLowerCase())) {
            const f = item.getAsFile();
            if (f) {
                addImageAttachment(f);
                handledImage = true;
            }
        }
    });
    if (handledImage) e.preventDefault();
});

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
    handleSelectedFiles(e.dataTransfer.files);
});

// OpenCLAWN Chat Client — single-agent & multi-agent SSE streaming, history,
// interactive HITL approvals, file drag-drop, and offline-safe markdown rendering.
const { T, SINGLE_ROLE, SINGLE_TITLE, ROLES_META_BE, ROLES_COLORS_BE = {}, ROLES_STARTER_PROMPTS_BE = {}, ROLES_AVATARS_BE = {}, ROLES_PREFERRED_MODELS_BE = {}, IS_ADMIN = false, CSRF_TOKEN = '', fillT } = window.OPENCLAWN_DATA;
window.openclawnPlanMode = false;
const modelOverrideSelect = document.getElementById('model-override-select');
const reasoningEffortSelect = document.getElementById('reasoning-effort-select');
const btnModeAct = document.getElementById('btn-mode-act');
const btnModePlan = document.getElementById('btn-mode-plan');
function setPlanMode(on) {
    window.openclawnPlanMode = !!on;
    if (btnModeAct) { btnModeAct.classList.toggle('active', !on); btnModeAct.setAttribute('aria-pressed', !on ? 'true' : 'false'); }
    if (btnModePlan) { btnModePlan.classList.toggle('active', !!on); btnModePlan.setAttribute('aria-pressed', on ? 'true' : 'false'); }
    document.body.classList.toggle('plan-mode-active', !!on);
    if (typeof renderInspector === 'function') renderInspector();
}
if (btnModeAct) btnModeAct.addEventListener('click', function () { setPlanMode(false); });
if (btnModePlan) btnModePlan.addEventListener('click', function () { setPlanMode(true); });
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

function _hasTurnArtifacts(wrapEl) {
    if (!wrapEl) return false;
    return !!wrapEl.querySelector('.think-block, .work-group, .tool-row, .tool-card, .action, .plan-checklist, .subagent-card, .question-options');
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

function refreshEmptyStarterPrompts(roleSlug) {
    if (!emptyState) return;
    const suggestBox = emptyState.querySelector('.suggest');
    const customPrompts = ROLES_STARTER_PROMPTS_BE && Array.isArray(ROLES_STARTER_PROMPTS_BE[roleSlug]) ? ROLES_STARTER_PROMPTS_BE[roleSlug] : [];
    if (suggestBox && customPrompts.length) {
        if (!suggestBox.dataset.defaultHtml) suggestBox.dataset.defaultHtml = suggestBox.innerHTML;
        suggestBox.innerHTML = '';
        customPrompts.forEach(function (q) {
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.dataset.q = q;
            btn.textContent = q;
            suggestBox.appendChild(btn);
        });
    } else if (suggestBox && suggestBox.dataset.defaultHtml) {
        suggestBox.innerHTML = suggestBox.dataset.defaultHtml;
    }
}
refreshEmptyStarterPrompts(activeRole);
if (emptyState) {
    const suggestBox = emptyState.querySelector('.suggest');
    if (suggestBox) {
        suggestBox.addEventListener('click', function (e) {
            const btn = e.target.closest('button[data-q]');
            if (!btn || !suggestBox.contains(btn)) return;
            textarea.value = btn.dataset.q;
            autoGrow();
            sendMessage();
        });
    }
}

function setActiveRole(nextRole) {
    if (!nextRole) return;
    activeRole = nextRole;
    const meta = (ROLES_META_BE && ROLES_META_BE[nextRole]) || [nextRole.toUpperCase(), ''];
    activeTitle = [meta[0] || nextRole.toUpperCase(), meta[1] || ''];
    form.role.value = nextRole;
    if (typeof syncModeUI === 'function') syncModeUI();
    if (modelOverrideSelect) {
        const pref = (ROLES_PREFERRED_MODELS_BE && ROLES_PREFERRED_MODELS_BE[nextRole]) || '';
        modelOverrideSelect.value = Array.from(modelOverrideSelect.options).some(function (o) { return o.value === pref; }) ? pref : '';
    }
    refreshEmptyStarterPrompts(nextRole);
    document.querySelectorAll('.role-link').forEach(function (link) {
        link.classList.toggle('active', link.getAttribute('href') === '/?role=' + nextRole);
    });
    if (typeof renderInspector === 'function') renderInspector();
    try { history.replaceState(null, '', '/?role=' + encodeURIComponent(nextRole)); } catch (_) {}
}

function resetChatToEmpty() {
    if (typeof clearAllThinkingTimers === 'function') clearAllThinkingTimers();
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
    if (typeof resetInspector === 'function') resetInspector();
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
    if (typeof renderInspector === 'function') renderInspector();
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
        const avatar = (ROLES_AVATARS_BE && ROLES_AVATARS_BE[role]) || '';
        header.innerHTML =
            (avatar ? '<span class="role-avatar">' + escapeHtml(avatar) + '</span>' : '<span class="role-dot"' + dotStyle + '></span>') +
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

function handleStatus(s, beforeEl) {
    if (s.text === 'question') {
        appendAction(statusLabel(s.text, s.detail), 'ask', beforeEl);
        if (s.data && Array.isArray(s.data.options) && s.data.options.length && typeof renderQuestionOptions === 'function') {
            renderQuestionOptions(s.data.options, beforeEl);
        }
        beginAnswerMode(s.detail);
        return;
    }
    if (s.text === 'thinking') {
        showStatus(statusLabel(s.text, s.detail));
    } else if (s.text === 'tool' || s.text === 'tool_trusted') {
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
    document.querySelectorAll('.question-options button:not(:disabled)').forEach(function (b) {
        b.disabled = true;
    });
}

// ── Mode SINGLE: 1 agent (endpoint /chat/stream) ──────────────────────────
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
        plan_mode: window.openclawnPlanMode ? '1' : '0',
        model_override: (modelOverrideSelect && modelOverrideSelect.value) || '',
        reasoning_effort: (reasoningEffortSelect && reasoningEffortSelect.value) || 'medium',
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
    bodyEl.dataset.turnIndex = String(Math.max(0, chatBox.querySelectorAll('.msg.user, .msg.assistant').length - 1));
    if (window.openclawnPlanMode) bodyEl.dataset.planMode = '1';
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
        const resp = await fetch('/chat/stream', {
            method: 'POST',
            headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
            body: params,
            signal: controller.signal,
        });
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
                if (typeof collapseThinking === 'function') collapseThinking(bodyEl);
                raw += piece;
                scheduleMarkdownRender(bodyEl, raw);
                showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + T.statusWriting);
            } else if (evType === 'status') {
                try {
                    const sObj = JSON.parse(data);
                    if ((sObj.text === 'approval' || sObj.text === 'question') && typeof collapseThinking === 'function') {
                        collapseThinking(bodyEl);
                    }
                    handleStatus(sObj, wrapEl);
                } catch (_) {}
            } else if (evType === 'tool_start') {
                if (typeof collapseThinking === 'function') collapseThinking(bodyEl);
                try { if (typeof handleToolStart === 'function') handleToolStart(JSON.parse(data), wrapEl); } catch (_) {}
            } else if (evType === 'tool_done') {
                try { if (typeof handleToolDone === 'function') handleToolDone(JSON.parse(data), wrapEl); } catch (_) {}
            } else if (evType === 'todo_update') {
                try { if (typeof handleTodoUpdate === 'function') handleTodoUpdate(JSON.parse(data), wrapEl); } catch (_) {}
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
            if (_hasTurnArtifacts(wrapEl)) {
                finalizeBody(bodyEl);
            } else {
                wrapEl.remove();
            }
            if (statusLine.className.indexOf('error') === -1 && !_hasTurnArtifacts(wrapEl)) {
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorNoAnswer, 'error', null);
            }
        } else {
            finalizeBody(bodyEl);
        }
        if (statusLine.className.indexOf('error') === -1) hideStatus();
    } catch (err) {
        clearTimeout(watchdog);
        if (typeof finalizeRunningTimeline === 'function') finalizeRunningTimeline(wrapEl);
        if (err.name === 'AbortError') {
            const pendingId = _rafPending.get(bodyEl);
            if (pendingId !== undefined) { cancelAnimationFrame(pendingId); _rafPending.delete(bodyEl); }
            if (form.session_id.value === mySessionId) {
                if (bodyEl.innerHTML.trim() || _hasTurnArtifacts(wrapEl)) finalizeBody(bodyEl);
                else wrapEl.remove();
                appendAction('<span class="status-tag stop">' + T.statusHalt + '</span> ' + T.convoStopped, 'error', null);
            }
        } else {
            if (bodyEl.innerHTML.trim() || _hasTurnArtifacts(wrapEl)) {
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorDisconnected, 'error', wrapEl);
                finalizeBody(bodyEl);
            } else {
                wrapEl.remove();
                appendAction('<span class="status-tag stop">' + T.statusErr + '</span> ' + T.errorDisconnected, 'error', null);
            }
        }
        hideStatus();
    } finally {
        if (typeof collapseThinking === 'function') collapseThinking(bodyEl);
        if (typeof finalizeRunningTimeline === 'function') finalizeRunningTimeline(wrapEl);
        endAnswerMode();
        if (activeSingle === controller) {
            activeSingle = null;
            if (stopBtn) stopBtn.hidden = true;
            sendBtn.hidden = false;
        }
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
        const resp = await fetch('/converse/stream', {
            method: 'POST',
            headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
            body,
            signal: controller.signal,
        });
        if (!resp.ok || !resp.body) { showStatus(T.errorHttp + ' ' + resp.status, 'error'); return; }
        await readSSE(resp, (evType, data) => {
            let d = {}; try { d = JSON.parse(data); } catch (_) {}
            if (evType === 'turn') {
                if (currentBody && typeof collapseThinking === 'function') collapseThinking(currentBody);
                if (!guardrailBlocked) flushMarkdownRender(currentBody);
                finalizeBody(currentBody);
                currentBody = newAssistantBubble(d.role);
                currentBody.dataset.isConvo = '1';
                currentWrap = currentBody.parentElement;
                currentRaw = '';
                guardrailBlocked = false;
                showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + fillT(T.statusAnswering, escapeHtml((d.label || d.role || '').toUpperCase())));
            } else if (evType === 'thinking') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentBody.dataset.isConvo = '1'; currentWrap = currentBody.parentElement; }
                appendThinking(currentBody, d.text || '');
            } else if (evType === 'token') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentBody.dataset.isConvo = '1'; currentWrap = currentBody.parentElement; }
                if (typeof collapseThinking === 'function') collapseThinking(currentBody);
                currentRaw += (d.text || '');
                scheduleMarkdownRender(currentBody, currentRaw);
            } else if (evType === 'status') {
                if ((d.text === 'approval' || d.text === 'question') && currentBody && typeof collapseThinking === 'function') {
                    collapseThinking(currentBody);
                }
                handleStatus(d, currentWrap);
            } else if (evType === 'tool_start') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentBody.dataset.isConvo = '1'; currentWrap = currentBody.parentElement; }
                if (typeof collapseThinking === 'function') collapseThinking(currentBody);
                if (typeof handleToolStart === 'function') handleToolStart(d, currentWrap);
            } else if (evType === 'tool_done') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentBody.dataset.isConvo = '1'; currentWrap = currentBody.parentElement; }
                if (typeof handleToolDone === 'function') handleToolDone(d, currentWrap);
            } else if (evType === 'todo_update') {
                if (!currentBody) { currentBody = newAssistantBubble(d.role); currentBody.dataset.isConvo = '1'; currentWrap = currentBody.parentElement; }
                if (typeof handleTodoUpdate === 'function') handleTodoUpdate(d, currentWrap);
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
        if (currentWrap && typeof finalizeRunningTimeline === 'function') finalizeRunningTimeline(currentWrap);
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
        if (currentBody && typeof collapseThinking === 'function') collapseThinking(currentBody);
        if (currentWrap && typeof finalizeRunningTimeline === 'function') finalizeRunningTimeline(currentWrap);
        if (form.session_id.value === mySessionId) finalizeBody(currentBody);
        endAnswerMode();
        if (activeConvo === controller) {
            activeConvo = null;
            if (stopBtn) stopBtn.hidden = true;
            sendBtn.hidden = false;
        }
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
        fetch('/answer', {
            method: 'POST',
            headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
            body,
        }).catch(() => {});
        showStatus('<span class="status-tag think">' + T.statusGen + '</span> ' + T.statusContinuing);
        return;
    }

    if (activeConvo) {
        if (!message) return;
        if (emptyState) emptyState.hidden = true;
        textarea.value = ''; autoGrow();
        userBubble(message);
        const body = new URLSearchParams({ session_id: form.session_id.value, message });
        fetch('/converse/interject', {
            method: 'POST',
            headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
            body,
        }).catch(() => {});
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
            fetch('/converse/stop', {
                method: 'POST',
                headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
                body,
            }).catch(() => {});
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
    if (mentionMenu && !mentionMenu.hidden) {
        if (e.key === 'ArrowDown') { e.preventDefault(); moveMentionSelection(1); return; }
        if (e.key === 'ArrowUp') { e.preventDefault(); moveMentionSelection(-1); return; }
        if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); runMentionItem(mentionIdx); return; }
        if (e.key === 'Escape') { e.preventDefault(); hideMentionMenu(); return; }
    }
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

// Starter prompts are handled via delegated listener on .suggest (above).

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
        { cmd: '/plan', desc: T.slashPlan || 'Toggle Plan (read-only) mode', run: function () { setPlanMode(!window.openclawnPlanMode); toast((window.openclawnPlanMode ? 'Plan' : 'Act') + ' mode', 'info'); } },
        { cmd: '/trust', desc: T.slashTrust || 'Toggle session Trust Mode', run: function () { if (trustToggle) { trustToggle.checked = !trustToggle.checked; toast('Trust mode: ' + (trustToggle.checked ? 'ON' : 'OFF'), 'info'); } } },
        { cmd: '/mode single', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'single'; syncModeUI(); } },
        { cmd: '/mode pipeline', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'pipeline'; syncModeUI(); } },
        { cmd: '/mode debate', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'debate'; syncModeUI(); } },
        { cmd: '/mode orchestrator', desc: T.slashMode || 'Switch mode', run: function () { modeSelect.value = 'orchestrator'; syncModeUI(); } },
        { cmd: '/bots', desc: 'Open Bot Builder', run: function () { window.location.href = '/bots'; } },
        { cmd: '/prompts', desc: 'Open Prompt Library', run: function () { window.location.href = '/prompts'; } },
        { cmd: '/approvals', desc: 'Open Approvals Center', run: function () { window.location.href = '/approvals/center'; } },
    ];
    if (IS_ADMIN) {
        items.push({
            cmd: '/create-bot',
            desc: T.slashCreateBot || 'Open Quick Bot Creator',
            run: function (rawArgs) {
                if (typeof openQuickBotModal === 'function') openQuickBotModal(rawArgs || '');
                else window.location.href = '/bots';
            },
        });
    }
    savedSquads.forEach(function (sq) {
        items.push({
            cmd: '/squad ' + sq.slug,
            desc: (T.slashSquad || 'Squad') + ' — ' + sq.name,
            run: function () { applySquadPreset(sq); },
        });
    });
    savedPrompts.forEach(function (p) {
        items.push({
            cmd: '/prompt ' + p.slug,
            desc: (T.slashPrompt || 'Saved prompt') + ' — ' + p.title,
            run: function () {
                if (p.role) {
                    modeSelect.value = 'single';
                    if (p.role !== activeRole && typeof startNewChat === 'function') {
                        setActiveRole(p.role);
                        startNewChat();
                    } else {
                        setActiveRole(p.role);
                    }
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
                if (slug !== activeRole && typeof startNewChat === 'function') {
                    setActiveRole(slug);
                    startNewChat();
                } else {
                    setActiveRole(slug);
                }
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
    const rawVal = textarea.value.trim();
    const spaceIdx = rawVal.indexOf(' ');
    const trailing = spaceIdx !== -1 ? rawVal.slice(spaceIdx + 1).trim() : '';
    hideSlashMenu();
    textarea.value = '';
    autoGrow();
    if (it && typeof it.run === 'function') it.run(trailing);
}

function updateSlashMenu() {
    if (!slashMenu) return;
    const val = textarea.value;
    if (!val.startsWith('/') || val.includes('\n')) { hideSlashMenu(); return; }
    const q = val.trim().toLowerCase();
    const all = buildSlashCommands();
    slashItems = all.filter(function (it) {
        const c = it.cmd.toLowerCase();
        return c.indexOf(q) !== -1 || (c === '/create-bot' && q.startsWith('/create-bot '));
    });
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

// ── Saved Squad Presets (Orca multi-agent teams) ─────────────────────────
let savedSquads = [];
const squadChipsEl = document.getElementById('squad-chips');
const saveSquadBtn = document.getElementById('save-squad-btn');

function applySquadPreset(sq) {
    if (!sq) return;
    modeSelect.value = sq.pattern || 'pipeline';
    const order = Array.isArray(sq.participants) ? sq.participants : [];
    const want = new Set(order);
    const chipByRole = new Map();
    chips.forEach(function (c) {
        chipByRole.set(c.dataset.role, c);
        c.classList.toggle('active', want.has(c.dataset.role));
    });
    if (participantsBox) {
        const frag = document.createDocumentFragment();
        order.forEach(function (role) {
            const el = chipByRole.get(role);
            if (el) frag.appendChild(el);
        });
        chips.forEach(function (c) {
            if (!want.has(c.dataset.role)) frag.appendChild(c);
        });
        participantsBox.appendChild(frag);
        chips.sort(function (a, b) {
            return Array.prototype.indexOf.call(participantsBox.children, a) -
                Array.prototype.indexOf.call(participantsBox.children, b);
        });
    }
    rounds = Math.min(5, Math.max(1, Number(sq.rounds || 1)));
    if (roundsVal) roundsVal.textContent = String(rounds);
    syncModeUI();
}

function renderSquadChips() {
    if (!squadChipsEl) return;
    squadChipsEl.innerHTML = '';
    savedSquads.forEach(function (sq) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'role-chip squad-chip';
        btn.title = sq.description || (sq.pattern + ': ' + (sq.participants || []).join(' → '));
        btn.textContent = sq.name;
        btn.addEventListener('click', function () { applySquadPreset(sq); });
        squadChipsEl.appendChild(btn);
    });
}

function loadSquads() {
    fetch('/squads')
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (d) {
            if (d && Array.isArray(d.squads)) {
                savedSquads = d.squads;
                renderSquadChips();
            }
        })
        .catch(function () {});
}
loadSquads();

if (saveSquadBtn) {
    saveSquadBtn.addEventListener('click', async function () {
        const name = window.prompt(T.squadNamePrompt || 'Squad name:');
        if (!name || !name.trim()) return;
        const parts = activeRoles();
        try {
            const resp = await fetch('/squads', {
                method: 'POST',
                headers: Object.assign(
                    { 'Content-Type': 'application/json' },
                    CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {}
                ),
                body: JSON.stringify({
                    name: name.trim(),
                    pattern: modeSelect.value === 'single' ? 'pipeline' : modeSelect.value,
                    participants: parts,
                    rounds,
                }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            if (typeof toast === 'function') toast(T.squadSaved || 'Squad saved', 'success');
            loadSquads();
        } catch (err) {
            if (typeof toast === 'function') toast(err.message, 'error');
        }
    });
}

// ── `@` Context Mentions autocomplete ────────────────────────────────────
const mentionMenu = document.getElementById('mention-menu');
let mentionItems = [];
let mentionIdx = 0;
let mentionTimer = null;
let mentionTokenStart = -1;
let mentionReqSeq = 0;
let mentionAbort = null;

function _caretPos(el) {
    return (el && typeof el.selectionStart === 'number') ? el.selectionStart : (el ? el.value.length : 0);
}

function hideMentionMenu() {
    clearTimeout(mentionTimer);
    mentionTimer = null;
    mentionReqSeq += 1;
    if (mentionAbort) {
        try { mentionAbort.abort(); } catch (_) {}
        mentionAbort = null;
    }
    if (mentionMenu) mentionMenu.hidden = true;
    mentionItems = [];
    mentionIdx = 0;
    mentionTokenStart = -1;
}

function moveMentionSelection(delta) {
    if (!mentionItems.length || !mentionMenu) return;
    mentionIdx = (mentionIdx + delta + mentionItems.length) % mentionItems.length;
    mentionMenu.querySelectorAll('.slash-item').forEach(function (el, i) {
        el.classList.toggle('active', i === mentionIdx);
        if (i === mentionIdx && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    });
}

function runMentionItem(idx) {
    const it = mentionItems[idx];
    const start = mentionTokenStart;
    const cur = textarea.value;
    const pos = _caretPos(textarea);
    hideMentionMenu();
    if (!it || start < 0 || pos < start) return;
    if (it.kind === 'bot') {
        const nextVal = cur.slice(0, start) + cur.slice(pos);
        modeSelect.value = 'single';
        if (it.value !== activeRole && typeof startNewChat === 'function') {
            setActiveRole(it.value);
            startNewChat();
        } else {
            setActiveRole(it.value);
        }
        textarea.value = nextVal;
        autoGrow();
        textarea.focus();
        try { textarea.setSelectionRange(start, start); } catch (_) {}
        return;
    }
    const token = it.kind === 'skill' ? ('@skill:' + it.value + ' ') : ('@' + it.value + ' ');
    const newPos = start + token.length;
    textarea.value = cur.slice(0, start) + token + cur.slice(pos);
    autoGrow();
    textarea.focus();
    try { textarea.setSelectionRange(newPos, newPos); } catch (_) {}
}

function updateMentionMenu() {
    if (!mentionMenu) return;
    if (slashMenu && !slashMenu.hidden) { hideMentionMenu(); return; }
    const pos = _caretPos(textarea);
    const before = textarea.value.slice(0, pos);
    const m = /(?:^|\s)@([^\s@]{0,60})$/.exec(before);
    if (!m) { hideMentionMenu(); return; }
    const tokenStart = before.lastIndexOf('@');
    const q = m[1] || '';
    clearTimeout(mentionTimer);
    if (mentionAbort) {
        try { mentionAbort.abort(); } catch (_) {}
        mentionAbort = null;
    }
    const seq = ++mentionReqSeq;
    mentionTokenStart = tokenStart;
    mentionTimer = setTimeout(async function () {
        if (seq !== mentionReqSeq) return;
        const controller = new AbortController();
        mentionAbort = controller;
        try {
            const url = '/context/mentions?q=' + encodeURIComponent(q) +
                '&session_id=' + encodeURIComponent(form.session_id.value || '') +
                '&workdir=' + encodeURIComponent(currentWorkdir());
            const resp = await fetch(url, { signal: controller.signal });
            if (seq !== mentionReqSeq) return;
            if (!resp.ok) { hideMentionMenu(); return; }
            const d = await resp.json();
            if (seq !== mentionReqSeq || (slashMenu && !slashMenu.hidden)) return;
            const built = [];
            (d.files || []).slice(0, 8).forEach(function (f) {
                built.push({ kind: 'file', label: '@' + f, desc: T.mentionFiles || 'File', value: f });
            });
            (d.skills || []).slice(0, 5).forEach(function (s) {
                built.push({ kind: 'skill', label: '@skill:' + s.name, desc: (T.mentionSkills || 'Skill') + (s.role ? ' · ' + s.role : ''), value: s.name });
            });
            (d.bots || []).slice(0, 5).forEach(function (b) {
                built.push({ kind: 'bot', label: '@' + b.slug, desc: (T.mentionBots || 'Bot') + ' — ' + b.name, value: b.slug });
            });
            if (!built.length) { hideMentionMenu(); return; }
            mentionTokenStart = tokenStart;
            mentionItems = built;
            mentionIdx = 0;
            mentionMenu.innerHTML = '';
            built.forEach(function (it, i) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'slash-item' + (i === 0 ? ' active' : '');
                btn.innerHTML = '<code>' + escapeHtml(it.label) + '</code><span class="slash-desc">' + escapeHtml(it.desc) + '</span>';
                btn.addEventListener('mousedown', function (e) { e.preventDefault(); });
                btn.addEventListener('click', function () { runMentionItem(i); });
                mentionMenu.appendChild(btn);
            });
            mentionMenu.hidden = false;
        } catch (err) {
            if (err && err.name === 'AbortError') return;
            if (seq === mentionReqSeq) hideMentionMenu();
        } finally {
            if (mentionAbort === controller) mentionAbort = null;
        }
    }, 140);
}
textarea.addEventListener('input', updateMentionMenu);
textarea.addEventListener('click', updateMentionMenu);
textarea.addEventListener('keyup', function (e) {
    if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === 'Home' || e.key === 'End') {
        updateMentionMenu();
    }
});
document.addEventListener('click', function (e) {
    if (!mentionMenu || mentionMenu.hidden) return;
    if (e.target === textarea || mentionMenu.contains(e.target)) return;
    hideMentionMenu();
});

// ── In-Chat Quick Bot Creator Modal (Orca-style) ─────────────────────────
const quickBotModal = document.getElementById('quick-bot-modal');
const quickBotPrompt = document.getElementById('quick-bot-prompt');
const quickBotPreview = document.getElementById('quick-bot-preview');
const quickBotCancel = document.getElementById('quick-bot-cancel');
const quickBotGenBtn = document.getElementById('quick-bot-gen-btn');
const quickBotCreateBtn = document.getElementById('quick-bot-create-btn');
const sidebarNewBotBtn = document.getElementById('sidebar-new-bot-btn');

function openQuickBotModal(prefill) {
    if (!quickBotModal) return;
    quickBotModal.hidden = false;
    if (quickBotPreview) quickBotPreview.hidden = true;
    if (quickBotPrompt) { quickBotPrompt.value = prefill || ''; quickBotPrompt.focus(); }
}
function closeQuickBotModal() {
    if (quickBotModal) quickBotModal.hidden = true;
}
if (sidebarNewBotBtn && quickBotModal && IS_ADMIN) {
    sidebarNewBotBtn.addEventListener('click', function (e) {
        e.preventDefault();
        openQuickBotModal();
    });
}
if (quickBotCancel) quickBotCancel.addEventListener('click', closeQuickBotModal);
if (quickBotModal) {
    quickBotModal.addEventListener('click', function (e) {
        if (e.target === quickBotModal) closeQuickBotModal();
    });
}
if (quickBotGenBtn && quickBotPrompt) {
    quickBotGenBtn.addEventListener('click', async function () {
        const prompt = quickBotPrompt.value.trim();
        if (!prompt) { quickBotPrompt.focus(); return; }
        quickBotGenBtn.disabled = true;
        try {
            const resp = await fetch('/bots/generate', {
                method: 'POST',
                headers: Object.assign(
                    { 'Content-Type': 'application/json' },
                    CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {}
                ),
                body: JSON.stringify({ prompt, use_llm: false }),
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            const b = data.bot || {};
            if (quickBotPreview) {
                quickBotPreview.innerHTML =
                    '<strong>' + escapeHtml(b.name || '') + '</strong> <code>' + escapeHtml(b.slug || '') + '</code>' +
                    '<div class="muted">' + escapeHtml(b.description || '') + '</div>' +
                    '<div class="muted">' + escapeHtml((b.tools || []).length + ' tools · ' + (b.policy_preset || 'standard')) + '</div>';
                quickBotPreview.hidden = false;
            }
        } catch (err) {
            if (typeof toast === 'function') toast(err.message, 'error');
        } finally {
            quickBotGenBtn.disabled = false;
        }
    });
}
if (quickBotCreateBtn && quickBotPrompt) {
    quickBotCreateBtn.addEventListener('click', async function () {
        const prompt = quickBotPrompt.value.trim();
        if (!prompt) { quickBotPrompt.focus(); return; }
        quickBotCreateBtn.disabled = true;
        try {
            const fd = new URLSearchParams({ prompt, use_llm: '0' });
            const resp = await fetch('/bots/quick-create', {
                method: 'POST',
                headers: Object.assign(
                    { Accept: 'application/json' },
                    CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {}
                ),
                body: fd,
            });
            const data = await resp.json();
            if (!resp.ok || !data.ok) throw new Error(data.error || ('HTTP ' + resp.status));
            window.location.href = data.chat_url || ('/?role=' + encodeURIComponent(data.bot.slug));
        } catch (err) {
            if (typeof toast === 'function') toast(err.message, 'error');
            quickBotCreateBtn.disabled = false;
        }
    });
}
document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && quickBotModal && !quickBotModal.hidden) {
        e.stopImmediatePropagation();
        e.stopPropagation();
        closeQuickBotModal();
    }
});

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


// ── Keyboard shortcuts (⌘K owned globally by ui.js Command Palette) ──────
document.addEventListener('keydown', function (e) {
    if (e.key !== 'Escape') return;
    const cmdOpen = document.getElementById('cmd-palette');
    const confirmOpen = document.getElementById('confirm-modal');
    if ((cmdOpen && !cmdOpen.hidden) || (confirmOpen && !confirmOpen.hidden)) return;
    if (mentionMenu && !mentionMenu.hidden) {
        if (e.key === 'ArrowDown') { e.preventDefault(); moveMentionSelection(1); return; }
        if (e.key === 'ArrowUp') { e.preventDefault(); moveMentionSelection(-1); return; }
        if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); runMentionItem(mentionIdx); return; }
        if (e.key === 'Escape') { e.preventDefault(); hideMentionMenu(); return; }
    }
    if (slashMenu && !slashMenu.hidden) { hideSlashMenu(); return; }
    if ((activeSingle || activeConvo) && stopBtn && !stopBtn.hidden) {
        stopBtn.click();
        return;
    }
    if (document.activeElement === textarea) {
        textarea.blur();
    }
});


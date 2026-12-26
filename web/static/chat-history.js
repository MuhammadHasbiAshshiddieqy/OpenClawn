// ── Chat history & per-role active session persistence ───────────────────
function lsSessionKey(roleOverride) {
    return 'openclawn_active_session_' + (roleOverride || activeRole || SINGLE_ROLE);
}
const historyListEl = document.getElementById('chat-history-list');
const newChatBtn = document.getElementById('new-chat-btn');

function currentSessionId() { return form.session_id.value; }
function setSessionId(id, roleOverride) {
    form.session_id.value = id;
    try { localStorage.setItem(lsSessionKey(roleOverride), id); } catch (_) { /* incognito: no-op */ }
}

function generateClientSessionId() {
    return 'sess-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
}
function startNewChat() {
    setSessionId(generateClientSessionId());
    if (typeof resetChatToEmpty === 'function') resetChatToEmpty();
    highlightActiveHistoryItem();
    loadPendingApprovals();
}
if (newChatBtn) newChatBtn.addEventListener('click', startNewChat);

async function loadChatSession(sessionId, opts) {
    if (typeof clearAllThinkingTimers === 'function') clearAllThinkingTimers();
    if (typeof activeSingle !== 'undefined' && activeSingle) {
        try { activeSingle.abort(); } catch (_) {}
    }
    if (typeof activeConvo !== 'undefined' && activeConvo) {
        try { activeConvo.abort(); } catch (_) {}
    }
    if (typeof endAnswerMode === 'function') endAnswerMode();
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
        chatBox.querySelectorAll('.msg, .action, .tool-card').forEach(function (el) { el.remove(); });
        if (typeof resetInspector === 'function') resetInspector();
        if (emptyState) emptyState.hidden = false;
        if (opts && opts.role && opts.role !== activeRole && typeof setActiveRole === 'function') {
            setActiveRole(opts.role);
        }
        setSessionId(sessionId, turnRole);
        highlightActiveHistoryItem();
        if (typeof renderInspector === 'function') renderInspector();
        return true;
    }
    if (emptyState) emptyState.hidden = true;
    chatBox.querySelectorAll('.msg, .action, .tool-card').forEach(function (el) { el.remove(); });
    if (typeof resetInspector === 'function') resetInspector();
    turns.forEach(function (turn, idx) {
        if (turn.role === 'user') {
            userBubble(turn.content);
        } else {
            const body = newAssistantBubble(turnRole);
            const wrap = body.parentElement;
            const meta = turn.meta && typeof turn.meta === 'object' ? turn.meta : {};
            if (meta.thinking_ms || meta.thinking_preview) {
                if (typeof renderHistoricalThinking === 'function') {
                    renderHistoricalThinking(wrap, meta.thinking_ms, meta.thinking_preview);
                }
            }
            if (Array.isArray(meta.tools) && meta.tools.length) {
                if (typeof renderHistoricalTools === 'function') {
                    renderHistoricalTools(wrap, meta.tools);
                }
            }
            if (meta.plan_mode) body.dataset.planMode = '1';
            body.dataset.turnIndex = String(idx);
            body.dataset.raw = turn.content || '';
            body.innerHTML = renderMarkdown(turn.content || '');
            finalizeBody(body);
        }
    });
    if (opts && opts.role && opts.role !== activeRole && typeof setActiveRole === 'function') {
        setActiveRole(opts.role);
    }
    setSessionId(sessionId, turnRole);
    highlightActiveHistoryItem();
    if (typeof renderInspector === 'function') renderInspector();
    smartScroll();
    return true;
}

async function deleteChatSession(sessionId, itemEl) {
    const confirmed = typeof window.openclawnConfirm === 'function'
        ? await window.openclawnConfirm(T.historyDeleteConfirm)
        : window.confirm(T.historyDeleteConfirm);
    if (!confirmed) return;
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

const BUCKET_LABELS = { pinned: 'bucketPinned', today: 'bucketToday', yesterday: 'bucketYesterday', '7d': 'bucket7d', '30d': 'bucket30d', older: 'bucketOlder' };
const BUCKET_ORDER = ['pinned', 'today', 'yesterday', '7d', '30d', 'older'];
const historySearchEl = document.getElementById('chat-history-search');
const exportChatBtn = document.getElementById('export-chat-btn');
let historySearchTimer = null;

if (exportChatBtn) {
    exportChatBtn.addEventListener('click', function () {
        const sid = currentSessionId();
        if (!sid) return;
        window.location.href = '/chat-sessions/' + encodeURIComponent(sid) + '/export?format=md';
    });
}

async function patchChatSession(sessionId, payload) {
    const headers = { 'Content-Type': 'application/json', 'Accept': 'application/json' };
    if (CSRF_TOKEN) headers['X-CSRF-Token'] = CSRF_TOKEN;
    const resp = await fetch('/chat-sessions/' + encodeURIComponent(sessionId), {
        method: 'PATCH',
        headers: headers,
        body: JSON.stringify(payload),
    });
    if (!resp.ok) throw new Error('HTTP ' + resp.status);
    return await resp.json();
}

function beginInlineRename(itemEl, session) {
    const titleEl = itemEl.querySelector('.history-title');
    if (!titleEl || itemEl.querySelector('.history-rename-input')) return;
    const orig = session.title || '';
    const inp = document.createElement('input');
    inp.type = 'text';
    inp.className = 'history-rename-input';
    inp.value = orig;
    inp.maxLength = 60;
    titleEl.hidden = true;
    titleEl.parentNode.insertBefore(inp, titleEl.nextSibling);
    inp.focus();
    inp.select();

    let finished = false;
    async function finish(save) {
        if (finished) return;
        finished = true;
        const nextTitle = inp.value.trim();
        inp.remove();
        titleEl.hidden = false;
        if (!save || !nextTitle || nextTitle === orig) return;
        try {
            await patchChatSession(session.session_id, { title: nextTitle });
            renderChatHistory(null, historySearchEl ? historySearchEl.value : '');
        } catch (_) {
            toast(T.errorDisconnected, 'error');
        }
    }
    inp.addEventListener('click', function (e) { e.stopPropagation(); });
    inp.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); finish(true); }
        else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    inp.addEventListener('blur', function () { finish(true); });
}

function renderChatHistory(sessions, queryOverride) {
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
        list.forEach(function (s) {
            const key = s.pinned ? 'pinned' : s.bucket;
            (byBucket[key] = byBucket[key] || []).push(s);
        });
        BUCKET_ORDER.forEach(function (bucket) {
            const items = byBucket[bucket];
            if (!items || !items.length) return;
            const heading = document.createElement('div');
            heading.className = 'history-bucket-label';
            heading.textContent = T[BUCKET_LABELS[bucket]] || bucket;
            historyListEl.appendChild(heading);
            items.forEach(function (s) {
                const item = document.createElement('div');
                item.className = 'history-item' + (s.session_id === currentSessionId() ? ' active' : '');
                item.dataset.sessionId = s.session_id;
                item.classList.add('role-' + s.role);
                const histColor = customRoleColor(s.role);
                const histDotStyle = histColor ? ' style="background:' + histColor + ';"' : '';
                const pinTitle = s.pinned ? (T.historyUnpin || 'Unpin') : (T.historyPin || 'Pin');
                const renameTitle = T.historyRename || 'Rename';
                item.innerHTML =
                    '<span class="history-role-dot"' + histDotStyle + ' title="' + escapeHtml(s.role.toUpperCase()) + '"></span>' +
                    '<span class="history-title">' + escapeHtml(s.title) + '</span>' +
                    '<span class="history-actions">' +
                    '<button type="button" class="history-pin' + (s.pinned ? ' is-pinned' : '') + '" title="' + escapeHtml(pinTitle) + '" aria-label="' + escapeHtml(pinTitle) + '">' + (s.pinned ? '★' : '☆') + '</button>' +
                    '<button type="button" class="history-rename" title="' + escapeHtml(renameTitle) + '" aria-label="' + escapeHtml(renameTitle) + '">✎</button>' +
                    '<button type="button" class="history-delete" title="' + escapeHtml(T.historyDelete) + '" aria-label="' + escapeHtml(T.historyDelete) + '">' +
                    '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6"><path d="M3 4.5h10M6.5 4.5V3a1 1 0 011-1h1a1 1 0 011 1v1.5M4.5 4.5l.6 8.4a1 1 0 001 .9h3.8a1 1 0 001-.9l.6-8.4"/></svg>' +
                    '</button>' +
                    '</span>';
                item.addEventListener('click', function (e) {
                    if (e.target.closest('.history-actions') || e.target.closest('.history-rename-input')) return;
                    loadChatSession(s.session_id, { role: s.role });
                });
                item.querySelector('.history-pin').addEventListener('click', async function (e) {
                    e.stopPropagation();
                    try {
                        await patchChatSession(s.session_id, { pinned: !s.pinned });
                        renderChatHistory(null, historySearchEl ? historySearchEl.value : '');
                    } catch (_) {
                        toast(T.errorDisconnected, 'error');
                    }
                });
                item.querySelector('.history-rename').addEventListener('click', function (e) {
                    e.stopPropagation();
                    beginInlineRename(item, s);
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
    const q = (queryOverride != null ? queryOverride : (historySearchEl ? historySearchEl.value : '')).trim();
    const url = q ? ('/chat-sessions?q=' + encodeURIComponent(q)) : '/chat-sessions';
    fetch(url).then(function (r) { return r.json(); }).then(function (data) {
        render(data.sessions || []);
    }).catch(function () { /* optional history sidebar */ });
}

if (historySearchEl) {
    historySearchEl.addEventListener('input', function () {
        clearTimeout(historySearchTimer);
        historySearchTimer = setTimeout(function () {
            renderChatHistory(null, historySearchEl.value);
        }, 220);
    });
}

// Restore active session for the current role and load its turns if present.
(function restoreActiveSession() {
    let saved = null;
    try {
        saved = localStorage.getItem(lsSessionKey(SINGLE_ROLE));
        if (!saved) localStorage.setItem(lsSessionKey(SINGLE_ROLE), form.session_id.value);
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

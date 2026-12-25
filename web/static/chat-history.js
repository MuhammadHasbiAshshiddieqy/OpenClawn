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
    if (emptyState) emptyState.hidden = true;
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
    if (opts && opts.role && opts.role !== activeRole && typeof setActiveRole === 'function') {
        setActiveRole(opts.role);
    }
    setSessionId(sessionId, turnRole);
    highlightActiveHistoryItem();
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

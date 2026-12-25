// ── Tool call, inline HITL approval cards, pending banner & subagent traces ──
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
                    headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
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
                            headers: CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {},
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

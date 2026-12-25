// Shared lightweight UI interactions across all OpenCLAWN pages (no deps).
(function () {
    'use strict';

    function escapeText(value) {
        return String(value == null ? '' : value)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    // ── Responsive sidebar drawer ───────────────────────────────────────────
    const openBtn = document.getElementById('mobile-menu-btn');
    const closeBtn = document.getElementById('sidebar-close-btn');
    const backdrop = document.getElementById('sidebar-backdrop');
    const sidebar = document.getElementById('sidebar');

    function setDrawerOpen(isOpen) {
        document.body.classList.toggle('sidebar-open', isOpen);
        if (openBtn) openBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
    }

    if (openBtn) {
        openBtn.addEventListener('click', function () {
            setDrawerOpen(!document.body.classList.contains('sidebar-open'));
        });
    }
    if (closeBtn) {
        closeBtn.addEventListener('click', function () { setDrawerOpen(false); });
    }
    if (backdrop) {
        backdrop.addEventListener('click', function () { setDrawerOpen(false); });
    }
    if (sidebar) {
        sidebar.querySelectorAll('.nav-link, .role-link').forEach(function (link) {
            link.addEventListener('click', function () {
                if (window.innerWidth <= 900) setDrawerOpen(false);
            });
        });
    }
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Escape' && document.body.classList.contains('sidebar-open')) {
            setDrawerOpen(false);
        }
    });

    // ── MCP transport field emphasis/toggle ─────────────────────────────────
    const transportSelect = document.querySelector('select[data-transport-toggle]');
    if (transportSelect) {
        const fields = document.querySelectorAll('[data-transport-field]');
        function syncTransportFields() {
            const val = transportSelect.value;
            fields.forEach(function (group) {
                const match = group.dataset.transportField === val;
                group.classList.toggle('is-hidden-field', !match);
                group.setAttribute('aria-hidden', match ? 'false' : 'true');
            });
        }
        transportSelect.addEventListener('change', syncTransportFields);
        syncTransportFields();
    }

    // ── Metrics: Audit Chain integrity verify & anchor ──────────────────────
    const auditCard = document.getElementById('audit-chain-card');
    const verifyBtn = document.getElementById('btn-audit-verify');
    const anchorBtn = document.getElementById('btn-audit-anchor');
    const auditOut = document.getElementById('audit-chain-status');

    function renderAuditMessage(kind, html) {
        if (!auditOut) return;
        auditOut.hidden = false;
        auditOut.className = 'audit-result ' + kind;
        auditOut.innerHTML = html;
    }

    if (auditCard && auditOut) {
        const labels = {
            valid: auditCard.dataset.labelValid || 'Chain valid',
            invalid: auditCard.dataset.labelInvalid || 'Chain broken',
            entries: auditCard.dataset.labelEntries || 'Entries checked',
            anchors: auditCard.dataset.labelAnchors || 'Anchors checked',
            head: auditCard.dataset.labelHead || 'Head hash',
            written: auditCard.dataset.labelWritten || 'New anchor written',
            noop: auditCard.dataset.labelNoop || 'No new entries since last anchor',
            error: auditCard.dataset.labelError || 'Request failed',
        };
        const csrfToken = auditCard.dataset.csrf || '';

        if (verifyBtn) {
            verifyBtn.addEventListener('click', async function () {
                verifyBtn.disabled = true;
                try {
                    const resp = await fetch('/audit/verify', { method: 'GET' });
                    if (!resp.ok) throw new Error('HTTP ' + resp.status);
                    const data = await resp.json();
                    const ok = !!(data.ok && (!data.anchors || data.anchors.ok !== false));
                    const badge = ok
                        ? '<span class="tag status-active">' + escapeText(labels.valid) + '</span>'
                        : '<span class="tag status-error">' + escapeText(labels.invalid) + '</span>';
                    const headHash = data.head && data.head.record_hash
                        ? data.head.record_hash.slice(0, 16) + '…'
                        : '—';
                    const anchorsChecked = data.anchors ? data.anchors.anchors_checked : 0;
                    const detail = [
                        '<div>' + badge + '</div>',
                        '<div class="audit-meta">',
                        '<span><strong>' + escapeText(labels.entries) + ':</strong> ' + escapeText(data.checked || 0) + '</span>',
                        '<span><strong>' + escapeText(labels.anchors) + ':</strong> ' + escapeText(anchorsChecked) + '</span>',
                        '<span><strong>' + escapeText(labels.head) + ':</strong> <code>' + escapeText(headHash) + '</code></span>',
                        '</div>',
                        (!ok && data.reason) ? '<div class="audit-reason">' + escapeText(data.reason) + '</div>' : '',
                        (data.anchors && data.anchors.reason && !data.anchors.ok)
                            ? '<div class="audit-reason">' + escapeText(data.anchors.reason) + '</div>' : '',
                    ].join('');
                    renderAuditMessage(ok ? 'is-ok' : 'is-bad', detail);
                } catch (err) {
                    renderAuditMessage('is-bad', '<span>' + escapeText(labels.error) + ': ' + escapeText(err.message) + '</span>');
                } finally {
                    verifyBtn.disabled = false;
                }
            });
        }

        if (anchorBtn) {
            anchorBtn.addEventListener('click', async function () {
                anchorBtn.disabled = true;
                try {
                    const body = new URLSearchParams();
                    if (csrfToken) body.set('csrf_token', csrfToken);
                    const resp = await fetch('/audit/anchor', { method: 'POST', body: body });
                    if (!resp.ok) throw new Error('HTTP ' + resp.status);
                    const data = await resp.json();
                    if (data.written && data.anchor) {
                        const hash = (data.anchor.record_hash || '').slice(0, 16) + '…';
                        renderAuditMessage(
                            'is-ok',
                            '<span class="tag status-active">' + escapeText(labels.written) + '</span> ' +
                            '<span class="muted">#' + escapeText(data.anchor.id) + ' · <code>' + escapeText(hash) + '</code></span>'
                        );
                    } else {
                        renderAuditMessage('is-neutral', '<span>' + escapeText(labels.noop) + '</span>');
                    }
                } catch (err) {
                    renderAuditMessage('is-bad', '<span>' + escapeText(labels.error) + ': ' + escapeText(err.message) + '</span>');
                } finally {
                    anchorBtn.disabled = false;
                }
            });
        }
    }

    // ── Dark/Light theme toggle (zero-FOUC localStorage pref) ───────────────
    const themeBtn = document.getElementById('theme-toggle-btn');
    if (themeBtn) {
        themeBtn.addEventListener('click', function () {
            const root = document.documentElement;
            const next = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
            root.setAttribute('data-theme', next);
            try { localStorage.setItem('openclawn_theme', next); } catch (_) {}
        });
    }

    // ── Sidebar live pending approvals badge (non-blocking) ─────────────────
    const approvalsBadge = document.getElementById('approvals-nav-badge');
    if (approvalsBadge) {
        fetch('/approvals/summary')
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) {
                if (data && data.total_pending > 0) {
                    approvalsBadge.textContent = String(data.total_pending);
                    approvalsBadge.hidden = false;
                }
            })
            .catch(function () {});
    }
})();

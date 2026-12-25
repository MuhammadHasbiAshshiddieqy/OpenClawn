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
            e.stopImmediatePropagation();
            e.stopPropagation();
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
    function syncThemeAria() {
        if (!themeBtn) return;
        const isLight = document.documentElement.getAttribute('data-theme') === 'light';
        themeBtn.setAttribute('aria-pressed', isLight ? 'true' : 'false');
    }
    syncThemeAria();
    if (themeBtn) {
        themeBtn.addEventListener('click', function () {
            const root = document.documentElement;
            const next = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
            root.setAttribute('data-theme', next);
            syncThemeAria();
            try { localStorage.setItem('openclawn_theme', next); } catch (_) {}
        });
    }

    // ── Reusable [data-copy-text] clipboard button helper ───────────────────
    document.addEventListener('click', function (e) {
        const btn = e.target && e.target.closest ? e.target.closest('[data-copy-text]') : null;
        if (!btn) return;
        const txt = btn.dataset.copyText || '';
        if (!txt || !navigator.clipboard) return;
        navigator.clipboard.writeText(txt).then(function () {
            const orig = btn.dataset.origLabel || btn.textContent;
            btn.dataset.origLabel = orig;
            btn.textContent = btn.dataset.copiedLabel || 'Copied';
            setTimeout(function () { btn.textContent = orig; }, 1500);
        }).catch(function () {});
    });

    // ── Desktop sidebar collapse (⌘B / Ctrl+B) & collapsible nav groups ─────
    const collapseBtn = document.getElementById('sidebar-collapse-btn');
    function setDesktopCollapsed(collapsed) {
        document.documentElement.classList.remove('sidebar-collapsed-init');
        document.body.classList.toggle('sidebar-collapsed', collapsed);
        if (collapseBtn) collapseBtn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        try { localStorage.setItem('openclawn_sidebar_collapsed', collapsed ? '1' : '0'); } catch (_) {}
    }
    try {
        if (localStorage.getItem('openclawn_sidebar_collapsed') === '1') {
            setDesktopCollapsed(true);
        }
    } catch (_) {}
    if (collapseBtn) {
        collapseBtn.addEventListener('click', function () {
            setDesktopCollapsed(!document.body.classList.contains('sidebar-collapsed'));
        });
    }

    const navGroups = Array.from(document.querySelectorAll('details.nav-section[data-nav-group]'));
    if (navGroups.length) {
        let savedGroups = {};
        try { savedGroups = JSON.parse(localStorage.getItem('openclawn_nav_groups') || '{}') || {}; } catch (_) {}
        navGroups.forEach(function (det) {
            const key = det.dataset.navGroup;
            const hasActive = !!det.querySelector('.nav-link.active');
            if (hasActive) {
                det.open = true;
            } else if (Object.prototype.hasOwnProperty.call(savedGroups, key)) {
                det.open = !!savedGroups[key];
            }
            det.addEventListener('toggle', function () {
                savedGroups[key] = det.open;
                try { localStorage.setItem('openclawn_nav_groups', JSON.stringify(savedGroups)); } catch (_) {}
            });
        });
    }

    // ── Sidebar live pending approvals badge (non-blocking + 20s poll) ──────
    const approvalsBadge = document.getElementById('approvals-nav-badge');
    function refreshApprovalsBadge() {
        if (!approvalsBadge) return;
        fetch('/approvals/summary')
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (data) {
                if (!data) return;
                if (data.total_pending > 0) {
                    approvalsBadge.textContent = String(data.total_pending);
                    approvalsBadge.hidden = false;
                } else {
                    approvalsBadge.hidden = true;
                }
            })
            .catch(function () {});
    }
    if (approvalsBadge) {
        refreshApprovalsBadge();
        setInterval(function () {
            if (document.visibilityState === 'visible') refreshApprovalsBadge();
        }, 20000);
    }

    // ── Real-time SSE broker subscription (falls back to polling cleanly) ──
    if (typeof EventSource !== 'undefined' && (approvalsBadge || document.getElementById('ctrl-kill-badge'))) {
        try {
            const es = new EventSource('/events/stream');
            es.addEventListener('approval_changed', function (ev) {
                refreshApprovalsBadge();
                window.dispatchEvent(new CustomEvent('openclawn:approval-changed', { detail: ev.data }));
            });
            es.addEventListener('kill_switch_changed', function (ev) {
                window.dispatchEvent(new CustomEvent('openclawn:control-changed', { detail: ev.data }));
            });
            es.addEventListener('run_changed', function (ev) {
                window.dispatchEvent(new CustomEvent('openclawn:control-changed', { detail: ev.data }));
            });
            window.addEventListener('beforeunload', function () {
                try { es.close(); } catch (_) {}
            });
        } catch (_) {}
    }

    // ── Tabbed panel controller (.tabs-bar / .tab-btn / .tab-panel) ─────────
    document.querySelectorAll('.tabs-bar').forEach(function (bar) {
        const btns = Array.from(bar.querySelectorAll('.tab-btn[data-tab]'));
        if (!btns.length) return;
        function activate(tabName, updateHash) {
            btns.forEach(function (btn) {
                const match = btn.dataset.tab === tabName;
                btn.classList.toggle('active', match);
                btn.setAttribute('aria-selected', match ? 'true' : 'false');
            });
            document.querySelectorAll('.tab-panel[data-tab-panel]').forEach(function (panel) {
                panel.hidden = panel.dataset.tabPanel !== tabName;
            });
            if (updateHash) {
                try { history.replaceState(null, '', '#' + tabName); } catch (_) {}
            }
        }
        btns.forEach(function (btn) {
            btn.addEventListener('click', function () { activate(btn.dataset.tab, true); });
        });
        const hash = (window.location.hash || '').replace(/^#/, '');
        const initial = btns.some(function (b) { return b.dataset.tab === hash; }) ? hash : btns[0].dataset.tab;
        activate(initial, false);
        window.addEventListener('hashchange', function () {
            const h = (window.location.hash || '').replace(/^#/, '');
            if (btns.some(function (b) { return b.dataset.tab === h; })) activate(h, false);
        });
    });

    // ── Custom confirm modal (replaces native browser confirm()) ────────────
    const confirmModal = document.getElementById('confirm-modal');
    const confirmMsg = document.getElementById('confirm-modal-msg');
    const confirmOk = document.getElementById('confirm-modal-ok');
    const confirmCancel = document.getElementById('confirm-modal-cancel');
    let pendingConfirmForm = null;
    let pendingConfirmResolve = null;
    let lastConfirmFocus = null;

    function closeConfirm(result) {
        if (confirmModal) confirmModal.hidden = true;
        pendingConfirmForm = null;
        const resolve = pendingConfirmResolve;
        pendingConfirmResolve = null;
        const prev = lastConfirmFocus;
        lastConfirmFocus = null;
        if (prev && typeof prev.focus === 'function') {
            try { prev.focus(); } catch (_) {}
        }
        if (resolve) resolve(!!result);
    }

    function openclawnConfirm(message) {
        if (!confirmModal || !confirmMsg) {
            return Promise.resolve(window.confirm(String(message || '')));
        }
        if (pendingConfirmResolve) closeConfirm(false);
        lastConfirmFocus = document.activeElement;
        return new Promise(function (resolve) {
            pendingConfirmResolve = resolve;
            confirmMsg.textContent = String(message || '');
            confirmModal.hidden = false;
            if (confirmOk) confirmOk.focus();
        });
    }
    window.openclawnConfirm = openclawnConfirm;

    if (confirmCancel) confirmCancel.addEventListener('click', function () { closeConfirm(false); });
    if (confirmModal) {
        confirmModal.addEventListener('click', function (e) {
            if (e.target === confirmModal) closeConfirm(false);
        });
    }
    if (confirmOk) {
        confirmOk.addEventListener('click', function () {
            const target = pendingConfirmForm;
            closeConfirm(true);
            if (target) {
                target.dataset.confirmed = '1';
                if (typeof target.requestSubmit === 'function') target.requestSubmit();
                else target.submit();
            }
        });
    }
    document.addEventListener('submit', function (e) {
        const form = e.target;
        if (!form || !form.dataset || !form.dataset.confirm) return;
        if (form.dataset.confirmed === '1') {
            delete form.dataset.confirmed;
            return;
        }
        e.preventDefault();
        if (!confirmModal || !confirmMsg) {
            if (window.confirm(form.dataset.confirm)) {
                form.dataset.confirmed = '1';
                form.submit();
            }
            return;
        }
        lastConfirmFocus = document.activeElement;
        pendingConfirmForm = form;
        confirmMsg.textContent = form.dataset.confirm;
        confirmModal.hidden = false;
        if (confirmOk) confirmOk.focus();
    });

    // ── Command Palette (⌘K / Ctrl+K) ───────────────────────────────────────
    const cmdOverlay = document.getElementById('cmd-palette');
    const cmdInput = document.getElementById('cmd-input');
    const cmdList = document.getElementById('cmd-list');
    const cmdEmpty = document.getElementById('cmd-empty');
    const cmdTrigger = document.getElementById('cmd-trigger-btn');
    const cmdData = window.OPENCLAWN_CMD || { roles: [], labels: {}, pageLabels: {} };
    const L = cmdData.labels || {};

    function buildCommands() {
        const isAdmin = !!cmdData.isAdmin;
        const P = cmdData.pageLabels || {};
        const items = [
            { group: L.actions || 'Actions', title: L.actTheme || 'Toggle Dark / Light theme', hint: 'theme', run: function () { if (themeBtn) themeBtn.click(); } },
            { group: L.actions || 'Actions', title: L.actPolicy || 'Simulate Tool Policy', hint: '/policy', href: '/policy' },
        ];
        if (isAdmin) {
            items.push(
                { group: L.actions || 'Actions', title: L.actNewBot || 'Create a new Bot', hint: '/bots', href: '/bots' },
                { group: L.actions || 'Actions', title: L.actNewTool || 'Create a Custom HTTP Tool', hint: '/tools', href: '/tools#custom' },
                { group: L.actions || 'Actions', title: L.actNewSkill || 'Create a new Skill', hint: '/skills', href: '/skills#create-skill' },
                { group: L.actions || 'Actions', title: L.actVault || 'Open Vault & Secrets', hint: '/settings#vault', href: '/settings#vault' },
                { group: L.actions || 'Actions', title: L.actKillSwitch || 'Toggle Global Kill-Switch', hint: cmdData.killSwitchActive ? 'ON' : 'OFF', run: function () {
                    const msg = cmdData.killSwitchActive
                        ? (L.confirmKillSwitchOff || 'Release Global Kill-Switch?')
                        : (L.confirmKillSwitchOn || 'Engage Global Kill-Switch?');
                    openclawnConfirm(msg).then(function (ok) {
                        if (!ok) return;
                        const headers = { 'Accept': 'application/json', 'Content-Type': 'application/json' };
                        if (cmdData.csrf) headers['X-CSRF-Token'] = cmdData.csrf;
                        fetch('/control/kill-switch', { method: 'POST', headers: headers, body: JSON.stringify({ toggle: true }) })
                            .then(function () { window.location.reload(); }).catch(function () {});
                    });
                } }
            );
        }
        items.push(
            { group: L.pages || 'Pages', title: P.chat || 'Chat', hint: '/', href: '/' },
            { group: L.pages || 'Pages', title: P.bots || 'Bots', hint: '/bots', href: '/bots' },
            { group: L.pages || 'Pages', title: P.prompts || 'Prompts', hint: '/prompts', href: '/prompts' },
            { group: L.pages || 'Pages', title: P.conversations || 'Conversations', hint: '/conversations', href: '/conversations' },
            { group: L.pages || 'Pages', title: P.autopilots || 'Autopilots', hint: '/autopilots', href: '/autopilots' },
            { group: L.pages || 'Pages', title: P.triggers || 'Triggers', hint: '/triggers', href: '/triggers' },
            { group: L.pages || 'Pages', title: P.approvals || 'Approvals', hint: '/approvals/center', href: '/approvals/center' },
            { group: L.pages || 'Pages', title: P.activity || 'Activity', hint: '/activity', href: '/activity' },
            { group: L.pages || 'Pages', title: P.tasks || 'Task Graphs', hint: '/tasks', href: '/tasks' },
            { group: L.pages || 'Pages', title: P.metrics || 'Metrics', hint: '/metrics', href: '/metrics' },
            { group: L.pages || 'Pages', title: P.evals || 'Evals', hint: '/evals', href: '/evals' },
            { group: L.pages || 'Pages', title: P.skills || 'Skills & Memory', hint: '/skills', href: '/skills' },
            { group: L.pages || 'Pages', title: P.tools || 'Tools Hub', hint: '/tools', href: '/tools' },
            { group: L.pages || 'Pages', title: P.mcp || 'MCP Registry', hint: '/mcp', href: '/mcp' },
            { group: L.pages || 'Pages', title: P.router || 'Router & Models', hint: '/router', href: '/router' },
            { group: L.pages || 'Pages', title: P.policy || 'Policy Engine', hint: '/policy', href: '/policy' },
            { group: L.pages || 'Pages', title: P.studio || 'Role Studio', hint: '/studio', href: '/studio' },
            { group: L.pages || 'Pages', title: P.settings || 'Settings', hint: '/settings', href: '/settings' }
        );
        if (isAdmin && cmdData.authEnabled) {
            items.push({ group: L.pages || 'Pages', title: P.adminUsers || 'Users', hint: '/admin/users', href: '/admin/users' });
        }
        (cmdData.roles || []).forEach(function (r) {
            items.push({
                group: L.roles || 'Agents',
                title: (r.slug || '').toUpperCase() + ' — ' + (r.name || ''),
                hint: r.desc || '',
                href: '/?role=' + encodeURIComponent(r.slug || ''),
            });
        });
        return items;
    }

    let cmdFiltered = [];
    let cmdIdx = 0;

    function renderCommands(query) {
        if (!cmdList || !cmdEmpty) return;
        const q = (query || '').trim().toLowerCase();
        const all = buildCommands();
        cmdFiltered = !q ? all : all.filter(function (it) {
            return (it.title + ' ' + it.hint + ' ' + it.group).toLowerCase().indexOf(q) !== -1;
        });
        cmdIdx = 0;
        cmdList.innerHTML = '';
        cmdEmpty.hidden = cmdFiltered.length > 0;
        let lastGroup = '';
        cmdFiltered.forEach(function (it, i) {
            if (it.group !== lastGroup) {
                lastGroup = it.group;
                const g = document.createElement('div');
                g.className = 'cmd-group-label';
                g.textContent = it.group;
                cmdList.appendChild(g);
            }
            const btn = document.createElement('button');
            btn.type = 'button';
            btn.className = 'cmd-item' + (i === 0 ? ' active' : '');
            btn.dataset.idx = String(i);
            btn.innerHTML = '<span>' + escapeText(it.title) + '</span><span class="cmd-hint">' + escapeText(it.hint) + '</span>';
            btn.addEventListener('click', function () { runCommand(i); });
            cmdList.appendChild(btn);
        });
    }

    function runCommand(idx) {
        const item = cmdFiltered[idx];
        closeCmdPalette();
        if (!item) return;
        if (typeof item.run === 'function') item.run();
        else if (item.href) window.location.href = item.href;
    }

    let lastCmdFocus = null;
    function trapFocus(container, e) {
        if (!container || e.key !== 'Tab') return;
        const focusable = Array.from(
            container.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])')
        ).filter(function (el) { return el.offsetParent !== null; });
        if (!focusable.length) return;
        const first = focusable[0];
        const last = focusable[focusable.length - 1];
        if (e.shiftKey && document.activeElement === first) {
            e.preventDefault(); last.focus();
        } else if (!e.shiftKey && document.activeElement === last) {
            e.preventDefault(); first.focus();
        }
    }

    function openCmdPalette() {
        if (!cmdOverlay || !cmdInput) return;
        lastCmdFocus = document.activeElement;
        cmdOverlay.hidden = false;
        cmdInput.value = '';
        renderCommands('');
        cmdInput.focus();
    }

    function closeCmdPalette() {
        if (!cmdOverlay) return;
        cmdOverlay.hidden = true;
        const prev = lastCmdFocus;
        lastCmdFocus = null;
        if (prev && typeof prev.focus === 'function') {
            try { prev.focus(); } catch (_) {}
        }
    }

    function moveCmdSelection(delta) {
        if (!cmdFiltered.length || !cmdList) return;
        cmdIdx = (cmdIdx + delta + cmdFiltered.length) % cmdFiltered.length;
        cmdList.querySelectorAll('.cmd-item').forEach(function (el) {
            const active = Number(el.dataset.idx) === cmdIdx;
            el.classList.toggle('active', active);
            if (active && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
        });
    }

    if (cmdTrigger) cmdTrigger.addEventListener('click', openCmdPalette);
    if (cmdOverlay) {
        cmdOverlay.addEventListener('click', function (e) {
            if (e.target === cmdOverlay) closeCmdPalette();
        });
    }
    if (cmdInput) {
        cmdInput.addEventListener('input', function () { renderCommands(cmdInput.value); });
        cmdInput.addEventListener('keydown', function (e) {
            if (e.key === 'ArrowDown') { e.preventDefault(); moveCmdSelection(1); }
            else if (e.key === 'ArrowUp') { e.preventDefault(); moveCmdSelection(-1); }
            else if (e.key === 'Enter') { e.preventDefault(); runCommand(cmdIdx); }
            else if (e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); e.stopPropagation(); closeCmdPalette(); }
        });
    }
    document.addEventListener('keydown', function (e) {
        if (e.key === 'Tab') {
            if (confirmModal && !confirmModal.hidden) { trapFocus(confirmModal, e); return; }
            if (cmdOverlay && !cmdOverlay.hidden) { trapFocus(cmdOverlay, e); return; }
        }
        if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
            e.preventDefault();
            if (cmdOverlay && !cmdOverlay.hidden) closeCmdPalette();
            else openCmdPalette();
        } else if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'b') {
            const tag = (e.target && e.target.tagName) || '';
            const editable = e.target && e.target.isContentEditable;
            if (tag !== 'INPUT' && tag !== 'TEXTAREA' && tag !== 'SELECT' && !editable && window.innerWidth > 900) {
                e.preventDefault();
                setDesktopCollapsed(!document.body.classList.contains('sidebar-collapsed'));
            }
        } else if (e.key === 'Escape') {
            if (confirmModal && !confirmModal.hidden) { e.stopImmediatePropagation(); e.stopPropagation(); closeConfirm(); }
            else if (cmdOverlay && !cmdOverlay.hidden) { e.stopImmediatePropagation(); e.stopPropagation(); closeCmdPalette(); }
        }
    });
})();

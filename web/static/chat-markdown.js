// ── Markdown, HTML escaping, rAF coalesced render & message finalizer ────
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

        if (bodyEl.dataset.planMode === '1') {
            const execBtn = document.createElement('button');
            execBtn.type = 'button';
            execBtn.className = 'msg-exec-plan-btn';
            execBtn.textContent = T.executePlan || 'Execute Plan →';
            execBtn.addEventListener('click', function () {
                if (activeSingle || activeConvo) return;
                if (typeof setPlanMode === 'function') setPlanMode(false);
                textarea.value = 'Execute the plan above step by step.';
                autoGrow();
                sendMessage();
            });
            actions.appendChild(execBtn);
        }

        if (bodyEl.dataset.isConvo !== '1') {
            const forkBtn = document.createElement('button');
            forkBtn.type = 'button';
            forkBtn.className = 'msg-fork-btn';
            forkBtn.textContent = T.forkChat || 'Fork';
            forkBtn.addEventListener('click', async function () {
                const sid = form && form.session_id ? form.session_id.value : '';
                if (!sid) return;
                forkBtn.disabled = true;
                try {
                    const body = {};
                    if (bodyEl.dataset.turnIndex !== undefined) {
                        body.up_to_turn_index = Number(bodyEl.dataset.turnIndex);
                    }
                    const resp = await fetch('/chat-sessions/' + encodeURIComponent(sid) + '/fork', {
                        method: 'POST',
                        headers: Object.assign(
                            { 'Content-Type': 'application/json', Accept: 'application/json' },
                            CSRF_TOKEN ? { 'X-CSRF-Token': CSRF_TOKEN } : {}
                        ),
                        body: JSON.stringify(body),
                    });
                    const data = await resp.json();
                    if (!resp.ok || !data.ok || !data.session) throw new Error(data.error || ('HTTP ' + resp.status));
                    if (typeof toast === 'function') toast(T.forkOk || 'Session forked', 'success');
                    if (typeof loadChatSession === 'function') {
                        await loadChatSession(data.session.session_id, { role: data.session.role });
                    }
                    document.dispatchEvent(new CustomEvent('openclawn:turn-complete'));
                } catch (_) {
                    if (typeof toast === 'function') toast(T.forkFailed || 'Failed to fork session', 'error');
                } finally {
                    forkBtn.disabled = false;
                }
            });
            actions.appendChild(forkBtn);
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

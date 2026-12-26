(function() {
    let adminSSE = null;
    let sseAutoScroll = true;
    let sseFilterCategory = 'all';

    function esc(text) {
        const div = document.createElement('div');
        div.textContent = text == null ? '' : String(text);
        return div.innerHTML;
    }

    function appendConsoleLog(category, message, timeStr) {
        const consoleEl = document.getElementById('adminLiveConsole');
        if (!consoleEl) return;

        const safeCat = String(category || 'system').toLowerCase().replace(/[^a-z0-9_-]/g, '');
        const row = document.createElement('div');
        row.className = 'sse-log-entry';
        row.dataset.category = safeCat;
        if (sseFilterCategory !== 'all' && sseFilterCategory !== safeCat) {
            row.style.display = 'none';
        }

        let catColor = '#38bdf8';
        if (safeCat === 'mcp') catColor = '#c084fc';
        else if (safeCat === 'audio') catColor = '#34d399';
        else if (safeCat === 'chat') catColor = '#fde047';
        else if (safeCat === 'material') catColor = '#fb923c';
        else if (safeCat === 'system') catColor = '#94a3b8';

        row.innerHTML = `<span style="color:#64748b;">[${esc(timeStr)}]</span> ` +
            `<span style="display:inline-block;padding:1px 6px;border-radius:4px;font-size:10px;font-weight:800;color:${catColor};background:rgba(255,255,255,0.06);margin-right:6px;">${esc(safeCat.toUpperCase())}</span> ` +
            `<span>${esc(message)}</span>`;

        consoleEl.appendChild(row);
        while (consoleEl.children.length > 200) {
            consoleEl.removeChild(consoleEl.firstChild);
        }
        if (sseAutoScroll) {
            consoleEl.scrollTop = consoleEl.scrollHeight;
        }
    }

    window.initAdminSSE = function() {
        if (adminSSE) {
            try { adminSSE.close(); } catch (e) {}
        }
        const badge = document.getElementById('sseStatusBadge');
        const dot = document.getElementById('sseStatusDot');
        const text = document.getElementById('sseStatusText');
        try {
            adminSSE = new EventSource('/admin/api/logs/stream');
            adminSSE.onopen = function() {
                if (badge) badge.className = 'app-chip app-chip-small app-chip-success';
                if (dot) dot.style.background = '#10b981';
                if (text) text.textContent = '● LIVE (SSE Terhubung)';
            };
            adminSSE.addEventListener('connected', function(e) {
                try {
                    const data = JSON.parse(e.data || '{}');
                    appendConsoleLog('system', data.message || 'Stream log aktif.', new Date().toLocaleTimeString());
                } catch (err) {}
            });
            adminSSE.addEventListener('log', function(e) {
                try {
                    const item = JSON.parse(e.data);
                    appendConsoleLog(item.category || 'system', item.message, item.time || new Date().toLocaleTimeString());
                } catch (err) {}
            });
            adminSSE.onerror = function() {
                if (badge) badge.className = 'app-chip app-chip-small app-chip-danger';
                if (dot) dot.style.background = '#ef4444';
                if (text) text.textContent = '● Terputus (Reconnecting...)';
            };
        } catch (e) {
            console.error('Failed to connect SSE:', e);
        }
    };

    window.toggleConsoleAutoScroll = function() {
        sseAutoScroll = !sseAutoScroll;
        const btn = document.getElementById('toggleAutoScrollBtn');
        if (btn) btn.textContent = sseAutoScroll ? 'Auto-Scroll: ON' : 'Auto-Scroll: OFF';
    };

    window.clearLiveConsole = function() {
        const consoleEl = document.getElementById('adminLiveConsole');
        if (consoleEl) consoleEl.innerHTML = '<div style="color:#64748b;font-style:italic;">Console dibersihkan. Menunggu event baru...</div>';
    };

    window.reconnectSSE = function() {
        window.clearLiveConsole();
        window.initAdminSSE();
    };

    window.setConsoleFilter = function(cat) {
        sseFilterCategory = cat;
        document.querySelectorAll('[data-sse-cat]').forEach(el => {
            el.classList.toggle('active', el.dataset.sseCat === cat);
        });
        document.querySelectorAll('.sse-log-entry').forEach(row => {
            row.style.display = (cat === 'all' || row.dataset.category === cat) ? 'block' : 'none';
        });
    };

    function closeSSE() {
        if (adminSSE) {
            try { adminSSE.close(); } catch (e) {}
            adminSSE = null;
        }
    }
    window.addEventListener('pagehide', closeSSE);
    window.addEventListener('beforeunload', closeSSE);
    document.addEventListener('DOMContentLoaded', window.initAdminSSE);
})();

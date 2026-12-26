(function() {
    function esc(v) {
        const d = document.createElement('div');
        d.textContent = v == null ? '' : String(v);
        return d.innerHTML;
    }

    function renderDailyChart(series) {
        const el = document.getElementById('ovDailyChart');
        if (!el) return;
        if (!Array.isArray(series) || series.length === 0) {
            el.textContent = 'Belum ada data 7 hari terakhir.';
            return;
        }
        const maxVal = Math.max(
            1,
            ...series.map(d => Math.max(d.tool_calls || 0, d.youtube_streams || 0, d.failed_calls || 0))
        );
        const w = 640;
        const h = 190;
        const padL = 32;
        const padB = 26;
        const chartH = h - padB - 14;
        const groupW = (w - padL - 12) / series.length;

        const bars = series.map((d, i) => {
            const x0 = padL + i * groupW + 8;
            const bw = Math.max(8, (groupW - 22) / 3);
            const hTool = Math.round(((d.tool_calls || 0) / maxVal) * chartH);
            const hYt = Math.round(((d.youtube_streams || 0) / maxVal) * chartH);
            const hFail = Math.round(((d.failed_calls || 0) / maxVal) * chartH);
            const yBase = 14 + chartH;
            return (
                `<g>` +
                `<rect x="${x0}" y="${yBase - hTool}" width="${bw}" height="${hTool}" rx="3" fill="#0284c7"><title>${esc(d.date)} MCP: ${d.tool_calls || 0}</title></rect>` +
                `<rect x="${x0 + bw + 2}" y="${yBase - hYt}" width="${bw}" height="${hYt}" rx="3" fill="#10b981"><title>${esc(d.date)} YouTube: ${d.youtube_streams || 0}</title></rect>` +
                `<rect x="${x0 + (bw + 2) * 2}" y="${yBase - hFail}" width="${bw}" height="${hFail}" rx="3" fill="#ef4444"><title>${esc(d.date)} Gagal: ${d.failed_calls || 0}</title></rect>` +
                `<text x="${x0 + bw * 1.5}" y="${h - 6}" font-size="11" fill="#64748b" text-anchor="middle">${esc(d.label)}</text>` +
                `</g>`
            );
        }).join('');

        el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width:100%; height:auto; max-height:210px;">` +
            `<line x1="${padL}" y1="${14 + chartH}" x2="${w - 8}" y2="${14 + chartH}" stroke="#cbd5e1" stroke-width="1"/>` +
            `<text x="${padL - 4}" y="22" font-size="10" fill="#64748b" text-anchor="end">${maxVal}</text>` +
            `<text x="${padL - 4}" y="${14 + chartH}" font-size="10" fill="#64748b" text-anchor="end">0</text>` +
            bars + `</svg>`;
    }

    function renderTopTools(tools) {
        const el = document.getElementById('ovTopToolsBox');
        if (!el) return;
        if (!Array.isArray(tools) || tools.length === 0) {
            el.textContent = 'Belum ada panggilan MCP tool 7 hari terakhir.';
            return;
        }
        const maxTotal = Math.max(1, ...tools.map(t => t.total || 0));
        el.innerHTML = tools.map(t => {
            const pct = Math.max(2, Math.round(((t.total || 0) / maxTotal) * 100));
            const failBadge = t.fail_pct >= 20 ? `color:#dc2626;font-weight:800;` : `color:#64748b;`;
            return (
                `<div style="margin-bottom:10px;">` +
                `<div style="display:flex;justify-content:space-between;gap:8px;font-size:12px;">` +
                `<code style="font-weight:700;">${esc(t.tool_name)}</code>` +
                `<span><strong>${t.total}×</strong> <span style="${failBadge}">(${t.failed} gagal / ${t.fail_pct}%)</span></span>` +
                `</div>` +
                `<div class="overview-meter"><div class="overview-meter-fill ${t.fail_pct >= 50 ? 'danger' : (t.fail_pct >= 20 ? 'warn' : '')}" style="width:${pct}%"></div></div>` +
                `</div>`
            );
        }).join('');
    }

    function renderResources(sys, db) {
        const el = document.getElementById('ovResourceBox');
        if (!el) return;
        const meterCls = p => (p >= 85 ? 'danger' : (p >= 70 ? 'warn' : ''));
        el.innerHTML =
            `<div style="margin-bottom:10px;"><div style="display:flex;justify-content:space-between;"><span>RAM Server</span><strong>${esc(sys.ram_used_mb)} / ${esc(sys.ram_total_mb)} MB (${esc(sys.ram_pct)}%)</strong></div><div class="overview-meter"><div class="overview-meter-fill ${meterCls(sys.ram_pct)}" style="width:${Math.min(100, sys.ram_pct || 0)}%"></div></div></div>` +
            `<div style="margin-bottom:10px;"><div style="display:flex;justify-content:space-between;"><span>Disk VPS</span><strong>${esc(sys.disk_used_gb)} / ${esc(sys.disk_total_gb)} GB (${esc(sys.disk_pct)}%)</strong></div><div class="overview-meter"><div class="overview-meter-fill ${meterCls(sys.disk_pct)}" style="width:${Math.min(100, sys.disk_pct || 0)}%"></div></div></div>` +
            `<div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:12px;font-size:12px;">` +
            `<div>MQTT Events: <strong>${Number(db.mqtt_events_rows || 0).toLocaleString()}</strong> (${esc(db.mqtt_events_size)})</div>` +
            `<div>Chat History: <strong>${Number(db.chat_history_rows || 0).toLocaleString()}</strong> (${esc(db.chat_history_size)})</div>` +
            `<div>Audio Queue: <strong>${Number(db.audio_queue_rows || 0).toLocaleString()}</strong></div>` +
            `<div>CPU VPS: <strong>${esc(sys.cpu_pct)}%</strong></div>` +
            `</div>`;
    }

    function renderAlerts(alerts) {
        const el = document.getElementById('ovAlertsBox');
        if (!el) return;
        if (!Array.isArray(alerts) || alerts.length === 0) {
            el.innerHTML = `<div class="overview-alert-item ok"><strong>Sistem sehat</strong><div style="font-size:11.5px;margin-top:2px;">Tidak ada peringatan resource atau error tool tinggi saat ini.</div></div>`;
            return;
        }
        el.innerHTML = alerts.map(a =>
            `<div class="overview-alert-item ${a.level === 'danger' ? 'danger' : ''}">` +
            `<strong>${esc(a.title)}</strong>` +
            `<div style="font-size:11.5px;margin-top:2px;">${esc(a.detail)}</div>` +
            `</div>`
        ).join('');
    }

    window.loadOverviewMetrics = async function(force) {
        try {
            const url = force ? '/admin/api/overview-metrics?force=1' : '/admin/api/overview-metrics';
            const res = await fetch(url, { credentials: 'same-origin' });
            const json = await res.json();
            if (!json.success) return;
            const d = json.data || {};
            const t = d.totals || {};
            const setText = (id, v) => { const n = document.getElementById(id); if (n) n.textContent = v; };
            setText('ovUsers', t.users ?? '-');
            setText('ovActiveToday', t.users_active_today ?? '-');
            setText('ovYtActive', t.youtube_active ?? '-');
            setText('ovDbLatency', d.database ? `${d.database.latency_ms} ms` : '-');
            setText('overviewUpdatedAt', d.generated_at ? `Update: ${d.generated_at}` : 'Siap');
            renderDailyChart(d.daily_series || []);
            renderTopTools(d.top_tools || []);
            renderResources(d.system || {}, d.database || {});
            renderAlerts(d.alerts || []);
        } catch (err) {
            const a = document.getElementById('overviewUpdatedAt');
            if (a) a.textContent = 'Gagal memuat metrik';
        }
    };

    window.pruneMqttEventsNow = async function() {
        if (!confirm('Hapus event mqtt_gateway_events yang lebih tua dari 7 hari secara bertahap?')) return;
        const btn = document.getElementById('ovPruneBtn');
        const msg = document.getElementById('ovPruneMsg');
        if (btn) btn.disabled = true;
        if (msg) msg.textContent = 'Membersihkan...';
        try {
            const fd = new FormData();
            fd.append('csrf_token', window.ADMIN_OVERVIEW_CSRF || '');
            const res = await fetch('/admin/api/maintenance/prune-mqtt', {
                method: 'POST',
                body: fd,
                credentials: 'same-origin',
            });
            const data = await res.json();
            if (msg) {
                msg.style.color = data.success ? '#047857' : '#dc2626';
                msg.textContent = data.message || (data.success ? 'Selesai.' : 'Gagal.');
            }
            if (data.success) window.loadOverviewMetrics(true);
        } catch (err) {
            if (msg) {
                msg.style.color = '#dc2626';
                msg.textContent = 'Gagal menghubungi server.';
            }
        } finally {
            if (btn) btn.disabled = false;
        }
    };

    document.addEventListener('DOMContentLoaded', function() {
        window.loadOverviewMetrics(false);
        setInterval(function() {
            if (!document.hidden) window.loadOverviewMetrics(false);
        }, 60000);
    });
})();

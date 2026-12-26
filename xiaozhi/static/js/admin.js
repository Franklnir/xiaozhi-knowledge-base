// Extracted from templates/admin.html for browser caching
const csrfToken = (window.ADMIN_BOOTSTRAP && window.ADMIN_BOOTSTRAP.csrfToken) || '';
const userData = (window.ADMIN_BOOTSTRAP && window.ADMIN_BOOTSTRAP.userData) || {};
let currentEditUserId = null;
let currentToolsUserId = null;

function safeHttpUrl(raw) {
    if (!raw) return '';
    try {
        const parsed = new URL(String(raw), window.location.origin);
        return (parsed.protocol === 'https:' || parsed.protocol === 'http:') ? parsed.href : '';
    } catch (e) {
        return '';
    }
}

    // ── Edit Overlay ─────────────────────────────────────────────────────

    function openEditOverlay(userId, username) {
        currentEditUserId = userId;
        document.getElementById('editUsername').textContent = username;
        document.getElementById('editForm').action = `/admin/users/${userId}/limits`;

        const data = userData[userId];
        if (data) {
            const form = document.getElementById('editForm');
            form.max_materials.value = data.max_materials;
            form.max_words_per_material.value = data.max_words_per_material;
            form.max_live_apis.value = data.max_live_apis;
            form.max_relay_rooms.value = data.max_relay_rooms;
        }

        // Load MCP block status
        loadMcpBlockStatus(userId);
        document.getElementById('editOverlay').classList.add('active');
    }

    function closeEditOverlay() {
        document.getElementById('editOverlay').classList.remove('active');
        currentEditUserId = null;
    }

    async function loadMcpBlockStatus(userId) {
        try {
            const r = await fetch('/admin/api/mcp/settings');
            const d = await r.json();
            const userSetting = d.settings.find(s => s.user_id === userId);
            const statusDiv = document.getElementById('mcpBlockStatus');

            if (userSetting && userSetting.mcp_blocked) {
                statusDiv.innerHTML = `<span class="block-badge block-badge-blocked">DIBLOKIR</span> <span style="font-size:12px;color:#64748b">${escapeHtml(userSetting.blocked_reason || '')}</span>`;
                document.getElementById('btnBlockMcp').style.display = 'none';
                document.getElementById('btnUnblockMcp').style.display = '';
            } else {
                statusDiv.innerHTML = `<span class="block-badge block-badge-allowed">AKTIF</span>`;
                document.getElementById('btnBlockMcp').style.display = '';
                document.getElementById('btnUnblockMcp').style.display = 'none';
            }
        } catch(e) {
            console.error('Error loading MCP settings:', e);
        }
    }

    async function blockMcp() {
        if (!currentEditUserId) return;
        const reason = prompt('Alasan pemblokiran (opsional):');
        const fd = new FormData();
        fd.append('csrf_token', csrfToken);
        fd.append('reason', reason || '');
        try {
            const r = await fetch(`/admin/api/mcp/block/${currentEditUserId}`, {method: 'POST', body: fd});
            const d = await r.json();
            if (d.success) {
                loadMcpBlockStatus(currentEditUserId);
            } else {
                alert(d.detail || 'Gagal blokir MCP');
            }
        } catch(e) { alert('Error: ' + e.message); }
    }

    async function unblockMcp() {
        if (!currentEditUserId) return;
        const fd = new FormData();
        fd.append('csrf_token', csrfToken);
        try {
            const r = await fetch(`/admin/api/mcp/unblock/${currentEditUserId}`, {method: 'POST', body: fd});
            const d = await r.json();
            if (d.success) {
                loadMcpBlockStatus(currentEditUserId);
            } else {
                alert(d.detail || 'Gagal aktifkan MCP');
            }
        } catch(e) { alert('Error: ' + e.message); }
    }

    // ── MCP Tools Overlay ────────────────────────────────────────────────
    let allAdminTools = [];

    async function openToolsOverlay(userId, username) {
        currentToolsUserId = userId;
        document.getElementById('toolsUsername').textContent = username;
        const searchInput = document.getElementById('adminToolsSearch');
        if (searchInput) searchInput.value = '';

        try {
            const r = await fetch(`/admin/api/mcp/tools/${userId}`);
            const d = await r.json();

            if (d.success) {
                allAdminTools = d.tools || [];
                const countEl = document.getElementById('toolsCount');
                if (countEl) countEl.textContent = allAdminTools.length;
                renderAdminToolsGrid(allAdminTools);
            }
        } catch(e) {
            console.error('Error loading tools:', e);
        }

        document.getElementById('toolsOverlay').classList.add('active');
    }

    function renderAdminToolsGrid(tools) {
        const grid = document.getElementById('mcpToolsGrid');
        if (!grid) return;
        const defaultToolIcon = '<svg class="app-icon app-icon-sm" viewBox="0 0 24 24"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg>';
        grid.innerHTML = tools.map(tool => {
            const safeName = escapeHtml(tool.name || '');
            const safeTitle = escapeHtml(tool.title || formatToolName(String(tool.name || '')));
            const safeCategory = escapeHtml(tool.category_label || 'Umum');
            const safeSearch = escapeHtml((String(tool.title || '') + ' ' + String(tool.name || '') + ' ' + String(tool.category_label || '')).toLowerCase());
            const iconHtml = tool.icon ? escapeHtml(tool.icon) : defaultToolIcon;
            return `
            <div class="mcp-tool-item" data-name="${safeSearch}">
                <input type="checkbox"
                    id="tool-${safeName}"
                    ${tool.enabled ? 'checked' : ''}
                    data-tool-name="${safeName}"
                    onchange="toggleTool(this.dataset.toolName, this.checked)">
                <span style="font-size: 18px; flex-shrink: 0;">${iconHtml}</span>
                <div style="flex:1; min-width:0;">
                    <div class="mcp-tool-name" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${safeTitle}">
                        ${safeTitle}
                    </div>
                    <div style="font-size:11px;color:#64748b;display:flex;align-items:center;gap:6px;margin-top:2px;">
                        <span style="font-family:monospace;font-size:10px;">${safeName}</span>
                        <span style="background:#e2e8f0;border-radius:3px;padding:1px 5px;font-size:9.5px;font-weight:600;">${safeCategory}</span>
                    </div>
                </div>
                <span class="mcp-tool-status ${tool.enabled ? 'active' : 'inactive'}">${tool.enabled ? 'ON' : 'OFF'}</span>
            </div>
        `;
        }).join('');
    }

    function filterAdminTools() {
        const q = (document.getElementById('adminToolsSearch')?.value || '').trim().toLowerCase();
        const items = document.querySelectorAll('#mcpToolsGrid .mcp-tool-item');
        items.forEach(item => {
            const text = item.getAttribute('data-name') || '';
            item.style.display = (!q || text.includes(q)) ? 'flex' : 'none';
        });
    }

    function closeToolsOverlay() {
        document.getElementById('toolsOverlay').classList.remove('active');
        currentToolsUserId = null;
    }

    async function toggleTool(toolName, enabled) {
        if (!currentToolsUserId) return;
        const fd = new FormData();
        fd.append('csrf_token', csrfToken);
        fd.append('tool_name', toolName);
        fd.append('enabled', enabled ? 'true' : 'false');
        try {
            const r = await fetch(`/admin/api/mcp/tools/${currentToolsUserId}/toggle`, {method: 'POST', body: fd});
            const d = await r.json();
            if (d.success) {
                // Update status badge
                const statusEl = document.querySelector(`#tool-${toolName}`).parentElement.querySelector('.mcp-tool-status');
                if (statusEl) {
                    statusEl.textContent = enabled ? 'ON' : 'OFF';
                    statusEl.className = `mcp-tool-status ${enabled ? 'active' : 'inactive'}`;
                }
            }
        } catch(e) { alert('Error: ' + e.message); }
    }

    function formatToolName(name) {
        return name.replace(/_/g, ' ').replace(/\b\w/g, l => l.toUpperCase());
    }

    // Close overlays on backdrop click
    document.getElementById('editOverlay').addEventListener('click', function(e) {
        if (e.target === this) closeEditOverlay();
    });
    document.getElementById('toolsOverlay').addEventListener('click', function(e) {
        if (e.target === this) closeToolsOverlay();
    });
    const bhOverlay = document.getElementById('boardHistoryOverlay');
    if (bhOverlay) {
        bhOverlay.addEventListener('click', function(e) {
            if (e.target === this) closeBoardHistoryOverlay();
        });
    }

    async function viewBoardHistoryAdmin(mac, userId, slot) {
        const overlay = document.getElementById('boardHistoryOverlay');
        const title = document.getElementById('boardHistoryTitle');
        const subtitle = document.getElementById('boardHistorySubtitle');
        const content = document.getElementById('boardHistoryContent');
        if (!overlay || !content) return;

        title.textContent = `Riwayat Hardware: ${mac || 'Semua Board'}`;
        subtitle.textContent = `User ID: ${userId || '-'} | Slot: ${slot || 'Semua'}`;
        content.innerHTML = `<div style="padding:24px; text-align:center; color:#64748b;">Memuat data audit riwayat...</div>`;
        overlay.classList.add('active');

        try {
            let url = `/api/mcp/slots/history?device_mac=${encodeURIComponent(mac || '')}`;
            if (userId) url += `&user_id=${encodeURIComponent(userId)}`;
            if (slot) url += `&slot=${encodeURIComponent(slot)}`;
            const r = await fetch(url, { credentials: "same-origin" });
            const d = await r.json();
            if (d.success && d.history && d.history.length > 0) {
                content.innerHTML = `
                    <div style="font-size:11px; color:#64748b; margin-bottom:10px; display:flex; justify-content:space-between; align-items:center;">
                        <span>Ditemukan <strong>${d.history.length}</strong> catatan riwayat</span>
                        <span>Request ID: <code>${escapeHtml(d.request_id || '-')}</code></span>
                    </div>
                    <div style="display:flex; flex-direction:column; gap:8px;">
                        ${d.history.map(h => `
                            <div style="background:#f8fafc; border:1px solid #e2e8f0; border-radius:8px; padding:10px 14px;">
                                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
                                    <span class="app-chip app-chip-small ${h.action === 'bind' ? 'app-chip-success' : 'app-chip-neutral'}" style="font-weight:700; text-transform:uppercase; font-size:10px;">
                                        ${h.action === 'bind' ? 'Diikat (Bind)' : 'Dilepas (Detach)'}
                                    </span>
                                    <span style="font-size:11px; color:#64748b;">${escapeHtml(h.bound_at || '-')}</span>
                                </div>
                                <div style="font-size:12px; font-weight:600; color:#1e293b;">
                                    Slot ${escapeHtml(h.slot_number || 1)} &bull; MAC: <code style="color:#047857; font-weight:800;">${escapeHtml(h.device_mac || '-')}</code>
                                </div>
                                <div style="font-size:11px; color:#64748b; margin-top:2px;">
                                    ${escapeHtml(h.notes || '-')} ${h.request_id ? `&bull; <code style="font-size:10px;">Req: ${escapeHtml(h.request_id)}</code>` : ''}
                                </div>
                            </div>
                        `).join('')}
                    </div>
                `;
            } else {
                content.innerHTML = `<div style="padding:28px; text-align:center; color:#64748b;">Belum ada riwayat tercatat untuk board/slot ini.</div>`;
            }
        } catch (e) {
            content.innerHTML = `<div style="padding:20px; text-align:center; color:#dc2626;">Gagal memuat riwayat: ${e.message}</div>`;
        }
    }

    function closeBoardHistoryOverlay() {
        const overlay = document.getElementById('boardHistoryOverlay');
        if (overlay) overlay.classList.remove('active');
    }

    // ── Feature Toggle ───────────────────────────────────────────────────

    async function toggleFeature(userId, feature, enabled) {
        const fd = new FormData();
        fd.append("csrf_token", csrfToken);
        fd.append("feature", feature);
        fd.append("enabled", enabled ? "true" : "false");
        try {
            const r = await fetch(`/admin/users/${userId}/feature`, {method:"POST", body:fd, credentials:"same-origin"});
            let d;
            const text = await r.text();
            try {
                d = JSON.parse(text);
            } catch(jsonErr) {
                throw new Error(r.ok ? "Respon server tidak valid" : `Server error (${r.status}): ${r.statusText || 'Gagal memproses'}`);
            }
            if (!r.ok || !d.success) {
                alert(d && d.detail ? d.detail : "Gagal mengubah fitur");
                // Revert checkbox state
                const cb = document.querySelector(`#user-row-${userId} input[type="checkbox"]`);
                if (cb) cb.checked = !enabled;
            } else {
                // If unchecking YouTube Music, notify admin
                if (feature === 'youtube_music' && !enabled) {
                    console.log(`Fitur YouTube Music dinonaktifkan untuk user ${userId}. Pemutaran aktif dihentikan jika ada.`);
                }
            }
        } catch(e) { 
            alert("Perhatian: " + e.message); 
            const cb = document.querySelector(`#user-row-${userId} input[type="checkbox"]`);
            if (cb) cb.checked = !enabled;
        }
    }

    async function unlockTrial(userId, username) {
        if (!confirm(`Buka trial YouTube untuk user "${username}" (ID: ${userId}) menjadi aktif permanen?`)) {
            return;
        }
        const fd = new FormData();
        fd.append("csrf_token", csrfToken);
        try {
            const r = await fetch(`/admin/users/${userId}/unlock-trial`, {
                method: "POST",
                body: fd,
                credentials: "same-origin"
            });
            const d = await r.json();
            if (!r.ok || !d.success) {
                alert(d && d.message ? d.message : "Gagal membuka trial user.");
                return;
            }
            alert(`Berhasil! [${d.request_id || 'OK'}] ${d.message}`);
            // Update checkbox state and button state in DOM
            const row = document.getElementById(`user-row-${userId}`);
            if (row) {
                const cb = row.querySelector('.col-feature input[type="checkbox"]');
                if (cb) cb.checked = true;
                const badge = row.querySelector('.col-feature .app-chip');
                if (badge) badge.remove();
                const btn = row.querySelector('.col-actions .btn-unlock-trial');
                if (btn) {
                    btn.disabled = true;
                    btn.style.opacity = '0.35';
                    btn.style.cursor = 'not-allowed';
                    btn.style.background = '';
                    btn.style.borderColor = '';
                    btn.style.color = '';
                    btn.title = 'User sudah bukan trial (aktif permanen)';
                }
            }
        } catch (err) {
            alert("Terjadi kesalahan: " + err.message);
        }
    }

    // ── Search, Multi-criteria Filter & Server-Side Pagination ───────────────

    const _bs = window.ADMIN_BOOTSTRAP || {};
    const IS_SERVER_PAGED = !!_bs.serverPaged;
    const USERS_PER_PAGE = IS_SERVER_PAGED ? (_bs.perPage || 25) : 15;
    let currentUserPage = _bs.page || 1;
    let currentFilter = _bs.filterMode || 'all';
    let _adminSearchTimer = null;
    const searchInput = document.getElementById("adminUserSearch");
    const noMatchRow = document.getElementById("adminNoMatchRow");

    function navigateAdminUsers(page, filter, q) {
        const params = new URLSearchParams();
        if (page && page > 1) params.set("page", String(page));
        if (filter && filter !== "all") params.set("filter", filter);
        const cleanQ = (q || "").trim();
        if (cleanQ) params.set("q", cleanQ);
        const qs = params.toString();
        window.location.href = "/admin" + (qs ? "?" + qs : "");
    }

    function setQuickFilter(filter) {
        currentFilter = filter;
        currentUserPage = 1;
        document.querySelectorAll('.filter-pill').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.filter === filter);
        });
        if (IS_SERVER_PAGED) {
            navigateAdminUsers(1, filter, searchInput ? searchInput.value : "");
            return;
        }
        applyFilters(true);
    }

    function slideUserPage(delta) {
        if (IS_SERVER_PAGED) {
            const totalPages = _bs.totalPages || 1;
            const next = Math.min(Math.max(1, currentUserPage + delta), totalPages);
            if (next !== currentUserPage) {
                navigateAdminUsers(next, currentFilter, searchInput ? searchInput.value : "");
            }
            return;
        }
        currentUserPage += delta;
        applyFilters(false);
        const wrap = document.querySelector(".app-table-wrap");
        if (wrap) {
            wrap.classList.add("app-live-flash");
            setTimeout(() => wrap.classList.remove("app-live-flash"), 350);
        }
    }

    function goToUserPage(page) {
        if (IS_SERVER_PAGED) {
            navigateAdminUsers(page, currentFilter, searchInput ? searchInput.value : "");
            return;
        }
        currentUserPage = page;
        applyFilters(false);
        const wrap = document.querySelector(".app-table-wrap");
        if (wrap) {
            wrap.classList.add("app-live-flash");
            setTimeout(() => wrap.classList.remove("app-live-flash"), 350);
        }
    }

    function renderUserPagination(totalMatching, totalPages, startIndex, endIndex) {
        const bar = document.getElementById("userPaginationBar");
        const rangeEl = document.getElementById("userPageRange");
        const totalEl = document.getElementById("userTotalCount");
        const prevBtn = document.getElementById("userPrevSlideBtn");
        const nextBtn = document.getElementById("userNextSlideBtn");
        const pillsContainer = document.getElementById("userSlidePills");

        if (!bar) return;

        if (totalMatching === 0) {
            bar.style.display = "none";
            return;
        }

        bar.style.display = "flex";
        if (rangeEl) rangeEl.textContent = `${startIndex + 1} - ${endIndex}`;
        if (totalEl) totalEl.textContent = totalMatching;

        if (prevBtn) {
            prevBtn.disabled = currentUserPage <= 1;
            prevBtn.style.opacity = currentUserPage <= 1 ? "0.4" : "1";
            prevBtn.style.cursor = currentUserPage <= 1 ? "not-allowed" : "pointer";
        }
        if (nextBtn) {
            nextBtn.disabled = currentUserPage >= totalPages;
            nextBtn.style.opacity = currentUserPage >= totalPages ? "0.4" : "1";
            nextBtn.style.cursor = currentUserPage >= totalPages ? "not-allowed" : "pointer";
        }

        if (pillsContainer) {
            let pillsHtml = "";
            const maxVisible = 7;
            let pStart = Math.max(1, currentUserPage - 3);
            let pEnd = Math.min(totalPages, pStart + maxVisible - 1);
            if (pEnd - pStart + 1 < maxVisible) pStart = Math.max(1, pEnd - maxVisible + 1);
            for (let p = pStart; p <= pEnd; p++) {
                const isActive = p === currentUserPage;
                pillsHtml += `
                    <button type="button" 
                        class="filter-pill ${isActive ? 'active' : ''}" 
                        style="min-width:32px;height:30px;padding:2px 8px;font-size:12px;font-weight:800;display:inline-flex;align-items:center;justify-content:center;border-radius:6px;cursor:pointer;"
                        onclick="goToUserPage(${p})"
                        title="Halaman ${p}">
                        ${p}
                    </button>
                `;
            }
            pillsContainer.innerHTML = pillsHtml;
        }
    }

    function applyFilters(resetPage = false) {
        if (IS_SERVER_PAGED) {
            const totalMatched = _bs.totalMatched || 0;
            const totalPages = _bs.totalPages || 1;
            const sIdx = (_bs.startIdx || 1) - 1;
            const eIdx = _bs.endIdx || 0;
            renderUserPagination(totalMatched, totalPages, Math.max(0, sIdx), eIdx);
            return;
        }
        if (resetPage) {
            currentUserPage = 1;
        }
        const q = (searchInput?.value || "").trim().toLowerCase();
        let effectiveFilter = currentFilter;

        // Auto-detect filter intent from search query keywords
        if (q.includes("aktivitas") || q.includes("hari ini") || q === "aktif") {
            effectiveFilter = "active_today";
        } else if (q === "stream" || q === "youtube" || q.includes("stream youtube")) {
            effectiveFilter = "stream_youtube";
        } else if (q.includes("tool") || q.includes("mcp tool")) {
            effectiveFilter = "tools_today";
        } else if (q === "mac" || q.includes("mac tersimpan") || q.includes("tersimpan mac") || q.includes("ada mac")) {
            effectiveFilter = "mac_saved";
        } else if (q === "mcp" || q === "konek" || q.includes("mcp konek")) {
            effectiveFilter = "mcp_connected";
        } else if (q.includes("blom") || q.includes("belum") || q.includes("tidak konek")) {
            effectiveFilter = "mcp_disconnected";
        } else if (q.includes("baru") || q === "newest") {
            effectiveFilter = "newest";
        } else if (q.includes("lama") || q === "oldest") {
            effectiveFilter = "oldest";
        }

        const tbody = document.querySelector(".admin-user-table tbody");
        if (!tbody) return;

        const rows = Array.from(tbody.querySelectorAll(".admin-user-row"));
        const matchingRows = [];

        rows.forEach(row => {
            const isPlaying = row.dataset.playing === "true";
            const isConnected = row.dataset.mcp === "true";
            const hasMac = row.dataset.hasMac === "true";
            const isActiveToday = row.dataset.activeToday === "true";
            const isStreamToday = row.dataset.streamToday === "true" || isPlaying;
            const isToolsToday = row.dataset.toolsToday === "true" || (parseInt(row.dataset.toolsCount || 0) > 0);
            const searchData = row.dataset.search || "";

            // Check keyword text match
            const isSpecialKeyword = ["stream", "youtube", "tool", "mcp", "aktivitas", "hari ini", "aktif", "mac", "konek", "blom", "belum", "baru", "lama"].some(k => q === k || q.includes(k));
            const textMatch = !q || isSpecialKeyword || searchData.includes(q);

            // Check pill filter condition
            let filterMatch = true;
            if (effectiveFilter === "active_today") {
                filterMatch = isActiveToday;
            } else if (effectiveFilter === "stream_youtube") {
                filterMatch = isStreamToday;
            } else if (effectiveFilter === "tools_today") {
                filterMatch = isToolsToday;
            } else if (effectiveFilter === "mac_saved") {
                filterMatch = hasMac;
            } else if (effectiveFilter === "mcp_connected") {
                filterMatch = isConnected;
            } else if (effectiveFilter === "mcp_disconnected") {
                filterMatch = !isConnected;
            }

            if (textMatch && filterMatch) {
                matchingRows.push(row);
            } else {
                row.style.display = "none";
            }
        });

        // Smart Priority Sorting
        if (effectiveFilter === "oldest") {
            matchingRows.sort((a, b) => parseInt(a.dataset.userId || 0) - parseInt(b.dataset.userId || 0));
        } else if (effectiveFilter === "newest") {
            matchingRows.sort((a, b) => parseInt(b.dataset.userId || 0) - parseInt(a.dataset.userId || 0));
        } else if (effectiveFilter === "active_today" || effectiveFilter === "tools_today") {
            // Prioritas: yang ada stream aktif -> jumlah tools terpanggil terbanyak -> ID terbaru
            matchingRows.sort((a, b) => {
                const playA = a.dataset.playing === "true" ? 0 : 1;
                const playB = b.dataset.playing === "true" ? 0 : 1;
                if (playA !== playB) return playA - playB;

                const toolsA = parseInt(a.dataset.toolsCount || 0);
                const toolsB = parseInt(b.dataset.toolsCount || 0);
                if (toolsA !== toolsB) return toolsB - toolsA;

                return parseInt(b.dataset.userId || 0) - parseInt(a.dataset.userId || 0);
            });
        } else if (effectiveFilter === "mac_saved") {
            // Prioritize users with saved MAC, then active playing, then newest ID
            matchingRows.sort((a, b) => {
                const macA = a.dataset.hasMac === "true" ? 0 : 1;
                const macB = b.dataset.hasMac === "true" ? 0 : 1;
                if (macA !== macB) return macA - macB;

                const playA = a.dataset.playing === "true" ? 0 : 1;
                const playB = b.dataset.playing === "true" ? 0 : 1;
                if (playA !== playB) return playA - playB;

                return parseInt(b.dataset.userId || 0) - parseInt(a.dataset.userId || 0);
            });
        } else {
            // Default Priority (Semua User):
            // 1. Paling atas: Sedang memutar YouTube
            // 2. Kedua: Memiliki aktivitas hari ini
            // 3. Ketiga: Sudah terhubung ke MCP
            // 4. Keempat: User lainnya (terbaru lebih dahulu)
            matchingRows.sort((a, b) => {
                const playA = a.dataset.playing === "true" ? 0 : 1;
                const playB = b.dataset.playing === "true" ? 0 : 1;
                if (playA !== playB) return playA - playB;

                const actA = a.dataset.activeToday === "true" ? 0 : 1;
                const actB = b.dataset.activeToday === "true" ? 0 : 1;
                if (actA !== actB) return actA - actB;

                const mcpA = a.dataset.mcp === "true" ? 0 : 1;
                const mcpB = b.dataset.mcp === "true" ? 0 : 1;
                if (mcpA !== mcpB) return mcpA - mcpB;

                return parseInt(b.dataset.userId || 0) - parseInt(a.dataset.userId || 0);
            });
        }

        // Apply 15 Users per slide
        const totalMatching = matchingRows.length;
        const totalPages = Math.max(1, Math.ceil(totalMatching / USERS_PER_PAGE));
        currentUserPage = Math.min(Math.max(1, currentUserPage), totalPages);

        const startIndex = (currentUserPage - 1) * USERS_PER_PAGE;
        const endIndex = startIndex + USERS_PER_PAGE;

        matchingRows.forEach((row, idx) => {
            const inCurrentSlide = (idx >= startIndex && idx < endIndex);
            row.style.display = inCurrentSlide ? "" : "none";
            tbody.appendChild(row);
        });

        if (noMatchRow) {
            noMatchRow.classList.toggle("hidden", totalMatching !== 0);
            tbody.appendChild(noMatchRow);
        }

        renderUserPagination(totalMatching, totalPages, startIndex, Math.min(endIndex, totalMatching));
    }

    if (searchInput) {
        if (IS_SERVER_PAGED) {
            searchInput.addEventListener("input", () => {
                if (_adminSearchTimer) clearTimeout(_adminSearchTimer);
                _adminSearchTimer = setTimeout(() => {
                    navigateAdminUsers(1, currentFilter, searchInput.value);
                }, 450);
            });
            searchInput.addEventListener("keydown", (e) => {
                if (e.key === "Enter") {
                    e.preventDefault();
                    if (_adminSearchTimer) clearTimeout(_adminSearchTimer);
                    navigateAdminUsers(1, currentFilter, searchInput.value);
                }
            });
        } else {
            searchInput.addEventListener("input", () => applyFilters(true));
        }
    }

    // Touch swipe & Keyboard arrow navigation for sliding sideways
    (function initTableSlideGestures() {
        let touchStartX = 0;
        let touchStartY = 0;
        const tableWrap = document.querySelector(".app-table-wrap");
        if (tableWrap) {
            tableWrap.addEventListener("touchstart", function(e) {
                if (e.touches.length > 0) {
                    touchStartX = e.touches[0].clientX;
                    touchStartY = e.touches[0].clientY;
                }
            }, { passive: true });

            tableWrap.addEventListener("touchend", function(e) {
                if (e.changedTouches.length > 0) {
                    const touchEndX = e.changedTouches[0].clientX;
                    const touchEndY = e.changedTouches[0].clientY;
                    const dx = touchEndX - touchStartX;
                    const dy = touchEndY - touchStartY;
                    if (Math.abs(dx) > 55 && Math.abs(dx) > Math.abs(dy) * 1.5) {
                        if (dx < 0) {
                            slideUserPage(1); // Swipe left -> Next 15
                        } else {
                            slideUserPage(-1); // Swipe right -> Prev 15
                        }
                    }
                }
            }, { passive: true });
        }

        // Keyboard arrow navigation
        document.addEventListener("keydown", function(e) {
            const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : "";
            if (tag === "input" || tag === "textarea" || tag === "select") return;
            if (e.key === "ArrowRight") {
                slideUserPage(1);
            } else if (e.key === "ArrowLeft") {
                slideUserPage(-1);
            }
        });
    })();

    // ── Real-time WebSocket Dashboard Sync ────────────────────────────────

    let adminWs = null;
    let wsReconnectTimeout = null;

    function initAdminWebSocket() {
        const wsProtocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const wsUrl = `${wsProtocol}//${window.location.host}/ws/admin/users`;

        try {
            adminWs = new WebSocket(wsUrl);

            adminWs.onopen = function() {
                const indicator = document.getElementById('wsStatusIndicator');
                if (indicator) {
                    indicator.textContent = '● Realtime Live';
                    indicator.className = 'app-chip app-chip-small app-chip-success';
                    indicator.title = 'Koneksi WebSocket real-time aktif';
                }
            };

            adminWs.onmessage = function(event) {
                try {
                    const msg = JSON.parse(event.data);
                    if (msg.type === 'init' || msg.type === 'update' || msg.type === 'tick') {
                        handleAdminDataUpdate(msg.data);
                    }
                } catch (err) {
                    console.error("Error parsing WebSocket message:", err);
                }
            };

            adminWs.onclose = function() {
                const indicator = document.getElementById('wsStatusIndicator');
                if (indicator) {
                    indicator.textContent = '○ Reconnecting...';
                    indicator.className = 'app-chip app-chip-small app-chip-neutral';
                    indicator.title = 'Koneksi real-time terputus, mencoba menghubungkan kembali...';
                }
                clearTimeout(wsReconnectTimeout);
                wsReconnectTimeout = setTimeout(initAdminWebSocket, 2500);
            };

            adminWs.onerror = function() {
                adminWs.close();
            };
        } catch (e) {
            console.error("WebSocket init error:", e);
            clearTimeout(wsReconnectTimeout);
            wsReconnectTimeout = setTimeout(initAdminWebSocket, 3000);
        }
    }

    function handleAdminDataUpdate(data) {
        if (!data) return;
        if (document.hidden && data.compact) return;

        // 1. Update metric stat cards & filter pill badges
        if (data.totals) {
            const statYt = document.getElementById('statYoutubeActive');
            if (statYt) {
                const count = data.totals.youtube_active || 0;
                statYt.innerHTML = `${count} ${count > 0 ? '<span class="pulse-green-dot" style="margin-left:4px"></span>' : ''}`;
                statYt.style.color = count > 0 ? '#047857' : 'inherit';
            }
            const activeTodayPill = document.querySelector('.filter-pill[data-filter="active_today"]');
            if (activeTodayPill && data.totals.users_active_today !== undefined) {
                const c = data.totals.users_active_today;
                activeTodayPill.innerHTML = `<svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg> Aktivitas Hari Ini ${c > 0 ? `<span class="app-chip app-chip-small app-chip-success" style="font-size:10px;padding:1px 5px;margin-left:4px;border-radius:999px;">${c}</span>` : ''}`;
            }
            const streamTodayPill = document.querySelector('.filter-pill[data-filter="stream_youtube"]');
            if (streamTodayPill && data.totals.users_stream_today !== undefined) {
                const c = data.totals.users_stream_today;
                streamTodayPill.innerHTML = `<svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg> Stream YouTube ${c > 0 ? `<span class="app-chip app-chip-small app-chip-success" style="font-size:10px;padding:1px 5px;margin-left:4px;border-radius:999px;">${c}</span>` : ''}`;
            }
            const toolsTodayPill = document.querySelector('.filter-pill[data-filter="tools_today"]');
            if (toolsTodayPill && data.totals.users_tools_today !== undefined) {
                const c = data.totals.users_tools_today;
                toolsTodayPill.innerHTML = `<svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/></svg> MCP Tools Hari Ini ${c > 0 ? `<span class="app-chip app-chip-small app-chip-info" style="font-size:10px;padding:1px 5px;margin-left:4px;border-radius:999px;">${c}</span>` : ''}`;
            }
        }

        // 2. Update Active Streams Container (YouTube Music Sedang Berjalan)
        const streams = data.active_streams || [];
        const totalActive = streams.length;

        const secEl = document.getElementById('activeStreamsSection');
        if (secEl) {
            secEl.style.display = totalActive > 0 ? 'block' : 'none';
        }

        const badgeEl = document.getElementById('activeStreamsBadge');
        if (badgeEl) {
            badgeEl.textContent = `${totalActive} sedang memutar YouTube Music`;
        }

        const container = document.getElementById('activeStreamsContainer');
        if (container) {
            if (streams.length === 0) {
                container.innerHTML = '';
            } else {
                container.innerHTML = `
                    <div style="display:flex;flex-direction:column;gap:10px" id="activeStreamsList">
                        ${streams.map(s => {
                            const sid = escapeHtml(s.session_id || '');
                            const thumb = safeHttpUrl(s.thumbnail_url);
                            const videoUrl = safeHttpUrl(s.video_url) || '#';
                            return `
                            <div class="stream-card" id="stream-card-${sid}">
                                ${thumb ? `<img src="${escapeHtml(thumb)}" alt="Thumbnail" style="width:60px;height:45px;border-radius:6px;object-fit:cover;flex-shrink:0;">` : `<div style="width:60px;height:45px;border-radius:6px;background:#e2e8f0;display:flex;align-items:center;justify-content:center;flex-shrink:0;"><svg class="app-icon app-icon-md" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg></div>`}
                                <div style="flex:1;min-width:0">
                                    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
                                        <span class="music-bar-anim"><span></span><span></span><span></span></span>
                                        <a href="${escapeHtml(videoUrl)}" target="_blank" rel="noopener noreferrer" style="font-weight:600;font-size:13.5px;color:#0f172a;text-decoration:none;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:340px;">
                                            ${escapeHtml(s.title || '')}
                                        </a>
                                        <span class="app-chip app-chip-small app-chip-success" style="font-size:10.5px">
                                            <span style="display:inline-flex; align-items:center; gap:4px;"><svg class="app-icon app-icon-xs" viewBox="0 0 24 24" fill="currentColor"><polygon points="6 3 20 12 6 21 6 3"/></svg> ${escapeHtml(s.stream_type || '')}</span>
                                        </span>
                                    </div>
                                    <div style="display:flex;align-items:center;gap:12px;margin-top:4px;font-size:11.5px;color:#64748b;flex-wrap:wrap">
                                        <span><svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg> <strong>${escapeHtml(s.username || '')}</strong> (ID ${escapeHtml(s.user_id)})</span>
                                        ${s.device_mac ? `<span><svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><circle cx="12" cy="12" r="2"/><path d="M16.24 7.76a6 6 0 0 1 0 8.49m-8.48-.01a6 6 0 0 1 0-8.49m11.31-2.82a10 10 0 0 1 0 14.14m-14.14 0a10 10 0 0 1 0-14.14"/></svg> <code>${escapeHtml(s.device_mac)}</code></span>` : ''}
                                        <span><svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg> Berjalan: <strong>${escapeHtml(s.elapsed_formatted || '')}</strong></span>
                                        <span><svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><line x1="18" y1="20" x2="18" y2="10"/><line x1="12" y1="20" x2="12" y2="4"/><line x1="6" y1="20" x2="6" y2="14"/></svg> ${escapeHtml(s.bytes_formatted || '')} (${escapeHtml(s.bitrate || '')})</span>
                                    </div>
                                </div>
                                <button type="button" class="app-button app-button-small" style="background:#dc2626;color:white;flex-shrink:0" data-session-id="${sid}" onclick="stopPlayback(this.dataset.sessionId)">
                                    <span style="display:inline-flex; align-items:center; gap:4px;"><svg class="app-icon app-icon-xs" viewBox="0 0 24 24" fill="currentColor"><rect x="4" y="4" width="16" height="16" rx="2"/></svg> Hentikan</span>
                                </button>
                            </div>
                        `;
                        }).join('')}
                    </div>
                `;
            }
        }

        // 3. Update User Table rows & badges in real-time
        const activeUserMap = {};
        streams.forEach(s => { activeUserMap[parseInt(s.user_id)] = s; });

        if (data.users && Array.isArray(data.users)) {
            // Update MAC count badge on filter pill dynamically
            const macCount = (data.totals && data.totals.mac_saved !== undefined) ? data.totals.mac_saved : data.users.filter(u => Boolean(u.device_mac)).length;
            const macPill = document.querySelector('.filter-pill[data-filter="mac_saved"]');
            if (macPill) {
                macPill.innerHTML = `<svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2"/></svg> MAC Tersimpan ${macCount > 0 ? `<span class="app-chip app-chip-small app-chip-success" style="font-size:10px;padding:1px 5px;margin-left:4px;border-radius:999px;">${macCount}</span>` : ''}`;
            }

            data.users.forEach(u => {
                const uid = u.id;
                const row = document.getElementById(`user-row-${uid}`);
                if (!row) return;

                const isStream = activeUserMap[uid] !== undefined;
                const isPlaying = u.is_playing || isStream;
                const isConnected = u.mcp_status && u.mcp_status.connected;
                const hasMac = Boolean(u.device_mac);

                const act = u.activity_today || {};
                const hasActivity = Boolean(act.has_activity || isPlaying || isStream);
                const hasStreamToday = Boolean(act.has_stream || isPlaying || isStream);
                const hasToolsToday = Boolean(act.has_tools);

                row.dataset.playing = isPlaying ? "true" : "false";
                row.dataset.mcp = isConnected ? "true" : "false";
                row.dataset.hasMac = hasMac ? "true" : "false";
                row.dataset.activeToday = hasActivity ? "true" : "false";
                row.dataset.streamToday = hasStreamToday ? "true" : "false";
                row.dataset.toolsToday = hasToolsToday ? "true" : "false";
                row.dataset.toolsCount = act.tools_count || 0;
                row.dataset.search = `${u.username} ${u.email || ''} ${u.id} ${u.device_mac || ''} ${hasMac ? 'mac tersimpan ada mac' : ''} ${isConnected ? 'mcp konek terhubung' : 'blom belum terhubung mcp'} ${isPlaying ? 'stream youtube playing memutar' : ''} ${hasActivity ? 'aktivitas hari ini aktif' : ''} ${act.last_song || ''}`.toLowerCase();

                // Update playback badge in username column
                const badge = document.getElementById(`user-playback-badge-${uid}`);
                if (badge) {
                    const streamInfo = activeUserMap[uid];
                    if (streamInfo || isPlaying) {
                        badge.style.display = 'block';
                        const titleEl = badge.querySelector('.playback-title');
                        const trackTitle = (streamInfo ? streamInfo.title : u.current_track) || "Audio Playing";
                        if (titleEl) titleEl.textContent = trackTitle.length > 24 ? trackTitle.substring(0, 24) + '...' : trackTitle;
                    } else {
                        badge.style.display = 'none';
                    }
                }

                // Update Board MAC cell if active playing
                const macCell = row.children[3];
                if (macCell) {
                    if (isPlaying) {
                        macCell.innerHTML = `
                            <div style="display: flex; flex-direction: column; gap: 3px; align-items: flex-start;">
                                <span class="app-chip app-chip-small app-chip-success" style="font-size: 11px; background: rgba(16, 185, 129, 0.18); border: 1px solid #10b981; color: #059669; font-weight: 700; display: inline-flex; align-items: center; gap: 5px;">
                                    <span style="display: inline-block; width: 6px; height: 6px; border-radius: 50%; background: #10b981; box-shadow: 0 0 6px #10b981;"></span>
                                    <span style="display:inline-flex; align-items:center; gap:4px;"><svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14M15.54 8.46a5 5 0 0 1 0 7.07"/></svg> Sedang Memutar</span>
                                </span>
                                ${u.device_mac ? `
                                    <div style="display: inline-flex; align-items: center; gap: 5px;">
                                        <code style="font-family: ui-monospace, monospace; font-size: 11px; font-weight: 800; color: #10b981;">${escapeHtml(u.device_mac)}</code>
                                        <span class="app-chip app-chip-small app-chip-success" style="font-size: 9px; padding: 1px 5px; font-weight: 700; border-radius: 4px;">Tersimpan OK</span>
                                    </div>
                                ` : ''}
                            </div>
                        `;
                    } else if (u.device_mac) {
                        macCell.innerHTML = `
                            <div style="display: flex; flex-direction: column; gap: 3px; align-items: flex-start;">
                                <div style="display: inline-flex; align-items: center; gap: 5px;">
                                    <code style="font-family: ui-monospace, monospace; font-size: 11.5px; font-weight: 800; color: #10b981; background: rgba(16, 185, 129, 0.1); padding: 3px 8px; border-radius: 6px; border: 1px solid rgba(16, 185, 129, 0.25);">
                                        ${escapeHtml(u.device_mac)}
                                    </code>
                                    <span class="app-chip app-chip-small app-chip-success" style="font-size: 9.5px; padding: 1px 6px; font-weight: 700; border-radius: 4px;">Tersimpan OK</span>
                                </div>
                                ${u.device_name ? `<span style="font-size: 10px; color: var(--app-muted); padding-left: 2px;">${escapeHtml(u.device_name)}</span>` : ''}
                            </div>
                        `;
                    } else if (isConnected) {
                        macCell.innerHTML = `
                            <span class="app-chip app-chip-small app-chip-info" style="font-size: 11px;" title="MCP terhubung. Menunggu board mengirim MAC address.">
                                <svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 14 14"/></svg> Menunggu Board (Belum kirim MAC)
                            </span>
                        `;
                    } else {
                        macCell.innerHTML = `<span class="app-table-subtext">-</span>`;
                    }
                }
            });

            // Re-apply filters to ensure sorting priority is maintained in real-time without resetting page
            applyFilters(false);
        }
    }

    async function stopPlayback(sessionId) {
        if (!confirm('Hentikan pemutaran musik untuk user ini?')) return;
        try {
            const res = await fetch(`/admin/api/youtube/stop/${sessionId}`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
                body: new URLSearchParams({ csrf_token: csrfToken })
            });
            let data;
            try {
                data = await res.json();
            } catch(_) {
                throw new Error(res.ok ? "Respon tidak valid" : `Server error (${res.status})`);
            }
            if (data.success) {
                // If WS is active, send refresh request
                if (adminWs && adminWs.readyState === WebSocket.OPEN) {
                    adminWs.send('refresh');
                } else {
                    pollActiveStreams();
                }
            } else {
                alert(data.message || 'Gagal menghentikan pemutaran');
            }
        } catch (err) {
            alert('Perhatian: ' + err.message);
        }
    }

    // Fallback polling if WebSocket fails
    async function pollActiveStreams() {
        try {
            const res = await fetch('/admin/api/users-data?compact=1');
            const data = await res.json();
            if (data.success) {
                handleAdminDataUpdate(data);
            }
        } catch (err) {
            // Silently retry
        }
    }

    // ── Live Server & MCP Console (SSE) ──────────────────────────────────
    let adminSSE = null;
    let sseAutoScroll = true;
    let sseFilterCategory = 'all';

    function initAdminSSE() {
        if (!document.getElementById('adminLiveConsole')) return;
        if (adminSSE) {
            try { adminSSE.close(); } catch(e) {}
        }
        const badge = document.getElementById('sseStatusBadge');
        const dot = document.getElementById('sseStatusDot');
        const text = document.getElementById('sseStatusText');

        try {
            adminSSE = new EventSource('/admin/api/logs/stream');

            adminSSE.onopen = function() {
                if (badge) badge.className = 'app-chip app-chip-small app-chip-success';
                if (dot) dot.style.background = '#10b981';
                if (text) text.innerText = '● LIVE (SSE Terhubung)';
            };

            adminSSE.addEventListener('connected', function(e) {
                try {
                    const data = JSON.parse(e.data || '{}');
                    appendConsoleLog('system', data.message || 'Stream log aktif.', new Date().toLocaleTimeString());
                } catch(err) {}
            });

            adminSSE.addEventListener('log', function(e) {
                try {
                    const item = JSON.parse(e.data);
                    appendConsoleLog(item.category || 'system', item.message, item.time || new Date().toLocaleTimeString());
                } catch(err) {
                    console.debug('Error parsing SSE log:', err);
                }
            });

            adminSSE.onerror = function() {
                if (badge) badge.className = 'app-chip app-chip-small app-chip-danger';
                if (dot) dot.style.background = '#ef4444';
                if (text) text.innerText = '● Terputus (Reconnecting...)';
            };
        } catch(e) {
            console.error('Failed to connect SSE:', e);
        }
    }

    function appendConsoleLog(category, message, timeStr) {
        const consoleEl = document.getElementById('adminLiveConsole');
        if (!consoleEl) return;

        const row = document.createElement('div');
        row.className = 'sse-log-entry';
        row.dataset.category = category;
        if (sseFilterCategory !== 'all' && sseFilterCategory !== category) {
            row.style.display = 'none';
        }

        let catColor = '#38bdf8';
        let catLabel = (category || 'SYSTEM').toUpperCase();
        if (category === 'mcp') { catColor = '#c084fc'; }
        else if (category === 'audio') { catColor = '#34d399'; }
        else if (category === 'chat') { catColor = '#fde047'; }
        else if (category === 'material') { catColor = '#fb923c'; }
        else if (category === 'system') { catColor = '#94a3b8'; }

        row.innerHTML = `<span style="color:#64748b;">[${escapeHtml(timeStr)}]</span> <span style="display:inline-block;padding:1px 6px;border-radius:4px;font-size:10px;font-weight:800;color:${catColor};background:rgba(255,255,255,0.06);margin-right:6px;">${escapeHtml(catLabel)}</span> <span>${escapeHtml(message)}</span>`;

        consoleEl.appendChild(row);

        while (consoleEl.children.length > 200) {
            consoleEl.removeChild(consoleEl.firstChild);
        }

        if (sseAutoScroll) {
            consoleEl.scrollTop = consoleEl.scrollHeight;
        }
    }

    function toggleConsoleAutoScroll() {
        sseAutoScroll = !sseAutoScroll;
        const btn = document.getElementById('toggleAutoScrollBtn');
        if (btn) {
            btn.innerHTML = sseAutoScroll ? '<svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><polyline points="19 12 12 19 5 12"/></svg> Auto-Scroll: ON' : '<svg class="app-icon app-icon-xs" viewBox="0 0 24 24"><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg> Auto-Scroll: OFF';
        }
    }

    function clearLiveConsole() {
        const consoleEl = document.getElementById('adminLiveConsole');
        if (consoleEl) {
            consoleEl.innerHTML = '<div style="color:#64748b;font-style:italic;">Console dibersihkan. Menunggu event baru...</div>';
        }
    }

    function reconnectSSE() {
        clearLiveConsole();
        initAdminSSE();
    }

    function setConsoleFilter(cat) {
        sseFilterCategory = cat;
        document.querySelectorAll('[data-sse-cat]').forEach(el => {
            el.classList.toggle('active', el.dataset.sseCat === cat);
        });
        document.querySelectorAll('.sse-log-entry').forEach(row => {
            if (cat === 'all' || row.dataset.category === cat) {
                row.style.display = 'block';
            } else {
                row.style.display = 'none';
            }
        });
    }

    function escapeHtml(text) {
        const div = document.createElement('div');
        div.textContent = text;
        return div.innerHTML;
    }

    function closeAdminLiveConnections() {
        if (typeof wsReconnectTimeout !== 'undefined' && wsReconnectTimeout) {
            clearTimeout(wsReconnectTimeout);
            wsReconnectTimeout = null;
        }
        if (typeof adminWs !== 'undefined' && adminWs) {
            try { adminWs.onclose = null; adminWs.close(); } catch (e) {}
            adminWs = null;
        }
        if (typeof adminSSE !== 'undefined' && adminSSE) {
            try { adminSSE.close(); } catch (e) {}
            adminSSE = null;
        }
    }
    window.addEventListener("pagehide", closeAdminLiveConnections);
    window.addEventListener("beforeunload", closeAdminLiveConnections);

    // Initialize real-time WebSocket slightly after first paint; SSE Console now runs exclusively on /admin/console
    document.addEventListener("DOMContentLoaded", function() {
        applyFilters();
        setTimeout(function() {
            initAdminWebSocket();
        }, 150);
    });

    // Auto-fallback poll every 8s if WebSocket is closed and tab is visible
    setInterval(function() {
        if (!document.hidden && (!adminWs || adminWs.readyState !== WebSocket.OPEN)) {
            pollActiveStreams();
        }
    }, 8000);

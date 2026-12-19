/**
 * Amlogic WebUSB Full-Factory Client for LINE / Naver Clova ON+ (Amlogic A113D / AXG)
 * Implements Amlogic U-Boot WorldCup USB protocol (VID 0x1B8E, PID 0xC003) via WebUSB API
 * with instant Auto-Grab (connect event + polling), U-Boot Keep-Alive, and proven
 * 256 KiB chunk / 4096 B slice transfers.
 */
(function (global) {
    'use strict';

    const AML_VID = 0x1b8e;
    const AML_PID = 0xc003;

    const REQ_WRITE_MEM = 0x01;
    const REQ_READ_MEM = 0x02;
    const REQ_WR_LARGE_MEM = 0x11;
    const REQ_IDENTIFY_HOST = 0x20;
    const REQ_BULKCMD = 0x34;

    // Proven stable Clova ON+ U-Boot transfer geometry (matches Windows installer: 256 KiB chunk, 4 KiB slice)
    const BLOCK_LEN = 4096;
    const CHUNK_BLOCKS = 64; // 64 * 4096 = 262,144 bytes (256 KiB)
    const CHUNK_SIZE = CHUNK_BLOCKS * BLOCK_LEN;
    const BULK_SUB_SIZE = 4096; // 4 KiB per Bulk OUT write

    function movzLsl16(reg, imm16) {
        return (0xD2A00000 | ((imm16 & 0xFFFF) << 5) | (reg & 0x1F)) >>> 0;
    }

    function buildArm64Trampoline(dtbAddr, kernelAddr) {
        const dtbHi = (dtbAddr >>> 16) & 0xFFFF;
        const krnHi = (kernelAddr >>> 16) & 0xFFFF;
        const insns = [
            0xD5034FDF,                // msr daifset, #0xf
            movzLsl16(0, dtbHi),       // movz x0, #dtbHi, lsl #16
            0xAA1F03E1,                // mov x1, xzr
            0xAA1F03E2,                // mov x2, xzr
            0xAA1F03E3,                // mov x3, xzr
            movzLsl16(4, krnHi),       // movz x4, #krnHi, lsl #16
            0xD5033F9F,                // dsb sy
            0xD5033FDF,                // isb
            0xD61F0080                 // br x4
        ];
        const buf = new ArrayBuffer(insns.length * 4);
        const view = new DataView(buf);
        for (let i = 0; i < insns.length; i++) {
            view.setUint32(i * 4, insns[i] >>> 0, true);
        }
        return new Uint8Array(buf);
    }

    class AmlogicWebUSBClient {
        constructor(logger) {
            this.device = null;
            this.interfaceNumber = 0;
            this.epIn = 1;
            this.epOut = 2;
            this.chipIdentifyHex = '';
            this.log = typeof logger === 'function' ? logger : function () {};

            this._busy = false;
            this._connecting = false;
            this._keepAliveTimer = null;
            this._pollTimer = null;
            this._watching = false;
            this._onConnected = null;
            this._onDisconnected = null;

            this._boundUsbConnect = this._handleUsbConnect.bind(this);
            this._boundUsbDisconnect = this._handleUsbDisconnect.bind(this);
        }

        static isSupported() {
            return typeof navigator !== 'undefined' && !!navigator.usb;
        }

        isConnected() {
            return !!(this.device && this.device.opened);
        }

        async _openAndAttach(device) {
            if (this._connecting) return null;
            this._connecting = true;
            try {
                if (!device.opened) {
                    await device.open();
                }
                if (!device.configuration) {
                    await device.selectConfiguration(1);
                }

                const iface = device.configuration.interfaces[0];
                this.interfaceNumber = iface ? iface.interfaceNumber : 0;
                await device.claimInterface(this.interfaceNumber);

                if (iface && iface.alternate && Array.isArray(iface.alternate.endpoints)) {
                    for (const ep of iface.alternate.endpoints) {
                        if (ep.type === 'bulk' && ep.direction === 'in') {
                            this.epIn = ep.endpointNumber;
                        } else if (ep.type === 'bulk' && ep.direction === 'out') {
                            this.epOut = ep.endpointNumber;
                        }
                    }
                }

                this.device = device;
                const ident = await this.identify();
                this.chipIdentifyHex = ident.hex;
                const isUboot = ident.compactHex.startsWith('00070010');

                this.startKeepAlive();
                const info = {
                    productName: device.productName || 'Clova ON+ (Amlogic A113D)',
                    manufacturerName: device.manufacturerName || 'Amlogic',
                    vendorId: '0x' + device.vendorId.toString(16).toUpperCase().padStart(4, '0'),
                    productId: '0x' + device.productId.toString(16).toUpperCase().padStart(4, '0'),
                    identifyHex: ident.hex,
                    isUboot: isUboot
                };
                this.log('[USB] Terdeteksi & terkunci: ' + info.productName + ' (1B8E:C003) • ID: ' + ident.hex);
                return info;
            } catch (err) {
                try {
                    if (device && device.opened) {
                        await device.close();
                    }
                } catch (_) {}
                if (this.device === device) {
                    this.device = null;
                }
                const msg = (err && err.message) ? err.message : String(err);
                if (
                    (err && (err.name === 'SecurityError' || err.name === 'NetworkError')) ||
                    /access denied|unable to claim interface|permission/i.test(msg)
                ) {
                    const e = new Error(
                        'Windows memblokir akses WebUSB ke 1B8E:C003. Pastikan WinUSB terpasang via Zadig dan aplikasi flasher lain sudah ditutup.'
                    );
                    e.code = 'DRIVER_BLOCKED';
                    throw e;
                }
                throw err;
            } finally {
                this._connecting = false;
            }
        }

        async _findPairedDevice() {
            if (!AmlogicWebUSBClient.isSupported()) return null;
            const devices = await navigator.usb.getDevices();
            return devices.find(d => d.vendorId === AML_VID && d.productId === AML_PID) || null;
        }

        async tryAutoGrab() {
            if (this.isConnected() || this._connecting || this._busy) return null;
            const paired = await this._findPairedDevice();
            if (!paired) return null;
            try {
                const info = await this._openAndAttach(paired);
                if (info && typeof this._onConnected === 'function') {
                    this._onConnected(info);
                }
                return info;
            } catch (_) {
                return null;
            }
        }

        async _handleUsbConnect(event) {
            const dev = event && event.device;
            if (!dev || dev.vendorId !== AML_VID || dev.productId !== AML_PID) return;
            if (this.isConnected() || this._connecting || this._busy) return;
            try {
                const info = await this._openAndAttach(dev);
                if (info && typeof this._onConnected === 'function') {
                    this._onConnected(info);
                }
            } catch (_) {}
        }

        _handleUsbDisconnect(event) {
            const dev = event && event.device;
            if (!dev || dev !== this.device) return;
            this.stopKeepAlive();
            this.device = null;
            this.chipIdentifyHex = '';
            if (!this._busy && typeof this._onDisconnected === 'function') {
                this._onDisconnected('disconnected');
            }
        }

        startAutoWatch(onConnected, onDisconnected) {
            if (!AmlogicWebUSBClient.isSupported()) return;
            this._onConnected = onConnected || this._onConnected;
            this._onDisconnected = onDisconnected || this._onDisconnected;
            if (this._watching) return;
            this._watching = true;

            navigator.usb.addEventListener('connect', this._boundUsbConnect);
            navigator.usb.addEventListener('disconnect', this._boundUsbDisconnect);

            this.tryAutoGrab();
            this._pollTimer = setInterval(() => {
                if (!this.isConnected() && !this._busy && !this._connecting) {
                    this.tryAutoGrab();
                }
            }, 80);
        }

        stopAutoWatch() {
            if (!this._watching) return;
            this._watching = false;
            if (AmlogicWebUSBClient.isSupported()) {
                navigator.usb.removeEventListener('connect', this._boundUsbConnect);
                navigator.usb.removeEventListener('disconnect', this._boundUsbDisconnect);
            }
            if (this._pollTimer) {
                clearInterval(this._pollTimer);
                this._pollTimer = null;
            }
        }

        startKeepAlive() {
            this.stopKeepAlive();
            this._keepAliveTimer = setInterval(async () => {
                if (!this.isConnected() || this._busy) return;
                try {
                    await this.identify();
                } catch (_) {
                    this.stopKeepAlive();
                    this.device = null;
                    this.chipIdentifyHex = '';
                    if (!this._busy && typeof this._onDisconnected === 'function') {
                        this._onDisconnected('timeout');
                    }
                }
            }, 800);
        }

        stopKeepAlive() {
            if (this._keepAliveTimer) {
                clearInterval(this._keepAliveTimer);
                this._keepAliveTimer = null;
            }
        }

        async connect() {
            if (!AmlogicWebUSBClient.isSupported()) {
                throw new Error('Browser tidak mendukung WebUSB. Gunakan Google Chrome atau Microsoft Edge terbaru.');
            }

            // 0. Already open and alive
            if (this.isConnected()) {
                try {
                    const ident = await this.identify();
                    this.chipIdentifyHex = ident.hex;
                    return {
                        productName: this.device.productName || 'Clova ON+ (Amlogic A113D)',
                        manufacturerName: this.device.manufacturerName || 'Amlogic',
                        vendorId: '0x' + this.device.vendorId.toString(16).toUpperCase().padStart(4, '0'),
                        productId: '0x' + this.device.productId.toString(16).toUpperCase().padStart(4, '0'),
                        identifyHex: ident.hex,
                        isUboot: ident.compactHex.startsWith('00070010')
                    };
                } catch (_) {
                    await this.disconnect().catch(() => {});
                }
            }

            // 1. Instant grab if already paired & plugged in right now
            const paired = await this._findPairedDevice();
            if (paired) {
                try {
                    return await this._openAndAttach(paired);
                } catch (_) {
                    // Fall through to requestDevice if stale handle
                }
            }

            this.log('[USB] Membuka izin perangkat Clova ON+ (1B8E:C003)...');
            let device;
            try {
                device = await navigator.usb.requestDevice({
                    filters: [{ vendorId: AML_VID, productId: AML_PID }]
                });
            } catch (err) {
                if (err && err.name === 'NotFoundError') {
                    const e = new Error('Perangkat tidak terdeteksi atau belum dipilih.');
                    e.code = 'NOT_DETECTED';
                    throw e;
                }
                throw err;
            }

            try {
                return await this._openAndAttach(device);
            } catch (err) {
                const detail = (err && (err.name || err.message))
                    ? ((err.name ? err.name + ': ' : '') + (err.message || ''))
                    : String(err);
                this.log('[USB-DETAIL] Error saat membuka 1B8E:C003 -> ' + detail);
                const e = new Error('Gagal membuka Clova ON+ (' + detail + ').');
                e.code = (err && err.code) || 'OPEN_FAILED';
                throw e;
            }
        }

        async identify() {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const res = await this.device.controlTransferIn({
                requestType: 'vendor',
                recipient: 'device',
                request: REQ_IDENTIFY_HOST,
                value: 0,
                index: 0
            }, 8);

            if (res.status !== 'ok' || !res.data) {
                throw new Error('Gagal membaca identitas BootROM (status: ' + res.status + ').');
            }

            const bytes = new Uint8Array(res.data.buffer, res.data.byteOffset, res.data.byteLength);
            const hex = Array.from(bytes).map(b => b.toString(16).toUpperCase().padStart(2, '0')).join(' ');
            const compactHex = Array.from(bytes).map(b => b.toString(16).toLowerCase().padStart(2, '0')).join('');
            return { bytes, hex, compactHex };
        }

        async writeMem(address, dataBytes) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const payload = dataBytes instanceof Uint8Array ? dataBytes : new Uint8Array(dataBytes);
            if (payload.byteLength > 64) {
                throw new Error('writeMem maksimum 64 byte.');
            }
            const res = await this.device.controlTransferOut({
                requestType: 'vendor',
                recipient: 'device',
                request: REQ_WRITE_MEM,
                value: (address >>> 16) & 0xFFFF,
                index: address & 0xFFFF
            }, payload);
            if (res.status !== 'ok') {
                throw new Error('Gagal writeMem @ 0x' + address.toString(16) + ' (status: ' + res.status + ').');
            }
        }

        async readMem(address, length) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const res = await this.device.controlTransferIn({
                requestType: 'vendor',
                recipient: 'device',
                request: REQ_READ_MEM,
                value: (address >>> 16) & 0xFFFF,
                index: address & 0xFFFF
            }, length);
            if (res.status !== 'ok' || !res.data) {
                throw new Error('Gagal readMem @ 0x' + address.toString(16) + ' (status: ' + res.status + ').');
            }
            return new Uint8Array(res.data.buffer, res.data.byteOffset, res.data.byteLength);
        }

        async writeLargeMem(address, dataBytes, onProgress) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const raw = dataBytes instanceof Uint8Array ? dataBytes : new Uint8Array(dataBytes);
            const origLen = raw.byteLength;
            const rem = origLen % BLOCK_LEN;
            const paddedLen = rem === 0 ? origLen : (origLen + (BLOCK_LEN - rem));

            let payload = raw;
            if (paddedLen !== origLen) {
                payload = new Uint8Array(paddedLen);
                payload.set(raw, 0);
            }

            let off = 0;
            while (off < paddedLen) {
                const chunkLen = Math.min(CHUNK_SIZE, paddedLen - off);
                const blocks = Math.floor(chunkLen / BLOCK_LEN);

                let attempt = 0;
                let chunkDone = false;
                while (!chunkDone && attempt < 2) {
                    attempt++;
                    try {
                        const hdr = new ArrayBuffer(16);
                        const view = new DataView(hdr);
                        view.setUint32(0, (address + off) >>> 0, true);
                        view.setUint32(4, chunkLen >>> 0, true);
                        view.setUint32(8, 0, true);
                        view.setUint32(12, 0, true);

                        const ctrl = await this.device.controlTransferOut({
                            requestType: 'vendor',
                            recipient: 'device',
                            request: REQ_WR_LARGE_MEM,
                            value: BLOCK_LEN,
                            index: blocks & 0xFFFF
                        }, hdr);
                        if (ctrl.status !== 'ok') {
                            throw new Error('Gagal WR_LARGE_MEM @ 0x' + ((address + off) >>> 0).toString(16));
                        }

                        let subOff = 0;
                        while (subOff < chunkLen) {
                            const subEnd = Math.min(subOff + BULK_SUB_SIZE, chunkLen);
                            const slice = payload.subarray(off + subOff, off + subEnd);
                            const out = await this.device.transferOut(this.epOut, slice);
                            if (out.status !== 'ok') {
                                throw new Error('Transfer USB Bulk terputus di byte ' + (off + subOff));
                            }
                            subOff = subEnd;
                            if (typeof onProgress === 'function' && (subOff % 32768 === 0 || subOff === chunkLen)) {
                                onProgress(Math.min(off + subOff, origLen), origLen);
                            }
                        }
                        chunkDone = true;
                    } catch (err) {
                        if (attempt >= 2) throw err;
                        await new Promise(r => setTimeout(r, 80));
                    }
                }
                off += chunkLen;
            }
            return origLen;
        }

        async bulkCmd(cmdStr, readStatus) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const enc = new TextEncoder().encode(cmdStr + '\0');
            const res = await this.device.controlTransferOut({
                requestType: 'vendor',
                recipient: 'device',
                request: REQ_BULKCMD,
                value: 0,
                index: 2
            }, enc);
            if (res.status !== 'ok') {
                throw new Error('Perintah U-Boot gagal: ' + cmdStr);
            }
            if (readStatus) {
                try {
                    const st = await this.device.transferIn(this.epIn, 512);
                    if (st && st.data) {
                        return new TextDecoder().decode(st.data).replace(/\0+$/, '');
                    }
                } catch (_) {
                    return '';
                }
            }
            return '';
        }

        async flashFullFactory(manifest, buffers, onProgress) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            this._busy = true;
            this.stopKeepAlive();
            try {
                const layout = manifest.ram_layout || {};
                const order = [
                    { key: 'dtb', label: 'Device Tree (DTB)' },
                    { key: 'kernel', label: 'Linux Kernel' },
                    { key: 'initrd', label: 'Auto-Flasher Initrd' },
                    { key: 'rootfs', label: 'Sistem Xiaozhi v1.2.3' }
                ];

                let totalBytes = 0;
                for (const item of order) {
                    if (!buffers[item.key]) {
                        throw new Error('Komponen ' + item.key + ' belum dimuat di RAM browser.');
                    }
                    totalBytes += buffers[item.key].byteLength;
                }

                let baseSent = 0;
                for (const item of order) {
                    const partMeta = manifest.parts[item.key];
                    const buf = buffers[item.key];
                    const addr = partMeta.addr >>> 0;
                    this.log('[USB] Mengirim ' + item.label + ' (' + (buf.byteLength / 1048576).toFixed(2) + ' MB) -> 0x' + addr.toString(16) + '...');

                    await this.writeLargeMem(addr, buf, function (partSent) {
                        if (typeof onProgress === 'function') {
                            onProgress({
                                phase: 'usb_upload',
                                sentBytes: baseSent + partSent,
                                totalBytes: totalBytes,
                                partKey: item.key,
                                stageLabel: 'Mengirim ' + item.label
                            });
                        }
                    });
                    baseSent += buf.byteLength;
                }

                const trampAddr = (layout.trampoline_addr || 0x01040400) >>> 0;
                const dtbAddr = (layout.dtb_addr || 0x03800000) >>> 0;
                const krnAddr = (layout.kernel_addr || 0x01200000) >>> 0;
                const tramp = buildArm64Trampoline(dtbAddr, krnAddr);

                if (typeof onProgress === 'function') {
                    onProgress({
                        phase: 'boot_jump',
                        sentBytes: totalBytes,
                        totalBytes: totalBytes,
                        partKey: 'trampoline',
                        stageLabel: 'Verifikasi & Menjalankan Auto-Flasher'
                    });
                }

                await this.writeMem(trampAddr, tramp);
                const verify = await this.readMem(trampAddr, tramp.byteLength);
                for (let i = 0; i < tramp.byteLength; i++) {
                    if (verify[i] !== tramp[i]) {
                        throw new Error('Verifikasi trampoline RAM gagal di byte ' + i + '. Cabut-colok USB lalu ulangi.');
                    }
                }
                this.log('[USB] Trampoline terverifikasi @ 0x' + trampAddr.toString(16) + '. Memulai boot auto-flasher...');

                const bootCmd = 'dcache off; icache off; go 0x' + trampAddr.toString(16).padStart(8, '0');
                try {
                    await this.bulkCmd(bootCmd, false);
                } catch (_) {
                    // Expected: USB resets immediately upon jumping to Linux kernel
                }
                this.log('[FLASH] Linux Auto-Flasher berjalan di Clova ON+ — menulis NAND & reboot otomatis...');
                return { totalBytes: totalBytes };
            } finally {
                this._busy = false;
            }
        }

        async disconnect() {
            this.stopKeepAlive();
            if (this.device) {
                try {
                    if (this.device.opened) {
                        try { await this.device.releaseInterface(this.interfaceNumber); } catch (_) {}
                        await this.device.close();
                    }
                } finally {
                    this.device = null;
                    this.chipIdentifyHex = '';
                }
            }
        }
    }

    global.AmlogicWebUSBClient = AmlogicWebUSBClient;
})(window);

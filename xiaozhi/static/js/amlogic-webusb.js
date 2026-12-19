/**
 * Amlogic WebUSB Full-Factory Client for LINE / Naver Clova ON+ (Amlogic A113D / AXG)
 * Implements Amlogic U-Boot WorldCup USB protocol (VID 0x1B8E, PID 0xC003) via WebUSB API
 * for 100% browser-based single-stage NAND auto-flashing (DTB + Kernel + Initrd + Rootfs).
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

    const BLOCK_LEN = 4096;
    const CHUNK_BLOCKS = 256; // 1 MiB per WR_LARGE_MEM command
    const CHUNK_SIZE = CHUNK_BLOCKS * BLOCK_LEN;
    const BULK_SUB_SIZE = 65536; // 64 KiB per USB Bulk OUT transfer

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
        }

        static isSupported() {
            return typeof navigator !== 'undefined' && !!navigator.usb;
        }

        isConnected() {
            return !!(this.device && this.device.opened);
        }

        async connect() {
            if (!AmlogicWebUSBClient.isSupported()) {
                throw new Error('Browser tidak mendukung WebUSB. Gunakan Google Chrome atau Microsoft Edge terbaru.');
            }

            this.log('[USB] Menunggu pilihan perangkat Clova ON+ (1B8E:C003)...');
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
                await device.open();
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
            } catch (err) {
                const msg = (err && err.message) ? err.message : String(err);
                if (
                    (err && (err.name === 'SecurityError' || err.name === 'NetworkError')) ||
                    /access denied|unable to claim interface|permission/i.test(msg)
                ) {
                    const e = new Error(
                        'Windows memblokir akses WebUSB ke 1B8E:C003. Pasang driver WinUSB 1x via Zadig (GX-CHIP / WorldCup Device -> WinUSB), lalu cabut-colok ulang USB.'
                    );
                    e.code = 'DRIVER_BLOCKED';
                    throw e;
                }
                throw err;
            }

            this.device = device;
            const ident = await this.identify();
            this.chipIdentifyHex = ident.hex;
            const isUboot = ident.compactHex.startsWith('00070010');
            this.log('[USB] Terdeteksi: ' + (device.productName || 'Clova ON+') + ' (1B8E:C003) • ID: ' + ident.hex);

            return {
                productName: device.productName || 'Clova ON+ (Amlogic A113D)',
                manufacturerName: device.manufacturerName || 'Amlogic',
                vendorId: '0x' + device.vendorId.toString(16).toUpperCase().padStart(4, '0'),
                productId: '0x' + device.productId.toString(16).toUpperCase().padStart(4, '0'),
                identifyHex: ident.hex,
                isUboot: isUboot
            };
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
                        throw new Error('Transfer USB Bulk terputus di byte ' + (off + subOff) + ' (status: ' + out.status + ').');
                    }
                    subOff = subEnd;
                    if (typeof onProgress === 'function') {
                        onProgress(Math.min(off + subOff, origLen), origLen);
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

        /**
         * Single-stage Full Factory Flash over WebUSB:
         * 1. Upload DTB, Kernel, Initrd Auto-Flasher, and Rootfs v1.2.3 to Clova RAM.
         * 2. Write & verify 36-byte ARM64 trampoline at trampoline_addr.
         * 3. Jump via U-Boot bulkcmd -> Linux auto-flashes MTD1 NAND & reboots into Xiaozhi!
         */
        async flashFullFactory(manifest, buffers, onProgress) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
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

            // Write and verify ARM64 trampoline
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

            // Boot Linux auto-flasher (USB disconnects immediately as Linux takes over)
            const bootCmd = 'dcache off; icache off; go 0x' + trampAddr.toString(16).padStart(8, '0');
            try {
                await this.bulkCmd(bootCmd, false);
            } catch (_) {
                // Expected if USB resets immediately upon jumping to kernel
            }
            this.log('[FLASH] Linux Auto-Flasher berjalan di Clova ON+ — menulis NAND & reboot otomatis...');
            return { totalBytes: totalBytes };
        }

        async disconnect() {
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

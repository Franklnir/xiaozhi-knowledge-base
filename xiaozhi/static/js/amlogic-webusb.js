/**
 * Amlogic WebUSB BootROM Client for LINE / Naver Clova ON+ (Amlogic A113D / AXG)
 * Implements Amlogic WorldCup USB protocol (VID 0x1B8E, PID 0xC003) via WebUSB API.
 */
(function (global) {
    'use strict';

    const AML_VID = 0x1b8e;
    const AML_PID = 0xc003;

    const REQ_WRITE_MEM = 0x01;
    const REQ_READ_MEM = 0x02;
    const REQ_RUN_IN_ADDR = 0x05;
    const REQ_WRITE_LARGE_MEM = 0x11;
    const REQ_IDENTIFY_HOST = 0x20;
    const REQ_TPL_CMD = 0x30;

    const CHUNK_SIZE = 4096;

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
                throw new Error('Browser tidak mendukung WebUSB API. Gunakan Google Chrome atau Microsoft Edge terbaru.');
            }

            this.log('[CLOVA-USB] Meminta izin perangkat USB Amlogic BootROM (VID 1B8E : PID C003)...');
            let device;
            try {
                device = await navigator.usb.requestDevice({
                    filters: [{ vendorId: AML_VID, productId: AML_PID }]
                });
            } catch (err) {
                if (err && err.name === 'NotFoundError') {
                    throw new Error('Tidak ada perangkat Clova ON+ (1B8E:C003) yang dipilih. Pastikan kabel USB-A tercolok sambil menahan tombol Mic Mute.');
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

                // Discover Bulk IN & OUT endpoints dynamically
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
                    throw new Error(
                        'Windows memblokir akses WebUSB ke 1B8E:C003. Pasang driver WinUSB 1x via Zadig (pilih GX-CHIP / WorldCup Device -> WinUSB), lalu cabut-colok ulang kabel USB.'
                    );
                }
                throw err;
            }

            this.device = device;
            this.log('[CLOVA-USB] Terhubung ke ' + (device.productName || 'Amlogic WorldCup Device') + ' (EP IN=' + this.epIn + ', OUT=' + this.epOut + ').');

            const ident = await this.identify();
            this.chipIdentifyHex = ident.hex;
            this.log('[CLOVA-USB] Identifikasi BootROM sukses: ' + ident.hex);
            return {
                productName: device.productName || 'Clova ON+ (Amlogic A113D)',
                manufacturerName: device.manufacturerName || 'Amlogic',
                vendorId: '0x' + device.vendorId.toString(16).toUpperCase().padStart(4, '0'),
                productId: '0x' + device.productId.toString(16).toUpperCase().padStart(4, '0'),
                identifyHex: ident.hex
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
                throw new Error('Gagal membaca identitas BootROM Amlogic (status: ' + res.status + ').');
            }

            const bytes = new Uint8Array(res.data.buffer, res.data.byteOffset, res.data.byteLength);
            const hex = Array.from(bytes).map(b => b.toString(16).toUpperCase().padStart(2, '0')).join(' ');
            return { bytes, hex };
        }

        async writeLargeMem(address, dataBytes, onProgress) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const payload = dataBytes instanceof Uint8Array ? dataBytes : new Uint8Array(dataBytes);
            const totalLen = payload.byteLength;
            const totalBlocks = Math.ceil(totalLen / CHUNK_SIZE);

            // Prepare 16-byte Amlogic large-memory transfer descriptor
            const header = new DataView(new ArrayBuffer(16));
            header.setUint32(0, address >>> 0, true);
            header.setUint32(4, totalLen >>> 0, true);
            header.setUint32(8, 0, true);
            header.setUint32(12, 0, true);

            const ctrl = await this.device.controlTransferOut({
                requestType: 'vendor',
                recipient: 'device',
                request: REQ_WRITE_LARGE_MEM,
                value: CHUNK_SIZE,
                index: totalBlocks & 0xffff
            }, header.buffer);

            if (ctrl.status !== 'ok') {
                throw new Error('Gagal memulai transfer memori Amlogic (status: ' + ctrl.status + ').');
            }

            let sent = 0;
            while (sent < totalLen) {
                const end = Math.min(sent + CHUNK_SIZE, totalLen);
                const chunk = payload.subarray(sent, end);
                const out = await this.device.transferOut(this.epOut, chunk);
                if (out.status !== 'ok') {
                    throw new Error('Transfer USB Bulk terputus di byte ' + sent + ' (status: ' + out.status + ').');
                }
                sent = end;
                if (typeof onProgress === 'function') {
                    onProgress(sent, totalLen);
                }
            }
            return sent;
        }

        async runInAddr(address) {
            if (!this.isConnected()) {
                throw new Error('Perangkat Clova ON+ belum terhubung.');
            }
            const buf = new DataView(new ArrayBuffer(4));
            buf.setUint32(0, address >>> 0, true);
            const res = await this.device.controlTransferOut({
                requestType: 'vendor',
                recipient: 'device',
                request: REQ_RUN_IN_ADDR,
                value: (address >>> 16) & 0xffff,
                index: address & 0xffff
            }, buf.buffer);
            if (res.status !== 'ok') {
                throw new Error('Gagal mengeksekusi alamat RAM 0x' + address.toString(16));
            }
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

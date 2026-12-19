"""Build self-contained single-stage WebUSB Flash-Only bundle for LINE/Naver Clova ON+."""

import gzip
import hashlib
import json
import shutil
import struct
from pathlib import Path

SRC_DIR = Path(r"C:\Users\frank\Downloads\Clova-Xiaozhi-v1.0-Windows-x64\Clova-Xiaozhi-v1.0-Windows-x64\firmware")
OUT_DIR = Path(__file__).resolve().parent.parent / "xiaozhi" / "protected_assets" / "firmware" / "clova_webusb"
ROOTFS_XZ = Path(__file__).resolve().parent.parent / "xiaozhi" / "protected_assets" / "firmware" / "clova_rootfs_v123.tar.xz"

INITRD_START = 0x03900000
PAYLOAD_ADDR = 0x04C00000  # 76 MiB (strictly outside mem=76M, 52 MiB window up to 128 MiB)

AUTOFLASH_INIT = b"""#!/bin/busybox sh
export PATH=/bin:/sbin:/usr/bin:/usr/sbin

/bin/busybox --install -s /bin

mount -t proc proc /proc
mount -t sysfs sysfs /sys
mount -t devtmpfs devtmpfs /dev 2>/dev/null || true
mkdir -p /dev/pts /dev/shm /run /tmp /var/run /etc/dropbear /root /mnt/sys
mount -t devpts devpts /dev/pts

# Load NAND & UBIFS modules (6.12.32-current-meson64)
for mod in nand meson_nand ubi ubifs; do
    insmod /lib/modules/${mod}.ko 2>/dev/null || true
done

# Check reserved WebUSB RAM payload at 0x04C00000 (page 19456, outside mem=76M)
HDR=$(dd if=/dev/mem bs=4096 skip=19456 count=1 2>/dev/null | tr -d '\\0')
MAGIC=$(printf '%s\\n' "$HDR" | sed -n '1p')
PLEN=$(printf '%s\\n' "$HDR" | sed -n '2p')
PSHA=$(printf '%s\\n' "$HDR" | sed -n '3p')

if [ "$MAGIC" = "CLOVA_WEBUSB_V1" ] && [ -n "$PLEN" ] && [ -n "$PSHA" ]; then
    echo "[CLOVA-AUTOFLASH] Payload terdeteksi: ${PLEN} bytes (SHA256=${PSHA})"
    BLOCKS=$(( (PLEN + 4095) / 4096 ))
    ACTUAL_SHA=$(dd if=/dev/mem bs=4096 skip=19457 count="$BLOCKS" 2>/dev/null | head -c "$PLEN" | sha256sum | awk '{print $1}')
    if [ "$ACTUAL_SHA" = "$PSHA" ]; then
        echo "[CLOVA-AUTOFLASH] Verifikasi SHA-256 COCOK! Memasang partisi mtd1 (system)..."
        sleep 1
        ubiattach -m 1 || true
        sleep 1
        if mount -t ubifs /dev/ubi0_0 /mnt/sys; then
            echo "[CLOVA-AUTOFLASH] Membersihkan rootfs lama di /mnt/sys (mtd0/mtd2 tidak disentuh)..."
            rm -rf /mnt/sys/*
            echo "[CLOVA-AUTOFLASH] Mengekstrak Clova Xiaozhi Rust v1.2.3 ke NAND..."
            if dd if=/dev/mem bs=4096 skip=19457 count="$BLOCKS" 2>/dev/null | head -c "$PLEN" | xzcat | tar -xf - -C /mnt/sys; then
                mkdir -p /mnt/sys/etc/xiaozhi /mnt/sys/tmp /mnt/sys/proc /mnt/sys/sys /mnt/sys/dev /mnt/sys/run /mnt/sys/bkupgrade
                sync
                umount /mnt/sys
                ubidetach -m 1 || true
                echo "[CLOVA-AUTOFLASH] FLASH SELESAI 100%! Rebooting Clova ON+..."
                sleep 1
                reboot -f
            else
                echo "[CLOVA-AUTOFLASH] ERROR: Ekstraksi tar.xz gagal!"
                sync
                umount /mnt/sys 2>/dev/null || true
            fi
        else
            echo "[CLOVA-AUTOFLASH] ERROR: Gagal mount /dev/ubi0_0!"
        fi
    else
        echo "[CLOVA-AUTOFLASH] ERROR: SHA-256 mismatch! expected=${PSHA} actual=${ACTUAL_SHA}"
    fi
fi

# Fallback: RNDIS USB Ethernet + Dropbear SSH recovery
mount -t configfs none /sys/kernel/config 2>/dev/null || true
for mod in libcomposite u_ether usb_f_rndis; do
    insmod /lib/modules/${mod}.ko 2>/dev/null || true
done
sleep 1
mount -t configfs none /sys/kernel/config 2>/dev/null || true
G=/sys/kernel/config/usb_gadget/clova
mkdir -p "$G"
echo 0x1d6b > "$G/idVendor"
echo 0x0104 > "$G/idProduct"
echo 0x0100 > "$G/bcdDevice"
echo 0x0200 > "$G/bcdUSB"
echo 0xEF > "$G/bDeviceClass"
echo 0x02 > "$G/bDeviceSubClass"
echo 0x01 > "$G/bDeviceProtocol"
mkdir -p "$G/strings/0x409"
echo "CLOVA-INSTALLER-01" > "$G/strings/0x409/serialnumber"
echo "Clova Xiaozhi Edition" > "$G/strings/0x409/manufacturer"
echo "Clova USB Recovery" > "$G/strings/0x409/product"
echo 1 > "$G/os_desc/use"
echo 0xcd > "$G/os_desc/b_vendor_code"
echo "MSFT100" > "$G/os_desc/qw_sign"
mkdir -p "$G/configs/c.1/strings/0x409"
echo "RNDIS Network" > "$G/configs/c.1/strings/0x409/configuration"
echo 250 > "$G/configs/c.1/MaxPower"
mkdir -p "$G/functions/rndis.usb0"
echo "02:43:4c:56:00:01" > "$G/functions/rndis.usb0/dev_addr"
echo "02:43:4c:56:00:02" > "$G/functions/rndis.usb0/host_addr"
echo "RNDIS" > "$G/functions/rndis.usb0/os_desc/interface.rndis/compatible_id"
echo "5162001" > "$G/functions/rndis.usb0/os_desc/interface.rndis/sub_compatible_id"
ln -s "$G/functions/rndis.usb0" "$G/configs/c.1/"
ln -s "$G/configs/c.1" "$G/os_desc/"
for i in $(seq 1 20); do
    UDC=$(ls /sys/class/udc 2>/dev/null | head -n 1)
    if [ -n "$UDC" ]; then
        echo "$UDC" > "$G/UDC"
        break
    fi
    sleep 1
done
ip link set lo up
ip addr add 127.0.0.1/8 dev lo 2>/dev/null || true
for i in $(seq 1 15); do
    if ip link show usb0 >/dev/null 2>&1; then
        ip addr add 192.168.77.1/30 dev usb0
        ip link set usb0 up
        break
    fi
    sleep 1
done
dropbearkey -t ed25519 -f /etc/dropbear/dropbear_ed25519_host_key >/dev/null 2>&1 || true
dropbear -R -B -E -p 22
while true; do
    sleep 60
done
"""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_initrd() -> Path:
    with gzip.open(SRC_DIR / "initrd-clova-installer.cpio.gz", "rb") as gz:
        raw_cpio = gz.read()
    out_chunks = []
    pos = 0
    replaced = False
    while pos < len(raw_cpio):
        if raw_cpio[pos : pos + 6] != b"070701":
            raise RuntimeError(f"Bad cpio magic at {pos}")
        hdr = raw_cpio[pos : pos + 110]
        ns = int(hdr[94:102], 16)
        fs = int(hdr[54:62], 16)
        name_bytes = raw_cpio[pos + 110 : pos + 110 + ns]
        name = name_bytes[:-1].decode("utf-8", "replace")
        ds = (pos + 110 + ns + 3) & ~3
        next_pos = (ds + fs + 3) & ~3
        if name == "init":
            new_fs = len(AUTOFLASH_INIT)
            new_hdr = hdr[:54] + f"{new_fs:08X}".encode("ascii") + hdr[62:]
            entry = new_hdr + name_bytes
            entry += b"\x00" * ((-len(entry)) % 4)
            entry += AUTOFLASH_INIT
            entry += b"\x00" * ((-len(entry)) % 4)
            out_chunks.append(entry)
            replaced = True
        else:
            out_chunks.append(raw_cpio[pos:next_pos])
        pos = next_pos
        if name == "TRAILER!!!":
            break
    if not replaced:
        raise RuntimeError("init not found in cpio!")
    out_path = OUT_DIR / "initrd-clova-autoflash.cpio.gz"
    with gzip.open(out_path, "wb", compresslevel=9) as f:
        f.write(b"".join(out_chunks))
    return out_path


def build_dtb(initrd_size: int) -> Path:
    dtb = (SRC_DIR / "clova-128m-final.dtb").read_bytes()
    magic, _totalsize, off_struct, off_strings, off_rsvmap, version, last_comp, boot_cpuid, size_strings, size_struct = struct.unpack(
        ">10I", dtb[:40]
    )
    assert magic == 0xD00DFEED
    strings = dtb[off_strings : off_strings + size_strings]
    struct_blk = dtb[off_struct : off_struct + size_struct]

    def get_str(off: int) -> str:
        end = strings.index(b"\x00", off)
        return strings[off:end].decode("ascii")

    initrd_end = INITRD_START + initrd_size
    new_bootargs = b"console=ttyAML0,115200n8 rdinit=/init nokaslr mem=76M\x00"

    new_struct = bytearray()
    p = 0
    in_chosen = False
    depth = 0
    chosen_depth = -1
    patched = set()

    while p < len(struct_blk):
        tok = struct.unpack(">I", struct_blk[p : p + 4])[0]
        p += 4
        if tok == 1:  # FDT_BEGIN_NODE
            depth += 1
            end = struct_blk.index(b"\x00", p)
            nname = struct_blk[p:end].decode("ascii", "replace")
            if nname == "chosen":
                in_chosen = True
                chosen_depth = depth
            raw_end = (end + 1 + 3) & ~3
            new_struct.extend(struct.pack(">I", tok))
            new_struct.extend(struct_blk[p:raw_end])
            p = raw_end
        elif tok == 2:  # FDT_END_NODE
            if in_chosen and depth == chosen_depth:
                in_chosen = False
            depth -= 1
            new_struct.extend(struct.pack(">I", tok))
        elif tok == 3:  # FDT_PROP
            plen, nameoff = struct.unpack(">II", struct_blk[p : p + 8])
            p += 8
            pdata = struct_blk[p : p + plen]
            p += (plen + 3) & ~3
            pname = get_str(nameoff)
            if in_chosen and pname == "bootargs":
                pdata = new_bootargs
                patched.add("bootargs")
            elif in_chosen and pname == "linux,initrd-start":
                pdata = struct.pack(">I", INITRD_START) if plen == 4 else struct.pack(">Q", INITRD_START)
                patched.add("linux,initrd-start")
            elif in_chosen and pname == "linux,initrd-end":
                pdata = struct.pack(">I", initrd_end) if plen == 4 else struct.pack(">Q", initrd_end)
                patched.add("linux,initrd-end")
            new_struct.extend(struct.pack(">III", tok, len(pdata), nameoff))
            new_struct.extend(pdata)
            new_struct.extend(b"\x00" * ((-len(pdata)) % 4))
        elif tok == 4:
            new_struct.extend(struct.pack(">I", tok))
        elif tok == 9:
            new_struct.extend(struct.pack(">I", tok))
            break
        else:
            raise RuntimeError(f"Unknown FDT token {tok} at {p - 4}")

    rsv_blk = dtb[off_rsvmap:off_struct]
    new_off_struct = off_rsvmap + len(rsv_blk)
    new_off_strings = new_off_struct + len(new_struct)
    new_totalsize = new_off_strings + len(strings)
    new_hdr = struct.pack(
        ">10I",
        magic,
        new_totalsize,
        new_off_struct,
        new_off_strings,
        off_rsvmap,
        version,
        last_comp,
        boot_cpuid,
        len(strings),
        len(new_struct),
    )
    out_path = OUT_DIR / "clova-128m-webusb.dtb"
    out_path.write_bytes(new_hdr + dtb[40:off_rsvmap] + rsv_blk + new_struct + strings)
    print(f"DTB patched={sorted(patched)} initrd_end={hex(initrd_end)} size={new_totalsize:,}")
    return out_path


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    kernel_out = OUT_DIR / "vmlinuz-6.12.32-current-meson64"
    shutil.copy2(SRC_DIR / "vmlinuz-6.12.32-current-meson64", kernel_out)
    initrd_out = build_initrd()
    dtb_out = build_dtb(initrd_out.stat().st_size)

    payload_out = OUT_DIR / "clova-rootfs-v123.bin"
    if ROOTFS_XZ.exists():
        xz_bytes = ROOTFS_XZ.read_bytes()
        xz_sha = hashlib.sha256(xz_bytes).hexdigest()
        max_window = 52 * 1024 * 1024 - 4096
        if len(xz_bytes) > max_window:
            raise RuntimeError(f"rootfs.tar.xz terlalu besar ({len(xz_bytes):,} > {max_window:,})")
        hdr = f"CLOVA_WEBUSB_V1\n{len(xz_bytes)}\n{xz_sha}\n".encode("ascii")
        hdr_page = hdr + b"\x00" * (4096 - len(hdr))
        payload_out.write_bytes(hdr_page + xz_bytes)
        print(f"Payload built -> {payload_out.stat().st_size:,} bytes (xz={len(xz_bytes):,}, sha={xz_sha[:12]})")

    manifest = {
        "version": "v1.2.3-webusb",
        "ram_layout": {
            "trampoline_addr": 0x01040400,
            "kernel_addr": 0x01200000,
            "dtb_addr": 0x03800000,
            "initrd_addr": INITRD_START,
            "payload_addr": PAYLOAD_ADDR,
        },
        "parts": {
            "dtb": {
                "filename": dtb_out.name,
                "addr": 0x03800000,
                "size_bytes": dtb_out.stat().st_size,
                "sha256": sha256_file(dtb_out),
            },
            "kernel": {
                "filename": kernel_out.name,
                "addr": 0x01200000,
                "size_bytes": kernel_out.stat().st_size,
                "sha256": sha256_file(kernel_out),
            },
            "initrd": {
                "filename": initrd_out.name,
                "addr": INITRD_START,
                "size_bytes": initrd_out.stat().st_size,
                "sha256": sha256_file(initrd_out),
            },
        },
    }
    if payload_out.exists():
        manifest["parts"]["rootfs"] = {
            "filename": payload_out.name,
            "addr": PAYLOAD_ADDR,
            "size_bytes": payload_out.stat().st_size,
            "sha256": sha256_file(payload_out),
        }
    manifest["total_bytes"] = sum(p["size_bytes"] for p in manifest["parts"].values())
    (OUT_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Manifest saved -> total_bytes={manifest['total_bytes']:,} ({manifest['total_bytes']/1024/1024:.2f} MiB)")


if __name__ == "__main__":
    main()

package main

import (
	"crypto/sha256"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"strings"
)

const (
	HelperName    = "clova-usb-helper"
	HelperVersion = "1.0.0"
	ListenAddr    = "127.0.0.1:17890"

	// Strict scope: ONLY Clova ON+ (Amlogic A113D / AXG)
	AllowedPresetID = "clova_on_plus"
	ClovaUSBVID     = 0x1B8E
	ClovaUSBPID     = 0xC003
	ClovaIdentifyPF = "00070010"

	// Amlogic U-Boot WorldCup vendor requests
	ReqWriteMem     = 0x01
	ReqReadMem      = 0x02
	ReqWrLargeMem   = 0x11
	ReqIdentifyHost = 0x20
	ReqBulkCmd      = 0x34

	// Proven Clova ON+ U-Boot transfer geometry (matches ClovaXiaozhiInstaller.exe)
	BlockLen    = 4096
	ChunkBlocks = 64 // 256 KiB per WR_LARGE_MEM
	ChunkSize   = ChunkBlocks * BlockLen
	BulkSubSize = 4096

	// Safe DDR RAM range for Clova ON+ (Amlogic AXG 128 MiB)
	ClovaDDRMin = uint32(0x01000000)
	ClovaDDRMax = uint32(0x07FFFFFF)

	// Per-part hard size caps
	MaxTotalBundleBytes = 160 * 1024 * 1024
)

var RequiredPartsOrder = []struct {
	Key   string
	Label string
	Max   int
}{
	{Key: "dtb", Label: "Device Tree (DTB)", Max: 2 * 1024 * 1024},
	{Key: "kernel", Label: "Linux Kernel", Max: 64 * 1024 * 1024},
	{Key: "initrd", Label: "Auto-Flasher Initrd", Max: 24 * 1024 * 1024},
	{Key: "rootfs", Label: "Sistem Xiaozhi", Max: 128 * 1024 * 1024},
}

func partSpec(key string) (string, int, bool) {
	for _, s := range RequiredPartsOrder {
		if s.Key == key {
			return s.Label, s.Max, true
		}
	}
	return "", 0, false
}

// ClovaManifest mirrors /api/v1/flasher/clova/bundle/manifest strictly for clova_on_plus.
type ClovaManifest struct {
	Version    string                     `json:"version"`
	TotalBytes int64                      `json:"total_bytes"`
	RAMLayout  ClovaRAMLayout             `json:"ram_layout"`
	Parts      map[string]ClovaPartRecord `json:"parts"`
}

type ClovaRAMLayout struct {
	TrampolineAddr uint32 `json:"trampoline_addr"`
	KernelAddr     uint32 `json:"kernel_addr"`
	DTBAddr        uint32 `json:"dtb_addr"`
	InitrdAddr     uint32 `json:"initrd_addr"`
	PayloadAddr    uint32 `json:"payload_addr"`
}

type ClovaPartRecord struct {
	Filename  string `json:"filename"`
	Addr      uint32 `json:"addr"`
	SizeBytes int64  `json:"size_bytes"`
	SHA256    string `json:"sha256"`
}

func validateDDRAddr(name string, addr uint32, size uint64) error {
	if addr < ClovaDDRMin || addr > ClovaDDRMax {
		return fmt.Errorf("alamat RAM %s (0x%08x) di luar rentang DDR Clova ON+", name, addr)
	}
	if size == 0 {
		return fmt.Errorf("ukuran %s tidak boleh nol", name)
	}
	end := uint64(addr) + size
	if end > uint64(ClovaDDRMax)+1 {
		return fmt.Errorf("rentang RAM %s (0x%08x + %d B) melewati batas DDR 128 MiB Clova ON+", name, addr, size)
	}
	return nil
}

func ValidateClovaManifest(m *ClovaManifest) error {
	if m == nil {
		return errors.New("manifest kosong")
	}
	if len(m.Parts) != len(RequiredPartsOrder) {
		return fmt.Errorf("manifest harus berisi tepat %d komponen Clova (dtb, kernel, initrd, rootfs)", len(RequiredPartsOrder))
	}
	if err := validateDDRAddr("trampoline_addr", m.RAMLayout.TrampolineAddr, 36); err != nil {
		return err
	}
	if err := validateDDRAddr("dtb_addr", m.RAMLayout.DTBAddr, 1); err != nil {
		return err
	}
	if err := validateDDRAddr("kernel_addr", m.RAMLayout.KernelAddr, 1); err != nil {
		return err
	}
	if m.RAMLayout.TrampolineAddr%4 != 0 || m.RAMLayout.DTBAddr%4096 != 0 || m.RAMLayout.KernelAddr%4096 != 0 {
		return errors.New("alignment alamat RAM Clova tidak valid")
	}

	var sum int64
	for _, spec := range RequiredPartsOrder {
		rec, ok := m.Parts[spec.Key]
		if !ok {
			return fmt.Errorf("komponen '%s' hilang dari manifest", spec.Key)
		}
		if rec.SizeBytes <= 0 || rec.SizeBytes > int64(spec.Max) {
			return fmt.Errorf("ukuran '%s' (%d B) di luar batas aman", spec.Key, rec.SizeBytes)
		}
		cleanSha := strings.ToLower(strings.TrimSpace(rec.SHA256))
		if len(cleanSha) != 64 {
			return fmt.Errorf("SHA-256 '%s' wajib 64 karakter hex", spec.Key)
		}
		if _, err := hex.DecodeString(cleanSha); err != nil {
			return fmt.Errorf("SHA-256 '%s' tidak valid: %w", spec.Key, err)
		}
		if err := validateDDRAddr(spec.Key, rec.Addr, uint64(rec.SizeBytes)); err != nil {
			return err
		}
		sum += rec.SizeBytes
	}

	if sum > MaxTotalBundleBytes {
		return fmt.Errorf("total ukuran paket (%d B) melewati batas 160 MiB", sum)
	}
	if m.TotalBytes > 0 && m.TotalBytes != sum {
		return fmt.Errorf("total_bytes manifest (%d) tidak cocok dengan jumlah part (%d)", m.TotalBytes, sum)
	}
	m.TotalBytes = sum
	return nil
}

func ValidatePartBytes(partKey string, rec ClovaPartRecord, data []byte) error {
	if int64(len(data)) != rec.SizeBytes {
		return fmt.Errorf("ukuran '%s' tidak cocok (got=%d, expected=%d)", partKey, len(data), rec.SizeBytes)
	}
	sum := sha256.Sum256(data)
	gotHex := hex.EncodeToString(sum[:])
	expHex := strings.ToLower(strings.TrimSpace(rec.SHA256))
	if gotHex != expHex {
		return fmt.Errorf("SHA-256 '%s' tidak cocok (got=%s..., expected=%s...)", partKey, gotHex[:12], expHex[:12])
	}
	switch partKey {
	case "dtb":
		if len(data) < 4 || data[0] != 0xD0 || data[1] != 0x0D || data[2] != 0xFE || data[3] != 0xED {
			return errors.New("magic DTB Clova tidak valid (bukan FDT 0xD00DFEED)")
		}
	case "initrd":
		if len(data) < 2 || data[0] != 0x1F || data[1] != 0x8B {
			return errors.New("magic initrd Clova tidak valid (bukan gzip 0x1F8B)")
		}
	}
	return nil
}

func movzLsl16(reg uint32, imm16 uint32) uint32 {
	return 0xD2A00000 | ((imm16 & 0xFFFF) << 5) | (reg & 0x1F)
}

func BuildArm64Trampoline(dtbAddr, kernelAddr uint32) []byte {
	dtbHi := (dtbAddr >> 16) & 0xFFFF
	krnHi := (kernelAddr >> 16) & 0xFFFF
	insns := []uint32{
		0xD5034FDF,             // msr daifset, #0xf
		movzLsl16(0, dtbHi),    // movz x0, #dtbHi, lsl #16
		0xAA1F03E1,             // mov x1, xzr
		0xAA1F03E2,             // mov x2, xzr
		0xAA1F03E3,             // mov x3, xzr
		movzLsl16(4, krnHi),    // movz x4, #krnHi, lsl #16
		0xD5033F9F,             // dsb sy
		0xD5033FDF,             // isb
		0xD61F0080,             // br x4
	}
	out := make([]byte, len(insns)*4)
	for i, insn := range insns {
		binary.LittleEndian.PutUint32(out[i*4:], insn)
	}
	return out
}

func ZeroBytes(b []byte) {
	for i := range b {
		b[i] = 0
	}
}

func FormatBytesHexSpaced(b []byte) string {
	parts := make([]string, len(b))
	for i, v := range b {
		parts[i] = fmt.Sprintf("%02X", v)
	}
	return strings.Join(parts, " ")
}

func FormatBytesHexCompact(b []byte) string {
	return strings.ToLower(hex.EncodeToString(b))
}

type FlashProgressEvent struct {
	Phase      string
	SentBytes  int64
	TotalBytes int64
	PartKey    string
	StageLabel string
}

type USBStatusSnapshot struct {
	State       string `json:"usb_state"`
	Service     string `json:"driver_service,omitempty"`
	IdentifyHex string `json:"identify_hex,omitempty"`
	Hint        string `json:"driver_hint,omitempty"`
}

// ClovaTransport abstracts USB access so unit tests can mock the device without hardware.
type ClovaTransport interface {
	Probe() USBStatusSnapshot
	OpenAndIdentify() (identifyHex string, err error)
	FlashFullFactory(manifest *ClovaManifest, parts map[string][]byte, logFn func(string), progFn func(FlashProgressEvent)) error
	Close()
}

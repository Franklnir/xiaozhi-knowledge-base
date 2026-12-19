//go:build windows

package main

import (
	"bytes"
	"encoding/binary"
	"errors"
	"fmt"
	"strings"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

const (
	digcfPresent         = 0x00000002
	digcfDeviceInterface = 0x00000010
	spdrpService         = 0x00000004

	genericRead          = 0x80000000
	genericWrite         = 0x40000000
	fileShareRead        = 0x00000001
	fileShareWrite       = 0x00000002
	openExisting         = 3
	fileAttributeNormal  = 0x00000080
	fileFlagOverlapped   = 0x40000000
	invalidHandleValue   = ^uintptr(0)
	errIOPending         = syscall.Errno(997) // ERROR_IO_PENDING
	waitObject0          = 0x00000000
	waitTimeout          = 0x00000102

	pipeTransferTimeout = 0x03
	usbDescTypeDevice   = 0x01
	diRegDev            = 0x00000001
	keyRead             = 0x20019

	// Strict USB ID match: ONLY Amlogic Clova ON+ U-Boot (1B8E:C003)
	clovaIDToken = "vid_1b8e&pid_c003"
)

type winGUID struct {
	Data1 uint32
	Data2 uint16
	Data3 uint16
	Data4 [8]byte
}

var (
	guidDevInterfaceUSBDevice = winGUID{
		Data1: 0xA5DCBF10,
		Data2: 0x6530,
		Data3: 0x11D2,
		Data4: [8]byte{0x90, 0x1F, 0x00, 0xC0, 0x4F, 0xB9, 0x51, 0xED},
	}

	setupapiDLL                        = syscall.NewLazyDLL("setupapi.dll")
	procSetupDiGetClassDevsW           = setupapiDLL.NewProc("SetupDiGetClassDevsW")
	procSetupDiEnumDeviceInfo          = setupapiDLL.NewProc("SetupDiEnumDeviceInfo")
	procSetupDiGetDeviceInstanceIdW    = setupapiDLL.NewProc("SetupDiGetDeviceInstanceIdW")
	procSetupDiGetDeviceRegistryPropW  = setupapiDLL.NewProc("SetupDiGetDeviceRegistryPropertyW")
	procSetupDiEnumDeviceInterfaces    = setupapiDLL.NewProc("SetupDiEnumDeviceInterfaces")
	procSetupDiGetDeviceInterfaceDetW  = setupapiDLL.NewProc("SetupDiGetDeviceInterfaceDetailW")
	procSetupDiOpenDevRegKey           = setupapiDLL.NewProc("SetupDiOpenDevRegKey")
	procSetupDiDestroyDeviceInfoList   = setupapiDLL.NewProc("SetupDiDestroyDeviceInfoList")

	advapi32DLL          = syscall.NewLazyDLL("advapi32.dll")
	procRegQueryValueExW = advapi32DLL.NewProc("RegQueryValueExW")
	procRegCloseKey      = advapi32DLL.NewProc("RegCloseKey")

	kernel32DLL             = syscall.NewLazyDLL("kernel32.dll")
	procCreateFileW         = kernel32DLL.NewProc("CreateFileW")
	procCloseHandle         = kernel32DLL.NewProc("CloseHandle")
	procCreateEventW        = kernel32DLL.NewProc("CreateEventW")
	procWaitForSingleObject = kernel32DLL.NewProc("WaitForSingleObject")

	winusbDLL                         = syscall.NewLazyDLL("winusb.dll")
	procWinUsbInitialize              = winusbDLL.NewProc("WinUsb_Initialize")
	procWinUsbFree                    = winusbDLL.NewProc("WinUsb_Free")
	procWinUsbGetDescriptor           = winusbDLL.NewProc("WinUsb_GetDescriptor")
	procWinUsbQueryInterfaceSettings  = winusbDLL.NewProc("WinUsb_QueryInterfaceSettings")
	procWinUsbQueryPipe               = winusbDLL.NewProc("WinUsb_QueryPipe")
	procWinUsbSetPipePolicy           = winusbDLL.NewProc("WinUsb_SetPipePolicy")
	procWinUsbControlTransfer         = winusbDLL.NewProc("WinUsb_ControlTransfer")
	procWinUsbWritePipe               = winusbDLL.NewProc("WinUsb_WritePipe")
	procWinUsbReadPipe                = winusbDLL.NewProc("WinUsb_ReadPipe")
	procWinUsbResetPipe               = winusbDLL.NewProc("WinUsb_ResetPipe")
	procWinUsbAbortPipe               = winusbDLL.NewProc("WinUsb_AbortPipe")
	procWinUsbGetOverlappedResult     = winusbDLL.NewProc("WinUsb_GetOverlappedResult")
)

type spDevInfoData struct {
	cbSize    uint32
	classGUID winGUID
	devInst   uint32
	reserved  uintptr
}

type spDeviceInterfaceData struct {
	cbSize             uint32
	interfaceClassGUID winGUID
	flags              uint32
	reserved           uintptr
}

type winusbPipeInfo struct {
	pipeType          uint32
	pipeID            byte
	_                 byte
	maximumPacketSize uint16
	interval          byte
	_                 [3]byte
}

func packSetupPacket(reqType, req byte, value, index, length uint16) [8]byte {
	var pkt [8]byte
	pkt[0] = reqType
	pkt[1] = req
	binary.LittleEndian.PutUint16(pkt[2:4], value)
	binary.LittleEndian.PutUint16(pkt[4:6], index)
	binary.LittleEndian.PutUint16(pkt[6:8], length)
	return pkt
}

func parseWindowsGUID(s string) (winGUID, bool) {
	clean := strings.TrimSpace(strings.Trim(s, "{}"))
	parts := strings.Split(clean, "-")
	if len(parts) != 5 {
		return winGUID{}, false
	}
	var g winGUID
	var d4a, d4b uint64
	if _, err := fmt.Sscanf(parts[0], "%x", &g.Data1); err != nil {
		return winGUID{}, false
	}
	var d2, d3 uint32
	if _, err := fmt.Sscanf(parts[1], "%x", &d2); err != nil {
		return winGUID{}, false
	}
	if _, err := fmt.Sscanf(parts[2], "%x", &d3); err != nil {
		return winGUID{}, false
	}
	if len(parts[3]) != 4 || len(parts[4]) != 12 {
		return winGUID{}, false
	}
	if _, err := fmt.Sscanf(parts[3], "%x", &d4a); err != nil {
		return winGUID{}, false
	}
	if _, err := fmt.Sscanf(parts[4], "%x", &d4b); err != nil {
		return winGUID{}, false
	}
	g.Data2 = uint16(d2)
	g.Data3 = uint16(d3)
	g.Data4[0] = byte(d4a >> 8)
	g.Data4[1] = byte(d4a)
	for i := 0; i < 6; i++ {
		g.Data4[2+i] = byte(d4b >> (8 * (5 - i)))
	}
	return g, true
}

func readDeviceInterfaceGUIDs(devInfo uintptr, devData *spDevInfoData) []winGUID {
	hKey, _, _ := procSetupDiOpenDevRegKey.Call(
		devInfo,
		uintptr(unsafe.Pointer(devData)),
		1, // DICS_FLAG_GLOBAL
		0,
		diRegDev,
		keyRead,
	)
	if hKey == invalidHandleValue || hKey == 0 {
		return nil
	}
	defer procRegCloseKey.Call(hKey)

	valName, err := syscall.UTF16PtrFromString("DeviceInterfaceGUIDs")
	if err != nil {
		return nil
	}
	var valType uint32
	var size uint32
	procRegQueryValueExW.Call(hKey, uintptr(unsafe.Pointer(valName)), 0, uintptr(unsafe.Pointer(&valType)), 0, uintptr(unsafe.Pointer(&size)))
	if size == 0 || size > 4096 {
		return nil
	}
	buf := make([]uint16, (size+1)/2)
	r1, _, _ := procRegQueryValueExW.Call(
		hKey,
		uintptr(unsafe.Pointer(valName)),
		0,
		uintptr(unsafe.Pointer(&valType)),
		uintptr(unsafe.Pointer(&buf[0])),
		uintptr(unsafe.Pointer(&size)),
	)
	if r1 != 0 {
		return nil
	}

	var out []winGUID
	start := 0
	for i, c := range buf {
		if c == 0 {
			if i > start {
				if g, ok := parseWindowsGUID(syscall.UTF16ToString(buf[start:i])); ok {
					out = append(out, g)
				}
			}
			start = i + 1
		}
	}
	return out
}

func enumerateInterfacePathsByGUID(classGUID winGUID) []string {
	devInfo, _, _ := procSetupDiGetClassDevsW.Call(
		uintptr(unsafe.Pointer(&classGUID)),
		0,
		0,
		digcfPresent|digcfDeviceInterface,
	)
	if devInfo == invalidHandleValue || devInfo == 0 {
		return nil
	}
	defer procSetupDiDestroyDeviceInfoList.Call(devInfo)

	var paths []string
	var ifData spDeviceInterfaceData
	ifData.cbSize = uint32(unsafe.Sizeof(ifData))
	cbDetailSize := uint32(6)
	if unsafe.Sizeof(uintptr(0)) == 8 {
		cbDetailSize = 8
	}

	for idx := uint32(0); ; idx++ {
		r1, _, _ := procSetupDiEnumDeviceInterfaces.Call(
			devInfo,
			0,
			uintptr(unsafe.Pointer(&classGUID)),
			uintptr(idx),
			uintptr(unsafe.Pointer(&ifData)),
		)
		if r1 == 0 {
			break
		}
		var reqSize uint32
		procSetupDiGetDeviceInterfaceDetW.Call(
			devInfo,
			uintptr(unsafe.Pointer(&ifData)),
			0,
			0,
			uintptr(unsafe.Pointer(&reqSize)),
			0,
		)
		if reqSize < 8 || reqSize > 4096 {
			continue
		}
		detailBuf := make([]byte, reqSize)
		binary.LittleEndian.PutUint32(detailBuf[0:4], cbDetailSize)
		r2, _, _ := procSetupDiGetDeviceInterfaceDetW.Call(
			devInfo,
			uintptr(unsafe.Pointer(&ifData)),
			uintptr(unsafe.Pointer(&detailBuf[0])),
			uintptr(reqSize),
			uintptr(unsafe.Pointer(&reqSize)),
			0,
		)
		if r2 == 0 {
			continue
		}
		u16Len := (len(detailBuf) - 4) / 2
		u16 := make([]uint16, u16Len)
		for i := 0; i < u16Len; i++ {
			u16[i] = binary.LittleEndian.Uint16(detailBuf[4+i*2:])
		}
		p := syscall.UTF16ToString(u16)
		if strings.Contains(strings.ToLower(p), clovaIDToken) {
			paths = append(paths, p)
		}
	}
	return paths
}

type winDetected struct {
	Found   bool
	Service string
	Paths   []string
}

func detectPresentClova() winDetected {
	var res winDetected
	devInfo, _, _ := procSetupDiGetClassDevsW.Call(0, 0, 0, digcfPresent|0x00000004) // DIGCF_ALLCLASSES = 0x04
	if devInfo == invalidHandleValue || devInfo == 0 {
		return res
	}
	defer procSetupDiDestroyDeviceInfoList.Call(devInfo)

	var customGUIDs []winGUID
	var devData spDevInfoData
	devData.cbSize = uint32(unsafe.Sizeof(devData))
	idBuf := make([]uint16, 512)
	propBuf := make([]uint16, 256)

	for idx := uint32(0); ; idx++ {
		r1, _, _ := procSetupDiEnumDeviceInfo.Call(devInfo, uintptr(idx), uintptr(unsafe.Pointer(&devData)))
		if r1 == 0 {
			break
		}
		var req uint32
		r2, _, _ := procSetupDiGetDeviceInstanceIdW.Call(
			devInfo,
			uintptr(unsafe.Pointer(&devData)),
			uintptr(unsafe.Pointer(&idBuf[0])),
			uintptr(len(idBuf)),
			uintptr(unsafe.Pointer(&req)),
		)
		if r2 == 0 {
			continue
		}
		instID := strings.ToLower(syscall.UTF16ToString(idBuf))
		if !strings.Contains(instID, clovaIDToken) {
			continue
		}
		res.Found = true

		var regType uint32
		var pSize uint32
		r3, _, _ := procSetupDiGetDeviceRegistryPropW.Call(
			devInfo,
			uintptr(unsafe.Pointer(&devData)),
			spdrpService,
			uintptr(unsafe.Pointer(&regType)),
			uintptr(unsafe.Pointer(&propBuf[0])),
			uintptr(len(propBuf)*2),
			uintptr(unsafe.Pointer(&pSize)),
		)
		if r3 != 0 {
			res.Service = syscall.UTF16ToString(propBuf)
		}
		customGUIDs = append(customGUIDs, readDeviceInterfaceGUIDs(devInfo, &devData)...)
	}

	if !res.Found {
		return res
	}

	seen := map[string]bool{}
	addPaths := func(list []string) {
		for _, p := range list {
			key := strings.ToLower(p)
			if !seen[key] {
				seen[key] = true
				res.Paths = append(res.Paths, p)
			}
		}
	}
	// Prefer device-specific WinUSB DeviceInterfaceGUIDs registered by Zadig/libwdi first
	for _, g := range customGUIDs {
		addPaths(enumerateInterfacePathsByGUID(g))
	}
	// Fallback to standard USB device interface GUID
	addPaths(enumerateInterfacePathsByGUID(guidDevInterfaceUSBDevice))
	return res
}

type winUSBTransport struct {
	mu           sync.Mutex
	fileHandle   uintptr
	usbHandle    uintptr
	bulkInPipe   byte
	bulkOutPipe  byte
	identifyHex  string
}

func NewClovaUSBTransport() ClovaTransport {
	return &winUSBTransport{}
}

func (w *winUSBTransport) Probe() USBStatusSnapshot {
	det := detectPresentClova()
	if !det.Found {
		return USBStatusSnapshot{
			State: "waiting",
			Hint:  "Cabut-colok kabel USB/daya Clova ON+ (1B8E:C003). Helper menangkap otomatis < 100 ms.",
		}
	}
	if !strings.EqualFold(det.Service, "WinUSB") {
		return USBStatusSnapshot{
			State:   "driver_needed",
			Service: det.Service,
			Hint:    fmt.Sprintf("1B8E:C003 terdeteksi dengan driver '%s'. Ganti ke WinUSB via Zadig lalu cabut-colok.", det.Service),
		}
	}
	return USBStatusSnapshot{
		State:   "present",
		Service: det.Service,
	}
}

func (w *winUSBTransport) closeLocked() {
	if w.usbHandle != 0 {
		procWinUsbFree.Call(w.usbHandle)
		w.usbHandle = 0
	}
	if w.fileHandle != 0 && w.fileHandle != invalidHandleValue {
		procCloseHandle.Call(w.fileHandle)
		w.fileHandle = 0
	}
	w.bulkInPipe = 0
	w.bulkOutPipe = 0
	w.identifyHex = ""
}

func (w *winUSBTransport) Close() {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.closeLocked()
}

func (w *winUSBTransport) setPipeTimeout(pipeID byte, ms uint32) {
	val := ms
	procWinUsbSetPipePolicy.Call(
		w.usbHandle,
		uintptr(pipeID),
		pipeTransferTimeout,
		uintptr(unsafe.Sizeof(val)),
		uintptr(unsafe.Pointer(&val)),
	)
}

func (w *winUSBTransport) openLocked() error {
	det := detectPresentClova()
	if !det.Found {
		return errors.New("perangkat Clova ON+ (1B8E:C003) belum terdeteksi")
	}
	if !strings.EqualFold(det.Service, "WinUSB") {
		return fmt.Errorf("driver 1B8E:C003 bukan WinUSB (saat ini: %q)", det.Service)
	}
	if len(det.Paths) == 0 {
		return errors.New("interface WinUSB 1B8E:C003 belum siap (PnP)")
	}

	var lastErr error
	for _, p := range det.Paths {
		pUTF16, err := syscall.UTF16PtrFromString(p)
		if err != nil {
			lastErr = err
			continue
		}
		hFile, _, callErr := procCreateFileW.Call(
			uintptr(unsafe.Pointer(pUTF16)),
			genericRead|genericWrite,
			fileShareRead|fileShareWrite,
			0,
			openExisting,
			fileAttributeNormal|fileFlagOverlapped,
			0,
		)
		if hFile == invalidHandleValue || hFile == 0 {
			lastErr = fmt.Errorf("gagal membuka WinUSB handle (%v). Tutup aplikasi flasher lain (mis. ClovaXiaozhiInstaller.exe)", callErr)
			continue
		}
		var hUSB uintptr
		r1, _, initErr := procWinUsbInitialize.Call(hFile, uintptr(unsafe.Pointer(&hUSB)))
		if r1 == 0 || hUSB == 0 {
			procCloseHandle.Call(hFile)
			lastErr = fmt.Errorf("WinUsb_Initialize gagal: %v", initErr)
			continue
		}

		// Double-check USB descriptor strictly equals 1B8E:C003
		var devDesc [18]byte
		var transferred uint32
		rd, _, _ := procWinUsbGetDescriptor.Call(
			hUSB,
			usbDescTypeDevice,
			0,
			0,
			uintptr(unsafe.Pointer(&devDesc[0])),
			uintptr(len(devDesc)),
			uintptr(unsafe.Pointer(&transferred)),
		)
		if rd == 0 || transferred < 12 {
			procWinUsbFree.Call(hUSB)
			procCloseHandle.Call(hFile)
			lastErr = errors.New("gagal membaca deskriptor USB perangkat")
			continue
		}
		vid := binary.LittleEndian.Uint16(devDesc[8:10])
		pid := binary.LittleEndian.Uint16(devDesc[10:12])
		if vid != ClovaUSBVID || pid != ClovaUSBPID {
			procWinUsbFree.Call(hUSB)
			procCloseHandle.Call(hFile)
			lastErr = fmt.Errorf("perangkat bukan Clova ON+ 1B8E:C003 (got %04X:%04X)", vid, pid)
			continue
		}

		// Discover bulk IN/OUT endpoints
		var ifaceDesc [16]byte
		qi, _, _ := procWinUsbQueryInterfaceSettings.Call(hUSB, 0, uintptr(unsafe.Pointer(&ifaceDesc[0])))
		if qi == 0 {
			procWinUsbFree.Call(hUSB)
			procCloseHandle.Call(hFile)
			lastErr = errors.New("gagal membaca interface USB Clova")
			continue
		}
		numEps := int(ifaceDesc[4])
		var bulkIn, bulkOut byte
		for ep := 0; ep < numEps; ep++ {
			var pi winusbPipeInfo
			qp, _, _ := procWinUsbQueryPipe.Call(hUSB, 0, uintptr(ep), uintptr(unsafe.Pointer(&pi)))
			if qp == 0 {
				continue
			}
			// UsbdPipeTypeBulk == 2
			if pi.pipeType == 2 {
				if (pi.pipeID & 0x80) != 0 {
					bulkIn = pi.pipeID
				} else {
					bulkOut = pi.pipeID
				}
			}
		}
		if bulkOut == 0 {
			bulkOut = 0x02
		}
		if bulkIn == 0 {
			bulkIn = 0x81
		}

		w.fileHandle = hFile
		w.usbHandle = hUSB
		w.bulkInPipe = bulkIn
		w.bulkOutPipe = bulkOut
		w.setPipeTimeout(0x00, 3000)
		w.setPipeTimeout(w.bulkOutPipe, 5000)
		w.setPipeTimeout(w.bulkInPipe, 3000)
		return nil
	}
	if lastErr == nil {
		lastErr = errors.New("gagal membuka interface WinUSB 1B8E:C003")
	}
	return lastErr
}

func (w *winUSBTransport) waitOverlapped(ov *syscall.Overlapped, pipeID byte, timeoutMs uint32) (uint32, error) {
	waitRes, _, _ := procWaitForSingleObject.Call(uintptr(ov.HEvent), uintptr(timeoutMs))
	if waitRes != waitObject0 {
		if pipeID != 0 {
			procWinUsbAbortPipe.Call(w.usbHandle, uintptr(pipeID))
		}
		var transferred uint32
		procWinUsbGetOverlappedResult.Call(w.usbHandle, uintptr(unsafe.Pointer(ov)), uintptr(unsafe.Pointer(&transferred)), 0)
		if waitRes == waitTimeout {
			return transferred, fmt.Errorf("timeout %d ms", timeoutMs)
		}
		return transferred, fmt.Errorf("WaitForSingleObject gagal (0x%x)", waitRes)
	}
	var transferred uint32
	r1, _, callErr := procWinUsbGetOverlappedResult.Call(
		w.usbHandle,
		uintptr(unsafe.Pointer(ov)),
		uintptr(unsafe.Pointer(&transferred)),
		0,
	)
	if r1 == 0 {
		return transferred, callErr
	}
	return transferred, nil
}

func newOverlapped() (syscall.Overlapped, error) {
	ev, _, callErr := procCreateEventW.Call(0, 1, 0, 0) // manual-reset, initially non-signaled
	if ev == 0 {
		return syscall.Overlapped{}, fmt.Errorf("CreateEventW gagal: %v", callErr)
	}
	return syscall.Overlapped{HEvent: syscall.Handle(ev)}, nil
}

func (w *winUSBTransport) controlRawLocked(reqType, req byte, value, index uint16, buf []byte, timeoutMs uint32) (uint32, error) {
	ov, err := newOverlapped()
	if err != nil {
		return 0, err
	}
	defer procCloseHandle.Call(uintptr(ov.HEvent))

	pkt := packSetupPacket(reqType, req, value, index, uint16(len(buf)))
	var bufPtr uintptr
	if len(buf) > 0 {
		bufPtr = uintptr(unsafe.Pointer(&buf[0]))
	}
	var transferred uint32
	r1, _, callErr := procWinUsbControlTransfer.Call(
		w.usbHandle,
		uintptr(*(*uint64)(unsafe.Pointer(&pkt[0]))),
		bufPtr,
		uintptr(len(buf)),
		uintptr(unsafe.Pointer(&transferred)),
		uintptr(unsafe.Pointer(&ov)),
	)
	if r1 == 0 {
		if callErr != errIOPending {
			return 0, fmt.Errorf("control 0x%02x/0x%02x gagal: %v", reqType, req, callErr)
		}
		transferred, err = w.waitOverlapped(&ov, 0, timeoutMs)
		if err != nil {
			return transferred, fmt.Errorf("control 0x%02x/0x%02x: %w", reqType, req, err)
		}
	}
	return transferred, nil
}

func (w *winUSBTransport) controlInLocked(req byte, value, index uint16, length uint16) ([]byte, error) {
	buf := make([]byte, length)
	n, err := w.controlRawLocked(0xC0, req, value, index, buf, 3000)
	if err != nil {
		return nil, err
	}
	return buf[:n], nil
}

func (w *winUSBTransport) controlOutLocked(req byte, value, index uint16, data []byte) error {
	_, err := w.controlRawLocked(0x40, req, value, index, data, 3000)
	return err
}

func (w *winUSBTransport) resetBulkPipesLocked() {
	if w.bulkOutPipe != 0 {
		procWinUsbResetPipe.Call(w.usbHandle, uintptr(w.bulkOutPipe))
		_, _ = w.controlRawLocked(0x02, 0x01, 0, uint16(w.bulkOutPipe), nil, 1500) // Standard CLEAR_FEATURE ENDPOINT_HALT
	}
	if w.bulkInPipe != 0 {
		procWinUsbResetPipe.Call(w.usbHandle, uintptr(w.bulkInPipe))
		_, _ = w.controlRawLocked(0x02, 0x01, 0, uint16(w.bulkInPipe), nil, 1500)
	}
}

func (w *winUSBTransport) bulkWriteLocked(data []byte) error {
	ov, err := newOverlapped()
	if err != nil {
		return err
	}
	defer procCloseHandle.Call(uintptr(ov.HEvent))

	var transferred uint32
	r1, _, callErr := procWinUsbWritePipe.Call(
		w.usbHandle,
		uintptr(w.bulkOutPipe),
		uintptr(unsafe.Pointer(&data[0])),
		uintptr(len(data)),
		uintptr(unsafe.Pointer(&transferred)),
		uintptr(unsafe.Pointer(&ov)),
	)
	if r1 == 0 {
		if callErr != errIOPending {
			return fmt.Errorf("bulkWrite gagal: %v", callErr)
		}
		transferred, err = w.waitOverlapped(&ov, w.bulkOutPipe, 5000)
		if err != nil {
			return fmt.Errorf("bulkWrite gagal: %w", err)
		}
	}
	if int(transferred) != len(data) {
		return fmt.Errorf("bulkWrite tidak lengkap (%d/%d B)", transferred, len(data))
	}
	return nil
}

func (w *winUSBTransport) OpenAndIdentify() (string, error) {
	w.mu.Lock()
	defer w.mu.Unlock()

	if w.usbHandle == 0 {
		if err := w.openLocked(); err != nil {
			return "", err
		}
	}
	idBytes, err := w.controlInLocked(ReqIdentifyHost, 0, 0, 8)
	if err != nil {
		w.closeLocked()
		return "", err
	}
	compact := FormatBytesHexCompact(idBytes)
	if !strings.HasPrefix(compact, ClovaIdentifyPF) {
		w.closeLocked()
		return "", fmt.Errorf("Identify tidak cocok dengan Clova ON+ AXG U-Boot (got=%s, expected prefix=%s)", compact, ClovaIdentifyPF)
	}
	w.identifyHex = FormatBytesHexSpaced(idBytes)
	return w.identifyHex, nil
}

func (w *winUSBTransport) writeLargeMemLocked(addr uint32, raw []byte, onSent func(int64)) error {
	origLen := len(raw)
	rem := origLen % BlockLen
	padded := raw
	if rem != 0 {
		padded = make([]byte, origLen+(BlockLen-rem))
		copy(padded, raw)
	}
	paddedLen := len(padded)

	for off := 0; off < paddedLen; off += ChunkSize {
		chunkLen := ChunkSize
		if off+chunkLen > paddedLen {
			chunkLen = paddedLen - off
		}
		blocks := uint16(chunkLen / BlockLen)
		var hdr [16]byte
		binary.LittleEndian.PutUint32(hdr[0:4], addr+uint32(off))
		binary.LittleEndian.PutUint32(hdr[4:8], uint32(chunkLen))

		var lastErr error
		done := false
		for attempt := 0; attempt < 3; attempt++ {
			if err := w.controlOutLocked(ReqWrLargeMem, BlockLen, blocks, hdr[:]); err != nil {
				lastErr = err
				w.resetBulkPipesLocked()
				time.Sleep(40 * time.Millisecond)
				continue
			}
			subOK := true
			for subOff := 0; subOff < chunkLen; subOff += BulkSubSize {
				subEnd := subOff + BulkSubSize
				if subEnd > chunkLen {
					subEnd = chunkLen
				}
				if err := w.bulkWriteLocked(padded[off+subOff : off+subEnd]); err != nil {
					lastErr = err
					w.resetBulkPipesLocked()
					time.Sleep(40 * time.Millisecond)
					subOK = false
					break
				}
				if onSent != nil && (subEnd%32768 == 0 || subEnd == chunkLen) {
					sent := off + subEnd
					if sent > origLen {
						sent = origLen
					}
					onSent(int64(sent))
				}
			}
			if subOK {
				done = true
				break
			}
		}
		if !done {
			return fmt.Errorf("WR_LARGE_MEM @0x%08x gagal: %w", addr+uint32(off), lastErr)
		}
	}
	return nil
}

func (w *winUSBTransport) FlashFullFactory(manifest *ClovaManifest, parts map[string][]byte, logFn func(string), progFn func(FlashProgressEvent)) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.usbHandle == 0 {
		return errors.New("handle WinUSB Clova belum terbuka")
	}
	defer w.closeLocked()

	totalBytes := manifest.TotalBytes
	var baseSent int64

	for _, spec := range RequiredPartsOrder {
		data, ok := parts[spec.Key]
		if !ok {
			return fmt.Errorf("komponen %s tidak tersedia di RAM helper", spec.Key)
		}
		rec := manifest.Parts[spec.Key]
		if logFn != nil {
			logFn(fmt.Sprintf("[USB] Mengirim %s (%.2f MB) -> 0x%08x...", spec.Label, float64(len(data))/1048576.0, rec.Addr))
		}
		err := w.writeLargeMemLocked(rec.Addr, data, func(partSent int64) {
			if progFn != nil {
				progFn(FlashProgressEvent{
					Phase:      "usb_upload",
					SentBytes:  baseSent + partSent,
					TotalBytes: totalBytes,
					PartKey:    spec.Key,
					StageLabel: "Mengirim " + spec.Label,
				})
			}
		})
		if err != nil {
			return err
		}
		baseSent += int64(len(data))
	}

	trampAddr := manifest.RAMLayout.TrampolineAddr
	tramp := BuildArm64Trampoline(manifest.RAMLayout.DTBAddr, manifest.RAMLayout.KernelAddr)
	if progFn != nil {
		progFn(FlashProgressEvent{
			Phase:      "boot_jump",
			SentBytes:  totalBytes,
			TotalBytes: totalBytes,
			PartKey:    "trampoline",
			StageLabel: "Verifikasi & Menjalankan Auto-Flasher",
		})
	}
	if err := w.controlOutLocked(ReqWriteMem, uint16(trampAddr>>16), uint16(trampAddr&0xFFFF), tramp); err != nil {
		return fmt.Errorf("gagal menulis trampoline RAM: %w", err)
	}
	verify, err := w.controlInLocked(ReqReadMem, uint16(trampAddr>>16), uint16(trampAddr&0xFFFF), uint16(len(tramp)))
	if err != nil {
		return fmt.Errorf("gagal memverifikasi trampoline RAM: %w", err)
	}
	if !bytes.Equal(verify, tramp) {
		return errors.New("verifikasi trampoline RAM tidak cocok; cabut-colok USB lalu ulangi")
	}
	if logFn != nil {
		logFn(fmt.Sprintf("[USB] Trampoline terverifikasi @ 0x%08x. Melompat ke Linux Auto-Flasher...", trampAddr))
	}

	cmd := append([]byte(fmt.Sprintf("dcache off; icache off; go 0x%08x", trampAddr)), 0)
	_ = w.controlOutLocked(ReqBulkCmd, 0, 2, cmd) // expected immediate USB reset on kernel jump
	if logFn != nil {
		logFn("[FLASH] Linux Auto-Flasher berjalan di Clova ON+ — menulis NAND & reboot otomatis...")
	}
	return nil
}

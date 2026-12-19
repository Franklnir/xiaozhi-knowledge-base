//go:build !windows

package main

import "errors"

type stubTransport struct{}

func NewClovaUSBTransport() ClovaTransport {
	return &stubTransport{}
}

func (s *stubTransport) Probe() USBStatusSnapshot {
	return USBStatusSnapshot{
		State: "unsupported_os",
		Hint:  "Helper WinUSB native ini khusus untuk Windows. Di macOS/Linux/Android gunakan mode WebUSB langsung.",
	}
}

func (s *stubTransport) OpenAndIdentify() (string, error) {
	return "", errors.New("WinUSB helper hanya mendukung Windows")
}

func (s *stubTransport) FlashFullFactory(manifest *ClovaManifest, parts map[string][]byte, logFn func(string), progFn func(FlashProgressEvent)) error {
	return errors.New("WinUSB helper hanya mendukung Windows")
}

func (s *stubTransport) Close() {}

package main

import (
	"flag"
	"fmt"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"
)

func main() {
	showVersion := flag.Bool("version", false, "tampilkan versi helper")
	checkOnly := flag.Bool("check", false, "cek status perangkat USB Clova ON+ (1B8E:C003) lalu keluar")
	flag.Parse()

	if *showVersion {
		fmt.Printf("%s v%s (scope: %s, usb: 1B8E:C003)\n", HelperName, HelperVersion, AllowedPresetID)
		return
	}

	transport := NewClovaUSBTransport()
	if *checkOnly {
		snap := transport.Probe()
		fmt.Printf("State=%s Service=%s Hint=%s\n", snap.State, snap.Service, snap.Hint)
		return
	}

	srv := NewHelperServer(transport, func(line string) {
		fmt.Println(line)
	})

	fmt.Println("===============================================================")
	fmt.Printf("  Clova ON+ Local USB Helper v%s (Bridge WinUSB RAM-Only)\n", HelperVersion)
	fmt.Println("===============================================================")
	fmt.Printf("  Alamat lokal : http://%s (loopback saja)\n", ListenAddr)
	fmt.Printf("  Target USB   : KHUSUS Clova ON+ (1B8E:C003 / %s)\n", AllowedPresetID)
	fmt.Println("  Keamanan     : Tanpa file firmware di disk (langsung lewat RAM)")
	fmt.Println("                 Hanya menerima origin Web Flasher Xiaozhi resmi.")
	fmt.Println("---------------------------------------------------------------")
	fmt.Println("  Biarkan jendela ini terbuka selama flashing di /web-flasher.")
	fmt.Println("  Tekan Ctrl+C untuk menutup.")
	fmt.Println("===============================================================")

	snap := transport.Probe()
	if snap.State == "driver_needed" || snap.State == "unsupported_os" {
		fmt.Println("[INFO]", snap.Hint)
	} else if snap.State == "present" {
		fmt.Println("[USB] Perangkat Clova ON+ (1B8E:C003) terdeteksi siap!")
	} else {
		fmt.Println("[USB] Menunggu perintah siaga dari halaman Web Flasher...")
	}

	reaperDone := make(chan struct{})
	go func() {
		tk := time.NewTicker(30 * time.Second)
		defer tk.Stop()
		for {
			select {
			case <-reaperDone:
				return
			case <-tk.C:
				srv.ReapExpired()
			}
		}
	}()

	httpServer := &http.Server{
		Addr:              ListenAddr,
		Handler:           srv,
		ReadHeaderTimeout: 10 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, os.Interrupt, syscall.SIGTERM)
	go func() {
		<-sigCh
		fmt.Println("\n[EXIT] Menutup helper dan menghapus buffer RAM...")
		close(reaperDone)
		srv.Shutdown()
		_ = httpServer.Close()
	}()

	if err := httpServer.ListenAndServe(); err != nil && err != http.ErrServerClosed {
		fmt.Fprintf(os.Stderr, "[ERR] Gagal menjalankan helper di %s: %v\n", ListenAddr, err)
		fmt.Fprintf(os.Stderr, "      Pastikan tidak ada ClovaUsbHelper.exe lain yang sedang berjalan.\n")
		os.Exit(1)
	}
}

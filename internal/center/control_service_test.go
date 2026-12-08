package center

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"io"
	"math/big"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestInitializeResumesWithExistingToken(t *testing.T) {
	dir := t.TempDir()
	token := []byte(strings.Repeat("test", 8) + "\n")
	tokenPath := filepath.Join(dir, "admin.token")
	if err := os.WriteFile(tokenPath, token, 0600); err != nil {
		t.Fatal(err)
	}
	blocked := filepath.Join(dir, "packages")
	if err := os.WriteFile(blocked, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := Initialize(dir); err == nil {
		t.Fatal("initialized over a conflicting packages file")
	}
	if err := os.Remove(blocked); err != nil {
		t.Fatal(err)
	}
	if err := Initialize(dir); err != nil {
		t.Fatal(err)
	}
	if data, err := os.ReadFile(tokenPath); err != nil || !bytes.Equal(data, token) {
		t.Fatal("initialization did not preserve the original token")
	}
	c, err := loadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := NewServer(c); err != nil {
		t.Fatal(err)
	}
}

func TestConcurrentInitializationPublishesOneConfig(t *testing.T) {
	dir := t.TempDir()
	results := make(chan error, 4)
	for range cap(results) {
		go func() { results <- Initialize(dir) }()
	}
	successes := 0
	for range cap(results) {
		if <-results == nil {
			successes++
		}
	}
	if successes != 1 {
		t.Fatalf("got %d successful initializations", successes)
	}
	c, err := loadConfig(filepath.Join(dir, "config.json"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := NewServer(c); err != nil {
		t.Fatal(err)
	}
}

func TestOpenStoreRejectsIncompleteSnapshots(t *testing.T) {
	for _, data := range []string{`null`, `{}`, `{"schema":1}`, `{"schema":1,"machines":[]}`, `{"schema":1,"machines":null,"jobs":[]}`, `{"schema":2,"machines":[],"jobs":[]}`} {
		dir := t.TempDir()
		path := filepath.Join(dir, "state.json")
		if err := os.WriteFile(path, []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := openStore(dir); err == nil {
			t.Fatalf("accepted incomplete or unsupported snapshot %s", data)
		}
		if got, err := os.ReadFile(path); err != nil || string(got) != data {
			t.Fatal("invalid snapshot changed")
		}
	}
	dir := t.TempDir()
	data := `{"schema":1,"machines":[{"id":"legacy"}],"jobs":[]}`
	if err := os.WriteFile(filepath.Join(dir, "state.json"), []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	s, err := openStore(dir)
	if err != nil || len(s.state.Machines) != 1 || s.state.Machines[0].ID != "legacy" {
		t.Fatalf("schema 1 snapshot did not reopen: %v", err)
	}
}

func syntheticServicePEM(t *testing.T) (cert, key []byte) {
	t.Helper()
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	template := &x509.Certificate{SerialNumber: big.NewInt(1), NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour),
		IsCA: true, BasicConstraintsValid: true, KeyUsage: x509.KeyUsageCertSign | x509.KeyUsageDigitalSignature,
		IPAddresses: []net.IP{net.IPv4(127, 0, 0, 1), net.IPv6loopback}}
	der, err := x509.CreateCertificate(rand.Reader, template, template, pub, priv)
	if err != nil {
		t.Fatal(err)
	}
	pk, err := x509.MarshalPKCS8PrivateKey(priv)
	if err != nil {
		t.Fatal(err)
	}
	return pem.EncodeToMemory(&pem.Block{Type: "CERTIFICATE", Bytes: der}), pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: pk})
}

func TestOnlyParsedCertificatesEnterBootstrapArtifacts(t *testing.T) {
	s := fixture(t)
	s.config.BootstrapCA = filepath.Join(t.TempDir(), "bootstrap.pem")
	cert, key := syntheticServicePEM(t)
	chain := string(cert) + string(cert)
	for _, invalid := range []string{"", string(key) + chain, chain + string(key), chain + "trailing bytes",
		"-----BEGIN CERTIFICATE-----\nbroken\n" + chain, "-----BEGIN CERTIFICATE-----\nAQID\n-----END CERTIFICATE-----"} {
		if err := os.WriteFile(s.config.BootstrapCA, []byte(invalid), 0600); err != nil {
			t.Fatal(err)
		}
		if _, err := NewServer(s.config); err == nil {
			t.Fatal("accepted malformed certificate chain or extra data")
		}
	}
	windowsChain := "\n" + strings.ReplaceAll(chain, "\n", "\r\n") + "\n"
	if err := os.WriteFile(s.config.BootstrapCA, []byte(windowsChain), 0600); err != nil {
		t.Fatal(err)
	}
	server, err := NewServer(s.config)
	if err != nil || string(server.ca) != chain {
		t.Fatalf("valid certificate chain did not round-trip: %v", err)
	}
}

func TestDedicatedIPv6KeepsManagementOnIPv4(t *testing.T) {
	probe, err := net.Listen("tcp6", "[::1]:0")
	if err != nil {
		t.Skipf("IPv6 loopback unavailable: %v", err)
	}
	probe.Close()
	primary, err := listenPrimary("0.0.0.0:0", true)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { primary.Close() })
	port := strconv.Itoa(primary.Addr().(*net.TCPAddr).Port)
	dir := t.TempDir()
	cert, key := syntheticServicePEM(t)
	c := Config{Listen: primary.Addr().String(), PXEIPv6URL: "https://[::1]:" + port,
		TLSCert: filepath.Join(dir, "test.crt"), TLSKey: filepath.Join(dir, "test.key")}
	if err := os.WriteFile(c.TLSCert, cert, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(c.TLSKey, key, 0600); err != nil {
		t.Fatal(err)
	}
	s := &Server{config: c}
	h := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(204) })}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- s.serveOn(ctx, h, primary, false) }()
	t.Cleanup(func() {
		cancel()
		if err := <-done; err != nil {
			t.Error(err)
		}
	})
	roots := x509.NewCertPool()
	roots.AppendCertsFromPEM(cert)
	client := &http.Client{Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: roots}}, Timeout: time.Second}
	defer client.CloseIdleConnections()
	for _, tc := range []struct {
		url    string
		status int
	}{
		{"https://127.0.0.1:" + port + "/api/overview", 204},
		{c.PXEIPv6URL + "/healthz", 204},
		{c.PXEIPv6URL + "/api/overview", 404},
	} {
		deadline := time.Now().Add(3 * time.Second)
		for {
			response, err := client.Get(tc.url)
			if err == nil {
				response.Body.Close()
				if response.StatusCode != tc.status {
					t.Fatalf("%s: got %d, want %d", tc.url, response.StatusCode, tc.status)
				}
				break
			}
			if time.Now().After(deadline) {
				t.Fatal(err)
			}
			time.Sleep(10 * time.Millisecond)
		}
	}
}

func TestDedicatedIPv6RejectsConflictingListeners(t *testing.T) {
	s := fixture(t)
	c := s.config
	c.PublicURL, c.TLSCert, c.TLSKey = "https://127.0.0.1:26080", "test.crt", "test.key"
	c.Listen = "[::1]:26080"
	load := func() error {
		t.Helper()
		path := filepath.Join(t.TempDir(), "config.json")
		data, err := json.Marshal(c)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(path, data, 0600); err != nil {
			t.Fatal(err)
		}
		_, err = loadConfig(path)
		return err
	}
	if err := load(); err != nil {
		t.Fatalf("single explicit IPv6 listener: %v", err)
	}
	c.PXEIPv6URL = "https://[::1]:26080"
	if err := load(); err == nil {
		t.Fatal("accepted primary IPv6 listener overlapping the PXE listener")
	}
	c.Listen = "0.0.0.0:26081"
	c.InstallerCacheDir, c.InstallerCacheURL, c.InstallerCacheListen = "cache", "http://127.0.0.1:26080", "0.0.0.0:26080"
	if err := load(); err == nil {
		t.Fatal("accepted overlapping IPv6 cache and PXE listeners")
	}
}

func TestServiceStopWaitsForActiveResponse(t *testing.T) {
	listener, err := listenPrimary("127.0.0.1:0", false)
	if err != nil {
		t.Fatal(err)
	}
	entered, release, shuttingDown := make(chan struct{}), make(chan struct{}), make(chan struct{})
	h := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(entered)
		<-release
		io.WriteString(w, "complete")
	})}
	h.RegisterOnShutdown(func() { close(shuttingDown) })
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- (&Server{}).serveOn(ctx, h, listener, false) }()
	body := make(chan string, 1)
	client := &http.Client{Transport: &http.Transport{}, Timeout: 5 * time.Second}
	defer client.CloseIdleConnections()
	go func() {
		resp, err := client.Get("http://" + listener.Addr().String())
		if err != nil {
			body <- err.Error()
			return
		}
		defer resp.Body.Close()
		b, _ := io.ReadAll(resp.Body)
		body <- string(b)
	}()
	select {
	case <-entered:
	case <-time.After(3 * time.Second):
		close(release)
		t.Fatal("request did not enter the handler")
	}
	cancel()
	select {
	case <-shuttingDown:
	case <-time.After(3 * time.Second):
		close(release)
		t.Fatal("service did not begin draining")
	}
	select {
	case err := <-done:
		close(release)
		t.Fatalf("service returned with an active request: %v", err)
	case <-time.After(20 * time.Millisecond):
	}
	close(release)
	if got := <-body; got != "complete" {
		t.Fatalf("response interrupted: %q", got)
	}
	if err := <-done; err != nil {
		t.Fatal(err)
	}
}

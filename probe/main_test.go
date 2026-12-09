package main

import (
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"errors"
	"math/big"
	"net"
	"sync/atomic"
	"testing"
	"time"
)

func testCert(t *testing.T) tls.Certificate {
	t.Helper()
	key, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	tmpl := &x509.Certificate{SerialNumber: big.NewInt(1), DNSNames: []string{"localhost"},
		NotBefore: time.Now().Add(-time.Hour), NotAfter: time.Now().Add(time.Hour)}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &key.PublicKey, key)
	if err != nil {
		t.Fatal(err)
	}
	return tls.Certificate{Certificate: [][]byte{der}, PrivateKey: key}
}

// serve runs a TLS server on a free local port. A nil cfg closes every connection at once.
func serve(t *testing.T, cfg *tls.Config) string {
	t.Helper()
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ln.Close() })
	go func() {
		for {
			c, err := ln.Accept()
			if err != nil {
				return
			}
			go func() {
				defer c.Close()
				if cfg == nil {
					return
				}
				s := tls.Server(c, cfg)
				_ = s.SetDeadline(time.Now().Add(5 * time.Second))
				_ = s.Handshake()
			}()
		}
	}()
	return ln.Addr().String()
}

func offersOnlyPQ(h *tls.ClientHelloInfo) bool {
	for _, c := range h.SupportedCurves {
		if !isPQ(c) {
			return false
		}
	}
	return true
}

// A server without ML-KEM that closes the connection on a PQ-only offer (no alert),
// as lighttpd, dart and others do with older OpenSSL builds.
func TestServerThatDropsPQOffersIsUnsupported(t *testing.T) {
	cfg := &tls.Config{Certificates: []tls.Certificate{testCert(t)}, CurvePreferences: classicGroups}
	cfg.GetConfigForClient = func(h *tls.ClientHelloInfo) (*tls.Config, error) {
		if offersOnlyPQ(h) {
			h.Conn.Close()
			return nil, errors.New("no shared group")
		}
		return nil, nil
	}
	r := probeTLS(serve(t, cfg), "localhost", "pq-only", "", time.Second)
	if r.Result != "unsupported" || r.Control == "" {
		t.Fatalf("got %+v, want unsupported with a classical control handshake", r)
	}
}

// A server that is down (closes every connection) stays inconclusive.
func TestServerThatDropsEverythingIsAnError(t *testing.T) {
	r := probeTLS(serve(t, nil), "localhost", "pq-only", "", time.Second)
	if r.Result != "error" || r.Control != "" {
		t.Fatalf("got %+v, want error", r)
	}
}

// A PQ-capable server that drops connections only while it is starting is not misread:
// the PQ offer is asked again after the control handshake.
func TestServerThatFinishesStartingDuringTheControlIsSupported(t *testing.T) {
	var pqOffers atomic.Int32
	cfg := &tls.Config{Certificates: []tls.Certificate{testCert(t)}}
	cfg.GetConfigForClient = func(h *tls.ClientHelloInfo) (*tls.Config, error) {
		// Ready once the probe gave up on its retries (3 PQ offers with -wait 1s).
		if offersOnlyPQ(h) && pqOffers.Add(1) <= 3 {
			h.Conn.Close()
			return nil, errors.New("starting")
		}
		return nil, nil
	}
	r := probeTLS(serve(t, cfg), "localhost", "pq-only", "", time.Second)
	if r.Result != "supported" || r.Group != "X25519MLKEM768" {
		t.Fatalf("got %+v (after %d PQ offers), want supported", r, pqOffers.Load())
	}
}

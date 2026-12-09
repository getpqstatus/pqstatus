// pqprobe: tiny, dependency-light probe that answers one question per run:
// does this endpoint negotiate post-quantum key exchange?
//
//	pqprobe tls -addr host:443 [-sni name] [-mode pq-only|mixed] [-starttls postgres] [-wait 30s]
//	pqprobe ssh -addr host:22 [-wait 30s]
//	pqprobe tls-serve -addr 127.0.0.1:8443 -cert c.pem -key k.pem [-wait 60s]
//	    (reverse direction: a server accepting ONLY post-quantum groups, to test a
//	    TLS client; reports the client's first handshake and the groups it offered)
//
// Output is a single JSON object on stdout. Exit code is always 0 unless the
// arguments are invalid; the verdict is in the "result" field:
//
//	"supported"   - handshake completed using a post-quantum group / kex
//	"unsupported" - the server answered but refused every PQ option
//	"error"       - could not reach the server or another problem (retry later)
package main

import (
	"crypto/tls"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"strings"
	"time"

	"golang.org/x/crypto/ssh"
)

var pqGroups = []tls.CurveID{tls.X25519MLKEM768, tls.SecP256r1MLKEM768, tls.SecP384r1MLKEM1024}

var classicGroups = []tls.CurveID{tls.X25519, tls.CurveP256, tls.CurveP384, tls.CurveP521}

type Result struct {
	Probe    string   `json:"probe"`
	Addr     string   `json:"addr"`
	Mode     string   `json:"mode,omitempty"`
	Result   string   `json:"result"`
	Group    string   `json:"group,omitempty"`
	Protocol string   `json:"protocol,omitempty"`
	Kex      string   `json:"kex,omitempty"`
	Offered  []string `json:"offered,omitempty"`
	Error    string   `json:"error,omitempty"`
	Control  string   `json:"control,omitempty"` // classical group of a control handshake, see probeTLS
	Prober   string   `json:"prober"`
}

const proberVersion = "pqprobe/1"

func emit(r Result) {
	r.Prober = proberVersion
	b, _ := json.Marshal(r)
	fmt.Println(string(b))
}

// waitTCP retries until the port accepts connections (containers take a moment to boot).
func waitTCP(addr string, wait time.Duration) error {
	deadline := time.Now().Add(wait)
	for {
		c, err := net.DialTimeout("tcp", addr, 2*time.Second)
		if err == nil {
			c.Close()
			return nil
		}
		if time.Now().After(deadline) {
			return err
		}
		time.Sleep(300 * time.Millisecond)
	}
}

func isPQ(id tls.CurveID) bool {
	for _, g := range pqGroups {
		if g == id {
			return true
		}
	}
	return false
}

// dialTLS connects and runs the TLS handshake, after a protocol-specific upgrade
// request for servers that negotiate TLS in-band (PostgreSQL's SSLRequest).
func dialTLS(addr string, cfg *tls.Config, starttls string) (*tls.Conn, error) {
	raw, err := net.DialTimeout("tcp", addr, 10*time.Second)
	if err != nil {
		return nil, err
	}
	_ = raw.SetDeadline(time.Now().Add(15 * time.Second))
	switch starttls {
	case "":
	case "postgres":
		if _, err := raw.Write([]byte{0, 0, 0, 8, 0x04, 0xd2, 0x16, 0x2f}); err != nil {
			raw.Close()
			return nil, err
		}
		b := make([]byte, 1)
		if _, err := io.ReadFull(raw, b); err != nil {
			raw.Close()
			return nil, err
		}
		if b[0] != 'S' {
			raw.Close()
			return nil, fmt.Errorf("postgres: server refused SSL (answered %q): connection reset", b[0])
		}
	default:
		raw.Close()
		return nil, fmt.Errorf("unknown -starttls %q", starttls)
	}
	c := tls.Client(raw, cfg)
	if err := c.Handshake(); err != nil {
		raw.Close()
		return nil, err
	}
	_ = raw.SetDeadline(time.Time{})
	return c, nil
}

func probeTLS(addr, sni, mode, starttls string, wait time.Duration) Result {
	r := Result{Probe: "tls", Addr: addr, Mode: mode}
	if err := waitTCP(addr, wait); err != nil {
		r.Result, r.Error = "error", "connect: "+err.Error()
		return r
	}
	groups := pqGroups
	if mode == "mixed" {
		groups = append(append([]tls.CurveID{}, pqGroups...), classicGroups...)
	}
	cfg := &tls.Config{
		ServerName:         sni,
		InsecureSkipVerify: true, // we test key exchange, not the certificate chain
		MinVersion:         tls.VersionTLS13,
		CurvePreferences:   groups,
	}
	var conn *tls.Conn
	var err error
	// A server that is still starting may reset or close early connections (Docker's
	// port proxy accepts before the server listens), so retry until the deadline.
	deadline := time.Now().Add(wait)
	for attempt := 0; ; attempt++ {
		conn, err = dialTLS(addr, cfg, starttls)
		if err == nil || !isTransient(err) || (attempt >= 2 && time.Now().After(deadline)) {
			break
		}
		time.Sleep(time.Second)
	}
	if err != nil && isTransient(err) {
		// Some servers that share no group with the client close the connection instead of
		// sending an alert, which looks the same as a server that is down. Tell them apart
		// with a classical handshake: if that succeeds, the server is up. Then ask once more,
		// so a server that only just finished starting answers now instead of being misread.
		if group, ok := classicalHandshake(addr, cfg, starttls); ok {
			conn, err = dialTLS(addr, cfg, starttls)
			if err != nil && isTransient(err) {
				r.Result, r.Control = "unsupported", group
				r.Error = err.Error() + " (closed on our offer; a classical " + group + " handshake succeeded)"
				return r
			}
		}
	}
	if err != nil {
		r.Error = err.Error()
		if isTransient(err) {
			r.Result = "error"
		} else {
			// The server spoke TLS but rejected our PQ-only offer (or TLS 1.3).
			r.Result = "unsupported"
		}
		return r
	}
	defer conn.Close()
	st := conn.ConnectionState()
	r.Group = st.CurveID.String()
	r.Protocol = tls.VersionName(st.Version)
	if isPQ(st.CurveID) {
		r.Result = "supported"
	} else {
		r.Result = "unsupported"
	}
	return r
}

// classicalHandshake reports whether the server completes a handshake offering only
// classical groups, and the group it chose.
func classicalHandshake(addr string, cfg *tls.Config, starttls string) (string, bool) {
	cc := cfg.Clone()
	cc.CurvePreferences = classicGroups
	c, err := dialTLS(addr, cc, starttls)
	if err != nil {
		return "", false
	}
	defer c.Close()
	return c.ConnectionState().CurveID.String(), true
}

func isTransient(err error) bool {
	var ne net.Error
	if errors.As(err, &ne) && ne.Timeout() {
		return true
	}
	s := err.Error()
	for _, t := range []string{"connection refused", "connection reset", "EOF", "no such host", "i/o timeout"} {
		if strings.Contains(s, t) {
			return true
		}
	}
	return false
}

func probeSSH(addr string, wait time.Duration) Result {
	r := Result{Probe: "ssh", Addr: addr}
	if err := waitTCP(addr, wait); err != nil {
		r.Result, r.Error = "error", "connect: "+err.Error()
		return r
	}
	const kex = ssh.KeyExchangeMLKEM768X25519
	cfg := &ssh.ClientConfig{
		User:            "pqstatus-probe",
		Auth:            []ssh.AuthMethod{ssh.Password("x")},
		HostKeyCallback: ssh.InsecureIgnoreHostKey(),
		Timeout:         10 * time.Second,
		Config:          ssh.Config{KeyExchanges: []string{kex}},
	}
	deadline := time.Now().Add(wait)
	var c *ssh.Client
	var err error
	for attempt := 0; ; attempt++ {
		c, err = ssh.Dial("tcp", addr, cfg)
		if err == nil || !isTransient(err) || (attempt >= 2 && time.Now().After(deadline)) {
			break
		}
		time.Sleep(time.Second)
	}
	if err == nil {
		c.Close()
		r.Result, r.Kex = "supported", kex
		return r
	}
	s := err.Error()
	switch {
	case strings.Contains(s, "unable to authenticate"), strings.Contains(s, "no supported methods"):
		// Key exchange finished; only authentication failed. That's a pass.
		r.Result, r.Kex = "supported", kex
	case strings.Contains(s, "no common algorithm for key exchange"):
		r.Result, r.Error = "unsupported", s
	default:
		r.Result, r.Error = "error", s
	}
	return r
}

// serveTLS accepts connections until one client attempts a TLS handshake, and reports it.
// Connections that close without sending a ClientHello (port checks) are ignored.
func serveTLS(addr, certFile, keyFile string, wait time.Duration) Result {
	r := Result{Probe: "tls-serve", Addr: addr, Mode: "pq-only"}
	cert, err := tls.LoadX509KeyPair(certFile, keyFile)
	if err != nil {
		r.Result, r.Error = "error", "load cert: "+err.Error()
		return r
	}
	var offered []string
	cfg := &tls.Config{
		Certificates:     []tls.Certificate{cert},
		MinVersion:       tls.VersionTLS13,
		CurvePreferences: pqGroups,
		GetConfigForClient: func(h *tls.ClientHelloInfo) (*tls.Config, error) {
			offered = offered[:0]
			for _, c := range h.SupportedCurves {
				offered = append(offered, c.String())
			}
			return nil, nil
		},
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		r.Result, r.Error = "error", "listen: "+err.Error()
		return r
	}
	defer ln.Close()
	deadline := time.Now().Add(wait)
	_ = ln.(*net.TCPListener).SetDeadline(deadline)
	for {
		c, err := ln.Accept()
		if err != nil {
			r.Result, r.Error = "error", "no client handshake before deadline: "+err.Error()
			return r
		}
		_ = c.SetDeadline(time.Now().Add(15 * time.Second))
		tc := tls.Server(c, cfg)
		offered = nil
		err = tc.Handshake()
		if err != nil && offered == nil {
			c.Close() // no ClientHello: a port check or a non-TLS client
			continue
		}
		r.Offered = append([]string{}, offered...)
		if err != nil {
			r.Result, r.Error = "unsupported", err.Error()
		} else {
			st := tc.ConnectionState()
			r.Group, r.Protocol = st.CurveID.String(), tls.VersionName(st.Version)
			r.Result = "unsupported"
			if isPQ(st.CurveID) {
				r.Result = "supported"
			}
			_, _ = tc.Write([]byte("HTTP/1.0 200 OK\r\nContent-Length: 3\r\n\r\nok\n"))
		}
		tc.Close()
		return r
	}
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: pqprobe tls|ssh -addr host:port [flags]")
		os.Exit(2)
	}
	fs := flag.NewFlagSet(os.Args[1], flag.ExitOnError)
	addr := fs.String("addr", "", "host:port")
	sni := fs.String("sni", "", "TLS server name (default: host part of -addr)")
	mode := fs.String("mode", "pq-only", "tls: pq-only (offer only PQ groups) or mixed")
	wait := fs.Duration("wait", 30*time.Second, "how long to wait for the port to open")
	certFile := fs.String("cert", "", "tls-serve: certificate PEM")
	keyFile := fs.String("key", "", "tls-serve: private key PEM")
	starttls := fs.String("starttls", "", "tls: in-band upgrade before the handshake (postgres)")
	_ = fs.Parse(os.Args[2:])
	if *addr == "" {
		fmt.Fprintln(os.Stderr, "-addr is required")
		os.Exit(2)
	}
	switch os.Args[1] {
	case "tls":
		name := *sni
		if name == "" {
			name, _, _ = net.SplitHostPort(*addr)
		}
		emit(probeTLS(*addr, name, *mode, *starttls, *wait))
	case "ssh":
		emit(probeSSH(*addr, *wait))
	case "tls-serve":
		emit(serveTLS(*addr, *certFile, *keyFile, *wait))
	default:
		fmt.Fprintln(os.Stderr, "unknown probe:", os.Args[1])
		os.Exit(2)
	}
}

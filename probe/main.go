// pqprobe: tiny, dependency-light probe that answers one question per run:
// does this endpoint negotiate post-quantum key exchange?
//
//	pqprobe tls -addr host:443 [-sni name] [-mode pq-only|mixed] [-wait 30s]
//	pqprobe ssh -addr host:22 [-wait 30s]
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
	"net"
	"os"
	"strings"
	"time"

	"golang.org/x/crypto/ssh"
)

var pqGroups = []tls.CurveID{tls.X25519MLKEM768, tls.SecP256r1MLKEM768, tls.SecP384r1MLKEM1024}

var classicGroups = []tls.CurveID{tls.X25519, tls.CurveP256, tls.CurveP384, tls.CurveP521}

type Result struct {
	Probe    string `json:"probe"`
	Addr     string `json:"addr"`
	Mode     string `json:"mode,omitempty"`
	Result   string `json:"result"`
	Group    string `json:"group,omitempty"`
	Protocol string `json:"protocol,omitempty"`
	Kex      string `json:"kex,omitempty"`
	Error    string `json:"error,omitempty"`
	Prober   string `json:"prober"`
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

func probeTLS(addr, sni, mode string, wait time.Duration) Result {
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
		d := &net.Dialer{Timeout: 10 * time.Second}
		conn, err = tls.DialWithDialer(d, "tcp", addr, cfg)
		if err == nil || !isTransient(err) || (attempt >= 2 && time.Now().After(deadline)) {
			break
		}
		time.Sleep(time.Second)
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
		emit(probeTLS(*addr, name, *mode, *wait))
	case "ssh":
		emit(probeSSH(*addr, *wait))
	default:
		fmt.Fprintln(os.Stderr, "unknown probe:", os.Args[1])
		os.Exit(2)
	}
}

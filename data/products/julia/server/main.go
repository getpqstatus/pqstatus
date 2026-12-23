// pqstatus test server for TLS clients (Julia's Downloads/LibCURL). Two listeners:
//   - 127.0.0.1:8443: TLS 1.3 that accepts ONLY X25519MLKEM768, so a completed handshake proves
//     the client offered that group;
//   - 127.0.0.1:8444: a classical control (TLS 1.2 or 1.3 with Go's default groups), which proves
//     the client, the certificate and the server work before any PQ verdict is drawn.
// The response body names the group that was negotiated (ConnectionState.CurveID, Go 1.25+).
package main

import (
	"crypto/tls"
	"fmt"
	"log"
	"net/http"
)

func serve(addr string, cfg *tls.Config) {
	srv := &http.Server{
		Addr:      addr,
		TLSConfig: cfg,
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			fmt.Fprintf(w, "group=%s\n", r.TLS.CurveID)
		}),
	}
	log.Fatal(srv.ListenAndServeTLS("", ""))
}

func main() {
	cert, err := tls.LoadX509KeyPair("/pq/cert.pem", "/pq/key.pem")
	if err != nil {
		log.Fatal(err)
	}
	go serve("127.0.0.1:8444", &tls.Config{
		Certificates: []tls.Certificate{cert},
		MinVersion:   tls.VersionTLS12,
	})
	serve("127.0.0.1:8443", &tls.Config{
		Certificates:     []tls.Certificate{cert},
		MinVersion:       tls.VersionTLS13,
		CurvePreferences: []tls.CurveID{tls.X25519MLKEM768},
	})
}

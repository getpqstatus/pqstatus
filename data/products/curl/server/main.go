// pqstatus test server for TLS clients (curl): TLS 1.3 that accepts ONLY X25519MLKEM768, so a
// completed handshake proves the client offered that group. The response body names the group
// that was negotiated (ConnectionState.CurveID, Go 1.25+) for the check to confirm.
package main

import (
	"crypto/tls"
	"fmt"
	"log"
	"net/http"
)

func main() {
	cert, err := tls.LoadX509KeyPair("/pq/cert.pem", "/pq/key.pem")
	if err != nil {
		log.Fatal(err)
	}
	srv := &http.Server{
		Addr: "127.0.0.1:8443",
		TLSConfig: &tls.Config{
			Certificates:     []tls.Certificate{cert},
			MinVersion:       tls.VersionTLS13,
			CurvePreferences: []tls.CurveID{tls.X25519MLKEM768},
		},
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			fmt.Fprintf(w, "group=%s\n", r.TLS.CurveID)
		}),
	}
	log.Fatal(srv.ListenAndServeTLS("", ""))
}

// Stand-in for cloudflared in this test: prints an address and keeps connections to the bot busy.
package main

import (
	"fmt"
	"io"
	"net/http"
	"os"
	"time"
)

func main() {
	url := os.Args[len(os.Args)-1]
	fmt.Fprintln(os.Stderr, "INF https://fake-editor-diag.trycloudflare.com")
	fmt.Fprintln(os.Stderr, "INF Registered tunnel connection connIndex=0")
	c := &http.Client{Transport: &http.Transport{MaxIdleConnsPerHost: 8, IdleConnTimeout: 300 * time.Second}}
	for i := 0; i < 4; i++ {
		go func() {
			for {
				if r, err := c.Get(url + "/up/ping"); err == nil {
					io.Copy(io.Discard, r.Body)
					r.Body.Close()
				}
				time.Sleep(700 * time.Millisecond)
			}
		}()
	}
	select {}
}

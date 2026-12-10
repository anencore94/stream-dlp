package streamdlp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"slices"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// Only tests choose the backend from the environment. Applications select
// an explicit constructor once at startup.
func fixtureEngine(ctx context.Context, config []byte, n int) (*Engine, error) {
	switch os.Getenv("STREAM_DLP_TEST_BACKEND") {
	case "native":
		return NewNative(ctx, config, n)
	case "", "wasm":
		wasm, err := os.ReadFile(os.Getenv("STREAM_DLP_WASM"))
		if err != nil {
			return nil, err
		}
		return New(ctx, wasm, config, n)
	default:
		return nil, ErrInvalid
	}
}

// Each family sees the same allowed 1 MiB fields. Include a less repetitive
// code fixture with identifiers, punctuation, numbers and near misses.
func BenchmarkFamilies(b *testing.B) {
	ctx := context.Background()
	var expanded map[string]any
	if err := json.Unmarshal([]byte(policy), &expanded); err != nil {
		b.Fatal(err)
	}
	var files []string
	for i := 0; i < 128; i++ {
		files = append(files, fmt.Sprintf("from pathlib import Path\nfrom typing import Iterable, Optional\ndef reserve_%03d(units, available, pending):\n    reserve = max(pending + %d, units * %d)\n    return min(available - reserve, units + %d)\n", i, 101+i, 3+i, 800+i))
	}
	expanded["dlp_code_sources"] = files
	expanded["dlp_code_width"] = 64
	expanded["dlp_rename_tokens"] = 24
	corpus, err := json.Marshal(expanded)
	if err != nil {
		b.Fatal(err)
	}
	for _, cfg := range []struct{ name, json string }{
		{"rules", `{"dlp_patterns":["DEMO-[0-9]{6}","4[0-9]{15}"],"dlp_luhn":[1],"dlp_proximity":[["account","transfer",4]]}`},
		{"exact", `{"dlp_code_sources":["def estimate_quota(units): return units * 137 + 1234567"],"dlp_code_width":48}`},
		{"code", `{"dlp_code_sources":["def estimate_quota(units): return units * 137 + 1234567"],"dlp_code_width":48,"dlp_rename_tokens":12}`},
		{"mixed", policy},
		{"corpus", string(corpus)},
	} {
		e, err := fixtureEngine(ctx, []byte(cfg.json), 1)
		if err != nil {
			b.Fatal(err)
		}
		for _, fixture := range []struct{ name, seed string }{
			{"log", "Logs OK."},
			{"prose", "Agent reviewed the public README and summarized changes in the previous release. Next, check the public status page.\n"},
			{"source", "def compute(value): return value * 137 + 1234568\nif ready: print(compute(counter))\n# DEMO-12345x 4111111111111119\n"},
		} {
			data := bytes.Repeat([]byte(fixture.seed), (1<<20)/len(fixture.seed)+1)[:1<<20]
			b.Run(cfg.name+"/"+fixture.name, func(b *testing.B) {
				b.SetBytes(int64(len(data)))
				b.ReportAllocs()
				for i := 0; i < b.N; i++ {
					if hit, err := e.ScanChunks(ctx, data); err != nil || hit != nil {
						b.Fatal(hit, err)
					}
				}
			})
		}
		e.Close()
	}
}

// Include decoding of Chat keys, tool arguments and a large tool result.
// Keep serialization and provider I/O outside the timer.
func BenchmarkInspect(b *testing.B) {
	ctx := context.Background()
	e := newEngine(b, 1)
	for _, size := range []int{1024, 65536, 1 << 20} {
		for _, label := range []string{"allow", "deny", "escaped"} {
			blocked := label == "deny"
			text := bytes.Repeat([]byte("Logs OK."), size/8)
			if label == "escaped" {
				// Same decoded size, with a line break every eight bytes.
				text = bytes.Repeat([]byte(`Logs OK\n`), size/8)
			}
			if blocked {
				copy(text[len(text)-11:], "DEMO-123456")
			}
			doc := []byte(fmt.Sprintf(`{"model":"demo","messages":[{"role":"user","content":"read the file"},{"role":"assistant","tool_calls":[{"function":{"name":"read_file","arguments":"{\"path\":\"README.md\"}"}}]},{"role":"tool","content":"%s"}]}`, text))
			b.Run(fmt.Sprintf("%s/%dB", label, size), func(b *testing.B) {
				b.SetBytes(int64(len(doc)))
				b.ReportAllocs()
				for i := 0; i < b.N; i++ {
					err := e.InspectJSON(ctx, doc)
					if (blocked && !errors.Is(err, ErrBlocked)) || (!blocked && err != nil) {
						b.Fatal("wrong verdict", err)
					}
				}
			})
		}
	}
}

// Match the native load driver's ready line and CSV result. The sampler uses
// an isolated process for each arm, excluding startup and policy compilation.
func TestFieldLoad(t *testing.T) {
	if os.Getenv("STREAM_DLP_LOAD") == "" {
		t.Skip("run benchmarks/embedding.py")
	}
	n, err := strconv.Atoi(os.Getenv("STREAM_DLP_LOAD"))
	if err != nil || n < 1 || n > 32 {
		t.Fatal("bad worker count")
	}
	duration, err := time.ParseDuration(os.Getenv("STREAM_DLP_DURATION"))
	if err != nil || duration <= 0 {
		t.Fatal("bad duration")
	}
	data, err := io.ReadAll(os.Stdin)
	if err != nil || len(data) == 0 {
		t.Fatal("bad input")
	}
	e := newEngine(t, n)
	var scan func()
	if os.Getenv("STREAM_DLP_LOAD_JSON") == "1" {
		scan = func() {
			if err := e.InspectJSON(context.Background(), data); err != nil {
				panic("unexpected Chat verdict")
			}
		}
	} else {
		var chunks [][]byte
		for len(data) > 0 {
			k := min(len(data), 4096)
			chunks = append(chunks, data[:k])
			data = data[k:]
		}
		scan = func() {
			if hit, err := e.ScanChunks(context.Background(), chunks...); err != nil || hit != nil {
				panic("unexpected verdict")
			}
		}
	}
	scan()
	var stop atomic.Bool
	var wg sync.WaitGroup
	ready := make(chan struct{})
	samples := make([][]int64, n)
	counts := make([]int, n)
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ring := make([]int64, 16384)
			<-ready
			count := 0
			for !stop.Load() {
				start := time.Now()
				scan()
				ring[count%len(ring)] = time.Since(start).Nanoseconds()
				count++
			}
			samples[i] = ring[:min(len(ring), count)]
			counts[i] = count
		}()
	}
	fmt.Println("ready")
	time.Sleep(100 * time.Millisecond)
	start := time.Now()
	close(ready)
	time.Sleep(duration)
	stop.Store(true)
	wg.Wait()
	wall := time.Since(start).Seconds()
	var values []int64
	total := 0
	for i, v := range samples {
		values = append(values, v...)
		total += counts[i]
	}
	slices.Sort(values)
	percentile := func(p int) int64 { return values[(len(values)*p+99)/100-1] }
	fmt.Printf("%d,%f,%d,%d,%d,%d\n", total, wall, len(values), percentile(50), percentile(95), percentile(99))
	time.Sleep(100 * time.Millisecond)
}

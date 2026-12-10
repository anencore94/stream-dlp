package streamdlp

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"
)

const policy = `{
 "dlp_patterns":["DEMO-[0-9]{6}","4[0-9]{15}"],"dlp_luhn":[1],
 "dlp_proximity":[["account","transfer",4]],
 "dlp_code_sources":["def estimate_quota(units): return units * 137 + 1234567"],
 "dlp_code_width":48,"dlp_rename_tokens":12
}`

func newEngine(t testing.TB, n int) *Engine {
	t.Helper()
	code, err := os.ReadFile(os.Getenv("STREAM_DLP_WASM"))
	if err != nil {
		t.Fatal(err)
	}
	e, err := New(context.Background(), code, []byte(policy), n)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	return e
}
func TestEveryCut(t *testing.T) {
	ctx := context.Background()
	e := newEngine(t, 2)
	for _, item := range []struct {
		text string
		want *Hit
	}{
		{"한글 DEMO-123456", &Hit{0, 0, 7, 18}},
		{"account -> transfer", &Hit{0, 2, 0, 19}},
		{"4111111111111119", nil},
		{"4111111111111111", &Hit{0, 1, 0, 16}},
		{"def cost(n): return n*137+1234567", &Hit{2, 0, 0, 33}},
		{"def cost(n): return n*137+1234568", nil},
		{"def estimate_quota(units): return units * 137 + 1234567", &Hit{1, 0, 0, 55}},
		{"public", nil},
	} {
		b := []byte(item.text)
		for cut := 0; cut <= len(b); cut++ {
			h, err := e.ScanChunks(ctx, b[:cut], nil, b[cut:])
			if err != nil || (h == nil) != (item.want == nil) || (h != nil && *h != *item.want) {
				t.Fatalf("%q cut %d, got %+v, want %+v, err %v", item.text, cut, h, item.want, err)
			}
		}
	}
	data := append(bytes.Repeat([]byte(" "), chunkSize-4), []byte("DEMO-123456")...)
	h, err := e.ScanChunks(ctx, data)
	if err != nil || h == nil || h.Start != chunkSize-4 || h.End != len(data) {
		t.Fatal(h, err)
	}
}

func TestFieldLifecycle(t *testing.T) {
	ctx := context.Background()
	e := newEngine(t, 1)
	f, err := e.Begin(ctx)
	if err != nil {
		t.Fatal(err)
	}
	if err = f.Push([]byte("DEMO-")); err != nil {
		t.Fatal(err)
	}
	waiting, cancel := context.WithTimeout(ctx, time.Millisecond)
	defer cancel()
	if _, err = e.Begin(waiting); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatal(err)
	}
	if err = f.Close(); err != nil {
		t.Fatal(err)
	}
	if _, err = f.Finish(); err == nil {
		t.Fatal("double finish")
	}
	if err = f.Push(nil); err == nil {
		t.Fatal("closed push")
	}
	if hit, err := e.ScanChunks(ctx, []byte("123456")); err != nil || hit != nil {
		t.Fatal(hit, err)
	}
	cancelled, stop := context.WithCancel(ctx)
	f, err = e.Begin(cancelled)
	if err != nil {
		t.Fatal(err)
	}
	stop()
	if _, err = f.Finish(); !errors.Is(err, context.Canceled) {
		t.Fatal(err)
	}
	if _, err = e.ScanChunks(ctx, make([]byte, MaxFieldBytes+1)); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
	if hit, err := e.ScanChunks(ctx, []byte("DEMO-123456")); hit == nil || err != nil {
		t.Fatal(hit, err)
	}
	e.Close()
	if _, err = e.ScanChunks(ctx, []byte("public")); err == nil {
		t.Fatal("closed engine allowed")
	}
}

func TestStagingOwnsReadsAndFlushesFinalByte(t *testing.T) {
	e := newEngine(t, 1)
	ctx := context.Background()
	for _, start := range []int{0, chunkSize - 11, chunkSize - 5, 2*chunkSize + 1} {
		f, err := e.Begin(ctx)
		if err != nil {
			t.Fatal(err)
		}
		if err := f.Push(bytes.Repeat([]byte(" "), start)); err != nil {
			t.Fatal(err)
		}
		buf := []byte{0}
		for _, b := range []byte("DEMO-123456") {
			buf[0] = b
			if err := f.Push(buf); err != nil {
				t.Fatal(err)
			}
			buf[0] = 0
		}
		hit, err := f.Finish()
		if err != nil || hit == nil || *hit != (Hit{0, 0, start, start + 11}) {
			t.Fatal(start, hit, err)
		}
	}
	if hit, err := e.ScanChunks(ctx, nil); hit != nil || err != nil {
		t.Fatal(hit, err)
	}
}

func TestJSONAndIsolation(t *testing.T) {
	e := newEngine(t, 3)
	ctx := context.Background()
	for _, doc := range []string{`{"arguments":"{\"path\":\"DEMO-\\u003123456\"}"}`, `{"DEMO-123456":"ok"}`, `{"num":4111111111111111}`} {
		if !errors.Is(e.InspectJSON(ctx, []byte(doc)), ErrBlocked) {
			t.Fatalf("missed %s", doc)
		}
	}
	for _, doc := range []string{`{"x":1,"x":2}`, `{}{}`, `{"x":`, strings.Repeat("[", 34) + strings.Repeat("]", 34)} {
		if !errors.Is(e.InspectJSON(ctx, []byte(doc)), ErrInvalid) {
			t.Fatal("ambiguous document allowed")
		}
	}
	var wg sync.WaitGroup
	for i := 0; i < 80; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			text := "public"
			if i%2 == 0 {
				text = "DEMO-123456"
			}
			hit, err := e.ScanChunks(ctx, []byte(text[:3]), []byte(text[3:]))
			if err != nil || (hit != nil) != (i%2 == 0) {
				t.Error("worker isolation failure", err)
			}
		}()
	}
	wg.Wait()
}

func TestBadConfig(t *testing.T) {
	code, err := os.ReadFile(os.Getenv("STREAM_DLP_WASM"))
	if err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{`{}`, `{"dlp_patterns":["x*"]}`, `{"dlp_patterns":["x"],"dlp_cross_turn":true}`, `{"dlp_patterns":["x"],"dlp_patterns":[]}`} {
		if e, err := New(context.Background(), code, []byte(p), 1); err == nil {
			e.Close()
			t.Fatal("accepted invalid policy")
		}
	}
}

func BenchmarkScan(b *testing.B) {
	ctx := context.Background()
	wasm, err := os.ReadFile(os.Getenv("STREAM_DLP_WASM"))
	if err != nil {
		b.Fatal(err)
	}
	for _, cfg := range []struct{ name, json string }{
		{"pattern", `{"dlp_patterns":["DEMO-[0-9]{6}"]}`}, {"mixed", policy},
	} {
		e, err := New(ctx, wasm, []byte(cfg.json), 1)
		if err != nil {
			b.Fatal(err)
		}
		for _, size := range []int{1024, 65536, 1 << 20} {
			data := bytes.Repeat([]byte("Logs OK."), size/8)
			for _, width := range []int{size, 4096} {
				if width > size {
					continue
				}
				var chunks [][]byte
				for i := 0; i < size; i += width {
					chunks = append(chunks, data[i:i+width])
				}
				b.Run(fmt.Sprintf("%s/%dB/%dB", cfg.name, size, width), func(b *testing.B) {
					b.SetBytes(int64(size))
					b.ReportAllocs()
					for i := 0; i < b.N; i++ {
						if hit, err := e.ScanChunks(ctx, chunks...); err != nil || hit != nil {
							b.Fatal("expected clean field", err)
						}
					}
				})
			}
		}
		e.Close()
	}
}

func TestNativeOracle(t *testing.T) {
	path := os.Getenv("STREAM_DLP_ORACLE")
	if path == "" {
		t.Skip("run scripts/check-go-wasm.sh to generate the native oracle")
	}
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var fixture struct {
		Policy json.RawMessage
		Cases  []struct {
			Padding int
			Text    string
			Hit     *Hit
		}
	}
	if err = json.Unmarshal(data, &fixture); err != nil || len(fixture.Cases) != 33 {
		t.Fatal("bad oracle", err)
	}
	wasm, err := os.ReadFile(os.Getenv("STREAM_DLP_WASM"))
	if err != nil {
		t.Fatal(err)
	}
	ctx := context.Background()
	e, err := New(ctx, wasm, fixture.Policy, 1)
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	count := 0
	for _, c := range fixture.Cases {
		data := []byte(strings.Repeat(" ", c.Padding) + c.Text)
		widths := []int{1, 7, 512}
		if c.Padding > 0 {
			widths = []int{127, 16384, 65536, 100000}
		}
		for _, width := range widths {
			f, err := e.Begin(ctx)
			if err != nil {
				t.Fatal(err)
			}
			for start := 0; start < len(data); start += width {
				if err = f.Push(data[start:min(start+width, len(data))]); err != nil {
					t.Fatal(err)
				}
			}
			hit, err := f.Finish()
			if err != nil || !reflect.DeepEqual(hit, c.Hit) {
				t.Fatalf("width=%d padding=%d: got %+v, want %+v: %v", width, c.Padding, hit, c.Hit, err)
			}
			count++
		}
	}
	t.Logf("%d native Rust / Go decisions and byte ranges matched", count)
}

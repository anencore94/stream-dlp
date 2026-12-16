// Package sdktest is imported only by the adapter tests.
package sdktest

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"slices"
	"strings"
	"testing"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
	"github.com/anencore94/streamredact/bindings/go/internal/loadtest"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
)

func Engine(t testing.TB, workers int) *dlp.Engine {
	t.Helper()
	policy := []byte(`{"dlp_patterns":["DEMO-[0-9]{6}","4[0-9]{15}"],"dlp_luhn":[1],"dlp_proximity":[["account","transfer",4]],"dlp_code_sources":["def estimate_quota(units): return units * 137 + 1234567"],"dlp_code_width":48,"dlp_rename_tokens":12}`)
	var e *dlp.Engine
	var err error
	if os.Getenv("STREAMREDACT_TEST_BACKEND") == "native" {
		e, err = dlp.NewNative(context.Background(), policy, workers)
	} else {
		var wasm []byte
		wasm, err = os.ReadFile(os.Getenv("STREAMREDACT_WASM"))
		if err == nil {
			e, err = dlp.New(context.Background(), wasm, policy, workers)
		}
	}
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	return e
}

// Match compares the entire ordered field sequence, even keys, empty values
// and nested tool arguments that would never hit the benchmark policy.
func Match(t testing.TB, req any, v *sdk.View) {
	t.Helper()
	data, err := json.Marshal(req)
	if err != nil {
		t.Fatal(err)
	}
	var a, b []string
	state := inspect.State{Context: context.Background(), Decode: inspect.NewTokens, Bytes: 2 * dlp.MaxFieldBytes,
		Values: inspect.MaxValues, Scan: func(p []byte) error { a = append(a, string(p)); return nil }}
	want := state.Document(data, 0)
	got := v.Walk(context.Background(), func(p []byte) error { b = append(b, string(p)); return nil })
	if !errors.Is(got, want) || !slices.Equal(a, b) {
		t.Fatalf("JSON fields %q (%v), direct fields %q (%v)", a, want, b, got)
	}
}

type Paths struct {
	Serialized, Direct func() error
}

type Fixture func(*dlp.Engine, string) Paths

func Payload(size int, label string) string {
	switch label {
	case "allow":
		return strings.Repeat("Logs OK.", size/8)
	case "escaped":
		return strings.Repeat("Logs OK\n", size/8)
	case "deny":
		return strings.Repeat("x", size-11) + "DEMO-123456"
	default:
		panic("unknown fixture")
	}
}

// Both paths include the same SDK validation, policy and prebuilt request.
func Benchmark(b *testing.B, fixture Fixture) {
	e := Engine(b, 1)
	for _, n := range []int{1024, 65536, 1 << 20} {
		for _, label := range []string{"allow", "escaped", "deny"} {
			p := fixture(e, Payload(n, label))
			var want error
			if label == "deny" {
				want = dlp.ErrBlocked
			}
			for _, path := range []struct {
				name  string
				check func() error
			}{{"json", p.Serialized}, {"direct", p.Direct}} {
				b.Run(fmt.Sprintf("%s/%dB/%s", label, n, path.name), func(b *testing.B) {
					b.SetBytes(int64(n))
					b.ReportAllocs()
					for i := 0; i < b.N; i++ {
						if err := path.check(); !errors.Is(err, want) {
							b.Fatalf("want %v, got %v", want, err)
						}
					}
				})
			}
		}
	}
}

func Load(t *testing.T, fixture Fixture) {
	loadtest.Run(t, func(n int) func() {
		e := Engine(t, n)
		// Workers share a prebuilt immutable SDK request and engine.
		paths := fixture(e, Payload(1<<20, "allow"))
		var check func() error
		switch os.Getenv("STREAMREDACT_SDK_PATH") {
		case "json":
			check = paths.Serialized
		case "direct":
			check = paths.Direct
		default:
			t.Fatal("unknown SDK path")
		}
		return func() {
			if err := check(); err != nil {
				panic(err)
			}
		}
	})
}

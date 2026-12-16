package sdk

import (
	"context"
	"errors"
	"os"
	"strings"
	"testing"

	dlp "github.com/anencore94/streamredact/bindings/go"
)

func TestViewLimits(t *testing.T) {
	for _, s := range []string{"\xff", strings.Repeat("<", dlp.MaxFieldBytes/6)} {
		var v View
		v.Text("long", s)
		if v.Ready() {
			t.Fatal("expected serializer")
		}
	}
	var v View
	for i := 0; i < maxEntries; i++ {
		v.Item()
	}
	if !v.Ready() {
		t.Fatal("too early")
	}
	v.Item()
	if v.Ready() {
		t.Fatal("unbounded projection")
	}
	if Pinned("no.such/sdk", "v1.0.0") {
		t.Fatal("unverified SDK allowed")
	}
}

func TestNestedBudgetAndCancellation(t *testing.T) {
	var v View
	v.Item()
	v.Text("x", "["+strings.Repeat("null,", 32766)+"null]")
	v.Text("y", "["+strings.Repeat("null,", 32766)+"null]")
	if !errors.Is(v.Walk(context.Background(), func([]byte) error { return nil }), dlp.ErrInvalid) {
		t.Fatal("nested budget reset")
	}
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	if !errors.Is(v.Walk(ctx, func([]byte) error { return nil }), context.Canceled) {
		t.Fatal("cancelled projection allowed")
	}
}

func TestBorrowedNativeString(t *testing.T) {
	if os.Getenv("STREAMREDACT_TEST_BACKEND") != "native" {
		t.Skip("native build")
	}
	ctx := context.Background()
	e, err := dlp.NewNative(ctx, []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	big := strings.Repeat("x", 1<<20) + "DEMO-123456"
	var v View
	v.Item()
	v.Text("result", big)
	if !errors.Is(v.Check(ctx, e), dlp.ErrBlocked) {
		t.Fatal("missed final match")
	}
	if !strings.HasSuffix(big, "DEMO-123456") {
		t.Fatal("mutated caller string")
	}
}

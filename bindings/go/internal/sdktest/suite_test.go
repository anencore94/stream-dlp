package sdktest

import (
	"os"
	"strings"
	"testing"
)

func TestToolResultFixtures(t *testing.T) {
	for _, name := range []string{"allow", "escaped", "deny"} {
		s := Payload(1024, name)
		if len(s) != 1024 || strings.HasSuffix(s, "DEMO-123456") != (name == "deny") || strings.Contains(s, "\n") != (name == "escaped") {
			t.Fatal(name)
		}
	}
}

func TestStreamRedactEngine(t *testing.T) {
	if os.Getenv("STREAMREDACT_WASM") == "" && os.Getenv("STREAMREDACT_TEST_BACKEND") != "native" {
		t.Skip("requires a built engine")
	}
	engine := Engine(t, 1)
	hit, err := engine.ScanChunks(t.Context(), []byte("DEMO-12"), []byte("3456"))
	if err != nil || hit == nil {
		t.Fatalf("missing split match: %v", err)
	}
}

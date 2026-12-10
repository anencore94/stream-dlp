package sdktest

import (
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

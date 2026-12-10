//go:build go1.27 && goexperiment.jsonv2

package streamdlp

import (
	"bytes"
	"testing"
)

// This is a storage contract, independent of CPU speed or Go heap sampling.
// Decode two values back to back without retaining either token across reads.
func TestJSONBorrowedStorage(t *testing.T) {
	doc := []byte(`["` + string(bytes.Repeat([]byte("x"), 1<<20)) + `",-12.30e+5,"a\nb","\u0061"]`)
	d := newJSONTokens(doc)
	if k, _, err := d.next(); k != '[' || err != nil {
		t.Fatal(k, err)
	}
	if k, data, err := d.next(); k != '"' || err != nil || len(data) != 1<<20 || &data[0] != &doc[2] {
		t.Fatal("plain string was copied")
	}
	if k, data, err := d.next(); k != '0' || err != nil || string(data) != "-12.30e+5" || &data[0] != &doc[(1<<20)+4] {
		t.Fatal("number was copied or reformatted")
	}
	for _, want := range []string{"a\nb", "a"} {
		if k, data, err := d.next(); k != '"' || err != nil || string(data) != want {
			t.Fatal("escape decoding failed")
		}
	}
}

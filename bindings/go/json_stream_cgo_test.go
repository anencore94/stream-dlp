//go:build streamredact_native && cgo && (linux || darwin)

package streamredact

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strings"
	"testing"
	"testing/iotest"
)

func jsonEngine(t *testing.T) *Engine {
	t.Helper()
	e, err := NewNative(context.Background(), []byte(`{"dlp_patterns":["DEMO-[0-9]{6}\\b"]}`), 1)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { e.Close() })
	return e
}

func TestJSONStream(t *testing.T) {
	e := jsonEngine(t)
	input := `{"messages":[{"content":"DEMO\u002d123456","name":"DEMO-234567","role":"user"},{"role":"assistant","content":"DEMO-123456"}]}`
	want := `{"messages":[{"content":"\"","name":"\"","role":"user"},{"role":"assistant","content":"DEMO-123456"}]}`
	options := JSONOptions{Paths: []string{"$.messages[*].content", "$.messages[*].name"}, Replacement: `"`, When: &SiblingCondition{"role", "user", 128}}
	for _, r := range []io.Reader{iotest.OneByteReader(strings.NewReader(input)), iotest.DataErrReader(strings.NewReader(input))} {
		var output bytes.Buffer
		counts, err := e.RedactJSON(context.Background(), r, &output, options)
		if err != nil || output.String() != want || counts != (JSONReport{2, 2}) {
			t.Fatal(output.String(), counts, err)
		}
	}
	for _, bad := range []string{input[:len(input)-1], strings.Replace(input, "role", "other", 1), strings.Replace(input, `"role":"user"`, `"role":"user","role":"admin"`, 1)} {
		if _, err := e.RedactJSON(context.Background(), strings.NewReader(bad), io.Discard, options); !errors.Is(err, ErrInvalid) {
			t.Fatal(err)
		}
	}
	options.When.MaxObjectBytes = 20
	if _, err := e.RedactJSON(context.Background(), strings.NewReader(input), io.Discard, options); !errors.Is(err, ErrInvalid) {
		t.Fatal(err)
	}
}

type jsonWriter func([]byte) (int, error)

func (f jsonWriter) Write(buf []byte) (int, error) { return f(buf) }

func TestJSONStreamFailure(t *testing.T) {
	e := jsonEngine(t)
	options := JSONOptions{Paths: []string{"$"}}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	run := func(w io.Writer) error {
		_, err := e.RedactJSON(ctx, strings.NewReader(`"DEMO-123456"`), w, options)
		return err
	}
	calls := 0
	if err := run(jsonWriter(func(b []byte) (int, error) { calls++; return 0, io.ErrClosedPipe })); err != io.ErrClosedPipe || calls != 1 {
		t.Fatal(err, calls)
	}
	if err := run(jsonWriter(func(b []byte) (int, error) { return 0, nil })); err != io.ErrShortWrite {
		t.Fatal(err)
	}
	if _, err := e.RedactJSON(ctx, iotest.ErrReader(io.ErrUnexpectedEOF), io.Discard, options); err != io.ErrUnexpectedEOF {
		t.Fatal(err)
	}
	if err := run(io.Discard); err != nil {
		t.Fatal(err)
	}
	cancel()
	if err := run(io.Discard); err != context.Canceled {
		t.Fatal(err)
	}
}

func TestJSONStreamEarlyOutputAndClose(t *testing.T) {
	e := jsonEngine(t)
	input := strings.NewReader(`"` + strings.Repeat("a", 65536) + `"`)
	first := true
	_, err := e.RedactJSON(context.Background(), input, jsonWriter(func(b []byte) (int, error) {
		if first {
			first = false
			if input.Len() == 0 {
				return 0, io.ErrUnexpectedEOF
			}
			e.Close()
		}
		return len(b), nil
	}), JSONOptions{Paths: []string{"$"}})
	if first || err != ErrUnavailable {
		t.Fatal(err)
	}
}

func TestJSONStreamRejectsUnsupportedPolicy(t *testing.T) {
	e, err := NewNative(context.Background(), []byte(policy), 1)
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	var out bytes.Buffer
	if _, err = e.RedactJSON(context.Background(), strings.NewReader(`"DEMO-123456"`), &out, JSONOptions{Paths: []string{"$"}}); err != ErrInvalid || out.Len() != 0 {
		t.Fatal(err)
	}
}

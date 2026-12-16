// Package sdk describes a checked subset of the pinned SDKs' JSON encodings.
// Unsupported shapes use the original whole-request serializer before scanning.
package sdk

import (
	"context"
	"encoding/json"
	"runtime/debug"
	"unicode/utf8"
	"unsafe"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
)

// Pinned prevents a new field or a changed MarshalJSON method in an upgraded
// SDK from silently bypassing checks. Resolve it once at adapter startup.
func Pinned(path, version string) bool {
	info, ok := debug.ReadBuildInfo()
	if ok {
		for _, dep := range info.Deps {
			if dep.Path == path {
				return dep.Replace == nil && dep.Version == version
			}
		}
	}
	return false
}

// Bytes is a synchronous, read-only borrow. Only pass it to the scanner or
// a read-only JSON validator. Neither may retain it or write through the slice.
func Bytes(s string) []byte { return unsafe.Slice(unsafe.StringData(s), len(s)) }

type entry struct {
	key, text       string
	hasKey, hasText bool
}

// View records one entry per emitted JSON value, in wire order. An object or
// array counts as one value, as do nulls and booleans. Keys are scanned but
// never recursively decoded. Each adapter has a fixed structural depth < 32.
type View struct {
	entries  []entry
	upper    int
	fallback bool
}

const maxEntries = 2048

func (v *View) add(f entry) {
	if v.fallback {
		return
	}
	// At most six JSON bytes per input byte (including HTML escapes), plus
	// punctuation, quotes and literals. If uncertain, measure the actual JSON
	// via the old path. This bound never rejects an otherwise valid request.
	if len(v.entries) >= maxEntries || len(f.key) > dlp.MaxFieldBytes || len(f.text) > dlp.MaxFieldBytes ||
		!utf8.ValidString(f.key) || !utf8.ValidString(f.text) {
		v.fallback = true
		return
	}
	v.upper += 16 + 6*(len(f.key)+len(f.text))
	if v.upper > dlp.MaxFieldBytes {
		v.fallback = true
		return
	}
	if v.entries == nil {
		v.entries = make([]entry, 0, 32)
	}
	v.entries = append(v.entries, f)
}

func (v *View) Item()          { v.add(entry{}) }
func (v *View) Key(key string) { v.add(entry{key: key, hasKey: true}) }
func (v *View) Text(key, text string) {
	v.add(entry{key: key, text: text, hasKey: true, hasText: true})
}
func (v *View) Optional(key, text string) {
	if text != "" {
		v.Text(key, text)
	}
}
func (v *View) Pointer(key string, text *string) {
	if text != nil {
		v.Text(key, *text)
	}
}
func (v *View) Ready() bool { return !v.fallback && len(v.entries) > 0 }

// Check is called only after projection succeeds. No errors, denials or
// cancellations may be retried on the compatibility path.
func (v *View) Check(ctx context.Context, e *dlp.Engine) error {
	return v.Walk(ctx, func(b []byte) error {
		hit, err := e.ScanChunks(ctx, b)
		if err != nil {
			return err
		}
		if hit != nil {
			return dlp.ErrBlocked
		}
		return nil
	})
}

// Walk visits exactly the keys and values that InspectJSON would scan.
func (v *View) Walk(ctx context.Context, scan func([]byte) error) error {
	if !v.Ready() {
		return dlp.ErrInvalid
	}
	// The direct path fits in 16 MiB even with worst-case escaping. Its
	// decoded fields total <= 16/6 MiB. Four nested levels can add at most
	// 4*16/6 MiB, safely within the shared 32 MiB budget.
	state := inspect.State{Context: ctx, Scan: scan, Decode: inspect.NewTokens,
		Bytes: 2*dlp.MaxFieldBytes - v.upper, Values: inspect.MaxValues}
	for _, f := range v.entries {
		if err := ctx.Err(); err != nil {
			return err
		}
		if f.hasKey {
			if err := scan(Bytes(f.key)); err != nil {
				return err
			}
		}
		state.Values--
		if state.Values < 0 {
			return dlp.ErrInvalid
		}
		if f.hasText {
			if err := state.String(Bytes(f.text), 0); err != nil {
				return err
			}
		}
	}
	return ctx.Err()
}

func Serialized(ctx context.Context, e *dlp.Engine, req any) error {
	body, err := json.Marshal(req)
	if err != nil {
		return dlp.ErrInvalid
	}
	return e.InspectJSON(ctx, body)
}

package streamredact

import (
	"context"
	"io"
)

// SiblingCondition requires one exact decoded string in the same JSON object.
type SiblingCondition struct {
	Key, Value     string
	MaxObjectBytes int
}

// JSONOptions selects compatible string fields for one replacement policy.
type JSONOptions struct {
	Paths       []string
	Replacement string
	When        *SiblingCondition
}

// JSONReport counts selected string fields and disjoint replacements.
type JSONReport struct{ Fields, Replacements uint64 }

// RedactJSON transforms one framed document with a native engine. It may write
// before EOF. Discard partial output on error. This does not authorize dispatch.
// Cancellation is checked between blocking I/O calls. Do not reenter the same
// worker pool from a callback. The caller owns both streams and flushes dst.
func (e *Engine) RedactJSON(ctx context.Context, src io.Reader, dst io.Writer, options JSONOptions) (JSONReport, error) {
	if err := ctx.Err(); err != nil {
		return JSONReport{}, err
	}
	if e == nil || len(e.native) == 0 {
		return JSONReport{}, ErrUnavailable
	}
	if src == nil || dst == nil {
		return JSONReport{}, ErrInvalid
	}
	return e.redactNativeJSON(ctx, src, dst, options)
}

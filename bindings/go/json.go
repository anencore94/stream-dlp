package streamredact

import (
	"context"
	"unicode/utf8"

	"github.com/anencore94/streamredact/bindings/go/internal/inspect"
)

// InspectJSON checks decoded keys, strings and number lexemes independently.
// Strings containing valid JSON objects or arrays are also checked decoded,
// including nested tool arguments. Reject ambiguous or oversized documents.
// Do not modify doc during the call. No input slices are retained on return.
func (e *Engine) InspectJSON(ctx context.Context, doc []byte) error {
	return e.inspectJSON(ctx, doc, inspect.NewTokens)
}

func (e *Engine) inspectJSON(ctx context.Context, doc []byte, decode func([]byte) inspect.Tokens) error {
	if e == nil || e.pool == nil {
		return ErrUnavailable
	}
	select {
	case <-e.done:
		return ErrUnavailable
	default:
	}
	if len(doc) == 0 || len(doc) > MaxFieldBytes || !utf8.Valid(doc) {
		return ErrInvalid
	}
	scan := func(data []byte) error {
		hit, err := e.ScanChunks(ctx, data)
		if err != nil {
			return err
		}
		if hit != nil {
			return ErrBlocked
		}
		return nil
	}
	state := inspect.State{Context: ctx, Scan: scan, Decode: decode, Bytes: 2 * MaxFieldBytes, Values: inspect.MaxValues}
	return state.Document(doc, 0)
}

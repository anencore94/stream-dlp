package streamdlp

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"unicode/utf8"
)

// InspectJSON checks decoded keys, strings and number lexemes independently.
// Strings containing valid JSON objects or arrays are also checked decoded,
// including nested tool arguments. Reject ambiguous or oversized documents.
func (e *Engine) InspectJSON(ctx context.Context, doc []byte) error {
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
	remaining := 65536
	budget := MaxFieldBytes * 2
	var inspect func([]byte, int) error
	inspect = func(raw []byte, level int) error {
		budget -= len(raw)
		if level > 4 || budget < 0 {
			return ErrInvalid
		}
		d := json.NewDecoder(bytes.NewReader(raw))
		d.UseNumber()
		var value func(int) error
		scan := func(s string) error {
			hit, err := e.ScanChunks(ctx, []byte(s))
			if err != nil {
				return err
			}
			if hit != nil {
				return ErrBlocked
			}
			return nil
		}
		value = func(depth int) error {
			remaining--
			if remaining < 0 || depth > 32 {
				return ErrInvalid
			}
			if ctx.Err() != nil {
				return ctx.Err()
			}
			tok, err := d.Token()
			if err != nil {
				return ErrInvalid
			}
			switch t := tok.(type) {
			case json.Delim:
				if t != '{' && t != '[' {
					return ErrInvalid
				}
				var seen map[string]struct{}
				if t == '{' {
					seen = make(map[string]struct{})
				}
				for d.More() {
					if t == '{' {
						k, err := d.Token()
						key, ok := k.(string)
						if err != nil || !ok {
							return ErrInvalid
						}
						if _, dup := seen[key]; dup {
							return ErrInvalid
						}
						seen[key] = struct{}{}
						if err := scan(key); err != nil {
							return err
						}
					}
					if err := value(depth + 1); err != nil {
						return err
					}
				}
				if _, err = d.Token(); err != nil {
					return ErrInvalid
				}
			case string:
				if err := scan(t); err != nil {
					return err
				}
				b := bytes.TrimSpace([]byte(t))
				if len(b) > 0 && (b[0] == '{' || b[0] == '[') && json.Valid(b) {
					return inspect(b, level+1)
				}
			case json.Number:
				return scan(string(t))
			}
			return nil
		}
		if err := value(0); err != nil {
			return err
		}
		if _, err := d.Token(); err != io.EOF {
			return ErrInvalid
		}
		return nil
	}
	return inspect(doc, 0)
}

package streamdlp

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"unicode/utf8"
)

// A token's data is valid only until the next decoder operation. A number
// uses kind '0' regardless of its sign or spelling. Never parse it as a float.
type jsonTokens interface {
	next() (kind byte, data []byte, err error)
	more() bool
}

// InspectJSON checks decoded keys, strings and number lexemes independently.
// Strings containing valid JSON objects or arrays are also checked decoded,
// including nested tool arguments. Reject ambiguous or oversized documents.
// Do not modify doc during the call. No input slices are retained on return.
func (e *Engine) InspectJSON(ctx context.Context, doc []byte) error {
	return e.inspectJSON(ctx, doc, newJSONTokens)
}

func (e *Engine) inspectJSON(ctx context.Context, doc []byte, decode func([]byte) jsonTokens) error {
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
	var inspect func([]byte, int) error
	inspect = func(raw []byte, level int) error {
		budget -= len(raw)
		if level > 4 || budget < 0 {
			return ErrInvalid
		}
		// Embedded JSON gets a separate decoder. The outer token stays
		// valid until the nested inspection has finished.
		d := decode(raw)
		var value func(int) error
		value = func(depth int) error {
			remaining--
			if remaining < 0 || depth > 32 {
				return ErrInvalid
			}
			if err := ctx.Err(); err != nil {
				return err
			}
			kind, data, err := d.next()
			if err != nil {
				return ErrInvalid
			}
			switch kind {
			case '{', '[':
				var seen map[string]struct{}
				if kind == '{' {
					seen = make(map[string]struct{})
				}
				for d.more() {
					if kind == '{' {
						k, key, err := d.next()
						if err != nil || k != '"' {
							return ErrInvalid
						}
						// Only keys outlive a read. Compare decoded names, including escapes.
						if _, dup := seen[string(key)]; dup {
							return ErrInvalid
						}
						seen[string(key)] = struct{}{}
						if err := scan(key); err != nil {
							return err
						}
					}
					if err := value(depth + 1); err != nil {
						return err
					}
				}
				end, _, err := d.next()
				if err != nil || (kind == '{' && end != '}') || (kind == '[' && end != ']') {
					return ErrInvalid
				}
			case '"':
				if err := scan(data); err != nil {
					return err
				}
				b := bytes.TrimSpace(data)
				if len(b) > 0 && (b[0] == '{' || b[0] == '[') && json.Valid(b) {
					return inspect(b, level+1)
				}
			case '0':
				return scan(data)
			case 'n', 't', 'f':
				// JSON null and booleans have no field to scan.
			default:
				return ErrInvalid
			}
			return nil
		}
		if err := value(0); err != nil {
			return err
		}
		if _, _, err := d.next(); err != io.EOF {
			return ErrInvalid
		}
		return ctx.Err()
	}
	return inspect(doc, 0)
}

// Keep the encoding/json path for older Go builds and as a differential
// test oracle on toolchains that support borrowed tokens.
type compatTokens struct{ *json.Decoder }

func newCompatTokens(doc []byte) jsonTokens {
	d := json.NewDecoder(bytes.NewReader(doc))
	d.UseNumber()
	return compatTokens{d}
}

func (d compatTokens) more() bool { return d.More() }

func (d compatTokens) next() (byte, []byte, error) {
	t, err := d.Token()
	if err != nil {
		return 0, nil, err
	}
	switch v := t.(type) {
	case json.Delim:
		return byte(v), nil, nil
	case string:
		return '"', []byte(v), nil
	case json.Number:
		return '0', []byte(v), nil
	case bool:
		if v {
			return 't', nil, nil
		}
		return 'f', nil, nil
	case nil:
		return 'n', nil, nil
	default:
		return 0, nil, ErrInvalid
	}
}

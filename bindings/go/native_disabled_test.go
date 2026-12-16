//go:build !streamredact_native || !cgo || (!linux && !darwin)

package streamredact

import (
	"context"
	"errors"
	"testing"
)

func TestNativeRequiresExplicitBuild(t *testing.T) {
	e, err := NewNative(context.Background(), []byte(policy), 1)
	if e != nil || !errors.Is(err, ErrUnavailable) {
		t.Fatal("missing native library did not fail closed")
	}
}

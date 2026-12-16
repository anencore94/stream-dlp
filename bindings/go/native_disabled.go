//go:build !streamredact_native || !cgo || (!linux && !darwin)

package streamredact

import "context"

// NewNative requires a supported platform, cgo and the streamredact_native tag.
// An unconfigured binary never silently switches the requested backend.
func NewNative(context.Context, []byte, int) (*Engine, error) {
	return nil, ErrUnavailable
}

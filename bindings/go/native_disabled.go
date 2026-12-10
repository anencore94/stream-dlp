//go:build !streamdlp_native || !cgo || (!linux && !darwin)

package streamdlp

import "context"

// NewNative requires a supported platform, cgo and the streamdlp_native tag.
// An unconfigured binary never silently switches the requested backend.
func NewNative(context.Context, []byte, int) (*Engine, error) {
	return nil, ErrUnavailable
}

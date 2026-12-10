//go:build !go1.27 || !goexperiment.jsonv2

package inspect

func NewTokens(doc []byte) Tokens { return CompatTokens(doc) }

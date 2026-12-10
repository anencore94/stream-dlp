//go:build !go1.27 || !goexperiment.jsonv2

package streamdlp

func newJSONTokens(doc []byte) jsonTokens { return newCompatTokens(doc) }

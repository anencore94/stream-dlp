// Package kagentdlp guards the Google ADK model.LLM used by kagent Go models.
package kagentdlp

import (
	"context"
	"iter"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

// Model borrows an engine and checks each request when iteration begins.
// The host must treat the returned error as a refusal to dispatch.
type Model struct {
	Engine *dlp.Engine
	Next   model.LLM
}

var _ model.LLM = (*Model)(nil)

func (m *Model) Name() string { return m.Next.Name() }

func checkContent(engine *dlp.Engine, ctx context.Context, c *genai.Content) error {
	if c == nil || len(c.Parts) == 0 {
		return dlp.ErrInvalid
	}
	var size int
	for _, p := range c.Parts {
		if p == nil || p.InlineData != nil || p.FileData != nil || p.ExecutableCode != nil || p.CodeExecutionResult != nil ||
			p.ToolCall != nil || p.ToolResponse != nil || len(p.ThoughtSignature) != 0 ||
			(p.FunctionResponse != nil && len(p.FunctionResponse.Parts) != 0) {
			return dlp.ErrInvalid
		}
		if p.Text == "" && p.FunctionCall == nil && p.FunctionResponse == nil {
			return dlp.ErrInvalid
		}
		if len(p.Text) > dlp.MaxFieldBytes-size {
			return dlp.ErrInvalid
		}
		size += len(p.Text)
	}
	if len(c.Parts) > 1 && size > 0 {
		// Keep cross-part matches without building another copy of the text.
		field, err := engine.Begin(ctx)
		if err != nil {
			return err
		}
		defer field.Close()
		for _, part := range c.Parts {
			if err := field.Push(sdk.Bytes(part.Text)); err != nil {
				return err
			}
		}
		hit, err := field.Finish()
		if err != nil {
			return err
		}
		if hit != nil {
			return dlp.ErrBlocked
		}
	}
	return nil
}

func (m *Model) validate(ctx context.Context, req *model.LLMRequest) error {
	if m == nil || m.Next == nil || m.Engine == nil || req == nil || len(req.Contents) == 0 {
		return dlp.ErrInvalid
	}
	for _, c := range req.Contents {
		if err := checkContent(m.Engine, ctx, c); err != nil {
			return err
		}
	}
	if req.Config != nil && req.Config.SystemInstruction != nil {
		if err := checkContent(m.Engine, ctx, req.Config.SystemInstruction); err != nil {
			return err
		}
	}
	return nil
}

func (m *Model) check(ctx context.Context, req *model.LLMRequest) error {
	if err := m.validate(ctx, req); err != nil {
		return err
	}
	// Tools contains executable objects. ADK serializes their declarations in Config.
	var fields sdk.View
	if project(req, &fields) {
		return fields.Check(ctx, m.Engine)
	}
	return sdk.Serialized(ctx, m.Engine, req)
}

func (m *Model) GenerateContent(ctx context.Context, req *model.LLMRequest, stream bool) iter.Seq2[*model.LLMResponse, error] {
	return func(yield func(*model.LLMResponse, error) bool) {
		if err := m.check(ctx, req); err != nil {
			yield(nil, err)
			return
		}
		m.Next.GenerateContent(ctx, req, stream)(yield)
	}
}

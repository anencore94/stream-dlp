// Package kagentdlp guards the Google ADK model.LLM used by kagent Go models.
package kagentdlp

import (
	"context"
	"encoding/json"
	"iter"
	"strings"

	dlp "github.com/anencore94/stream-dlp/bindings/go"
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
	var joined strings.Builder
	for _, p := range c.Parts {
		if p == nil || p.InlineData != nil || p.FileData != nil || p.ExecutableCode != nil || p.CodeExecutionResult != nil ||
			p.ToolCall != nil || p.ToolResponse != nil || len(p.ThoughtSignature) != 0 ||
			(p.FunctionResponse != nil && len(p.FunctionResponse.Parts) != 0) {
			return dlp.ErrInvalid
		}
		if p.Text == "" && p.FunctionCall == nil && p.FunctionResponse == nil {
			return dlp.ErrInvalid
		}
		if len(p.Text) > dlp.MaxFieldBytes-joined.Len() {
			return dlp.ErrInvalid
		}
		joined.WriteString(p.Text)
	}
	if len(c.Parts) > 1 && joined.Len() > 0 {
		hit, err := engine.ScanChunks(ctx, []byte(joined.String()))
		if err != nil {
			return err
		}
		if hit != nil {
			return dlp.ErrBlocked
		}
	}
	return nil
}

func (m *Model) check(ctx context.Context, req *model.LLMRequest) error {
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
	// Tools contains executable objects. ADK serializes their declarations in Config.
	data, err := json.Marshal(req)
	if err != nil {
		return dlp.ErrInvalid
	}
	return m.Engine.InspectJSON(ctx, data)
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

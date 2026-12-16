package kagentdlp

import (
	"context"
	"errors"
	"iter"
	"os"
	"testing"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

type spy struct{ calls int }

func (*spy) Name() string { return "spy" }
func (s *spy) GenerateContent(context.Context, *model.LLMRequest, bool) iter.Seq2[*model.LLMResponse, error] {
	s.calls++
	return func(yield func(*model.LLMResponse, error) bool) { yield(&model.LLMResponse{}, nil) }
}

func TestNoDispatchBeforeVerdict(t *testing.T) {
	ctx := context.Background()
	policy := []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`)
	var e *dlp.Engine
	var err error
	if os.Getenv("STREAMREDACT_TEST_BACKEND") == "native" {
		e, err = dlp.NewNative(ctx, policy, 1)
	} else {
		var wasm []byte
		wasm, err = os.ReadFile(os.Getenv("STREAMREDACT_WASM"))
		if err == nil {
			e, err = dlp.New(ctx, wasm, policy, 1)
		}
	}
	if err != nil {
		t.Fatal(err)
	}
	defer e.Close()
	next := &spy{}
	m := Model{Engine: e, Next: next}
	req := &model.LLMRequest{Contents: []*genai.Content{{Role: "user", Parts: []*genai.Part{{Text: "public"}}}}}
	for _, stream := range []bool{false, true} {
		for _, tc := range []struct {
			parts []*genai.Part
			want  error
		}{
			{[]*genai.Part{{Text: "DEMO-12"}, {Text: "3456"}}, dlp.ErrBlocked},
			{[]*genai.Part{{FunctionCall: &genai.FunctionCall{Name: "read", Args: map[string]any{"x": "DEMO-123456"}}}}, dlp.ErrBlocked},
			{[]*genai.Part{{FunctionResponse: &genai.FunctionResponse{Name: "read", Response: map[string]any{"result": "DEMO-123456"}}}}, dlp.ErrBlocked},
			{[]*genai.Part{{InlineData: &genai.Blob{Data: []byte("raw")}}}, dlp.ErrInvalid},
			{[]*genai.Part{{Text: "hello"}}, nil},
		} {
			// A rewrite after obtaining the lazy iterator must still be inspected.
			it := m.GenerateContent(ctx, req, stream)
			req.Contents[0].Parts = tc.parts
			before, n := next.calls, 0
			for _, err := range it {
				n++
				if !errors.Is(err, tc.want) {
					t.Fatalf("got %v, want %v", err, tc.want)
				}
			}
			if n != 1 || (next.calls != before) != (tc.want == nil) {
				t.Fatal("wrong model dispatch count")
			}
		}
	}
}

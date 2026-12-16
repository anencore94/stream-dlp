package kagentdlp

import (
	"context"
	"errors"
	"testing"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/anencore94/streamredact/bindings/go/internal/sdktest"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

func transcript(text string) *model.LLMRequest {
	return &model.LLMRequest{Model: "demo", Contents: []*genai.Content{
		{Role: "user", Parts: []*genai.Part{{Text: "read file"}}},
		{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{Name: "read_file", ID: "123", Args: map[string]any{"path": "README.md"}}}}},
		{Role: "user", Parts: []*genai.Part{{FunctionResponse: &genai.FunctionResponse{Name: "read_file", ID: "123", Response: map[string]any{"result": text}}}}},
	}}
}

func TestDirectFields(t *testing.T) {
	e := sdktest.Engine(t, 1)
	m := Model{Engine: e, Next: &spy{}}
	ctx := context.Background()
	for _, text := range []string{"", "한글\n<&>", "DEMO-123456", `{"a":"DEMO-\u003123456"}`, `{"x":1,"\u0078":2}`} {
		r := transcript(text)
		r.Config = &genai.GenerateContentConfig{SystemInstruction: &genai.Content{Parts: []*genai.Part{{Text: "safe"}}}}
		r.Contents[0].Parts[0].Thought = true
		r.Contents[0].Parts[0].PartMetadata = map[string]any{"z": "last", "": "empty key", "a": "first"}
		r.Contents[1].Parts[0].FunctionCall.WillContinue = new(bool)
		r.Contents[2].Parts[0].FunctionResponse.WillContinue = new(bool)
		r.Contents[2].Parts[0].FunctionResponse.Scheduling = "SILENT"
		var v sdk.View
		if !project(r, &v) {
			t.Fatal("unexpected fallback", directSDK)
		}
		sdktest.Match(t, r, &v)
		if got, want := m.check(ctx, r), sdk.Serialized(ctx, e, r); !errors.Is(got, want) {
			t.Fatalf("direct %v, JSON %v", got, want)
		}
	}
	r := transcript("public")
	var v sdk.View
	if !project(r, &v) {
		t.Fatal("unexpected fallback")
	}
	sdktest.Match(t, r, &v)
}

func TestJoinedTextAndFieldBoundaries(t *testing.T) {
	m := Model{Engine: sdktest.Engine(t, 1), Next: &spy{}}
	r := transcript("public")
	// The additional concatenation check applies within a single content,
	// even when a tool part sits between two text parts.
	r.Contents[0].Parts = []*genai.Part{{Text: "DEMO-12"}, {FunctionCall: &genai.FunctionCall{Name: "read"}}, {Text: "3456"}}
	if err := m.check(context.Background(), r); !errors.Is(err, dlp.ErrBlocked) {
		t.Fatal(err)
	}
	r.Contents[0].Parts = r.Contents[0].Parts[:1]
	r.Contents[1].Parts = []*genai.Part{{Text: "3456"}}
	if err := m.check(context.Background(), r); err != nil {
		t.Fatal(err)
	}
}

func TestSerializedFallback(t *testing.T) {
	e := sdktest.Engine(t, 1)
	m := Model{Engine: e, Next: &spy{}}
	for i := 0; i < 4; i++ {
		r := transcript("public")
		switch i {
		case 0:
			r.Config = &genai.GenerateContentConfig{StopSequences: []string{"DEMO-123456"}}
		case 1:
			r.Contents[2].Parts[0].FunctionResponse.Response["nested"] = map[string]any{"x": "DEMO-123456"}
		case 2:
			r.Contents[1].Parts[0].FunctionCall.Args["number"] = int64(4111111111111111)
		case 3:
			r.Contents[0].Parts[0].PartMetadata = map[string]any{"invalid": make(chan int)}
		}
		if project(r, &sdk.View{}) {
			t.Fatal("unsupported projection", i)
		}
		got := m.check(context.Background(), r)
		if got == nil || !errors.Is(got, sdk.Serialized(context.Background(), e, r)) {
			t.Fatal(i, got)
		}
	}
}

func fixture(e *dlp.Engine, text string) sdktest.Paths {
	ctx := context.Background()
	r := transcript(text)
	m := Model{Engine: e, Next: &spy{}}
	if !project(r, &sdk.View{}) {
		panic("kagent benchmark would use fallback")
	}
	return sdktest.Paths{
		Serialized: func() error {
			if err := m.validate(ctx, r); err != nil {
				return err
			}
			return sdk.Serialized(ctx, e, r)
		},
		Direct: func() error { return m.check(ctx, r) },
	}
}

func BenchmarkSDK(b *testing.B) { sdktest.Benchmark(b, fixture) }

func TestSDKLoad(t *testing.T) { sdktest.Load(t, fixture) }

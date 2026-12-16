package bifrostdlp

import (
	"context"
	"errors"
	"strings"
	"testing"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/anencore94/streamredact/bindings/go/internal/sdktest"
	"github.com/maximhq/bifrost/core/schemas"
)

func transcript(text string) *schemas.BifrostChatRequest {
	name, id, kind := "read_file", "123", "function"
	r := chat("read file")
	r.Input = append(r.Input, schemas.ChatMessage{Role: "assistant", ChatAssistantMessage: &schemas.ChatAssistantMessage{
		ToolCalls: []schemas.ChatAssistantMessageToolCall{{ID: &id, Type: &kind, Index: 17, Function: schemas.ChatAssistantMessageToolCallFunction{
			Name: &name, Arguments: `{"path":"README.md"}`,
		}}},
	}}, schemas.ChatMessage{Role: "tool", Content: &schemas.ChatMessageContent{ContentStr: &text},
		ChatToolMessage: &schemas.ChatToolMessage{ToolCallID: &id}})
	return r
}

func TestDirectFields(t *testing.T) {
	e := sdktest.Engine(t, 1)
	ctx, cancel := schemas.NewBifrostContextWithCancel(context.Background())
	defer cancel()
	for _, text := range []string{"", "한글\n<&>", "DEMO-123456", `{"a":"DEMO-\u003123456"}`, `{"x":1,"\u0078":2}`} {
		r := transcript(text)
		r.Input[0].Name = &text
		r.Input[1].Reasoning = &text
		r.Input[1].Refusal = &text
		r.Fallbacks[0].KeyID = "key"
		r.Input[2].IsError = new(bool)
		var v sdk.View
		if !project(r, &v) {
			t.Fatal("unexpected fallback", directSDK)
		}
		sdktest.Match(t, r, &v)
		if got, want := inspectChat(ctx, e, r), sdk.Serialized(ctx, e, r); !errors.Is(got, want) {
			t.Fatalf("direct %v, JSON %v", got, want)
		}
	}
	for _, r := range []*schemas.BifrostChatRequest{chat("public"), transcript("public"), {Input: []schemas.ChatMessage{{Content: &schemas.ChatMessageContent{}}}}} {
		var v sdk.View
		if !project(r, &v) {
			t.Fatal("unexpected fallback")
		}
		sdktest.Match(t, r, &v)
	}
}

func TestSerializedFallback(t *testing.T) {
	e := sdktest.Engine(t, 1)
	for i := 0; i < 4; i++ {
		r := transcript("DEMO-123456")
		switch i {
		case 0:
			r.Params = &schemas.ChatParameters{}
		case 1:
			r.Input[1].Context = []byte(`{"k":"DEMO-123456"}`)
		case 2:
			r.Model = "\xff"
		case 3:
			r.Model = strings.Repeat("x", 3<<20)
		}
		if project(r, &sdk.View{}) {
			t.Fatal("unsupported projection", i)
		}
		got := inspectChat(context.Background(), e, r)
		if !errors.Is(got, dlp.ErrBlocked) || !errors.Is(got, sdk.Serialized(context.Background(), e, r)) {
			t.Fatal(i, got)
		}
	}
}

func fixture(e *dlp.Engine, text string) sdktest.Paths {
	ctx, _ := schemas.NewBifrostContextWithCancel(context.Background())
	r := transcript(text)
	req := &schemas.BifrostRequest{RequestType: schemas.ChatCompletionRequest, ChatRequest: r}
	if !project(r, &sdk.View{}) {
		panic("Bifrost benchmark would use fallback")
	}
	return sdktest.Paths{
		Serialized: func() error {
			if !inspectable(ctx, req) {
				return dlp.ErrInvalid
			}
			return sdk.Serialized(ctx, e, r)
		},
		Direct: func() error {
			if !inspectable(ctx, req) {
				return dlp.ErrInvalid
			}
			return inspectChat(ctx, e, r)
		},
	}
}

func BenchmarkSDK(b *testing.B) { sdktest.Benchmark(b, fixture) }

func TestSDKLoad(t *testing.T) { sdktest.Load(t, fixture) }

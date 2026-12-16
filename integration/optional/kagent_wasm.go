// Run from the pinned kagent checkout with scripts/check-kagent-wasm.sh.
// No Python, provider account, real model or outbound network call is used at runtime.
package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"time"

	dlp "github.com/anencore94/streamredact/bindings/go"
	guard "github.com/anencore94/streamredact/bindings/go/kagent"
	"github.com/kagent-dev/kagent/go/adk/pkg/models"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	policy := []byte(`{"dlp_patterns":["DEMO-[0-9]{6}"]}`)
	var e *dlp.Engine
	var err error
	if os.Getenv("STREAMREDACT_TEST_BACKEND") == "native" {
		e, err = dlp.NewNative(ctx, policy, 2)
	} else {
		var wasm []byte
		wasm, err = os.ReadFile(os.Getenv("STREAMREDACT_WASM"))
		if err == nil {
			e, err = dlp.New(ctx, wasm, policy, 2)
		}
	}
	if err != nil {
		panic(err)
	}
	defer e.Close()
	var calls, received atomic.Int64
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(r.Body)
		if err != nil {
			panic(err)
		}
		calls.Add(1)
		received.Add(int64(len(body)))
		if !strings.Contains(string(body), "public README") || r.URL.Path != "/v1/chat/completions" {
			w.WriteHeader(400)
			return
		}
		if strings.Contains(string(body), `"stream":true`) {
			w.Header().Set("Content-Type", "text/event-stream")
			fmt.Fprintln(w, `data: {"id":"test","object":"chat.completion.chunk","created":1,"model":"demo","choices":[{"index":0,"delta":{"role":"assistant","content":"ok"}}]}`)
			fmt.Fprintln(w)
			fmt.Fprintln(w, `data: {"id":"test","object":"chat.completion.chunk","created":1,"model":"demo","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}`)
			fmt.Fprintln(w)
			fmt.Fprintln(w, "data: [DONE]")
			fmt.Fprintln(w)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"id":"test","created":1,"object":"chat.completion","model":"demo","choices":[{"index":0,"message":{"role":"assistant","content":"ok"},"finish_reason":"stop"}]}`)
	}))
	defer srv.Close()
	next, err := models.NewOpenAIModel(ctx, &models.OpenAIConfig{Model: "demo", APIKey: "loopback-only", BaseUrl: srv.URL + "/v1", APIFormat: models.OpenAIAPIFormatChatCompletions})
	if err != nil {
		panic(err)
	}
	wrapped := &guard.Model{Engine: e, Next: next}
	send := func(stream bool, arg, result string) error {
		req := &model.LLMRequest{Contents: []*genai.Content{
			{Role: "user", Parts: []*genai.Part{{Text: "Summarize the file"}}},
			{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{Name: "read_file", ID: "a1", Args: map[string]any{"path": arg}}}}},
			{Role: "user", Parts: []*genai.Part{{FunctionResponse: &genai.FunctionResponse{Name: "read_file", ID: "a1", Response: map[string]any{"result": result}}}}},
		}}
		got := false
		for response, err := range wrapped.GenerateContent(ctx, req, stream) {
			if err != nil {
				return err
			}
			if response.Content != nil {
				for _, part := range response.Content.Parts {
					if part.Text == "ok" {
						got = true
					}
				}
			}
		}
		if !got {
			return errors.New("missing model response")
		}
		return nil
	}
	for _, stream := range []bool{false, true} {
		start := calls.Load()
		if err := send(stream, "README.md", "public README"); err != nil {
			panic(err)
		}
		n := received.Load()
		if n == 0 || calls.Load() != start+1 {
			panic("clean request missing")
		}
		denied := [][2]string{
			{"DEMO-123456", "public README"},
			{"README.md", strings.Repeat("x", 65535) + "DEMO-123456"},
			{"README.md", `{"nested":"DEMO-\u003123456"}`},
			{"README.md", strings.Repeat("x", (1<<20)-11) + "DEMO-123456"},
		}
		for _, tc := range denied {
			if err := send(stream, tc[0], tc[1]); !errors.Is(err, dlp.ErrBlocked) {
				panic(fmt.Errorf("expected denial: %v", err))
			}
			if calls.Load() != start+1 || received.Load() != n {
				panic("blocked input reached provider")
			}
		}
		fmt.Printf("kagent stream=%v: clean allowed once, %d denials added 0 requests and 0 body bytes\n", stream, len(denied))
	}
}

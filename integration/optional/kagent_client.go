// Exercise the model implementation and MCP transport used by kagent v1.0.1.
// The test driver supplies only loopback URLs and an ephemeral mock credential.
package main

import (
	"context"
	"fmt"
	"os"
	"strings"
	"time"

	"github.com/kagent-dev/kagent/go/adk/pkg/models"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

func main() {
	ctx, cancel := context.WithTimeout(context.Background(), 40*time.Second)
	defer cancel()
	client := mcp.NewClient(&mcp.Implementation{Name: "reader", Version: "1"}, nil)
	session, err := client.Connect(ctx, &mcp.StreamableClientTransport{Endpoint: os.Args[1]}, nil)
	if err != nil {
		panic(err)
	}
	defer session.Close()
	tools, err := session.ListTools(ctx, nil)
	if err != nil || len(tools.Tools) != 1 || tools.Tools[0].Name != "read_file" {
		panic(fmt.Errorf("tool discovery failed: %v", err))
	}
	read := func(path string) (*mcp.CallToolResult, error) {
		return session.CallTool(ctx, &mcp.CallToolParams{Name: "read_file", Arguments: map[string]any{"path": path}})
	}
	result, err := read("README.md")
	if err != nil || len(result.Content) == 0 {
		panic(fmt.Errorf("clean read: %v", err))
	}
	text := result.Content[0].(*mcp.TextContent).Text
	if text != "public text" {
		panic("unexpected tool result")
	}
	for _, path := range []string{"WHEEL-123456", "private.txt"} {
		denied, err := read(path)
		if err != nil || !denied.IsError || len(denied.Content) != 1 ||
			denied.Content[0].(*mcp.TextContent).Text != "Blocked by DLP policy" {
			panic("expected MCP denial")
		}
	}

	if retry, err := read("README.md"); err != nil || retry.IsError {
		panic("clean read failed after denial")
	}

	llm, err := models.NewOpenAIModel(ctx, &models.OpenAIConfig{
		BaseUrl: os.Args[2], Model: "demo", APIKey: os.Getenv("MOCK_CLIENT_KEY"),
		APIFormat: models.OpenAIAPIFormatChatCompletions,
	})
	if err != nil {
		panic(err)
	}
	send := func(output string, stream bool) error {
		req := &model.LLMRequest{
			Contents: []*genai.Content{
				{Role: "user", Parts: []*genai.Part{{Text: "Summarize README.md"}}},
				{Role: "model", Parts: []*genai.Part{{FunctionCall: &genai.FunctionCall{ID: "c1", Name: "read_file", Args: map[string]any{"path": "README.md"}}}}},
				{Role: "user", Parts: []*genai.Part{{FunctionResponse: &genai.FunctionResponse{ID: "c1", Name: "read_file", Response: map[string]any{"result": output}}}}},
			},
			Config: &genai.GenerateContentConfig{Tools: []*genai.Tool{{FunctionDeclarations: []*genai.FunctionDeclaration{{
				Name: "read_file", ParametersJsonSchema: map[string]any{"type": "object", "properties": map[string]any{"path": map[string]any{"type": "string"}}},
			}}}}},
		}
		gotText := false
		for response, err := range llm.GenerateContent(ctx, req, stream) {
			if err != nil {
				return err
			}
			if response.ErrorCode != "" {
				return fmt.Errorf("%s: %s", response.ErrorCode, response.ErrorMessage)
			}
			if response.Content != nil {
				for _, part := range response.Content.Parts {
					if part.Text == "ok" {
						gotText = true
					}
				}
			}
		}
		if !gotText {
			panic("missing model response")
		}
		return nil
	}
	for _, stream := range []bool{false, true} {
		if err := send(text, stream); err != nil {
			panic(err)
		}
		if err := send("WHEEL-123456", stream); err == nil || !strings.Contains(err.Error(), "400") {
			panic(fmt.Errorf("expected model denial: %v", err))
		}
	}
}

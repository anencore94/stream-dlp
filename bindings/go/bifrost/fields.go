package bifrostdlp

import (
	"context"
	"strconv"

	dlp "github.com/anencore94/streamredact/bindings/go"
	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"github.com/maximhq/bifrost/core/schemas"
)

var directSDK = sdk.Pinned("github.com/maximhq/bifrost/core", "v1.18.0")

// project mirrors the concrete JSON shapes accepted by inspectable. In
// particular, ChatMessage flattens the tool and assistant substructures.
func project(r *schemas.BifrostChatRequest, v *sdk.View) bool {
	if !directSDK || r.Params != nil {
		return false
	}
	v.Item()
	v.Text("provider", string(r.Provider))
	v.Text("model", r.Model)
	v.Key("input")
	for i := range r.Input {
		if !v.Ready() {
			return false
		}
		m := &r.Input[i]
		v.Item()
		v.Pointer("name", m.Name)
		v.Optional("role", string(m.Role))
		if m.Content == nil || m.Content.ContentStr == nil {
			v.Key("content")
		} else {
			v.Text("content", *m.Content.ContentStr)
		}
		if t := m.ChatToolMessage; t != nil {
			v.Pointer("tool_call_id", t.ToolCallID)
			if t.IsError != nil {
				v.Key("is_error")
			}
		}
		if a := m.ChatAssistantMessage; a != nil {
			if len(a.ReasoningDetails) != 0 || len(a.Annotations) != 0 || len(a.Context) != 0 {
				return false
			}
			if a.Refusal == nil {
				v.Key("refusal")
			} else {
				v.Text("refusal", *a.Refusal)
			}
			v.Pointer("reasoning", a.Reasoning)
			if len(a.ToolCalls) > 0 {
				v.Key("tool_calls")
			}
			for j := range a.ToolCalls {
				t := &a.ToolCalls[j]
				if !v.Ready() || len(t.ExtraContent) > 0 || t.CacheControl != nil {
					return false
				}
				v.Item()
				// The decimal index is also a policy-visible field.
				v.Text("index", strconv.Itoa(int(t.Index)))
				v.Pointer("type", t.Type)
				v.Pointer("id", t.ID)
				v.Key("function")
				v.Pointer("name", t.Function.Name)
				v.Text("arguments", t.Function.Arguments)
			}
			// The SDK emits the same reasoning twice under different names.
			v.Pointer("reasoning_content", a.Reasoning)
		}
	}
	if len(r.Fallbacks) > 0 {
		v.Key("fallbacks")
	}
	for _, f := range r.Fallbacks {
		if !v.Ready() {
			return false
		}
		v.Item()
		v.Text("provider", string(f.Provider))
		v.Text("model", f.Model)
		v.Optional("key_id", f.KeyID)
	}
	return v.Ready()
}

func inspectChat(ctx context.Context, engine *dlp.Engine, r *schemas.BifrostChatRequest) error {
	var fields sdk.View
	if project(r, &fields) {
		return fields.Check(ctx, engine)
	}
	return sdk.Serialized(ctx, engine, r)
}

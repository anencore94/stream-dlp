package kagentdlp

import (
	"reflect"
	"sort"

	"github.com/anencore94/streamredact/bindings/go/internal/sdk"
	"google.golang.org/adk/v2/model"
	"google.golang.org/genai"
)

var directSDK = sdk.Pinned("google.golang.org/adk/v2", "v2.6.0") && sdk.Pinned("google.golang.org/genai", "v1.77.0")

// Tool maps are arbitrary Go values. Only plain strings use this path.
// Preserve the JSON encoder's sorted key order, including empty keys.
func stringMap(v *sdk.View, key string, data map[string]any) bool {
	if len(data) == 0 {
		return true
	}
	if len(data) > 256 {
		return false
	}
	v.Key(key)
	names := make([]string, 0, len(data))
	for name, value := range data {
		if _, ok := value.(string); !ok {
			return false
		}
		names = append(names, name)
	}
	sort.Strings(names)
	for _, name := range names {
		v.Text(name, data[name].(string))
	}
	return v.Ready()
}

// Called only after checkContent has validated each part and checked the
// concatenated text. Keep the JSON names, case and omission rules intact.
func contentFields(v *sdk.View, c *genai.Content) bool {
	v.Key("parts")
	for _, p := range c.Parts {
		if !v.Ready() || p.MediaResolution != nil || p.VideoMetadata != nil || p.AudioTranscription != nil || p.SpeechMetadata != nil {
			return false
		}
		v.Item()
		if f := p.FunctionCall; f != nil {
			if len(f.PartialArgs) != 0 {
				return false
			}
			v.Key("functionCall")
			v.Optional("id", f.ID)
			if !stringMap(v, "args", f.Args) {
				return false
			}
			v.Optional("name", f.Name)
			if f.WillContinue != nil {
				v.Key("willContinue")
			}
		}
		if f := p.FunctionResponse; f != nil {
			v.Key("functionResponse")
			if f.WillContinue != nil {
				v.Key("willContinue")
			}
			v.Optional("scheduling", string(f.Scheduling))
			v.Optional("id", f.ID)
			v.Optional("name", f.Name)
			if !stringMap(v, "response", f.Response) {
				return false
			}
		}
		v.Optional("text", p.Text)
		if p.Thought {
			v.Key("thought")
		}
		if !stringMap(v, "partMetadata", p.PartMetadata) {
			return false
		}
		v.Optional("mediaProcessing", string(p.MediaProcessing))
	}
	v.Optional("role", c.Role)
	return v.Ready()
}

func project(req *model.LLMRequest, v *sdk.View) bool {
	if !directSDK {
		return false
	}
	v.Item()
	v.Text("Model", req.Model)
	v.Key("Contents")
	for _, c := range req.Contents {
		v.Item()
		if !contentFields(v, c) {
			return false
		}
	}
	// ADK emits Config even when null. A populated generation option or
	// tool declaration requires the full serializer.
	v.Key("Config")
	if req.Config != nil {
		cfg := *req.Config
		cfg.SystemInstruction = nil
		if !reflect.ValueOf(cfg).IsZero() {
			return false
		}
		if c := req.Config.SystemInstruction; c != nil {
			v.Key("systemInstruction")
			if !contentFields(v, c) {
				return false
			}
		}
	}
	return v.Ready()
}

package controller

import (
	"bytes"
	"encoding/json"
	"net/http"
	"os"
	"path/filepath"
	"testing"
)

func TestProfileRejectsNonIPv4LoopbackBindings(t *testing.T) {
	for _, host := range []string{"", "0.0.0.0", "::", "::1", "192.0.2.10", "example.test"} {
		t.Run(host, func(t *testing.T) {
			if _, err := loopbackHost(host); err == nil {
				t.Errorf("unsupported host %q was accepted", host)
			}
		})
	}
	for _, host := range []string{"127.0.0.1", "localhost"} {
		if result, err := loopbackHost(host); err != nil || result != "127.0.0.1" {
			t.Errorf("supported host %q: result=%q error=%v", host, result, err)
		}
	}
}

func TestStartupRevalidatesCurrentProfileBeforeChangingChildren(t *testing.T) {
	for name, change := range map[string]func(map[string]any, string){
		"public-core":      func(value map[string]any, _ string) { value["api_ip"] = "0.0.0.0" },
		"public-panel":     func(value map[string]any, _ string) { value["webui"].(map[string]any)["ip"] = "0.0.0.0" },
		"legacy-login":     func(value map[string]any, _ string) { value["login"] = map[string]any{"enable": true} },
		"string-login":     func(value map[string]any, _ string) { value["login"] = map[string]any{"enable": "false"} },
		"null-login":       func(value map[string]any, _ string) { value["login"] = map[string]any{"enable": nil} },
		"missing-database": func(value map[string]any, _ string) { delete(value, "database") },
		"absent-database": func(value map[string]any, root string) {
			value["database"] = map[string]any{"path": filepath.Join(root, "must-not-create.db")}
		},
		"directory-database": func(value map[string]any, root string) { value["database"] = map[string]any{"path": root} },
		"blank-database":     func(value map[string]any, _ string) { value["database"] = map[string]any{"path": "  "} },
	} {
		for _, action := range []string{"start", "restart"} {
			t.Run(name+"/"+action, func(t *testing.T) {
				server, manager := fixture(t, "http://127.0.0.1:1", "", false)
				raw, err := os.ReadFile(server.settings.ConfigPath)
				if err != nil {
					t.Fatal(err)
				}
				var value map[string]any
				if err = json.Unmarshal(raw, &value); err != nil {
					t.Fatal(err)
				}
				value["chatgpt"] = map[string]any{"character_id": "kept-custom-id", "channel": "kept-custom-channel"}
				change(value, server.settings.Root)
				raw, err = json.Marshal(value)
				if err != nil {
					t.Fatal(err)
				}
				if err = os.WriteFile(server.settings.ConfigPath, raw, 0600); err != nil {
					t.Fatal(err)
				}
				response := request(server, "POST", "/api/process", `{"action":"`+action+`"}`, nil)
				if response.Code != http.StatusUnprocessableEntity || manager.starts != 0 || manager.stops != 0 {
					t.Errorf("invalid current profile changed children: HTTP=%d starts=%d stops=%d body=%s", response.Code, manager.starts, manager.stops, response.Body.String())
				}
				after, err := os.ReadFile(server.settings.ConfigPath)
				if err != nil || !bytes.Equal(raw, after) {
					t.Error("startup changed the saved profile")
				}
				if _, err = os.Stat(filepath.Join(server.settings.Root, "must-not-create.db")); !os.IsNotExist(err) {
					t.Error("startup created a replacement database")
				}
			})
		}
	}
}

func TestPlanAcceptsExistingRelativeDatabaseWithoutChangingRoleFields(t *testing.T) {
	server, _ := fixture(t, "http://127.0.0.1:1", "", false)
	raw, err := os.ReadFile(server.settings.ConfigPath)
	if err != nil {
		t.Fatal(err)
	}
	var value map[string]any
	if err = json.Unmarshal(raw, &value); err != nil {
		t.Fatal(err)
	}
	value["database"] = map[string]any{"path": "fixture.db"}
	value["login"] = map[string]any{"enable": false}
	value["webui"].(map[string]any)["ip"] = "localhost"
	value["api_ip"] = "localhost"
	value["small_character"] = map[string]any{"character_id": "pet-custom", "channel": "offline-custom", "preset": "retained"}
	raw, err = json.Marshal(value)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(server.settings.ConfigPath, raw, 0600); err != nil {
		t.Fatal(err)
	}
	if _, err = makePlan(server.settings.Root, server.settings.ConfigPath, "not-executed", "127.0.0.1:18081", nil); err != nil {
		t.Fatal(err)
	}
	after, err := os.ReadFile(server.settings.ConfigPath)
	if err != nil || !bytes.Equal(raw, after) {
		t.Error("planning rewrote identities or configuration")
	}
}

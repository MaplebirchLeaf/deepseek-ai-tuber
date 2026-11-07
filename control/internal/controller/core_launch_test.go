package controller

import (
	"context"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
	"time"
)

func fixtureCoreBinary(t *testing.T, root string) string {
	t.Helper()
	path := filepath.Join(root, "rust", "broadcaster-core", "target", "release", "deepseek-broadcaster")
	if err := os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(path, []byte("offline test fixture, never executed\n"), 0700); err != nil {
		t.Fatal(err)
	}
	return path
}

func TestPlanStartsRustDirectlyAndKeepsOwnedMainIdentity(t *testing.T) {
	s, _ := fixture(t, "http://127.0.0.1:1", "", false)
	env := []string{"PULSE_SINK=dafeiyu_stream", "LUNA_LINUX_LIPSYNC=1"}
	p, err := makePlan(s.settings.Root, s.settings.ConfigPath, "trusted-python", "127.0.0.1:18081", env)
	if err != nil {
		t.Fatal(err)
	}
	main := p.Programs[len(p.Programs)-1]
	wantBinary := filepath.Join(s.settings.Root, "rust", "broadcaster-core", "target", "release", "deepseek-broadcaster")
	wantArgs := []string{"--root", s.settings.Root, "--config", s.settings.ConfigPath, "--python", "trusted-python", "--port", "18082"}
	if main.Name != "main" || main.Executable != wantBinary || main.Dir != s.settings.Root || !reflect.DeepEqual(main.Args, wantArgs) || !reflect.DeepEqual(main.Env, env) {
		t.Fatalf("Rust must own the supervised main PID: %#v", main)
	}
}

func TestMissingOrInvalidRustBinaryNeverFallsBackToPython(t *testing.T) {
	for _, kind := range []string{"missing", "directory", "not-executable"} {
		t.Run(kind, func(t *testing.T) {
			s, manager := fixture(t, "http://127.0.0.1:1", "", false)
			path := filepath.Join(s.settings.Root, "rust", "broadcaster-core", "target", "release", "deepseek-broadcaster")
			if err := os.Remove(path); err != nil {
				t.Fatal(err)
			}
			if kind == "directory" {
				if err := os.Mkdir(path, 0700); err != nil {
					t.Fatal(err)
				}
			} else if kind == "not-executable" {
				if err := os.WriteFile(path, []byte("fixture"), 0600); err != nil {
					t.Fatal(err)
				}
			}
			response := request(s, "POST", "/api/process", `{"action":"restart"}`, nil)
			if response.Code != 422 || manager.starts != 0 || manager.stops != 0 || !strings.Contains(response.Body.String(), "tools/build_core.sh") {
				t.Fatalf("invalid Rust binary changed children or hid recovery instructions: %d %s", response.Code, response.Body.String())
			}
		})
	}
}

func TestCoreReadinessRequiresRustBackend(t *testing.T) {
	for _, backend := range []string{"rust", "python", "", "bad-json"} {
		t.Run(backend, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != "/runtime/status" {
					t.Errorf("unexpected probe: %s", r.URL.Path)
				}
				if backend == "bad-json" {
					_, _ = fmt.Fprint(w, "not-json")
					return
				}
				_, _ = fmt.Fprintf(w, `{"code":200,"data":{"brain_backend":%q}}`, backend)
			}))
			defer server.Close()
			s, _ := fixture(t, "http://127.0.0.1:1", "", false)
			ctx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
			defer cancel()
			if got := s.waitCore(ctx, server.URL); got != (backend == "rust") {
				t.Errorf("backend %q accepted=%v", backend, got)
			}
		})
	}
}

func TestStageSignalsSharePrivateStateOutsideTheCheckout(t *testing.T) {
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	t.Setenv("LUNA_STAGE_SIGNAL_DIR", "")
	root := t.TempDir()
	state, err := StateDirectory(root)
	if err != nil {
		t.Fatal(err)
	}
	want := "LUNA_STAGE_SIGNAL_DIR=" + filepath.Join(state, "stage-signals")
	if !slices.Contains(Environment(root, "fixture.json"), want) {
		t.Fatal("stage and media must share volatile signals outside the checkout")
	}
	custom := filepath.Join(t.TempDir(), "isolated-signals")
	t.Setenv("LUNA_STAGE_SIGNAL_DIR", custom)
	if !slices.Contains(Environment(root, "fixture.json"), "LUNA_STAGE_SIGNAL_DIR="+custom) {
		t.Fatal("explicit rehearsal signal directory was overwritten")
	}
}

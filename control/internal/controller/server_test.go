package controller

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"

	"dafeiyu.local/control/internal/supervisor"
)

type fakeSupervisor struct {
	states        map[string]supervisor.ChildState
	starts, stops int
}

func (m *fakeSupervisor) Status() (map[string]supervisor.ChildState, error) { return m.states, nil }
func (m *fakeSupervisor) Start([]supervisor.Program) error {
	m.starts++
	return supervisor.ErrAlreadyRunning
}
func (m *fakeSupervisor) Stop() error {
	m.stops++
	m.states = map[string]supervisor.ChildState{}
	return nil
}

func fixture(t *testing.T, worker, core string, running bool) (*Server, *fakeSupervisor) {
	t.Helper()
	root := t.TempDir()
	fixtureCoreBinary(t, root)
	path := filepath.Join(root, "profile.json")
	port := 18082
	if core != "" {
		u, _ := url.Parse(core)
		port, _ = strconv.Atoi(u.Port())
	}
	database := filepath.Join(root, "fixture.db")
	if err := os.WriteFile(database, []byte("SQLite format 3\x00"), 0600); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(map[string]any{"webui": map[string]any{"ip": "127.0.0.1", "port": 18081}, "api_ip": "127.0.0.1", "api_port": port, "coordination_program": []any{}, "database": map[string]any{"path": database}})
	if err := os.WriteFile(path, raw, 0600); err != nil {
		t.Fatal(err)
	}
	manager := &fakeSupervisor{states: map[string]supervisor.ChildState{"main": {Running: running, PID: 321}}}
	s, err := New(Settings{Root: root, ConfigPath: path, Python: "python3", PublicAddress: "127.0.0.1:18081", WorkerURL: worker, WorkerToken: "private-token", Manager: manager})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(s.client.CloseIdleConnections)
	return s, manager
}

func request(s *Server, method, path, body string, headers map[string]string) *httptest.ResponseRecorder {
	r := httptest.NewRequest(method, "http://127.0.0.1:18081"+path, strings.NewReader(body))
	r.RemoteAddr = "127.0.0.1:40000"
	if method != "GET" {
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("X-Dafeiyu-Operator", "1")
	}
	for key, value := range headers {
		r.Header.Set(key, value)
	}
	w := httptest.NewRecorder()
	s.ServeHTTP(w, r)
	return w
}

func TestWorkerForwardingIsSameOriginBoundedAndPrivate(t *testing.T) {
	calls := 0
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.URL.Path != "/api/config" || r.Header.Get("X-Dafeiyu-Worker-Token") != "private-token" || r.Header.Get("Origin") != "" {
			t.Error("invalid private request")
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, `{"code":200,"data":{"revision":"abc","config":{}}}`)
	}))
	defer backend.Close()
	s, _ := fixture(t, backend.URL, "", false)
	if w := request(s, "GET", "/api/config", "", nil); w.Code != 200 || strings.Contains(w.Body.String(), "private-token") {
		t.Fatal(w.Code, w.Body.String())
	}
	for _, headers := range []map[string]string{{"Origin": "https://attacker.example"}, {"Origin": "null"}} {
		if w := request(s, "GET", "/api/config", "", headers); w.Code != 403 {
			t.Fatal(w.Code)
		}
	}
	if w := request(s, "PUT", "/api/config", `{}`, map[string]string{"X-Dafeiyu-Operator": ""}); w.Code != 403 {
		t.Fatal(w.Code)
	}
	if w := request(s, "POST", "/api/unlisted", `{}`, nil); w.Code != 404 {
		t.Fatal(w.Code)
	}
	if calls != 1 {
		t.Fatal("unexpected forwarding", calls)
	}
}

func TestCallbackGoesToRecordsWorkerAndSpeechToOriginalCoreOnce(t *testing.T) {
	callbacks, speeches := 0, 0
	worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/callback" {
			t.Error(r.URL.Path)
		}
		callbacks++
		_, _ = io.WriteString(w, `{"code":200,"data":{}}`)
	}))
	defer worker.Close()
	core := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/send" || r.Header.Get("X-Dafeiyu-Worker-Token") != "" {
			t.Error("wrong core routing")
		}
		var body struct {
			Type string                             `json:"type"`
			Data struct{ Content, Username string } `json:"data"`
		}
		if json.NewDecoder(r.Body).Decode(&body) != nil || body.Type != "reread" || body.Data.Content != "真正使用原播放链路" {
			t.Error("speech payload mismatch")
		}
		speeches++
		_, _ = io.WriteString(w, `{"code":200,"message":"成功"}`)
	}))
	defer core.Close()
	s, _ := fixture(t, worker.URL, core.URL, true)
	if w := request(s, "POST", "/callback", `{"type":"llm","data":{"content":"hello"}}`, nil); w.Code != 200 {
		t.Fatal(w.Code)
	}
	if w := request(s, "POST", "/api/speech", `{"content":"真正使用原播放链路"}`, nil); w.Code != 200 {
		t.Fatal(w.Code, w.Body.String())
	}
	if callbacks != 1 || speeches != 1 {
		t.Fatal(callbacks, speeches)
	}
}

func TestCoreErrorsAndStoppedGuardsArePreserved(t *testing.T) {
	calls := 0
	core := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		w.WriteHeader(429)
		_, _ = io.WriteString(w, `{"detail":"队列已满"}`)
	}))
	defer core.Close()
	s, manager := fixture(t, "http://127.0.0.1:1", core.URL, true)
	if w := request(s, "POST", "/api/chat", `{"type":"comment","data":{}}`, nil); w.Code != 429 || !strings.Contains(w.Body.String(), "队列已满") {
		t.Fatal(w.Code, w.Body.String())
	}
	if w := request(s, "POST", "/api/memory/export", `{}`, nil); w.Code != 409 {
		t.Fatal(w.Code)
	}
	manager.states = map[string]supervisor.ChildState{}
	if w := request(s, "POST", "/api/chat", `{}`, nil); w.Code != 503 {
		t.Fatal(w.Code)
	}
	if calls != 1 {
		t.Fatal(calls)
	}
}

func TestStaticServingNeverExposesRepositoryOrSource(t *testing.T) {
	s, _ := fixture(t, "http://127.0.0.1:1", "", false)
	if err := os.MkdirAll(filepath.Join(s.settings.Root, "ui/admin/assets"), 0700); err != nil {
		t.Fatal(err)
	}
	_ = os.WriteFile(filepath.Join(s.settings.Root, "ui/admin/index.html"), []byte("<h1>大肥鱼</h1>"), 0600)
	_ = os.WriteFile(filepath.Join(s.settings.Root, "secrets.json"), []byte("PRIVATE"), 0600)
	_ = os.Symlink(filepath.Join(s.settings.Root, "secrets.json"), filepath.Join(s.settings.Root, "ui/admin/assets/bad.json"))
	if w := request(s, "GET", "/", "", nil); w.Code != 200 || !strings.Contains(w.Body.String(), "大肥鱼") {
		t.Fatal(w.Code, w.Body.String())
	}
	for _, path := range []string{"/secrets.json", "/src/main.ts", "/assets/bad.json", "/assets/../../../secrets.json"} {
		w := request(s, "GET", path, "", nil)
		if w.Code == 200 || bytes.Contains(w.Body.Bytes(), []byte("PRIVATE")) {
			t.Fatal(path, w.Code)
		}
	}
}

func TestForeignHostAndNonLoopbackClientsAreRejected(t *testing.T) {
	s, _ := fixture(t, "http://127.0.0.1:1", "", false)
	for _, pair := range [][2]string{{"evil.example:18081", "127.0.0.1:1000"}, {"127.0.0.1:9999", "127.0.0.1:1000"}, {"127.0.0.1:18081", "192.0.2.1:1000"}} {
		r := httptest.NewRequest("GET", "http://"+pair[0]+"/api/health", nil)
		r.RemoteAddr = pair[1]
		w := httptest.NewRecorder()
		s.ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatal(pair, w.Code)
		}
	}
}

func TestProcessCommandsDoNotAcceptArbitraryExecutables(t *testing.T) {
	s, m := fixture(t, "http://127.0.0.1:1", "", false)
	for _, body := range []string{`{"action":"shell"}`, `{"action":"stop","command":"bad"}`, `{} {}`} {
		if w := request(s, "POST", "/api/process", body, nil); w.Code != 422 {
			t.Fatal(w.Code)
		}
	}
	if m.starts != 0 || m.stops != 0 {
		t.Fatal("invalid action mutated processes")
	}
	if w := request(s, "POST", "/api/process", `{"action":"stop"}`, nil); w.Code != 200 || m.stops != 1 {
		t.Fatal(w.Code, m.stops)
	}
}

func TestPlanPreservesCoordinationArgumentsAndRejectsWrongPanelPort(t *testing.T) {
	s, _ := fixture(t, "http://127.0.0.1:1", "", false)
	var original map[string]any
	raw, _ := os.ReadFile(s.settings.ConfigPath)
	_ = json.Unmarshal(raw, &original)
	original["coordination_program"] = []any{map[string]any{"enable": true, "name": "linux-stage", "executable": "python-original", "parameters": []string{filepath.Join(s.settings.Root, "tools/serve_linux_live2d.py"), "--stage-backend", "rust", "--port", "12346"}}}
	raw, _ = json.Marshal(original)
	_ = os.WriteFile(s.settings.ConfigPath, raw, 0600)
	p, err := makePlan(s.settings.Root, s.settings.ConfigPath, "python-core", "127.0.0.1:18081", nil)
	if err != nil || p.StagePort != 12346 || len(p.Programs) != 2 || p.Programs[0].Args[2] != "rust" || p.Programs[1].Name != "main" {
		t.Fatal(p, err)
	}
	if _, err = makePlan(s.settings.Root, s.settings.ConfigPath, "python-core", "127.0.0.1:18080", nil); err == nil {
		t.Fatal("callback port mismatch accepted")
	}
}

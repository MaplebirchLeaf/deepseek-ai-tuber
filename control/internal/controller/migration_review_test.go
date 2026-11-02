package controller

import (
	"context"
	"encoding/json"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"dafeiyu.local/control/internal/supervisor"
)

func TestMigrationWorkerRejectsOccupiedPortWithoutSendingToken(t *testing.T) {
	var calls atomic.Int64
	existing := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		_, _ = io.WriteString(w, `{"code":200,"data":{"service":"another-service","status":"ok"}}`)
	}))
	defer existing.Close()
	address, _ := url.Parse(existing.URL)
	port, _ := strconv.Atoi(address.Port())
	root := t.TempDir()
	fakePython := filepath.Join(root, "python")
	// It ignores CLI arguments and waits for controller EOF. No Python module,
	// provider, original service or model can be loaded by this executable.
	if err := os.WriteFile(fakePython, []byte("#!/bin/sh\ncat >/dev/null\n"), 0700); err != nil {
		t.Fatal(err)
	}
	worker, err := StartWorker(context.Background(), root, fakePython, filepath.Join(root, "profile.json"), port)
	if worker != nil {
		defer worker.Close()
	}
	if err == nil {
		t.Error("occupied port was accepted as the private worker endpoint")
	}
	if calls.Load() != 0 {
		t.Error("controller sent a private authenticated request to an unowned port")
	}
}

// This fake owns only test HTTP listeners. It never starts models or touches
// the checkout's saved configuration, databases or process records.
type reviewSupervisor struct {
	mu      sync.Mutex
	states  map[string]supervisor.ChildState
	starts  int
	stops   int
	onStart func([]supervisor.Program) error
}

func (m *reviewSupervisor) Status() (map[string]supervisor.ChildState, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	result := map[string]supervisor.ChildState{}
	for name, state := range m.states {
		result[name] = state
	}
	return result, nil
}

func (m *reviewSupervisor) Start(programs []supervisor.Program) error {
	m.mu.Lock()
	m.starts++
	m.mu.Unlock()
	if m.onStart != nil {
		return m.onStart(programs)
	}
	return nil
}

func (m *reviewSupervisor) Stop() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.stops++
	m.states = map[string]supervisor.ChildState{}
	return nil
}

func reviewFixture(t *testing.T, worker string, helper bool) (*Server, *reviewSupervisor, string) {
	t.Helper()
	listener, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	address := listener.Addr().String()
	port := listener.Addr().(*net.TCPAddr).Port
	_ = listener.Close()
	root := t.TempDir()
	programs := []any{}
	fixtureCoreBinary(t, root)
	if helper {
		programs = append(programs, map[string]any{"enable": true, "name": "helper", "executable": "not-executed", "parameters": []string{filepath.Join(root, "helper.py")}})
	}
	database := filepath.Join(root, "fixture.db")
	if err := os.WriteFile(database, []byte("SQLite format 3\x00"), 0600); err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(map[string]any{"webui": map[string]any{"ip": "127.0.0.1", "port": 18081}, "api_ip": "127.0.0.1", "api_port": port, "coordination_program": programs, "database": map[string]any{"path": database}})
	config := filepath.Join(root, "profile.json")
	if err := os.WriteFile(config, raw, 0600); err != nil {
		t.Fatal(err)
	}
	manager := &reviewSupervisor{states: map[string]supervisor.ChildState{}}
	s, err := New(Settings{Root: root, ConfigPath: config, Python: "not-executed", PublicAddress: "127.0.0.1:18081", WorkerURL: worker, WorkerToken: "private-review-token", Manager: manager})
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(s.client.CloseIdleConnections)
	return s, manager, address
}

func reviewCore(t *testing.T, address string) error {
	t.Helper()
	listener, err := net.Listen("tcp", address)
	if err != nil {
		return err
	}
	server := &http.Server{Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/runtime/status" {
			http.NotFound(w, r)
			return
		}
		_, _ = io.WriteString(w, `{"code":200,"data":{"mode":"running","brain_backend":"rust"}}`)
	})}
	t.Cleanup(func() { _ = server.Close() })
	go func() { _ = server.Serve(listener) }()
	return nil
}

func TestMigrationRollsBackWhenCoordinationProgramExited(t *testing.T) {
	s, manager, address := reviewFixture(t, "http://127.0.0.1:1", true)
	manager.onStart = func(programs []supervisor.Program) error {
		if len(programs) != 2 || programs[0].Name != "helper" || programs[1].Name != "main" {
			t.Error("test coordination chain was not preserved")
		}
		if err := reviewCore(t, address); err != nil {
			return err
		}
		manager.mu.Lock()
		manager.states = map[string]supervisor.ChildState{"main": {Running: true, PID: 321}, "helper": {Running: false, PID: 320}}
		manager.mu.Unlock()
		return nil
	}
	w := request(s, "POST", "/api/process", `{"action":"start"}`, nil)
	if w.Code != http.StatusServiceUnavailable {
		t.Errorf("core became ready but a requested coordination program exited: status=%d body=%s", w.Code, w.Body.String())
	}
	manager.mu.Lock()
	defer manager.mu.Unlock()
	if manager.starts != 1 || manager.stops != 1 {
		t.Errorf("partial startup was not rolled back: starts=%d stops=%d", manager.starts, manager.stops)
	}
}

func TestMigrationStagePortConflictDoesNotTouchExternalService(t *testing.T) {
	for _, occupied := range []string{"stage", "signal"} {
		t.Run(occupied, func(t *testing.T) {
			var calls atomic.Int64
			existing := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				w.WriteHeader(http.StatusOK)
			}))
			defer existing.Close()
			u, _ := url.Parse(existing.URL)
			occupiedPort, _ := strconv.Atoi(u.Port())
			listener, err := net.Listen("tcp", "127.0.0.1:0")
			if err != nil {
				t.Fatal(err)
			}
			freePort := listener.Addr().(*net.TCPAddr).Port
			_ = listener.Close()
			stagePort, signalPort := occupiedPort, freePort
			if occupied == "signal" {
				stagePort, signalPort = freePort, occupiedPort
			}
			s, manager, _ := reviewFixture(t, "http://127.0.0.1:1", false)
			raw, _ := os.ReadFile(s.settings.ConfigPath)
			var profile map[string]any
			_ = json.Unmarshal(raw, &profile)
			profile["coordination_program"] = []any{map[string]any{"enable": true, "name": "stage", "executable": "not-executed", "parameters": []string{filepath.Join(s.settings.Root, "tools/serve_linux_live2d.py"), "--port", strconv.Itoa(stagePort), "--signal-port", strconv.Itoa(signalPort)}}}
			raw, _ = json.Marshal(profile)
			if err := os.WriteFile(s.settings.ConfigPath, raw, 0600); err != nil {
				t.Fatal(err)
			}
			response := request(s, "POST", "/api/process", `{"action":"start"}`, nil)
			if response.Code != http.StatusConflict {
				t.Error("occupied external service was not rejected", response.Code, response.Body.String())
			}
			manager.mu.Lock()
			defer manager.mu.Unlock()
			if manager.starts != 0 || manager.stops != 0 || calls.Load() != 0 {
				t.Error("occupied service must not be started over, adopted, stopped or queried")
			}
		})
	}
}

func TestMigrationProtectedMutationsSerializeWithStartup(t *testing.T) {
	for _, path := range []string{"/api/memory/export", "/api/memory/restore", "/api/storage/collect", "/api/storage/clean", "/api/config"} {
		t.Run(path, func(t *testing.T) {
			entered, release, started := make(chan struct{}), make(chan struct{}), make(chan struct{})
			var once sync.Once
			releaseWrite := func() { once.Do(func() { close(release) }) }
			worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path != path {
					t.Error("unexpected worker route", r.URL.Path)
				}
				close(entered)
				<-release
				_, _ = io.WriteString(w, `{"code":200,"data":{}}`)
			}))
			defer worker.Close()
			defer releaseWrite()
			s, manager, address := reviewFixture(t, worker.URL, false)
			manager.onStart = func(_ []supervisor.Program) error {
				close(started)
				if err := reviewCore(t, address); err != nil {
					return err
				}
				manager.mu.Lock()
				manager.states["main"] = supervisor.ChildState{Running: true, PID: 321}
				manager.mu.Unlock()
				return nil
			}
			writeDone := make(chan *httptest.ResponseRecorder, 1)
			method := "POST"
			if path == "/api/config" {
				method = "PUT"
			}
			go func() { writeDone <- request(s, method, path, `{}`, nil) }()
			select {
			case <-entered:
			case <-time.After(2 * time.Second):
				t.Fatal("protected mutation did not reach its test worker")
			}
			startDone := make(chan *httptest.ResponseRecorder, 1)
			go func() { startDone <- request(s, "POST", "/api/process", `{"action":"start"}`, nil) }()
			select {
			case <-started:
				t.Error("capability chain started before the protected mutation completed")
			case <-time.After(100 * time.Millisecond):
			}
			releaseWrite()
			select {
			case response := <-writeDone:
				if response.Code != http.StatusOK {
					t.Error("protected mutation failed", response.Code, response.Body.String())
				}
			case <-time.After(2 * time.Second):
				t.Fatal("protected mutation did not finish")
			}
			select {
			case response := <-startDone:
				if response.Code != http.StatusOK {
					t.Error("serialized startup failed", strconv.Itoa(response.Code), response.Body.String())
				}
			case <-time.After(2 * time.Second):
				t.Fatal("startup did not finish after the protected mutation")
			}
		})
	}
}

func TestMigrationCanceledMutationKeepsLifecycleLock(t *testing.T) {
	entered, release, started := make(chan struct{}), make(chan struct{}), make(chan struct{})
	var once sync.Once
	releaseWrite := func() { once.Do(func() { close(release) }) }
	worker := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		close(entered)
		<-release // Like a synchronous SQLite operation, this outlives its client.
		_, _ = io.WriteString(w, `{"code":200,"data":{}}`)
	}))
	defer worker.Close()
	defer releaseWrite()
	s, manager, address := reviewFixture(t, worker.URL, false)
	manager.onStart = func(_ []supervisor.Program) error {
		close(started)
		if err := reviewCore(t, address); err != nil {
			return err
		}
		manager.mu.Lock()
		manager.states["main"] = supervisor.ChildState{Running: true, PID: 321}
		manager.mu.Unlock()
		return nil
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	r := httptest.NewRequest("POST", "http://127.0.0.1:18081/api/storage/clean", http.NoBody).WithContext(ctx)
	r.RemoteAddr = "127.0.0.1:40000"
	r.Header.Set("Content-Type", "application/json")
	r.Header.Set("X-Dafeiyu-Operator", "1")
	writeDone := make(chan struct{})
	go func() { s.ServeHTTP(httptest.NewRecorder(), r); close(writeDone) }()
	select {
	case <-entered:
	case <-time.After(2 * time.Second):
		t.Fatal("mutation did not enter its worker")
	}
	cancel()
	startDone := make(chan *httptest.ResponseRecorder, 1)
	go func() { startDone <- request(s, "POST", "/api/process", `{"action":"start"}`, nil) }()
	select {
	case <-started:
		t.Error("canceling the client unlocked startup while the worker was still mutating data")
	case <-time.After(100 * time.Millisecond):
	}
	releaseWrite()
	select {
	case <-writeDone:
	case <-time.After(2 * time.Second):
		t.Fatal("mutation handler did not complete after its worker")
	}
	select {
	case response := <-startDone:
		if response.Code != http.StatusOK {
			t.Error("startup failed after worker completed", response.Code, response.Body.String())
		}
	case <-time.After(2 * time.Second):
		t.Fatal("startup did not complete after its worker")
	}
}

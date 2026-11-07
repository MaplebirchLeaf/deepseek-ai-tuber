package controller

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"
)

// Worker owns only the management bridge. The original core keeps its model,
// audio queues and memory writer. Closing stdin also stops orphaned bridges.
type Worker struct {
	mu                   sync.Mutex
	command              *exec.Cmd
	input                io.WriteCloser
	done                 chan struct{}
	URL, Token           string
	closing              bool
	ready                bool
	root, python, config string
	stateDir             string
	port                 int
	context              context.Context
	cancel               context.CancelFunc
}

func Environment(root, config string) []string {
	paths := filepath.Join(root, "src") + string(os.PathListSeparator) + root
	if existing := os.Getenv("PYTHONPATH"); existing != "" {
		paths += string(os.PathListSeparator) + existing
	}
	noProxy := os.Getenv("NO_PROXY") + ",127.0.0.1,localhost,::1"
	environment := []string{"LUNA_CONFIG_PATH=" + config, "LUNA_LINUX_LIPSYNC=1", "PYTHONPATH=" + paths, "NO_PROXY=" + noProxy, "no_proxy=" + noProxy}
	signals := os.Getenv("LUNA_STAGE_SIGNAL_DIR")
	if signals == "" {
		if state, err := StateDirectory(root); err == nil {
			signals = filepath.Join(state, "stage-signals")
		}
	}
	if signals != "" {
		environment = append(environment, "LUNA_STAGE_SIGNAL_DIR="+signals)
	}
	return environment
}

func syncAudioEnvironment() error {
	home, err := os.UserHomeDir()
	if err != nil {
		return err
	}
	raw, err := os.ReadFile(filepath.Join(home, ".config", "dafeiyu", "audio-route.json"))
	if os.IsNotExist(err) {
		return nil
	}
	if err != nil {
		return err
	}
	var setting struct {
		Enabled bool `json:"enabled"`
	}
	if err = json.Unmarshal(raw, &setting); err != nil {
		return err
	}
	if setting.Enabled {
		return os.Setenv("PULSE_SINK", "dafeiyu_stream")
	}
	if os.Getenv("PULSE_SINK") == "dafeiyu_stream" {
		return os.Unsetenv("PULSE_SINK")
	}
	return nil
}

func overlayEnvironment(extra []string) []string {
	keys := map[string]bool{}
	for _, value := range extra {
		key, _, _ := strings.Cut(value, "=")
		keys[key] = true
	}
	var result []string
	for _, value := range os.Environ() {
		key, _, _ := strings.Cut(value, "=")
		if !keys[key] {
			result = append(result, value)
		}
	}
	return append(result, extra...)
}

func StartWorker(parent context.Context, root, python, config string, port int, stateDir ...string) (*Worker, error) {
	secret := make([]byte, 32)
	if _, err := rand.Read(secret); err != nil {
		return nil, err
	}
	ctx, cancel := context.WithCancel(parent)
	w := &Worker{Token: hex.EncodeToString(secret), root: root, python: python, config: config, port: port, context: ctx, cancel: cancel}
	if len(stateDir) > 0 {
		w.stateDir = stateDir[0]
	}
	if err := w.launch(); err != nil {
		cancel()
		return nil, err
	}
	if !w.waitReady() {
		_ = w.Close()
		return nil, errors.New("Python管理worker未就绪，请检查现有Python依赖")
	}
	go w.monitor()
	return w, nil
}

func (w *Worker) launch() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.closing {
		return errors.New("worker正在退出")
	}
	listener, err := net.Listen("tcp", "127.0.0.1:"+strconv.Itoa(w.port))
	if err != nil {
		return errors.New("管理worker端口已占用，未向该端口发送认证信息")
	}
	defer listener.Close()
	if w.port == 0 {
		w.port = listener.Addr().(*net.TCPAddr).Port
		w.URL = "http://127.0.0.1:" + strconv.Itoa(w.port)
	}
	if w.URL == "" {
		w.URL = "http://127.0.0.1:" + strconv.Itoa(w.port)
	}
	socket, err := listener.(*net.TCPListener).File()
	if err != nil {
		return err
	}
	defer socket.Close()
	arguments := []string{"-m", "control_worker", "--config", w.config, "--port", strconv.Itoa(w.port), "--fd", "3", "--watch-stdin"}
	if w.stateDir != "" {
		arguments = append(arguments, "--state-dir", w.stateDir)
	}
	command := exec.Command(w.python, arguments...)
	command.ExtraFiles = []*os.File{socket}
	command.Dir = w.root
	command.Env = overlayEnvironment(append(Environment(w.root, w.config), "DAFEIYU_WORKER_TOKEN="+w.Token))
	command.Stdout = os.Stdout
	command.Stderr = os.Stderr
	input, err := command.StdinPipe()
	if err != nil {
		return err
	}
	if err = command.Start(); err != nil {
		_ = input.Close()
		return err
	}
	if w.input != nil {
		_ = w.input.Close()
	}
	w.command = command
	w.input = input
	w.done = make(chan struct{})
	w.ready = false
	done := w.done
	go func() {
		_ = command.Wait()
		w.mu.Lock()
		if w.command == command {
			w.ready = false
		}
		w.mu.Unlock()
		close(done)
	}()
	return nil
}

func (w *Worker) waitReady() bool {
	ctx, cancel := context.WithTimeout(w.context, 15*time.Second)
	defer cancel()
	client := &http.Client{Timeout: 500 * time.Millisecond, Transport: &http.Transport{Proxy: nil}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	defer client.CloseIdleConnections()
	w.mu.Lock()
	done := w.done
	w.mu.Unlock()
	for {
		request, _ := http.NewRequestWithContext(ctx, "GET", w.URL+"/api/health", nil)
		request.Header.Set("X-Dafeiyu-Worker-Token", w.Token)
		if response, err := client.Do(request); err == nil {
			var payload struct {
				Data struct {
					Service string `json:"service"`
					Status  string `json:"status"`
				} `json:"data"`
			}
			decodeErr := json.NewDecoder(io.LimitReader(response.Body, 32768)).Decode(&payload)
			_ = response.Body.Close()
			if response.StatusCode == 200 && decodeErr == nil && payload.Data.Service == "dafeiyu-python-worker" && payload.Data.Status == "ok" {
				select {
				case <-done:
					return false
				default:
				}
				w.mu.Lock()
				w.ready = true
				w.mu.Unlock()
				return true
			}
			if response.StatusCode == 200 {
				return false
			}
		}
		select {
		case <-ctx.Done():
			return false
		case <-done:
			return false
		case <-time.After(100 * time.Millisecond):
		}
	}
}

func (w *Worker) monitor() {
	for attempt := 0; attempt < 3; attempt++ {
		w.mu.Lock()
		done := w.done
		w.mu.Unlock()
		select {
		case <-w.context.Done():
			return
		case <-done:
		}
		select {
		case <-w.context.Done():
			return
		case <-time.After(time.Duration(attempt+1) * time.Second):
		}
		fmt.Fprintln(os.Stderr, "Python管理worker退出，尝试恢复（不重启模型或播放核心）")
		if err := w.launch(); err != nil {
			return
		}
		if !w.waitReady() {
			w.stopCurrent()
			continue
		}
	}
}

func (w *Worker) State() map[string]any {
	w.mu.Lock()
	defer w.mu.Unlock()
	pid := 0
	running := false
	if w.command != nil && w.command.Process != nil {
		pid = w.command.Process.Pid
		select {
		case <-w.done:
		default:
			running = true
		}
	}
	return map[string]any{"running": running, "ready": w.ready, "pid": pid}
}

func (w *Worker) Close() error {
	w.mu.Lock()
	if w.closing {
		w.mu.Unlock()
		return nil
	}
	w.closing = true
	w.cancel()
	w.mu.Unlock()
	w.stopCurrent()
	return nil
}

func (w *Worker) stopCurrent() {
	w.mu.Lock()
	input, command, done := w.input, w.command, w.done
	w.ready = false
	w.mu.Unlock()
	if input != nil {
		_ = input.Close()
	}
	if command != nil {
		select {
		case <-done:
			return
		case <-time.After(5 * time.Second):
		}
		_ = command.Process.Kill()
		select {
		case <-done:
		case <-time.After(time.Second):
		}
	}
}

package controller

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"dafeiyu.local/control/internal/supervisor"
)

type Supervisor interface {
	Start([]supervisor.Program) error
	Stop() error
	Status() (map[string]supervisor.ChildState, error)
}

type Settings struct {
	Root, ConfigPath, Python, PublicAddress, WorkerURL, WorkerToken string
	Manager                                                         Supervisor
	WorkerState                                                     func() map[string]any
	Environment                                                     []string
}

type Server struct {
	settings    Settings
	client      *http.Client
	transport   *http.Transport
	mu          sync.RWMutex
	operation   sync.Mutex
	startCancel context.CancelFunc
	active      plan
}

func New(settings Settings) (*Server, error) {
	if settings.Manager == nil {
		return nil, errors.New("缺少进程管理器")
	}
	p, err := makePlan(settings.Root, settings.ConfigPath, settings.Python, settings.PublicAddress, settings.Environment)
	if err != nil {
		return nil, err
	}
	transport := &http.Transport{Proxy: nil, DialContext: (&net.Dialer{Timeout: 3 * time.Second}).DialContext,
		ResponseHeaderTimeout: 180 * time.Second, IdleConnTimeout: 30 * time.Second, MaxIdleConnsPerHost: 8}
	return &Server{settings: settings, active: p, transport: transport,
		client: &http.Client{Transport: transport, Timeout: 2 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}}, nil
}

func reply(w http.ResponseWriter, status int, data any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"code": status, "data": data})
}

func failure(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(map[string]any{"code": status, "message": message})
}

func readJSON(w http.ResponseWriter, r *http.Request, value any) error {
	r.Body = http.MaxBytesReader(w, r.Body, 2<<20)
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(value); err != nil {
		return err
	}
	if decoder.Decode(new(any)) != io.EOF {
		return errors.New("请求中有额外JSON")
	}
	return nil
}

func (s *Server) local(w http.ResponseWriter, r *http.Request) bool {
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil || net.ParseIP(host) == nil || !net.ParseIP(host).IsLoopback() {
		failure(w, 403, "管理接口仅允许本机访问")
		return false
	}
	host, port, err := net.SplitHostPort(r.Host)
	_, expectedPort, _ := net.SplitHostPort(s.settings.PublicAddress)
	if err != nil || (host != "localhost" && host != "127.0.0.1" && host != "::1") || port != expectedPort {
		failure(w, 403, "后台Host不受信任")
		return false
	}
	if origin := r.Header.Get("Origin"); origin != "" {
		u, e := url.Parse(origin)
		if e != nil || u.Scheme != "http" || u.Host != r.Host || u.Path != "" || u.RawQuery != "" || u.Fragment != "" || u.User != nil {
			failure(w, 403, "请使用同源本机后台")
			return false
		}
	}
	if r.Method != "GET" && r.Method != "HEAD" {
		legacy := r.URL.Path == "/callback" || r.URL.Path == "/send" || r.URL.Path == "/tts" || r.URL.Path == "/llm"
		if r.Header.Get("X-Dafeiyu-Operator") != "1" && !(legacy && r.Header.Get("Origin") == "") {
			failure(w, 403, "缺少本机操作标识")
			return false
		}
		if !strings.HasPrefix(r.Header.Get("Content-Type"), "application/json") {
			failure(w, 415, "写入请求须使用JSON")
			return false
		}
	}
	return true
}

var workerRoutes = map[string]string{
	"/api/config": "GET PUT", "/api/records": "GET", "/api/memory": "GET",
	"/api/memory/export": "POST", "/api/memory/backup": "POST", "/api/memory/inspect": "POST", "/api/memory/restore": "POST",
	"/api/storage/collect": "POST", "/api/storage/preview": "POST", "/api/storage/clean": "POST",
	"/api/models/catalog": "GET", "/api/stage/control": "POST", "/api/audio/status": "GET", "/api/audio/control": "POST",
	"/api/obs/status": "GET", "/api/obs/preview": "POST", "/api/openfilm/control": "POST", "/api/providers/models": "POST",
	"/api/music/credential": "GET PUT",
}

var coreRoutes = map[string]string{
	"/api/runtime/status": "GET", "/api/runtime/control": "POST", "/api/music/status": "GET", "/api/music/control": "POST",
	"/api/game/status": "GET", "/api/game/control": "POST",
}

func allowed(method, methods string) bool { return strings.Contains(" "+methods+" ", " "+method+" ") }

func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Referrer-Policy", "same-origin")
	w.Header().Set("Cache-Control", "no-store")
	if !s.local(w, r) {
		return
	}
	path := r.URL.Path
	if path == "/api/health" || path == "/health" {
		if r.Method != "GET" {
			failure(w, 405, "不支持的方法")
			return
		}
		reply(w, 200, map[string]any{"service": "dafeiyu-go-control", "version": "1"})
		return
	}
	if path == "/api/status" && r.Method == "GET" {
		s.status(w, r)
		return
	}
	if path == "/api/process" && r.Method == "POST" {
		s.process(w, r)
		return
	}
	if methods, ok := workerRoutes[path]; ok {
		if !allowed(r.Method, methods) {
			failure(w, 405, "不支持的方法")
			return
		}
		dataOperation := path == "/api/memory/export" || path == "/api/memory/restore" || path == "/api/storage/clean" || path == "/api/storage/collect"
		protectedMutation := dataOperation || (path == "/api/config" && r.Method == "PUT")
		if protectedMutation {
			s.operation.Lock()
			defer s.operation.Unlock()
		}
		if dataOperation {
			if running, err := s.coreRunning(); err != nil || running {
				failure(w, 409, "请先停止能力链，再执行数据管理")
				return
			}
		}
		if protectedMutation {
			// Python sync handlers keep writing after a browser disconnects. Keep
			// the lifecycle lock until that work finishes, including long backups.
			r = r.Clone(context.WithoutCancel(r.Context()))
			transport := s.transport.Clone()
			transport.ResponseHeaderTimeout = 0
			defer transport.CloseIdleConnections()
			s.forwardWithTransport(w, r, s.settings.WorkerURL, path, true, transport)
		} else {
			s.forward(w, r, s.settings.WorkerURL, path, true)
		}
		return
	}
	if methods, ok := coreRoutes[path]; ok {
		if !allowed(r.Method, methods) {
			failure(w, 405, "不支持的方法")
			return
		}
		s.forwardCore(w, r, strings.TrimPrefix(path, "/api"))
		return
	}
	if path == "/api/chat" || path == "/api/speech" {
		if r.Method != "POST" {
			failure(w, 405, "不支持的方法")
			return
		}
		if path == "/api/speech" {
			var input struct {
				Content  string `json:"content"`
				Username string `json:"username"`
			}
			if readJSON(w, r, &input) != nil || strings.TrimSpace(input.Content) == "" || len([]rune(input.Content)) > 4000 {
				failure(w, 422, "试听正文须为1至4000字符")
				return
			}
			if input.Username == "" {
				input.Username = "音色试听"
			}
			raw, _ := json.Marshal(map[string]any{"type": "reread", "data": map[string]any{"content": input.Content, "username": input.Username}})
			r.Body = io.NopCloser(strings.NewReader(string(raw)))
			r.ContentLength = int64(len(raw))
		}
		s.forwardCore(w, r, "/send")
		return
	}
	if path == "/callback" {
		if r.Method != "POST" {
			failure(w, 405, "不支持的方法")
			return
		}
		s.forward(w, r, s.settings.WorkerURL, path, true)
		return
	}
	if path == "/send" || path == "/llm" || path == "/tts" {
		if r.Method != "POST" {
			failure(w, 405, "不支持的方法")
			return
		}
		s.forwardCore(w, r, path)
		return
	}
	if strings.HasPrefix(path, "/api/") {
		failure(w, 404, "管理接口不存在")
		return
	}
	s.static(w, r)
}

func (s *Server) forwardCore(w http.ResponseWriter, r *http.Request, path string) {
	if running, err := s.coreRunning(); err != nil || !running {
		failure(w, 503, "核心未运行，请先启动能力链")
		return
	}
	s.mu.RLock()
	target := s.active.CoreURL
	s.mu.RUnlock()
	s.forward(w, r, target, path, false)
}

func (s *Server) forward(w http.ResponseWriter, r *http.Request, target, path string, worker bool) {
	s.forwardWithTransport(w, r, target, path, worker, s.transport)
}

func (s *Server) forwardWithTransport(w http.ResponseWriter, r *http.Request, target, path string, worker bool, transport http.RoundTripper) {
	parsed, err := url.Parse(target)
	if err != nil {
		failure(w, 503, "服务地址不可用")
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 2<<20)
	proxy := httputil.ReverseProxy{Transport: transport, Rewrite: func(p *httputil.ProxyRequest) {
		p.SetURL(parsed)
		p.Out.URL.Path = path
		p.Out.URL.RawPath = ""
		p.Out.Host = parsed.Host
		p.Out.Header.Del("Origin")
		p.Out.Header.Del("Cookie")
		p.Out.Header.Del("Authorization")
		p.Out.Header.Set("X-Dafeiyu-Operator", "1")
		p.Out.Header.Del("X-Dafeiyu-Worker-Token")
		if worker {
			p.Out.Header.Set("X-Dafeiyu-Worker-Token", s.settings.WorkerToken)
		}
	}, ErrorHandler: func(w http.ResponseWriter, _ *http.Request, _ error) {
		failure(w, 503, "能力服务未响应，请检查运行状态")
	},
		ModifyResponse: func(response *http.Response) error {
			response.Header.Del("X-Dafeiyu-Worker-Token")
			response.Header.Set("Cache-Control", "no-store")
			return nil
		}}
	proxy.ServeHTTP(w, r)
}

func (s *Server) coreRunning() (bool, error) {
	states, err := s.settings.Manager.Status()
	return states["main"].Running, err
}

func (s *Server) status(w http.ResponseWriter, r *http.Request) {
	states, err := s.settings.Manager.Status()
	if err != nil {
		failure(w, 409, "进程记录无法安全核验，请检查原运行记录")
		return
	}
	s.mu.RLock()
	p := s.active
	s.mu.RUnlock()
	var runtime any
	if states["main"].Running {
		request, _ := http.NewRequestWithContext(r.Context(), "GET", p.CoreURL+"/runtime/status", nil)
		if response, e := s.client.Do(request); e == nil {
			defer response.Body.Close()
			var value struct {
				Data json.RawMessage `json:"data"`
			}
			if response.StatusCode == 200 && json.NewDecoder(io.LimitReader(response.Body, 65536)).Decode(&value) == nil {
				runtime = value.Data
			}
		}
	}
	worker := map[string]any{"running": true}
	if s.settings.WorkerState != nil {
		worker = s.settings.WorkerState()
	}
	base := fmt.Sprintf("http://127.0.0.1:%d/Live2D/", p.StagePort)
	coreURL, _ := url.Parse(p.CoreURL)
	query := url.Values{"stage_port": {fmt.Sprint(p.SignalPort)}, "core_port": {coreURL.Port()}}
	reply(w, 200, map[string]any{"children": map[string]any{"worker": worker, "core": states["main"], "stage": states[p.StageName]},
		"programs": states, "runtime": runtime, "config_path": s.settings.ConfigPath, "config_revision": p.Revision,
		"links": map[string]string{"portrait": base + "stage-portrait.html?" + query.Encode(), "landscape": base + "stage-landscape.html?" + query.Encode(), "model": base + "index.html?model=DeepSeekChan&" + query.Encode()}})
}

func (s *Server) process(w http.ResponseWriter, r *http.Request) {
	var body struct {
		Action string `json:"action"`
	}
	if readJSON(w, r, &body) != nil {
		failure(w, 422, "运行命令格式无效")
		return
	}
	if body.Action != "start" && body.Action != "stop" && body.Action != "restart" {
		failure(w, 422, "不支持的运行命令")
		return
	}
	if body.Action == "stop" || body.Action == "restart" {
		s.mu.Lock()
		if s.startCancel != nil {
			s.startCancel()
		}
		s.mu.Unlock()
	}
	s.operation.Lock()
	defer s.operation.Unlock()
	var p plan
	if body.Action != "stop" {
		var err error
		p, err = makePlan(s.settings.Root, s.settings.ConfigPath, s.settings.Python, s.settings.PublicAddress, s.settings.Environment)
		if err != nil {
			failure(w, 422, err.Error())
			return
		}
	}
	if body.Action == "stop" || body.Action == "restart" {
		if err := s.settings.Manager.Stop(); err != nil {
			failure(w, 409, "能力链停止失败，未启动新副本")
			return
		}
	}
	if body.Action != "stop" {
		if err := preflightPorts(p); err != nil {
			failure(w, 409, err.Error())
			return
		}
		var err error
		if err = syncAudioEnvironment(); err != nil {
			failure(w, 409, "夜间音频路由设置不可读取，请检查原音频设置")
			return
		}
		if err = s.settings.Manager.Start(p.Programs); err != nil {
			failure(w, 409, "能力链未启动：存在运行程序、记录异常或启动失败")
			return
		}
		s.mu.Lock()
		s.active = p
		s.mu.Unlock()
		ctx, cancel := context.WithTimeout(r.Context(), 25*time.Second)
		defer cancel()
		s.mu.Lock()
		s.startCancel = cancel
		s.mu.Unlock()
		defer func() { s.mu.Lock(); s.startCancel = nil; s.mu.Unlock() }()
		if !s.waitCore(ctx, p.CoreURL) {
			_ = s.settings.Manager.Stop()
			failure(w, 503, "核心未在启动期限内就绪，已回滚本次能力链")
			return
		}
		states, err := s.settings.Manager.Status()
		for _, program := range p.Programs {
			if err != nil || !states[program.Name].Running {
				_ = s.settings.Manager.Stop()
				failure(w, 503, "协同程序未能保持运行，已回滚本次能力链")
				return
			}
		}
	}
	s.status(w, r)
}

func preflightPorts(p plan) error {
	u, _ := url.Parse(p.CoreURL)
	addresses := []string{u.Host}
	if p.StageName != "" {
		addresses = append(addresses, fmt.Sprintf("127.0.0.1:%d", p.StagePort), fmt.Sprintf("127.0.0.1:%d", p.SignalPort))
	}
	seen := map[string]bool{}
	for _, address := range addresses {
		if seen[address] {
			return errors.New("能力服务端口重复，未启动程序")
		}
		seen[address] = true
		probe, err := net.Listen("tcp", address)
		if err != nil {
			return errors.New("核心、画面或信号端口已占用，未接管或停止外部进程")
		}
		_ = probe.Close()
	}
	return nil
}

func (s *Server) waitCore(ctx context.Context, target string) bool {
	for {
		request, _ := http.NewRequestWithContext(ctx, "GET", target+"/runtime/status", nil)
		if response, err := s.client.Do(request); err == nil {
			var payload struct {
				Code int `json:"code"`
				Data struct {
					BrainBackend string `json:"brain_backend"`
				} `json:"data"`
			}
			decoder := json.NewDecoder(io.LimitReader(response.Body, 65536))
			decodeErr := decoder.Decode(&payload)
			complete := decodeErr == nil && decoder.Decode(new(any)) == io.EOF
			_ = response.Body.Close()
			if response.StatusCode == 200 && complete && payload.Code == 200 && payload.Data.BrainBackend == "rust" {
				return true
			}
		}
		select {
		case <-ctx.Done():
			return false
		case <-time.After(150 * time.Millisecond):
		}
	}
}

func (s *Server) static(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" && r.Method != "HEAD" {
		failure(w, 405, "不支持的方法")
		return
	}
	path := r.URL.Path
	if path == "/" {
		path = "/index.html"
	}
	if path != "/index.html" && !strings.HasPrefix(path, "/assets/") {
		http.NotFound(w, r)
		return
	}
	root := filepath.Join(s.settings.Root, "ui", "admin")
	file := filepath.Join(root, filepath.FromSlash(path))
	resolved, err := filepath.EvalSymlinks(file)
	if err != nil || !strings.HasPrefix(resolved, root+string(os.PathSeparator)) {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-src http://127.0.0.1:* http://localhost:*; object-src 'none'; base-uri 'none'")
	http.ServeFile(w, r, resolved)
}

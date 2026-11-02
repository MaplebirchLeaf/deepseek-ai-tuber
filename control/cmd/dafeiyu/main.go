package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"syscall"
	"time"

	"dafeiyu.local/control/internal/controller"
	"dafeiyu.local/control/internal/supervisor"
)

func run() error {
	working, _ := os.Getwd()
	home, _ := os.UserHomeDir()
	rootFlag := flag.String("root", working, "repository root")
	configFlag := flag.String("config", filepath.Join(home, ".config", "deepseek-ai-tuber", "config.json"), "protected existing configuration")
	pythonFlag := flag.String("python", "", "existing project Python interpreter")
	listenFlag := flag.String("listen", "", "loopback address (defaults to saved webui address)")
	stateFlag := flag.String("state-dir", "", "private state directory; separate directory for isolated tests")
	workerPort := flag.Int("worker-port", 0, "private Python bridge port, 0 selects a free port")
	flag.Parse()
	root, err := filepath.Abs(*rootFlag)
	if err != nil {
		return err
	}
	root, err = filepath.EvalSymlinks(root)
	if err != nil {
		return err
	}
	config, err := filepath.Abs(*configFlag)
	if err != nil {
		return err
	}
	python := *pythonFlag
	if python == "" {
		python = filepath.Join(root, ".venv", "bin", "python")
	}
	address := *listenFlag
	if address == "" {
		address, err = controller.Address(config)
		if err != nil {
			return err
		}
	}
	host, _, err := net.SplitHostPort(address)
	if err != nil || host != "127.0.0.1" {
		return errors.New("当前主控必须监听127.0.0.1，以保持原核心回显地址一致")
	}
	// Bind before starting any child, so an occupied panel never creates a second
	// worker or interferes with the existing broadcaster.
	listener, err := net.Listen("tcp", address)
	if err != nil {
		return errors.New("后台端口已占用，未启动或接管其他程序")
	}
	defer listener.Close()
	state := *stateFlag
	if state == "" {
		state, err = controller.StateDirectory(root)
		if err != nil {
			return err
		}
	}
	manager, err := supervisor.New(state)
	if err != nil {
		return err
	}
	defer manager.Close()
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	workerState := ""
	if *stateFlag != "" {
		workerState = filepath.Join(state, "data")
	}
	worker, err := controller.StartWorker(ctx, root, python, config, *workerPort, workerState)
	if err != nil {
		return err
	}
	defer worker.Close()
	handler, err := controller.New(controller.Settings{Root: root, ConfigPath: config, Python: python, PublicAddress: listener.Addr().String(),
		WorkerURL: worker.URL, WorkerToken: worker.Token, Manager: manager, WorkerState: worker.State, Environment: controller.Environment(root, config)})
	if err != nil {
		return err
	}
	server := &http.Server{Handler: handler, BaseContext: func(net.Listener) context.Context { return ctx }, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 20 * time.Second, WriteTimeout: 190 * time.Second, IdleTimeout: 60 * time.Second, MaxHeaderBytes: 32768}
	done := make(chan error, 1)
	go func() { done <- server.Serve(listener) }()
	fmt.Println("大肥鱼 Go 主控与 TS 管理界面：http://" + listener.Addr().String())
	fmt.Println("不会自动启动模型或声音；退出主控保留已登记能力链，页面停止按钮可先完整停止。")
	select {
	case <-ctx.Done():
	case err = <-done:
		if !errors.Is(err, http.ErrServerClosed) {
			return err
		}
	}
	shutdown, stop := context.WithTimeout(context.Background(), 5*time.Second)
	defer stop()
	return server.Shutdown(shutdown)
}

func main() {
	if err := run(); err != nil {
		fmt.Fprintln(os.Stderr, "主控未启动：", err)
		os.Exit(1)
	}
}

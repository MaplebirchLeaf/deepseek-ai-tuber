//go:build linux

// Package supervisor manages only children whose private identities it can verify.
package supervisor

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"sync"
	"syscall"
	"time"
)

var (
	ErrAlreadyRunning   = errors.New("recorded programs are already running")
	ErrControllerLocked = errors.New("another Go controller owns this checkout")
	ErrClosed           = errors.New("process manager is closed")
)

type Program struct {
	Name       string
	Executable string
	Args       []string
	Dir        string
	Env        []string // Appended to the controller environment; later values win.
}

type ChildState struct {
	Running bool `json:"running"`
	PID     int  `json:"pid"`
}

type ownedProcess struct {
	cmd      *exec.Cmd
	identity identity
	done     chan struct{}
}

type Manager struct {
	mu         sync.Mutex
	dir        string
	boot       string
	controller *os.File
	closed     bool
	grace      time.Duration
	owned      map[string]*ownedProcess
}

func New(stateDir string) (*Manager, error) {
	dir, err := filepath.Abs(stateDir)
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(dir, 0700); err != nil {
		return nil, err
	}
	info, err := os.Lstat(dir)
	if err != nil {
		return nil, err
	}
	if !info.IsDir() || info.Mode().Perm()&0077 != 0 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return nil, errors.New("process state must be a private directory owned by this user")
	}
	boot, err := os.ReadFile("/proc/sys/kernel/random/boot_id")
	if err != nil || !validBoot(strings.TrimSpace(string(boot))) {
		return nil, errors.New("cannot read the current Linux boot identity")
	}
	controller, err := privateFile(filepath.Join(dir, "controller.lock"), syscall.O_CREAT|syscall.O_RDWR)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(controller.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		controller.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) {
			return nil, ErrControllerLocked
		}
		return nil, err
	}
	m := &Manager{dir: dir, boot: strings.TrimSpace(string(boot)), controller: controller,
		grace: 2 * time.Second, owned: map[string]*ownedProcess{}}
	if err := m.withRecordLock(func() error { _, _, err := m.readRecord(); return err }); err != nil {
		m.Close()
		return nil, err
	}
	return m, nil
}

func (m *Manager) Status() (map[string]ChildState, error) {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return nil, ErrClosed
	}
	var states map[string]ChildState
	err := m.withRecordLock(func() error {
		_, value, err := m.readRecord()
		states = value
		return err
	})
	return states, err
}

func validatePrograms(programs []Program) error {
	if len(programs) == 0 || len(programs) > 64 {
		return errors.New("provide between 1 and 64 programs")
	}
	names := map[string]bool{}
	for _, program := range programs {
		if program.Name == "" || len(program.Name) > 128 || program.Executable == "" || names[program.Name] {
			return errors.New("programs need unique names and an executable")
		}
		names[program.Name] = true
	}
	return nil
}

func (m *Manager) Start(programs []Program) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return ErrClosed
	}
	return m.withRecordLock(func() error {
		_, states, err := m.readRecord()
		if err != nil {
			return err
		}
		for _, state := range states {
			if state.Running {
				return ErrAlreadyRunning
			}
		}
		if err := validatePrograms(programs); err != nil {
			return err
		}
		value := record{Version: 1, Boot: m.boot, Processes: map[string]identity{}}
		m.owned = map[string]*ownedProcess{}
		for _, program := range programs {
			cmd := exec.Command(program.Executable, program.Args...)
			cmd.Dir = program.Dir
			cmd.Env = append(os.Environ(), program.Env...)
			cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
			cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
			if err := cmd.Start(); err != nil {
				return m.rollback(value, fmt.Errorf("start %q: %w", program.Name, err))
			}
			child := &ownedProcess{cmd: cmd, done: make(chan struct{})}
			m.owned[program.Name] = child
			go func() { _ = cmd.Wait(); close(child.done) }()
			start, running, err := readStart(cmd.Process.Pid)
			if err != nil || !running {
				return m.rollback(value, errors.New("new program exited before its identity could be recorded"))
			}
			child.identity = identity{PID: cmd.Process.Pid, Start: start}
			if running, err := matches(child.identity); err != nil || !running {
				return m.rollback(value, errors.New("new program has no verifiable isolated identity"))
			}
			value.Processes[program.Name] = child.identity
			if err := m.writeRecord(value); err != nil {
				return m.rollback(value, fmt.Errorf("record new program: %w", err))
			}
		}
		return nil
	})
}

func (m *Manager) rollback(value record, original error) error {
	problems := []error{original}
	for name, child := range m.owned {
		var err error
		if child.identity.Start == "" {
			// The exact exec.Cmd still owns the process handle, but no group is
			// signalled until a recorded Linux identity has been established.
			err = child.cmd.Process.Kill()
			if errors.Is(err, os.ErrProcessDone) {
				err = nil
			}
		} else {
			err = m.stopIdentity(child.identity)
		}
		if err == nil {
			delete(value.Processes, name)
		} else {
			problems = append(problems, fmt.Errorf("rollback %q: %w", name, err))
		}
		select {
		case <-child.done:
		case <-time.After(m.grace):
			problems = append(problems, errors.New("new child has not been reaped"))
		}
	}
	if err := m.writeRecord(value); err != nil {
		problems = append(problems, err)
	}
	return errors.Join(problems...)
}

func (m *Manager) Stop() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return ErrClosed
	}
	return m.withRecordLock(func() error {
		value, states, err := m.readRecord()
		if err != nil {
			return err
		}
		names := make([]string, 0, len(value.Processes))
		for name := range value.Processes {
			names = append(names, name)
		}
		sort.Strings(names)
		var problems []error
		for _, name := range names {
			item := value.Processes[name]
			if states[name].Running {
				if err := m.stopIdentity(item); err != nil {
					problems = append(problems, fmt.Errorf("stop %q: %w", name, err))
					continue
				}
			}
			delete(value.Processes, name)
		}
		if err := m.writeRecord(value); err != nil {
			problems = append(problems, err)
		}
		return errors.Join(problems...)
	})
}

func (m *Manager) waitInactive(item identity) (bool, error) {
	deadline := time.Now().Add(m.grace)
	for {
		running, err := matches(item)
		if err != nil || !running {
			return !running, err
		}
		if time.Now().After(deadline) {
			return false, nil
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func (m *Manager) stopIdentity(item identity) error {
	running, err := matches(item)
	if err != nil || !running {
		return err
	}
	if err := syscall.Kill(-item.PID, syscall.SIGTERM); err != nil && !errors.Is(err, syscall.ESRCH) {
		return err
	}
	stopped, err := m.waitInactive(item)
	if err != nil || stopped {
		return err
	}
	// Recheck start time, owner and group immediately before escalation.
	running, err = matches(item)
	if err != nil || !running {
		return err
	}
	if err := syscall.Kill(-item.PID, syscall.SIGKILL); err != nil && !errors.Is(err, syscall.ESRCH) {
		return err
	}
	stopped, err = m.waitInactive(item)
	if err != nil {
		return err
	}
	if !stopped {
		return errors.New("recorded process did not stop")
	}
	return nil
}

// Close releases ownership of the controller only. A replacement can recover
// the recorded services; the caller chooses when to invoke Stop explicitly.
func (m *Manager) Close() error {
	m.mu.Lock()
	defer m.mu.Unlock()
	if m.closed {
		return nil
	}
	m.closed = true
	unlock := syscall.Flock(int(m.controller.Fd()), syscall.LOCK_UN)
	return errors.Join(unlock, m.controller.Close())
}

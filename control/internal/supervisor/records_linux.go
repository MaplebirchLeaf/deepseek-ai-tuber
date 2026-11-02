//go:build linux

package supervisor

import (
	"bytes"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
)

const maxRecordBytes = 32768

type identity struct {
	PID   int    `json:"pid"`
	Start string `json:"start"`
}

type record struct {
	Version   int                 `json:"version"`
	Boot      string              `json:"boot"`
	Processes map[string]identity `json:"processes"`
}

func privateFile(path string, flags int) (*os.File, error) {
	fd, err := syscall.Open(path, flags|syscall.O_CLOEXEC|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		return nil, err
	}
	file := os.NewFile(uintptr(fd), path)
	info, err := file.Stat()
	if err == nil {
		if !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
			err = errors.New("process record and lock must be private regular files owned by this user")
		}
	}
	if err != nil {
		file.Close()
		return nil, err
	}
	return file, nil
}

func validBoot(value string) bool {
	if len(value) != 36 || value[8] != '-' || value[13] != '-' || value[18] != '-' || value[23] != '-' {
		return false
	}
	_, err := hex.DecodeString(strings.ReplaceAll(value, "-", ""))
	return err == nil
}

// readStart uses the same /proc identity as the original Python launcher.
func readStart(pid int) (string, bool, error) {
	return readStartWith(pid, os.Stat, os.ReadFile)
}

// Per-call I/O keeps the stat/read disappearance boundary deterministic in tests
// without package-global hooks or timing changes to real child processes.
func readStartWith(pid int, stat func(string) (os.FileInfo, error), readFile func(string) ([]byte, error)) (string, bool, error) {
	path := filepath.Join("/proc", strconv.Itoa(pid))
	info, err := stat(path)
	// Linux /proc may report ENOENT or ESRCH as a task exits between lookups.
	if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ESRCH) {
		return "", false, nil
	}
	if err != nil {
		return "", false, err
	}
	if info.Sys().(*syscall.Stat_t).Uid != uint32(os.Getuid()) {
		return "", false, errors.New("recorded process belongs to a different user")
	}
	data, err := readFile(filepath.Join(path, "stat"))
	if errors.Is(err, os.ErrNotExist) || errors.Is(err, syscall.ESRCH) {
		return "", false, nil
	}
	if err != nil {
		return "", false, err
	}
	closing := strings.LastIndexByte(string(data), ')')
	if closing < 0 {
		return "", false, errors.New("invalid process identity")
	}
	fields := strings.Fields(string(data[closing+1:]))
	if len(fields) < 20 {
		return "", false, errors.New("incomplete process identity")
	}
	if fields[0] == "Z" || fields[0] == "X" {
		return "", false, nil
	}
	if _, err := strconv.ParseUint(fields[19], 10, 64); err != nil {
		return "", false, errors.New("invalid process start time")
	}
	return fields[19], true, nil
}

func matches(item identity) (bool, error) {
	start, running, err := readStart(item.PID)
	if err != nil || !running || start != item.Start {
		return false, err
	}
	group, err := syscall.Getpgid(item.PID)
	if errors.Is(err, syscall.ESRCH) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	if group != item.PID || group == syscall.Getpgrp() || item.PID == os.Getpid() {
		return false, errors.New("recorded process is not in its own process group")
	}
	return true, nil
}

func (m *Manager) withRecordLock(action func() error) error {
	file, err := privateFile(filepath.Join(m.dir, "children.lock"), syscall.O_CREAT|syscall.O_RDWR)
	if err != nil {
		return err
	}
	defer file.Close()
	if err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX); err != nil {
		return err
	}
	defer syscall.Flock(int(file.Fd()), syscall.LOCK_UN)
	return action()
}

func (m *Manager) readRecord() (record, map[string]ChildState, error) {
	value := record{Version: 1, Boot: m.boot, Processes: map[string]identity{}}
	states := map[string]ChildState{}
	file, err := privateFile(filepath.Join(m.dir, "children.json"), syscall.O_RDONLY)
	if errors.Is(err, os.ErrNotExist) {
		return value, states, nil
	}
	if err != nil {
		return value, nil, err
	}
	defer file.Close()
	data, err := io.ReadAll(io.LimitReader(file, maxRecordBytes+1))
	if err != nil || len(data) > maxRecordBytes {
		return value, nil, errors.New("process record is unreadable or too large")
	}
	decoder := json.NewDecoder(bytes.NewReader(data))
	decoder.DisallowUnknownFields()
	value = record{} // Missing required JSON fields must not inherit defaults.
	if err := decoder.Decode(&value); err != nil {
		return value, nil, errors.New("invalid process record JSON")
	}
	if decoder.Decode(new(any)) != io.EOF || value.Version != 1 || value.Processes == nil || !validBoot(value.Boot) {
		return value, nil, errors.New("invalid process record schema")
	}
	if value.Boot != m.boot {
		return record{Version: 1, Boot: m.boot, Processes: map[string]identity{}}, states, nil
	}
	for name, item := range value.Processes {
		if item.PID <= 1 || item.Start == "" {
			return value, nil, errors.New("invalid recorded PID or start time")
		}
		if _, err := strconv.ParseUint(item.Start, 10, 64); err != nil || strings.HasPrefix(item.Start, "+") {
			return value, nil, errors.New("invalid recorded start time")
		}
		running, err := matches(item)
		if err != nil {
			return value, nil, fmt.Errorf("cannot verify recorded child %q: %w", name, err)
		}
		states[name] = ChildState{Running: running, PID: item.PID}
	}
	return value, states, nil
}

func (m *Manager) writeRecord(value record) error {
	data, err := json.Marshal(value)
	if err != nil {
		return err
	}
	if len(data) > maxRecordBytes {
		return errors.New("process record is too large")
	}
	file, err := os.CreateTemp(m.dir, ".children-")
	if err != nil {
		return err
	}
	defer os.Remove(file.Name())
	_, writeErr := file.Write(data)
	if writeErr == nil {
		writeErr = file.Sync()
	}
	if err := file.Close(); writeErr == nil {
		writeErr = err
	}
	if writeErr != nil {
		return writeErr
	}
	if err := os.Rename(file.Name(), filepath.Join(m.dir, "children.json")); err != nil {
		return err
	}
	directory, err := os.Open(m.dir)
	if err != nil {
		return err
	}
	defer directory.Close()
	return directory.Sync()
}

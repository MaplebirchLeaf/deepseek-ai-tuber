//go:build linux

package supervisor

import (
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"testing"
	"time"
)

func TestHelperProcess(t *testing.T) {
	if os.Getenv("DFY_SUPERVISOR_HELPER") != "1" {
		return
	}
	if os.Getenv("DFY_SUPERVISOR_MODE") == "exit" {
		os.Exit(7)
	}
	if os.Getenv("DFY_SUPERVISOR_MODE") == "ignore-term" {
		signal.Notify(make(chan os.Signal, 1), syscall.SIGTERM)
	}
	if ready := os.Getenv("DFY_SUPERVISOR_READY"); ready != "" {
		if err := os.WriteFile(ready, []byte(strconv.Itoa(os.Getpid())), 0600); err != nil {
			os.Exit(8)
		}
	}
	for {
		time.Sleep(time.Hour)
	}
}

func helper(t *testing.T, name, mode string) (Program, string) {
	t.Helper()
	ready := filepath.Join(t.TempDir(), "ready")
	return Program{Name: name, Executable: os.Args[0], Args: []string{"-test.run=^TestHelperProcess$"},
		Env: []string{"DFY_SUPERVISOR_HELPER=1", "DFY_SUPERVISOR_MODE=" + mode, "DFY_SUPERVISOR_READY=" + ready}}, ready
}

func await(t *testing.T, condition func() bool) {
	t.Helper()
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		if condition() {
			return
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatal("timed out waiting for the isolated test child")
}

func manager(t *testing.T) *Manager {
	t.Helper()
	m, err := New(filepath.Join(t.TempDir(), "state"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = m.Stop(); _ = m.Close() })
	return m
}

func privateStateDir(t *testing.T) string {
	t.Helper()
	dir := filepath.Join(t.TempDir(), "state")
	if err := os.Mkdir(dir, 0700); err != nil {
		t.Fatal(err)
	}
	return dir
}

func TestControllerLockAndPrivateFiles(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "state")
	m, err := New(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer m.Close()
	if _, err := New(dir); !errors.Is(err, ErrControllerLocked) {
		t.Fatalf("second controller was not rejected: %v", err)
	}
	for path, want := range map[string]os.FileMode{dir: 0700, filepath.Join(dir, "controller.lock"): 0600, filepath.Join(dir, "children.lock"): 0600} {
		info, err := os.Stat(path)
		if err != nil || info.Mode().Perm() != want {
			t.Fatalf("unexpected private mode at %s: %v / %v", path, info, err)
		}
	}
	if err := m.Close(); err != nil {
		t.Fatal(err)
	}
	next, err := New(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer next.Close()
}

func TestStartStopAndDuplicateRun(t *testing.T) {
	m := manager(t)
	program, ready := helper(t, "main", "sleep")
	if err := m.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
	states, err := m.Status()
	if err != nil || !states["main"].Running || states["main"].PID <= 1 {
		t.Fatalf("missing live child: %v / %v", states, err)
	}
	if err := m.Start([]Program{program}); !errors.Is(err, ErrAlreadyRunning) {
		t.Fatalf("duplicate start was not rejected: %v", err)
	}
	if err := m.Stop(); err != nil {
		t.Fatal(err)
	}
	states, err = m.Status()
	if err != nil || len(states) != 0 {
		t.Fatalf("stop did not clear the record: %v / %v", states, err)
	}
}

func TestCloseLeavesServicesForTheNextController(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "state")
	first, err := New(dir)
	if err != nil {
		t.Fatal(err)
	}
	program, ready := helper(t, "disabled-after-start", "sleep")
	if err := first.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	defer func() { _ = first.Stop(); _ = first.Close() }()
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
	before, _ := first.Status()
	if err := first.Close(); err != nil {
		t.Fatal(err)
	}
	next, err := New(dir)
	if err != nil {
		t.Fatal(err)
	}
	defer next.Close()
	defer next.Stop()
	after, err := next.Status()
	if err != nil || after[program.Name] != before[program.Name] || !after[program.Name].Running {
		t.Fatalf("recorded identity not recovered: %v / %v", after, err)
	}
	if err := next.Stop(); err != nil {
		t.Fatal(err)
	}
}

func TestPartialStartRollsBackOnlyItsNewChildren(t *testing.T) {
	m := manager(t)
	program, _ := helper(t, "stage", "sleep")
	err := m.Start([]Program{program, {Name: "main", Executable: filepath.Join(t.TempDir(), "missing")}})
	if err == nil {
		t.Fatal("failed executable unexpectedly started")
	}
	for _, child := range m.owned {
		select {
		case <-child.done:
		case <-time.After(3 * time.Second):
			t.Fatal("new child was not reaped during rollback")
		}
	}
	states, err := m.Status()
	if err != nil || len(states) != 0 {
		t.Fatalf("failed start left records: %v / %v", states, err)
	}
}

func TestChangedStartTimeNeverSignalsAReusedPID(t *testing.T) {
	m := manager(t)
	program, ready := helper(t, "main", "sleep")
	if err := m.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
	states, _ := m.Status()
	pid := states["main"].PID
	defer syscall.Kill(-pid, syscall.SIGKILL) // This test's own known child only.
	raw, _ := os.ReadFile(filepath.Join(m.dir, "children.json"))
	var value map[string]any
	if err := json.Unmarshal(raw, &value); err != nil {
		t.Fatal(err)
	}
	item := value["processes"].(map[string]any)["main"].(map[string]any)
	start, _ := strconv.ParseUint(item["start"].(string), 10, 64)
	item["start"] = strconv.FormatUint(start+1, 10)
	raw, _ = json.Marshal(value)
	if err := os.WriteFile(filepath.Join(m.dir, "children.json"), raw, 0600); err != nil {
		t.Fatal(err)
	}
	if err := m.Stop(); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Kill(pid, 0); err != nil {
		t.Fatalf("unverified PID was signalled: %v", err)
	}
}

func TestTermIgnoringChildIsKilledAndReaped(t *testing.T) {
	m := manager(t)
	m.grace = 50 * time.Millisecond
	program, ready := helper(t, "main", "ignore-term")
	if err := m.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
	if err := m.Stop(); err != nil {
		t.Fatal(err)
	}
	select {
	case <-m.owned["main"].done:
	case <-time.After(3 * time.Second):
		t.Fatal("force-stopped test child was not reaped")
	}
}

func TestShortFailureDoesNotBlockTheNextManualStart(t *testing.T) {
	m := manager(t)
	program, _ := helper(t, "main", "exit")
	// exec may succeed before the short-lived helper exits. Readiness is the
	// controller's responsibility; a dead recorded child must not block retry.
	_ = m.Start([]Program{program})
	await(t, func() bool {
		states, err := m.Status()
		return err == nil && !states["main"].Running
	})
	program, ready := helper(t, "main", "sleep")
	if err := m.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
}

func TestInvalidRecordNeverStartsOrAdoptsAnything(t *testing.T) {
	for _, mode := range []string{"json", "permissions", "symlink"} {
		t.Run(mode, func(t *testing.T) {
			dir := privateStateDir(t)
			path := filepath.Join(dir, "children.json")
			first, err := New(dir)
			if err != nil {
				t.Fatal(err)
			}
			if err := first.Stop(); err != nil {
				t.Fatal(err)
			}
			if err := first.Close(); err != nil {
				t.Fatal(err)
			}
			if mode == "json" {
				if err := os.WriteFile(path, []byte("{broken"), 0600); err != nil {
					t.Fatal(err)
				}
			}
			if mode == "permissions" {
				if err := os.Chmod(path, 0644); err != nil {
					t.Fatal(err)
				}
			}
			if mode == "symlink" {
				if err := os.Rename(path, path+".original"); err != nil {
					t.Fatal(err)
				}
				if err := os.Symlink(path+".original", path); err != nil {
					t.Fatal(err)
				}
			}
			m, err := New(dir)
			if err == nil {
				m.Close()
				t.Fatal("unsafe record unexpectedly accepted")
			}
		})
	}
}

func TestPreviousBootRecordCannotSignalCurrentProcesses(t *testing.T) {
	m := manager(t)
	program, ready := helper(t, "main", "sleep")
	if err := m.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
	states, _ := m.Status()
	pid := states["main"].PID
	defer syscall.Kill(-pid, syscall.SIGKILL)
	raw, err := os.ReadFile(filepath.Join(m.dir, "children.json"))
	if err != nil {
		t.Fatal(err)
	}
	var value map[string]any
	if err := json.Unmarshal(raw, &value); err != nil {
		t.Fatal(err)
	}
	value["boot"] = "00000000-0000-0000-0000-000000000000"
	raw, _ = json.Marshal(value)
	if err := os.WriteFile(filepath.Join(m.dir, "children.json"), raw, 0600); err != nil {
		t.Fatal(err)
	}
	if err := m.Stop(); err != nil {
		t.Fatal(err)
	}
	if err := syscall.Kill(pid, 0); err != nil {
		t.Fatalf("a previous boot's record was trusted: %v", err)
	}
}

func TestMissingFieldsAndOversizedRecordsAreRejected(t *testing.T) {
	for _, data := range []string{"{}", "null", `{"version":1,"boot":"00000000-0000-0000-0000-000000000000"}`,
		strings.Repeat(" ", maxRecordBytes+1)} {
		dir := privateStateDir(t)
		if err := os.WriteFile(filepath.Join(dir, "children.json"), []byte(data), 0600); err != nil {
			t.Fatal(err)
		}
		if m, err := New(dir); err == nil {
			m.Close()
			t.Fatal("incomplete or oversized record accepted")
		}
	}
}

func TestPythonLauncherCanReadAndRewriteGoChildRecords(t *testing.T) {
	m := manager(t)
	program, ready := helper(t, "小肥鱼", "sleep")
	if err := m.Start([]Program{program}); err != nil {
		t.Fatal(err)
	}
	await(t, func() bool { _, err := os.Stat(ready); return err == nil })
	before, _ := m.Status()
	packageDir, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}
	root := filepath.Clean(filepath.Join(packageDir, "..", "..", ".."))
	code := `import json,sys
from pathlib import Path
from webui_app import process_records as records
records.RECORD=Path(sys.argv[1])/'children.json'
with records.locked():
    children=records.recover()
    records.save(children)
    print(json.dumps({name:child.pid for name,child in children.items()}))
`
	command := exec.Command("python3", "-c", code, m.dir)
	command.Env = append(os.Environ(), "PYTHONPATH="+filepath.Join(root, "src"))
	output, err := command.CombinedOutput()
	if err != nil {
		t.Fatalf("original Python launcher rejected the Go record: %s / %v", output, err)
	}
	var recovered map[string]int
	if err := json.Unmarshal(output, &recovered); err != nil || recovered[program.Name] != before[program.Name].PID {
		t.Fatalf("Python recovered a different identity: %s / %v", output, err)
	}
	after, err := m.Status()
	if err != nil || after[program.Name] != before[program.Name] {
		t.Fatalf("Go rejected the Python-rewritten record: %v / %v", after, err)
	}
}

func TestSharedChildrenLockSerializesRecordAccess(t *testing.T) {
	m := manager(t)
	lock, err := privateFile(filepath.Join(m.dir, "children.lock"), syscall.O_RDWR)
	if err != nil {
		t.Fatal(err)
	}
	defer lock.Close()
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_EX); err != nil {
		t.Fatal(err)
	}
	done := make(chan error, 1)
	go func() { _, err := m.Status(); done <- err }()
	select {
	case err := <-done:
		t.Fatalf("record lock was ignored: %v", err)
	case <-time.After(30 * time.Millisecond):
	}
	if err := syscall.Flock(int(lock.Fd()), syscall.LOCK_UN); err != nil {
		t.Fatal(err)
	}
	select {
	case err := <-done:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("record lock was not released")
	}
}

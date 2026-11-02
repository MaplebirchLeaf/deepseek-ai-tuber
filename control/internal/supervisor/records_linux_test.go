//go:build linux

package supervisor

import (
	"errors"
	"fmt"
	"os"
	"strings"
	"syscall"
	"testing"
)

func ownProcInfo(t *testing.T) os.FileInfo {
	t.Helper()
	info, err := os.Stat("/proc/self")
	if err != nil {
		t.Fatal(err)
	}
	return info
}

func TestReadStartProcessExitRaces(t *testing.T) {
	info := ownProcInfo(t)
	for _, stage := range []string{"stat", "read"} {
		for _, missing := range []struct {
			name string
			err  error
		}{
			{"not_exist", os.ErrNotExist},
			{"enoent", syscall.ENOENT},
			{"esrch", syscall.ESRCH},
			{"wrapped_esrch", fmt.Errorf("proc read: %w", syscall.ESRCH)},
		} {
			t.Run(stage+"/"+missing.name, func(t *testing.T) {
				reads := 0
				stat := func(path string) (os.FileInfo, error) {
					if path != "/proc/42" {
						t.Fatalf("unexpected process lookup: %s", path)
					}
					if stage == "stat" {
						return nil, &os.PathError{Op: "stat", Path: path, Err: missing.err}
					}
					return info, nil
				}
				read := func(path string) ([]byte, error) {
					reads++
					if path != "/proc/42/stat" || stage != "read" {
						t.Fatalf("unexpected stat-file read: %s", path)
					}
					return nil, &os.PathError{Op: "read", Path: path, Err: missing.err}
				}
				start, running, err := readStartWith(42, stat, read)
				if err != nil || running || start != "" {
					t.Fatalf("exited process was not inactive: %q / %v / %v", start, running, err)
				}
				if stage == "read" && reads != 1 {
					t.Fatalf("did not exercise disappearance after directory stat: %d", reads)
				}
			})
		}
	}
}

func TestReadStartDoesNotHidePermissionOrIOFailures(t *testing.T) {
	info := ownProcInfo(t)
	for _, stage := range []string{"stat", "read"} {
		for _, failure := range []error{os.ErrPermission, syscall.EACCES, syscall.EPERM, syscall.EIO} {
			t.Run(stage+"/"+failure.Error(), func(t *testing.T) {
				stat := func(path string) (os.FileInfo, error) {
					if stage == "stat" {
						return nil, &os.PathError{Op: "stat", Path: path, Err: failure}
					}
					return info, nil
				}
				read := func(path string) ([]byte, error) {
					return nil, &os.PathError{Op: "read", Path: path, Err: failure}
				}
				start, running, err := readStartWith(42, stat, read)
				if !errors.Is(err, failure) || running || start != "" {
					t.Fatalf("verification failure was hidden: %q / %v / %v", start, running, err)
				}
			})
		}
	}
}

type procInfo struct {
	os.FileInfo
	owner syscall.Stat_t
}

func (info procInfo) Sys() any { return &info.owner }

func TestReadStartKeepsOwnerAndIdentityValidation(t *testing.T) {
	info := ownProcInfo(t)
	foreign := *info.Sys().(*syscall.Stat_t)
	foreign.Uid++
	read := false
	_, running, err := readStartWith(42, func(string) (os.FileInfo, error) {
		return procInfo{FileInfo: info, owner: foreign}, nil
	}, func(string) ([]byte, error) {
		read = true
		return nil, syscall.ESRCH
	})
	if err == nil || running || read {
		t.Fatal("a foreign owner was treated as a harmless exited process")
	}
	fields := make([]string, 20)
	for index := range fields {
		fields[index] = "0"
	}
	fields[0], fields[19] = "S", "12345"
	for _, payload := range []string{"invalid", "42 (helper) S", "42 (helper) " + strings.Join(fields[:19], " ")} {
		_, running, err := readStartWith(42, func(string) (os.FileInfo, error) { return info, nil }, func(string) ([]byte, error) { return []byte(payload), nil })
		if err == nil || running {
			t.Fatalf("malformed identity was hidden: %q", payload)
		}
	}
	fields[19] = "invalid-start"
	_, running, err = readStartWith(42, func(string) (os.FileInfo, error) { return info, nil }, func(string) ([]byte, error) { return []byte("42 (helper) " + strings.Join(fields, " ")), nil })
	if err == nil || running {
		t.Fatal("an invalid start-time identity was treated as exited")
	}
}

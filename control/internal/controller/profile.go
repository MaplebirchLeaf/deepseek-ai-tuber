package controller

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"

	"dafeiyu.local/control/internal/supervisor"
)

type profile struct {
	WebUI struct {
		IP   string `json:"ip"`
		Port int    `json:"port"`
	} `json:"webui"`
	APIIP    string `json:"api_ip"`
	APIPort  int    `json:"api_port"`
	Database struct {
		Path string `json:"path"`
	} `json:"database"`
	Login struct {
		Enable json.RawMessage `json:"enable"`
	} `json:"login"`
	Programs []struct {
		Enable     bool     `json:"enable"`
		Name       string   `json:"name"`
		Executable string   `json:"executable"`
		Parameters []string `json:"parameters"`
	} `json:"coordination_program"`
}

type plan struct {
	CoreURL    string               `json:"core_url"`
	StagePort  int                  `json:"stage_port"`
	SignalPort int                  `json:"signal_port"`
	StageName  string               `json:"stage_name"`
	Revision   string               `json:"revision"`
	Programs   []supervisor.Program `json:"-"`
}

func loopbackHost(host string) (string, error) {
	switch host {
	case "localhost", "127.0.0.1":
		return "127.0.0.1", nil
	default:
		return "", errors.New("主控仅连接本机能力服务")
	}
}

func readProfile(path string) (profile, string, error) {
	var value profile
	raw, err := os.ReadFile(path)
	if err != nil {
		return value, "", err
	}
	if len(raw) > 4<<20 {
		return value, "", errors.New("配置文件超过4 MiB")
	}
	if err = json.Unmarshal(raw, &value); err != nil {
		return value, "", errors.New("配置JSON无效")
	}
	digest := sha256.Sum256(raw)
	return value, hex.EncodeToString(digest[:]), nil
}

func Address(path string) (string, error) {
	p, _, err := readProfile(path)
	if err != nil {
		return "", err
	}
	if p.WebUI.Port < 1 || p.WebUI.Port > 65535 {
		return "", errors.New("后台端口无效")
	}
	host, err := loopbackHost(p.WebUI.IP)
	return net.JoinHostPort(host, strconv.Itoa(p.WebUI.Port)), err
}

func makePlan(root, config, python, publicAddress string, environment []string) (plan, error) {
	p, revision, err := readProfile(config)
	if err != nil {
		return plan{}, err
	}
	if _, err = loopbackHost(p.WebUI.IP); err != nil {
		return plan{}, err
	}
	if len(p.Login.Enable) != 0 && string(p.Login.Enable) != "false" {
		return plan{}, errors.New("当前主控仅支持本机模式；login.enable须为false")
	}
	if strings.TrimSpace(p.Database.Path) == "" {
		return plan{}, errors.New("数据库路径无效，未启动能力链")
	}
	database := p.Database.Path
	if !filepath.IsAbs(database) {
		database = filepath.Join(root, database)
	}
	info, err := os.Stat(database)
	if err != nil || !info.Mode().IsRegular() {
		return plan{}, errors.New("所选数据库不存在或不是常规文件，未创建空库代替")
	}
	_, publicPort, err := net.SplitHostPort(publicAddress)
	if err != nil {
		return plan{}, err
	}
	if strconv.Itoa(p.WebUI.Port) != publicPort {
		return plan{}, errors.New("已保存后台端口与当前主控不同，请用新配置重启主控后再启动能力链")
	}
	if p.APIPort < 1 || p.APIPort > 65535 {
		return plan{}, errors.New("核心端口无效")
	}
	host, err := loopbackHost(p.APIIP)
	if err != nil {
		return plan{}, err
	}
	if strconv.Itoa(p.APIPort) == publicPort {
		return plan{}, errors.New("核心和管理后台不能共用端口")
	}
	core := filepath.Join(root, "rust", "broadcaster-core", "target", "release", "deepseek-broadcaster")
	coreInfo, err := os.Stat(core)
	if err != nil || !coreInfo.Mode().IsRegular() || coreInfo.Mode().Perm()&0111 == 0 {
		return plan{}, errors.New("缺少可执行的 Rust 主播核心，请先运行：bash tools/build_core.sh；不会退回旧 Python 大脑")
	}
	result := plan{CoreURL: (&url.URL{Scheme: "http", Host: net.JoinHostPort(host, strconv.Itoa(p.APIPort))}).String(), StagePort: 12345, SignalPort: 5500, Revision: revision}
	names := map[string]bool{"main": true}
	for _, program := range p.Programs {
		if !program.Enable {
			continue
		}
		if names[program.Name] || program.Name == "" || len(program.Name) > 96 || program.Executable == "" || len(program.Parameters) == 0 {
			return plan{}, errors.New("协同程序名称、执行文件或参数无效")
		}
		names[program.Name] = true
		directory := filepath.Dir(program.Parameters[0])
		if !filepath.IsAbs(directory) {
			directory = filepath.Join(root, directory)
		}
		result.Programs = append(result.Programs, supervisor.Program{Name: program.Name, Executable: program.Executable, Args: program.Parameters, Dir: directory, Env: environment})
		if filepath.Base(program.Parameters[0]) == "serve_linux_live2d.py" {
			result.StageName = program.Name
			for i, arg := range program.Parameters {
				if (arg == "--port" || arg == "--signal-port") && i+1 < len(program.Parameters) {
					port, e := strconv.Atoi(program.Parameters[i+1])
					if e != nil || port < 1 || port > 65535 {
						return plan{}, errors.New("画面端口无效")
					}
					if arg == "--port" {
						result.StagePort = port
					} else {
						result.SignalPort = port
					}
				}
			}
		}
	}
	result.Programs = append(result.Programs, supervisor.Program{Name: "main", Executable: core,
		Args: []string{"--root", root, "--config", config, "--python", python, "--port", strconv.Itoa(p.APIPort)}, Dir: root, Env: environment})
	return result, nil
}

func StateDirectory(root string) (string, error) {
	resolved, err := filepath.EvalSymlinks(root)
	if err != nil {
		return "", err
	}
	digest := sha256.Sum256([]byte(resolved))
	home, err := os.UserHomeDir()
	if err != nil {
		return "", err
	}
	base := os.Getenv("XDG_STATE_HOME")
	if !filepath.IsAbs(base) {
		base = filepath.Join(home, ".local", "state")
	}
	return filepath.Join(base, "dafeiyu", fmt.Sprintf("%x", digest[:8])), nil
}

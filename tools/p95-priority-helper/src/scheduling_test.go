package main

import (
	"os"
	"testing"
)

func TestNodeStartAndRestartInSameGroup(t *testing.T) {
	group := "/system.slice/fyhocsys-node.service"
	files := map[string]string{"/proc/101/cgroup": "0::" + group, "/proc/102/cgroup": "0::" + group}
	read := func(name string) ([]byte, error) {
		if value, ok := files[name]; ok {
			return []byte(value), nil
		}
		return nil, os.ErrNotExist
	}
	node := nodeService{group: group}
	if state, err := node.scheduling(read, true); err != nil || state.NodeActive || state.CPUActive {
		t.Fatal("watch must wait for MainPID", state, err)
	}
	if _, err := node.scheduling(read, false); err == nil {
		t.Fatal("explicit check verified an inactive node")
	}
	node.pid = 101
	if state, err := node.scheduling(read, true); err == nil || !state.NodeActive || state.CPUActive {
		t.Fatal("node started without the CPU controller", state, err)
	}
	weight := "/sys/fs/cgroup" + group + "/cpu.weight"
	files[weight] = "100"
	if state, err := node.scheduling(read, false); err != nil || !state.CPUActive {
		t.Fatal("active node did not pass", state, err)
	}
	delete(files, weight)
	node.pid = 102
	if state, err := node.scheduling(read, true); err == nil || state.CPUActive {
		t.Fatal("restarted node was not rechecked", state, err)
	}
	delete(files, "/proc/102/cgroup")
	if state, err := node.scheduling(read, true); err != nil || state.NodeActive {
		t.Fatal("watch did not tolerate an exited main process", state, err)
	}
}

func TestSchedulingRequiresRealCPUController(t *testing.T) {
	group := "/system.slice/fyhocsys-node.service"
	for _, tc := range []struct {
		name, membership, weight string
		ok                       bool
	}{
		{"v2_without_cpu", "0::" + group + "\n", "", false},
		{"v2_active", "0::" + group + "\n", "100\n", true},
		{"v2_invalid_weight", "0::" + group + "\n", "idle", false},
		{"v2_other_service", "0::/system.slice/unrelated.service\n", "100", false},
		{"v1_cpu_root", "1:name=systemd:" + group + "\n2:cpu,cpuacct:/\n", "", false},
		{"v1_cpu_active", "1:name=systemd:" + group + "\n2:cpu,cpuacct:" + group + "\n", "", true},
		{"hybrid_cpu_root", "0::" + group + "\n2:cpu,cpuacct:/\n", "100", false},
		{"systemd_only", "1:name=systemd:" + group + "\n", "", false},
		{"path_escape", "0::" + group + "/../other\n", "100", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			read := func(name string) ([]byte, error) {
				if name != "/sys/fs/cgroup"+group+"/cpu.weight" || tc.weight == "" {
					return nil, os.ErrNotExist
				}
				return []byte(tc.weight), nil
			}
			got, err := inspectScheduling([]byte(tc.membership), group, read)
			if (err == nil) != tc.ok || got.CPUActive != tc.ok {
				t.Fatalf("got %+v err=%v; want active=%v", got, err, tc.ok)
			}
		})
	}
}

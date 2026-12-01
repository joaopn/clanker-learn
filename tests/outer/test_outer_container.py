"""The outer container, started for real in privileged mode."""
import base64
import json
import time

import pytest
from conftest import IMAGE, fetch_code, fetch_from, fetched, probe_from, run

pytestmark = pytest.mark.integration


PATH_WITH_FAKES = "/fake:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


def processes(outer):
    """The command line of every process in the outer container."""
    code = (
        "import glob\n"
        "for path in glob.glob('/proc/[0-9]*/cmdline'):\n"
        "    try:\n"
        "        line = open(path, 'rb').read().replace(b'\\0', b' ').decode(errors='replace').strip()\n"
        "    except OSError:\n"
        "        continue\n"
        "    if line and 'import glob' not in line:\n"
        "        print(line)\n"
    )
    return run("docker", "exec", outer.name, "python3", "-c", code).stdout.splitlines()


def daemon_runs(outer):
    return "dockerd" in processes(outer)


def fake_tools(tmp_path, scripts):
    """A directory to put first on PATH, holding the given scripts."""
    tools = tmp_path / "tools"
    tools.mkdir(exist_ok=True)
    tools.chmod(0o755)
    for name, text in scripts.items():
        (tools / name).write_text(text)
        (tools / name).chmod(0o755)
    return tools


def test_comes_up_ready_and_says_so_on_its_port(ready, peer):
    ready.wait_sandboxes()
    ready.wait_broker()
    state = ready.wait_web("off")   # the tests start it with CL_WEB=off
    assert daemon_runs(ready)
    assert len(state.pop("boot")) == 32
    assert state == {"state": "ready", "mode": "privileged", "reason": "", "limits": True, "sandboxes": "started", "broker": "up", "web": "off"}
    status, body = fetch_from(peer["name"], f"http://{ready.address()}:8080/")
    assert (status, body.strip()) == (200, "clanker-learn: ready")
    status, body = fetch_from(peer["name"], f"http://{ready.address()}:8080/state.json")
    assert status == 200 and '"mode": "privileged"' in body


def test_inner_container_cannot_reach_the_outer_container_or_its_neighbours(ready, peer):
    # the neighbour answers the outer container itself on each port: the timeouts below are the guard's
    for kind, port, answer in (("tcp", peer["port"], "connected"), ("udp", peer["port"], "answered"), ("tcp", 53, "connected"), ("udp", 53, "answered")):
        assert probe_from(ready.name, kind, peer["address"], port) == answer
        assert ready.reach(peer["address"], port, kind) == "timeout", (kind, port)
    docker0 = ready.sh("ip -4 -o addr show docker0 | awk '{print $4}' | cut -d/ -f1").stdout.strip()
    assert docker0
    for own_address in (ready.sandbox_gateway, docker0, ready.address()):
        assert probe_from(ready.name, "tcp", own_address, 8080) == "connected"
        assert ready.reach(own_address, 8080) == "timeout", own_address
    # the same from the inner daemon's default bridge, which the rules name separately
    assert ready.reach(peer["address"], peer["port"], network="bridge") == "timeout"
    assert ready.reach(docker0, 8080, network="bridge") == "timeout"


FAKE_RESTORE = {
    "fails": "#!/bin/sh\necho 'fake iptables-restore: refusing' >&2\nexit 1\n",
    # reports success and leaves every chain empty
    "empty-chains": "#!/bin/sh\ncat >/dev/null\nfor c in CL-GUARD CL-GUARD-INNER CL-GUARD-IN; do /usr/sbin/iptables -N $c; done\nexit 0\n",
}


@pytest.mark.parametrize("kind, said", [
    ("fails", "could not be applied"),
    ("empty-chains", "are not in place after applying them"),
])
def test_starts_nothing_when_the_guard_rules_fail(outer, tmp_path, kind, said):
    tools = fake_tools(tmp_path, {"iptables-restore": FAKE_RESTORE[kind]})
    one = outer().start(env={"CL_MODE": "privileged", "PATH": PATH_WITH_FAKES}, extra=("-v", f"{tools}:/fake:ro"))
    state = one.wait()
    assert state["state"] == "refused"
    assert said in state["reason"] and "nothing was started" in state["reason"]
    # no daemon was ever started, so no container can have run
    assert not daemon_runs(one)
    assert one.sh("test -e /var/log/dockerd.log", check=False).returncode != 0


RECORDING_TOOL = (
    '#!/bin/sh\n'
    'echo "$(basename "$0") $*" >> /ran/log\n'
    'PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin exec "$(basename "$0")" "$@"\n'
)
TOOLS_THAT_ACT = ("iptables", "iptables-restore", "ip6tables", "ip6tables-restore", "dockerd")
CANDIDATE = "candidate"


def machine_with_candidate(outer, *flags):
    """A ready outer container as the machine, and inside it the image started with `flags`
    (with the web server off, unless a flag names CL_WEB). Every tool by which the candidate
    could act on a network or start a daemon is replaced by one that writes its name to the
    machine's /cl-ran/log first."""
    machine = outer().start()
    assert machine.wait()["state"] == "ready", machine.state()
    machine.load_probe()
    stub = base64.b64encode(RECORDING_TOOL.encode()).decode()
    machine.sh("mkdir -p /cl-fake /cl-ran && " + " && ".join(
        f"echo {stub} | base64 -d > /cl-fake/{tool} && chmod 755 /cl-fake/{tool}" for tool in TOOLS_THAT_ACT))
    machine.inner("run", "-d", "--name", CANDIDATE, "--privileged", "-e", "CL_WEB=off", *flags, "-e", "CL_MODE=privileged",
                  "-e", f"PATH={PATH_WITH_FAKES}", "-v", "/cl-fake:/fake:ro", "-v", "/cl-ran:/ran", IMAGE)
    return machine


def candidate_state(machine, timeout=90):
    deadline = time.monotonic() + timeout
    state = {"state": "unknown"}
    while time.monotonic() < deadline:
        done = machine.inner("exec", CANDIDATE, "cat", "/run/cl/state.json", check=False)
        try:
            state = json.loads(done.stdout)
        except ValueError:
            state = {"state": "unknown", "reason": done.stderr}
        if state["state"] in ("ready", "refused"):
            return state
        time.sleep(0.5)
    logs = machine.inner("logs", "--tail", "30", CANDIDATE, check=False)
    raise AssertionError(f"the candidate reached neither ready nor refused; state {state}; log:\n{logs.stderr[-2000:]}")


def tools_the_candidate_ran(machine):
    return machine.sh("cat /cl-ran/log 2>/dev/null", check=False).stdout


def assert_the_recording_works(machine):
    """An empty record means something only if the tools do record."""
    machine.inner("exec", CANDIDATE, "iptables", "-S", "INPUT")
    assert tools_the_candidate_ran(machine) == "iptables -S INPUT\n"


def test_refuses_the_machines_network_and_touches_nothing(outer):
    """--network=host: nothing is run that could change a rule or start a daemon, and no port
    is opened on the machine. The container stays up and its log says why."""
    machine = machine_with_candidate(outer, "--network=host", "-e", "CL_STATUS_PORT=8081")
    state = candidate_state(machine)
    assert state["state"] == "refused", state
    assert "--network=host" in state["reason"] and "docker0" in state["reason"]
    assert tools_the_candidate_ran(machine) == ""
    listening = machine.sh("ss -ltnH").stdout
    assert ":8080 " in listening and ":8081 " not in listening, listening
    assert machine.inner("inspect", "-f", "{{.State.Status}}", CANDIDATE).stdout.strip() == "running"
    assert state["reason"] in machine.inner("logs", CANDIDATE).stderr
    assert_the_recording_works(machine)


def test_refuses_the_machines_control_groups_and_starts_nothing(outer):
    """--cgroupns=host: refused before a rule is applied or a daemon started. The network is
    the candidate's own, so its port says why."""
    machine = machine_with_candidate(outer, "--cgroupns=host")
    state = candidate_state(machine)
    assert state["state"] == "refused", state
    assert "cgroup: private" in state["reason"] and state["mode"] == "privileged"
    assert tools_the_candidate_ran(machine) == ""
    status, body = fetched(machine.inner("exec", CANDIDATE, "python3", "-c", fetch_code("http://127.0.0.1:8080/")).stdout)
    assert status == 503 and state["reason"] in body
    assert_the_recording_works(machine)

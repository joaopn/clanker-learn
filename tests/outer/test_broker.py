"""The broker, asked through its socket from inside a real outer container in privileged mode.

Every request goes through `broker.py call`, the broker's own small client, run in the outer
container as the web server will later reach it from its own. A `docker` stand-in first on the
path makes `docker start` slow while /tmp/slow exists, so that an operation can be caught
under way.
"""
import json
import subprocess
import time

import broker_auth
import pytest
from conftest import Outer, run
from test_outer_container import PATH_WITH_FAKES, fake_tools
from test_sandboxes import left_of

pytestmark = pytest.mark.integration

PASSWORD = "correct horse battery"
SLOW_DOCKER = "#!/bin/sh\nif [ \"$1\" = start ] && [ -e /tmp/slow ]; then sleep 12; fi\nexec /usr/bin/docker \"$@\"\n"
ENV = {"CL_MODE": "privileged", "CL_WATCH_S": "1", "PATH": PATH_WITH_FAKES}


def call(lab, verb, args=None, token=None, op_id=None, user=None):
    """One request to the broker, from inside the outer container."""
    command = ["docker", "exec", *(["-u", user] if user else []), lab.name, "python3", "/opt/cl/broker.py", "call", verb,
               json.dumps(args or {}), token or "", *([op_id] if op_id else [])]
    done = run(*command, check=False)
    assert done.returncode == 0, f"{verb}: {done.stderr[-600:]}"
    return json.loads(done.stdout)


def kind(reply):
    return "ok" if reply["ok"] else reply["error"]["kind"]


def set_password(lab, password, expect=0):
    done = subprocess.run(["docker", "exec", "-i", lab.name, "cl", "passwd"], input=password + "\n", capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == expect, done.stderr
    return done


def login(lab, password=PASSWORD):
    return call(lab, "login", {"proof": broker_auth.derive_login_proof(password)})


def finished(lab, op_id, timeout=120):
    """How an operation ended, once it is no longer running."""
    deadline = time.monotonic() + timeout
    while True:
        stands = call(lab, "op", {"op_id": op_id})["result"]
        if stands["state"] != "running":
            return stands
        assert time.monotonic() < deadline, f"{op_id} is still running: {stands}"
        time.sleep(0.3)


def do(lab, token, verb, name, op_id, **more):
    """Start an operation and wait for its end."""
    assert call(lab, verb, dict(more, name=name), token, op_id) == {"ok": True, "result": {"op_id": op_id, "state": "running", "started": True}}
    return finished(lab, op_id)


def a_desk(sandbox_image, tmp_path_factory=None, tools=None):
    one = Outer().start(env=ENV, extra=("-v", f"{tools}:/fake:ro"))
    assert one.wait_sandboxes()["state"] == "ready", one.state()
    one.load_image(sandbox_image)
    one.sandbox_image = sandbox_image
    one.wait_broker()
    set_password(one, PASSWORD)
    one.token = login(one)["result"]["token"]
    return one


@pytest.fixture(scope="module")
def desk(image, peer, sandbox_image, tmp_path_factory):
    """One outer container with the sandbox image, a password and a session, shared by the
    tests that each use projects of their own."""
    tools = fake_tools(tmp_path_factory.mktemp("desk"), {"docker": SLOW_DOCKER})
    one = a_desk(sandbox_image, tools=tools)
    try:
        yield one
    finally:
        one.remove()


def test_destroy_needs_the_password_again_and_the_proof_is_written_nowhere(desk):
    proof = broker_auth.derive_login_proof(PASSWORD)
    do(desk, desk.token, "create", "doomed", "d-create")
    for args in ({"name": "doomed"}, {"name": "doomed", "proof": broker_auth.derive_login_proof("not the password")}):
        assert kind(call(desk, "destroy", args, desk.token, "d-refused")) == "step_up_required"
    assert call(desk, "status", {"name": "doomed"})["result"]["state"] == "running"
    assert desk.sh("ls /run/cl/broker/oplogs/d-refused.view.log", check=False).returncode != 0   # a refused request leaves no log
    assert call(desk, "destroy", {"name": "doomed", "proof": proof}, desk.token, "d-destroy")["ok"]
    assert finished(desk, "d-destroy")["msg"] == "doomed is destroyed." and left_of(desk, "doomed") == []
    searched = desk.sh(f"grep -rc -- '{proof}' /run/cl /data/broker", check=False).stdout.splitlines()
    assert "/data/broker/audit.log:0" in searched and "/run/cl/broker/oplogs/d-destroy.view.log:0" in searched   # the search ran, on these files
    assert [line for line in searched if not line.endswith(":0")] == []
    assert proof not in run("docker", "logs", desk.name).stderr
    audit = [json.loads(line) for line in desk.sh("cat /data/broker/audit.log").stdout.splitlines()]
    assert [(a["verb"], a["outcome"]) for a in audit if a["verb"] == "destroy"] == [("destroy", "step_up_fail")] * 2 + [("destroy", "ok")]
    assert all(sorted(a) == ["outcome", "principal", "ts", "verb"] for a in audit)


def test_only_root_in_the_container_reaches_the_broker(desk):
    def as_nobody():
        return run("docker", "exec", "-u", "65534", desk.name, "python3", "/opt/cl/broker.py", "call", "list", check=False)

    assert desk.sh("stat -c %a /run/cl/broker/broker.sock").stdout.strip() == "600"
    refused = as_nobody()
    assert refused.returncode != 0 and "PermissionError" in refused.stderr          # the socket's mode
    desk.sh("chmod 666 /run/cl/broker/broker.sock")
    try:
        answered = as_nobody()
        assert answered.returncode == 0
        assert json.loads(answered.stdout) == {"ok": False, "error": {"kind": "forbidden", "message": "peer is not the owning user"}}   # the peer check
    finally:
        desk.sh("chmod 600 /run/cl/broker/broker.sock")
    assert "peer refused: uid 65534" in run("docker", "logs", desk.name).stderr
    assert kind(call(desk, "list")) == "ok"

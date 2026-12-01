"""The web server, `cl-web`, in a real outer container in privileged mode.

Both images are built on the test daemon and put in the outer container's preload folder
before it starts, so that the core loads them and builds nothing. Every request comes from
the neighbour container (`peer`) over HTTPS to the outer container's address on the page's
port, through web_client.py, as a browser on the machine would reach it. Most tests share one
outer container (`site`) on ports other than the defaults; those that stop, restart or mis-set
something take their own.
"""
import functools
import json
import pathlib
import re
import subprocess
import time
import uuid

import broker_auth
import pytest
from conftest import PEER, Outer, fetch_from, run
from cryptography import x509
from test_outer_container import PATH_WITH_FAKES, fake_tools
from test_sandboxes import reach

pytestmark = pytest.mark.integration

PORT = 7790
ENV = {"CL_MODE": "privileged", "CL_WATCH_S": "1", "CL_WEB": "on", "CL_WEB_PORT": str(PORT),
       "CL_ORIGIN_PORTS": "11300-11310", "CL_PASSTHROUGH_PORTS": "11400-11410"}
PASSWORD = "a dummy test password"
FOREIGN = "https://elsewhere.example:7790"
CLIENT = (pathlib.Path(__file__).parent / "web_client.py").read_text()
SETUP_CODE = re.compile(r"The set-up code is ([a-z0-9]{20})\.")

# `docker create` of a sandbox fails while /tmp/fail-create exists in the outer container, after
# noting which networks exist then and which the web server is on.
FAILING_CREATE = (
    "#!/bin/sh\n"
    "if [ \"$1\" = create ] && [ -e /tmp/fail-create ]; then\n"
    "    case \" $* \" in *\" --name cl-sb-\"*)\n"
    "        /usr/bin/docker network ls --format '{{.Name}}' > /tmp/networks-at-create\n"
    "        /usr/bin/docker inspect -f '{{range $k, $v := .NetworkSettings.Networks}}{{$k}} {{end}}' cl-web > /tmp/web-at-create\n"
    "        echo 'fake docker: create fails' >&2\n"
    "        exit 1;;\n"
    "    esac\n"
    "fi\n"
    "exec /usr/bin/docker \"$@\"\n"
)


@functools.cache
def proof(password=PASSWORD):
    return broker_auth.derive_login_proof(password)


class Page:
    """The page's routes, asked from the neighbour container. Each Page keeps its own cookies."""

    def __init__(self, outer, port=PORT):
        self.base = f"https://{outer.address()}:{port}"
        self.jar = f"/tmp/jar-{uuid.uuid4().hex[:12]}"

    def ask(self, method, path, **more):
        request = {"url": self.base + path, "method": method, "jar": self.jar, **more}
        done = subprocess.run(["docker", "exec", "-i", PEER, "python3", "-c", CLIENT], input=json.dumps(request),
                              capture_output=True, text=True, timeout=60, check=False)
        assert done.returncode == 0, done.stderr[-800:]
        return json.loads(done.stdout)

    def get(self, path, **more):
        return self.ask("GET", path, **more)

    def post(self, path, body=None, **more):
        return self.ask("POST", path, json=body or {}, **more)

    def cert(self):
        return x509.load_pem_x509_certificate(self.ask("cert", "/")["cert"].encode())


def said(answer):
    return json.loads(answer["body"])


def setup_code(outer):
    codes = SETUP_CODE.findall(run("docker", "logs", outer.name).stderr)
    assert codes, "no set-up code in the log"
    return codes[-1]


def networks_of(outer, container):
    shown = outer.inner("inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}}={{$v.IPAddress}} {{end}}", container).stdout.split()
    return dict(pair.split("=") for pair in shown)


def web_on(one, preload, env=None, **start):
    one.start(env=dict(ENV, **(env or {})), preload=preload, **start)
    assert one.wait()["state"] == "ready", one.state()
    one.wait_web("up", timeout=180)
    return one


@pytest.fixture(scope="module")
def site(image, peer, preload, web_image, sandbox_image, tmp_path_factory):
    """One outer container with the web server on and both images preloaded, shared by the
    tests that only look or use projects of their own."""
    tools = fake_tools(tmp_path_factory.mktemp("site"), {"docker": FAILING_CREATE})
    one = Outer()
    try:
        web_on(one, preload, env={"PATH": PATH_WITH_FAKES}, extra=("-v", f"{tools}:/fake:ro"))
        one.web_image, one.sandbox_image = web_image, sandbox_image
        yield one
    finally:
        one.remove()


SEARCH = r'''
import json, os, sys
code = sys.stdin.read().strip().encode()
me, found, read, files = str(os.getpid()), [], [], 0
for pid in os.listdir("/proc"):
    if not pid.isdigit() or pid == me:
        continue
    try:
        environ, cmdline = (open(f"/proc/{pid}/{part}", "rb").read() for part in ("environ", "cmdline"))
    except OSError:
        continue
    read.append(cmdline.replace(b"\0", b" ").decode(errors="replace"))
    found += [f"/proc/{pid}/{part}" for part, data in (("environ", environ), ("cmdline", cmdline)) if code in data]
for top in ("/run/cl", "/data"):
    for base, dirs, names in os.walk(top):
        for name in names:
            path = os.path.join(base, name)
            if os.path.islink(path) or not os.path.isfile(path):
                continue
            files += 1
            with open(path, "rb") as fh:
                if code in fh.read():
                    found.append(path)
print(json.dumps({"found": found, "read": read, "files": files}))
'''


def test_the_setup_code_is_in_the_log_and_nowhere_else(site, peer):
    code = setup_code(site)
    assert code not in json.dumps(site.state())
    status, body = fetch_from(peer["name"], f"http://{site.address()}:8080/state.json")
    assert status == 200 and "boot" in body and code not in body
    searched = json.loads(subprocess.run(["docker", "exec", "-i", site.name, "python3", "-c", SEARCH], input=code,
                                         capture_output=True, text=True, timeout=120, check=True).stdout)
    assert searched["found"] == []
    # The search did read what matters: the init's, the broker's and the web server's processes, and files.
    for process in ("/opt/cl/init.py", "/opt/cl/broker.py serve", "/opt/cl/server.py"):
        assert any(process in line for line in searched["read"]), process
    assert searched["files"] >= 3                                    # the state, the certificate and its key at least
    inspected = site.inner("inspect", "cl-web").stdout
    assert '"CL_WEB_PORT=7790"' in inspected and code not in inspected   # environment, mounts, labels, arguments


GATED_GETS = ("/broker/projects", "/broker/project/some", "/broker/lifecycle", "/broker/op/some-op", "/broker/op/some-op/log",
              "/broker/op/some-op/alive")
GATED_POSTS = ("/broker/project", "/broker/project/some/limits", "/broker/project/some/start", "/broker/project/some/stop",
               "/broker/project/some/recreate", "/broker/project/some/destroy")
OPEN_POSTS = ("/broker/login", "/broker/logout", "/broker/setup")


def test_every_gated_route_wants_a_session_and_every_post_its_own_origin(site):
    page = Page(site)
    for path in GATED_GETS:
        assert page.get(path)["status"] == 401, path
    for path in GATED_POSTS:
        assert page.post(path, {"name": "some", "pids": 300})["status"] == 401, path
    for path in GATED_POSTS + OPEN_POSTS:
        body = {"name": "some", "code": "x" * 20, "proof": proof()}
        assert page.post(path, body, origin=FOREIGN)["status"] == 403, path
        assert page.post(path, body, origin=None)["status"] == 403, path


def follow(page, op_id, timeout=180):
    """An operation followed to its end through the page: (its end, its log as read piece by piece)."""
    deadline, read_from, pieces = time.monotonic() + timeout, 0, []
    while True:
        log = said(page.get(f"/broker/op/{op_id}/log?from={read_from}"))
        assert log["ok"] and log["from"] == read_from
        if log["data"]:
            pieces.append(log["data"])
            read_from = log["next"]
        stands = said(page.get(f"/broker/op/{op_id}"))["result"]
        if stands["state"] != "running":
            break
        assert time.monotonic() < deadline, f"{op_id} is still running"
        time.sleep(0.3)
    rest = said(page.get(f"/broker/op/{op_id}/log?from={read_from}"))
    pieces.append(rest["data"])
    whole = said(page.get(f"/broker/op/{op_id}/log?from=0"))
    assert "".join(pieces) == whole["data"] and whole["next"] == rest["next"] == len(whole["data"].encode())
    assert said(page.get(f"/broker/op/{op_id}/alive")) == {"ok": True, "alive": False}
    return stands, [json.loads(line) for line in whole["data"].splitlines()]


def act(page, path, body=None):
    answer = page.post(path, body)
    assert answer["status"] == 200 and said(answer)["ok"], answer
    stands, records = follow(page, said(answer)["op_id"])
    assert stands["state"] == "done", stands
    assert records[0]["step"] == "accepted" and records[-1]["status"] == "done"
    return stands


def status_of(page, name):
    answer = page.get(f"/broker/project/{name}")
    assert answer["status"] == 200, answer
    return said(answer)["result"]


def test_the_first_password_is_set_with_the_code_and_a_project_lives_and_dies_through_the_page(site):
    page = Page(site)
    assert said(page.get("/broker/setup")) == {"ok": True, "needed": True}
    assert page.post("/broker/setup", {"code": "0" * 20, "proof": proof()})["status"] == 401
    code = setup_code(site)
    assert page.post("/broker/setup", {"code": code, "proof": proof()})["status"] == 200
    assert said(page.get("/broker/setup")) == {"ok": True, "needed": False}
    assert page.post("/broker/setup", {"code": code, "proof": proof("another password")})["status"] == 401

    assert page.post("/broker/login", {"proof": proof("not the password")})["status"] == 401
    login = page.post("/broker/login", {"proof": proof()})
    assert login["status"] == 200 and len(login["set_cookie"]) == 1
    cookie = login["set_cookie"][0]
    assert cookie.startswith(f"cl_broker_{PORT}=")
    assert {"secure", "httponly", "path=/broker"} <= {part.strip().lower() for part in cookie.split(";")}
    assert said(page.get("/broker/projects")) == {"ok": True, "result": []}

    made = act(page, "/broker/project", {"name": "paged", "memory": "512m"})
    assert made["msg"] == "paged is running."
    assert [p["name"] for p in said(page.get("/broker/projects"))["result"]] == ["paged"]
    assert status_of(page, "paged")["state"] == "running"
    assert act(page, "/broker/project/paged/stop")["msg"] == "paged is stopped."
    assert status_of(page, "paged")["state"] == "stopped"
    act(page, "/broker/project/paged/start")
    assert status_of(page, "paged")["state"] == "running"
    before = status_of(page, "paged")["container"]
    act(page, "/broker/project/paged/recreate")
    assert status_of(page, "paged")["state"] == "running" and status_of(page, "paged")["container"] != before
    limited = page.post("/broker/project/paged/limits", {"pids": 300, "memory": "1g"})
    assert limited["status"] == 200 and said(limited)["ok"], limited
    assert status_of(page, "paged")["limits"] == {"pids": 300, "memory": 1024 ** 3, "cpus": None}
    assert said(page.get("/broker/lifecycle")) == {"ok": True, "result": {"ops": []}}

    for body in ({}, {"proof": proof("not the password")}):
        refused = page.post("/broker/project/paged/destroy", body)
        assert refused["status"] == 200 and said(refused)["error"]["kind"] == "step_up_required", refused
    assert status_of(page, "paged")["state"] == "running"
    assert act(page, "/broker/project/paged/destroy", {"proof": proof()})["msg"] == "paged is destroyed."
    assert said(page.get("/broker/projects")) == {"ok": True, "result": []}

    run("docker", "exec", PEER, "cp", page.jar, page.jar + ".old")
    logout = page.post("/broker/logout")
    assert logout["status"] == 200 and said(logout) == {"ok": True}
    assert page.get("/broker/projects")["status"] == 401
    page.jar += ".old"                                                # the cookie of before is no good either
    assert page.get("/broker/projects")["status"] == 401


def test_from_a_sandbox_the_pages_port_is_not_reachable(site):
    site.cl("create", "fenced")
    web = networks_of(site, "cl-web")
    gateway = site.inner("network", "inspect", "cl-net-fenced", "-f", "{{(index .IPAM.Config 0).Gateway}}").stdout.strip()
    assert reach(site, "cl-sb-fenced", web["cl-net-fenced"], PORT) == "refused"   # nothing listens on its project-side address
    assert reach(site, "cl-sb-fenced", web["cl-front"], PORT) == "timeout"
    assert reach(site, "cl-sb-fenced", gateway, PORT) == "timeout"
    assert reach(site, "cl-sb-fenced", site.address(), PORT) == "timeout"

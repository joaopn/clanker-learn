"""Projects and their sandboxes, in a real outer container in privileged mode.

The sandbox image is built once on the test daemon and loaded into the outer container, so the
core finds it and builds nothing; one test (the last) lets the core build it. A "peer" is a
container of the inner daemon on a project's network: it stands in for the tutor service,
which will log in over SSH, and for the web server.
"""
import time

import pytest
from conftest import PROBE, Outer

pytestmark = pytest.mark.integration

FRONT = "cl-test-front"
PEER_LISTENS_ON = 9000


@pytest.fixture(scope="module")
def lab(image, peer, sandbox_image):
    """One outer container with the sandbox image loaded, shared by the tests that each use a
    project of their own. At the end: the core must not have built an image in it."""
    one = Outer().start()
    try:
        assert one.wait_sandboxes()["state"] == "ready", one.state()
        one.load_image(sandbox_image)
        one.sandbox_image = sandbox_image
        yield one
        images = one.inner("images", "--format", "{{.Repository}}:{{.Tag}}", "cl-sandbox").stdout.split()
        assert images == [sandbox_image], f"an image was built: {images}"
        assert one.inner("network", "inspect", "cl-build", check=False).returncode != 0, "a build was started"
    finally:
        one.remove()


def peer_of(lab, project):
    """A container on the project's network, from the sandbox image (it has ssh and python)."""
    name = f"peer-{project}"
    lab.inner("run", "-d", "--name", name, "--network", f"cl-net-{project}", "--entrypoint", "sleep", lab.sandbox_image, "infinity")
    return name


def reach(lab, container, host, port, kind="tcp"):
    """What a container of the inner daemon gets from host:port, in one word."""
    out = lab.inner("exec", container, "python3", "-c", PROBE, kind, host, str(port)).stdout.strip()
    assert out in ("connected", "answered", "timeout", "refused"), out
    return out


def left_of_folders(lab, project):
    return lab.sh(f"ls -d /data/core/projects/{project}.json /data/projects/{project} /data/homes/{project} /data/core/provision/{project} "
                  f"/data/core/keys/{project} /data/tutor/keys/{project} 2>/dev/null", check=False).stdout.split()


def left_of(lab, project):
    """What exists under a project's name in the outer container and its daemon."""
    found = left_of_folders(lab, project)
    found += [kind for kind in ("container", "network")
              if lab.inner(kind, "inspect", f"cl-{'sb' if kind == 'container' else 'net'}-{project}", check=False).returncode == 0]
    return found


def test_a_sandbox_reaches_the_internet_and_its_own_network_and_nothing_else(lab, peer):
    a, b = lab.cl("create", "fence-a"), lab.cl("create", "fence-b")
    # The peer sits on A's network and on another one, as the web server and the tutor will.
    peer_name = peer_of(lab, "fence-a")
    lab.inner("network", "create", FRONT)
    lab.inner("network", "connect", FRONT, peer_name)
    lab.inner("exec", "-d", peer_name, "python3", "-m", "http.server", str(PEER_LISTENS_ON), "--directory", "/opt")
    addresses = lab.inner("inspect", "-f", "{{range $k, $v := .NetworkSettings.Networks}}{{$k}}={{$v.IPAddress}} {{end}}", peer_name).stdout.split()
    near, far = dict(x.split("=") for x in addresses)["cl-net-fence-a"], dict(x.split("=") for x in addresses)[FRONT]
    gateway = lab.inner("network", "inspect", "cl-net-fence-a", "-f", "{{(index .IPAM.Config 0).Gateway}}").stdout.strip()
    sandbox = "cl-sb-fence-a"
    deadline = time.monotonic() + 20
    while reach(lab, peer_name, far, PEER_LISTENS_ON) != "connected":
        assert time.monotonic() < deadline, "the peer's listener did not come up"
        time.sleep(0.3)

    assert reach(lab, sandbox, "deb.debian.org", 443) == "connected"
    assert reach(lab, sandbox, near, PEER_LISTENS_ON) == "connected"
    assert reach(lab, sandbox, far, PEER_LISTENS_ON) == "timeout"            # the peer, at its other network's address
    assert reach(lab, "cl-sb-fence-b", b["address"], 22) == "connected"      # B's sshd listens there...
    assert reach(lab, sandbox, b["address"], 22) == "timeout"                # ...and A cannot reach it
    assert reach(lab, sandbox, gateway, 8080) == "timeout"                   # the outer container, at A's gateway
    assert reach(lab, sandbox, lab.address(), 8080) == "timeout"             # and at its own address
    assert reach(lab, sandbox, peer["address"], peer["port"]) == "timeout"   # a neighbour at a private address
    assert a["address"] and a["address"] != b["address"]

    raw = "import socket\ntry:\n    socket.socket(socket.AF_PACKET, socket.SOCK_RAW); print('opened')\nexcept PermissionError:\n    print('refused')\n"
    assert lab.sandbox("fence-a", "python3", "-c", raw).stdout.strip() == "refused"        # as root
    assert lab.inner("exec", peer_name, "python3", "-c", raw).stdout.strip() == "opened"   # a container with Docker's defaults can
    assert lab.sandbox("fence-a", "ping", "-c1", "-W3", near, user="learner", check=False).returncode == 0


RAW_GET = (
    "import socket, sys\n"
    "s = socket.create_connection((sys.argv[1], 7070), timeout=5)\n"
    "s.sendall((sys.argv[2] + ' ' + sys.argv[3] + ' HTTP/1.0\\r\\n\\r\\n').encode())\n"
    "data = b''\n"
    "while True:\n"
    "    chunk = s.recv(65536)\n"
    "    if not chunk:\n"
    "        break\n"
    "    data += chunk\n"
    "head, _, body = data.partition(b'\\r\\n\\r\\n')\n"
    "print(head.split()[1].decode()); print(body.decode(errors='replace'))\n"
)


def test_the_files_server_serves_the_workspace_and_nothing_else(lab):
    lab.cl("create", "files")
    peer_name = peer_of(lab, "files")
    lab.sandbox("files", "sh", "-c", "mkdir /workspace/sub && echo hello > /workspace/sub/hello.txt && ln -s /etc/hostname /workspace/leak "
                "&& echo top-secret > /srv/outside && chmod 644 /srv/outside && ln -s /srv/outside /workspace/leak2", user="root")

    def get(path, method="GET"):
        out = lab.inner("exec", peer_name, "python3", "-c", RAW_GET, "cl-sb-files", method, path).stdout.split("\n", 1)
        return out[0], out[1].strip()

    assert get("/sub/hello.txt") == ("200", "hello")
    assert lab.sandbox("files", "cat", "/workspace/leak2", user="learner").stdout == "top-secret\n"   # the server's user can read the target
    for refused in ("/leak", "/leak2", "/../srv/outside", "/sub/../../srv/outside", "/%2e%2e/srv/outside", "/sub", "/"):
        assert get(refused)[0] == "404", refused
        assert "top-secret" not in get(refused)[1]
    # Ended (a learner's pkill, say), it is started again.
    lab.sandbox("files", "pkill", "-f", "files_server")
    deadline = time.monotonic() + 30
    while lab.inner("exec", peer_name, "python3", "-c", RAW_GET, "cl-sb-files", "GET", "/sub/hello.txt", check=False).stdout.split("\n", 1)[0] != "200":
        assert time.monotonic() < deadline, "the files server did not come back"
        time.sleep(0.5)
    assert get("/sub/hello.txt", "POST")[0] == "501"
    assert get("/sub/hello.txt", "PUT")[0] == "501"
    assert lab.sandbox("files", "cat", "/workspace/sub/hello.txt").stdout == "hello\n"
    owner = lab.sandbox("files", "sh", "-c", "ps -eo user:20,args | grep '[f]iles_server'").stdout.split()[0]
    assert owner == "learner"

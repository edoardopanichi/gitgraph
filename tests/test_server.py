import http.client
import json
import os
import socket
import threading
import time

import pytest

from gitgraph import gitdata
from gitgraph.server import GitGraphServer, Lifetime


@pytest.fixture
def server(repo):
    srv = GitGraphServer(str(repo.path), auto_exit=False, watch_interval_s=0.2)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    yield srv
    srv.shutdown()
    t.join(5)


def request(srv, path, host=None, token=True):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    full = ("/%s/" % srv.token if token else "/") + path
    conn.request("GET", full, headers={"Host": host or "127.0.0.1:%d" % srv.port})
    res = conn.getresponse()
    body = res.read()
    conn.close()
    return res.status, res.getheader("Content-Type"), body


def get_json(srv, path):
    status, ctype, body = request(srv, path)
    assert ctype == "application/json", body
    return status, json.loads(body)


def test_static_files(server):
    status, ctype, body = request(server, "")
    assert status == 200 and ctype.startswith("text/html") and b"layout.js" in body
    for name in ("app.js", "layout.js", "style.css", "favicon.svg"):
        status, _, body = request(server, name)
        assert status == 200 and body


def test_token_and_host_are_enforced(server):
    assert request(server, "api/meta", token=False)[0] == 404
    assert request(server, "api/meta", host="evil.example:%d" % server.port)[0] == 403
    assert request(server, "api/meta", host="localhost:%d" % server.port)[0] == 200
    assert request(server, "../etc/passwd")[0] == 404
    assert request(server, "api/nope")[0] == 404


def test_launch_link_is_single_use(server, tmp_path):
    launch_file = tmp_path / "open.html"
    launch_file.write_text("x")
    server.launch_file = str(launch_file)
    code = server.launch_code
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("GET", "/open/" + code, headers={"Host": "127.0.0.1:%d" % server.port})
    res = conn.getresponse()
    res.read()
    assert res.status == 302 and res.getheader("Location") == "/%s/" % server.token
    conn.close()
    assert not launch_file.exists()  # the private redirect page is removed once used
    status, _, body = request(server, "open/" + code, token=False)
    assert status == 404 and b"already used" in body
    assert request(server, "open/wrong", token=False)[0] == 404
    # raw non-ASCII bytes in the path must give a 404, not a crash
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=10)
    sock.sendall(b"GET /open/\xc3\xa9 HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % server.port)
    assert sock.makefile("rb").readline().startswith(b"HTTP/1.0 404")
    sock.close()


def test_security_headers(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("GET", "/%s/" % server.token)
    res = conn.getresponse()
    res.read()
    assert "script-src 'self'" in res.getheader("Content-Security-Policy")
    assert res.getheader("X-Content-Type-Options") == "nosniff"
    conn.close()


def test_meta(server, repo):
    status, meta = get_json(server, "api/meta")
    assert status == 200
    assert meta["repo"] == repo.path.name
    assert meta["head"]["ref"] == "refs/heads/main"
    assert {r["name"] for r in meta["refs"]} >= {"main", "feature/x", "wip", "origin/main", "v1.0", "v1.1"}
    assert meta["defaults"]["order"] == "date"
    assert len(meta["signature"]) == 40


def test_first_meta_is_prepared_and_a_later_change_is_still_announced(server, repo):
    assert server._first_meta_done.wait(10)  # computed while the browser would be starting
    repo.git("branch", "late")  # changes after the warm-up
    status, first = get_json(server, "api/meta")
    assert "late" not in {r["name"] for r in first["refs"]}  # the prepared answer...
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=10)
    sock.sendall(("GET /%s/api/events HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % (server.token, server.port)).encode())
    f = sock.makefile("rb")
    assert f.readline().startswith(b"HTTP/1.0 200")
    assert read_event(f) == ("hello", first["signature"])
    assert read_event(f)[0] == "refs"  # ...is followed by the change, so the page refreshes
    f.close()
    sock.close()
    status, again = get_json(server, "api/meta")
    assert "late" in {r["name"] for r in again["refs"]}  # used once only


def parse_stream(body):
    text = body.decode("utf-8")
    assert text.endswith("\x1eEND\t0\n"), text[-40:]
    lines = [ln for ln in text.split("\n") if ln and not ln.startswith("\x1e")]
    return [ln.split("\x1f") for ln in lines]


def test_log_stream(server, repo):
    status, _, body = request(server, "api/log?order=date")
    assert status == 200
    rows = parse_stream(body)
    assert len(rows) == len(repo.shas)
    status, _, body = request(server, "api/log?order=topo&remotes=0&tags=0&max=3")
    assert len(parse_stream(body)) == 3


def test_log_ref_scope(server, repo):
    status, _, body = request(server, "api/log?scope=refs&ref=refs%2Fheads%2Fwip")
    assert status == 200
    assert parse_stream(body)[0][0] == repo.shas["w1"]
    status, _, body = request(server, "api/log?scope=refs&ref=--all")
    assert status == 400
    status, _, body = request(server, "api/log?scope=refs&ref=refs%2Fheads%2Fnope")
    assert status == 400
    assert request(server, "api/log?order=sideways")[0] == 400
    assert request(server, "api/log?max=abc")[0] == 400


def test_commit_and_files(server, repo):
    status, d = get_json(server, "api/commit?sha=" + repo.shas["m1"])
    assert status == 200 and d["message"].endswith("With two lines.")
    status, d = get_json(server, "api/commit?sha=--help")
    assert status == 400
    status, d = get_json(server, "api/commit?sha=" + "0" * 40)
    assert status == 500 and d["error"]
    status, d = get_json(server, "api/files?sha=" + repo.shas["f1"])
    assert status == 200 and d["files"][0]["path"] == "b.txt"


def read_event(sock_file):
    event, data = None, None
    while True:
        line = sock_file.readline().decode().rstrip("\n")
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: "):
            data = line[6:]
        elif line == "" and event:
            return event, data


def test_events_announce_repo_changes(server, repo):
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=10)
    sock.sendall(("GET /%s/api/events HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % (server.token, server.port)).encode())
    f = sock.makefile("rb")
    assert f.readline().startswith(b"HTTP/1.0 200")
    assert read_event(f)[0] == "hello"
    deadline = time.time() + 5
    while server.lifetime.clients != 1 and time.time() < deadline:
        time.sleep(0.02)
    assert server.lifetime.clients == 1
    repo.commit("new commit while watching")
    assert read_event(f)[0] == "refs"
    f.close()
    sock.close()
    deadline = time.time() + 5
    while server.lifetime.clients != 0 and time.time() < deadline:
        time.sleep(0.05)
    assert server.lifetime.clients == 0  # closing the page is noticed quickly


@pytest.mark.parametrize("threaded", [
    pytest.param(False, marks=pytest.mark.skipif(os.name == "nt", reason="select() on pipes is POSIX only")),
    True,
])
def test_pipe_reader(threaded):
    """Both strategies (select on POSIX, reader thread on Windows) behave alike."""
    from gitgraph.server import _PipeReader
    r, w = os.pipe()
    reader = _PipeReader(r, threaded=threaded)
    try:
        assert reader.read(0.2) is None  # nothing yet: timeout, not EOF
        os.write(w, b"abc")
        got = b""
        deadline = time.time() + 5
        while got != b"abc" and time.time() < deadline:
            got += reader.read(0.5) or b""
        assert got == b"abc"
        os.close(w)
        w = -1
        tail = None
        while tail != b"" and time.time() < deadline:
            tail = reader.read(0.5)
        assert tail == b""  # EOF
    finally:
        reader.close()
        if w != -1:
            os.close(w)
        os.close(r)


def test_lifetime_policy():
    lt = Lifetime(auto_exit=True, startup_timeout_s=10, grace_s=2, idle_s=100)
    t0 = time.monotonic()
    assert not lt.should_exit(t0 + 5)
    assert lt.should_exit(t0 + 11)  # nobody ever connected
    lt.connect()
    assert not lt.should_exit(t0 + 1000)
    lt.bye()  # window closing: pagehide beacon, then the connection drops
    lt.disconnect()
    t1 = time.monotonic()
    assert not lt.should_exit(t1 + 1)  # reload grace
    assert lt.should_exit(t1 + 3)
    assert not Lifetime(auto_exit=False).should_exit(time.monotonic() + 1e6)


def test_lifetime_dropped_connection_waits_longer():
    lt = Lifetime(auto_exit=True, grace_s=2, idle_s=100)
    lt.connect()
    lt.disconnect()  # no bye: e.g. the browser discarded a background tab
    t1 = time.monotonic()
    assert not lt.should_exit(t1 + 3)
    assert lt.should_exit(t1 + 101)
    lt.connect()
    lt.disconnect()
    lt.bye()  # a beacon arriving just after the disconnect still counts
    assert lt.should_exit(time.monotonic() + 3)


def test_lifetime_goodbyes_are_per_page():
    lt = Lifetime(auto_exit=True, grace_s=2, idle_s=100)
    lt.connect("a")
    lt.connect("b")
    lt.bye("a")
    lt.disconnect("a")  # window A closed properly
    lt.disconnect("b")  # tab B dropped without a goodbye (discarded)
    assert not lt.should_exit(time.monotonic() + 3)
    lt.connect("c")
    lt.disconnect("c")
    lt.bye("c")  # late beacon from the last page
    assert lt.should_exit(time.monotonic() + 3)


def test_activity_restarts_the_countdown():
    lt = Lifetime(auto_exit=True, grace_s=2, idle_s=100)
    lt.connect("a")
    lt.bye("a")
    lt.disconnect("a")
    time.sleep(0.3)
    lt.touch()  # the reloaded page is fetching api/meta
    assert not lt.should_exit(time.monotonic() + 1.9)


def test_idle_connection_is_dropped(server, monkeypatch):
    from gitgraph import server as server_mod
    monkeypatch.setattr(server_mod.Handler, "timeout", 0.5)
    sock = socket.create_connection(("127.0.0.1", server.port), timeout=10)
    t0 = time.time()
    assert sock.recv(10) == b""  # the server gives up on a client that sends nothing
    assert time.time() - t0 < 5
    sock.close()


def test_fresh_launch_url(server):
    first = server.launch_code
    assert server.redeem_launch_code(first)
    url = server.fresh_launch_url()
    assert url.endswith(server.launch_code) and server.launch_code != first


def test_bye_endpoint(server):
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("POST", "/%s/api/bye" % server.token, body=b"", headers={"Host": "127.0.0.1:%d" % server.port})
    assert conn.getresponse().status == 204
    conn.close()
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    conn.request("POST", "/wrong/api/bye", body=b"", headers={"Host": "127.0.0.1:%d" % server.port})
    assert conn.getresponse().status == 404
    conn.close()


def test_server_exits_when_no_window(repo):
    srv = GitGraphServer(str(repo.path), auto_exit=True, startup_timeout_s=0.3)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    t.join(5)
    assert not t.is_alive()


def test_log_ref_scope_sees_new_and_deleted_refs(server, repo):
    get_json(server, "api/meta")  # fills the server's list of known refs
    repo.git("branch", "brand-new", repo.shas["f1"])
    status, _, body = request(server, "api/log?scope=refs&ref=refs%2Fheads%2Fbrand-new")
    assert status == 200 and parse_stream(body)[0][0] == repo.shas["f1"]  # unknown -> asked git again
    repo.git("branch", "-D", "brand-new")
    status, _, body = request(server, "api/log?scope=refs&ref=refs%2Fheads%2Fbrand-new")
    # still in the cached list: git log runs and reports the vanished ref with a non-zero exit
    assert status == 200 and body.endswith(b"\n") and not body.endswith(b"\x1eEND\t0\n")
    get_json(server, "api/meta")
    assert request(server, "api/log?scope=refs&ref=refs%2Fheads%2Fbrand-new")[0] == 400


def test_log_without_commits(empty_repo):
    srv = GitGraphServer(str(empty_repo.path), auto_exit=False, avatars=False)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    try:
        for scope in ("all", "local", "head"):
            status, _, body = request(srv, "api/log?scope=" + scope)
            assert status == 200 and body == b"\x1eEND\t0\n", (scope, body)
    finally:
        srv.shutdown()
        t.join(5)


def test_git_process_counts(repo, monkeypatch):
    """Each git start costs ~15 ms on macOS and ~60 ms on Windows: keep the counts low."""
    import subprocess
    srv = GitGraphServer(str(repo.path), auto_exit=False, avatars=False, watch_interval_s=3600)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    started = []
    real = subprocess.Popen

    class Counting(real):  # subprocess.run starts its process through Popen too
        def __init__(self, args, *a, **k):
            started.append((list(args), k.get("env")))
            super().__init__(args, *a, **k)

    try:
        assert srv._first_meta_done.wait(10)
        get_json(srv, "api/meta")  # the warmed-up answer
        srv.watcher.current()
        srv.lifetime.connect("p")  # a page is open: the poller's signature is used
        monkeypatch.setattr(subprocess, "Popen", Counting)

        def count(fn):
            del started[:]
            fn()
            return len(started)

        assert count(lambda: get_json(srv, "api/meta")) <= 2
        assert count(lambda: srv.watcher.current_state() and gitdata.repo_signature(srv.repo)) <= 2
        for q in ("scope=all", "scope=local", "scope=head", "scope=refs&ref=refs%2Fheads%2Fwip"):
            assert count(lambda: request(srv, "api/log?" + q)) == 1, q
        log_env = started[-1][1]
        assert log_env is not None and log_env.get("GIT_FLUSH") == "0"  # git writes whole blocks
    finally:
        monkeypatch.undo()
        srv.lifetime.disconnect("p")
        srv.shutdown()
        t.join(5)

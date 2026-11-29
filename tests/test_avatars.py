"""Author pictures: host detection, lookups, caching and limits (no real network)."""

import io
import json
import os
import struct
import time
import urllib.error
import zlib

import pytest

from gitgraph import avatars


def png(color=b"\xff\x00\x00"):
    """A valid 1x1 PNG."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    raw = b"\x00" + color
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class FakeResponse(io.BytesIO):
    def __init__(self, body, ctype):
        super().__init__(body)
        self.headers = {"Content-Type": ctype}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeWeb:
    """Stands in for urlopen: routes by URL prefix, records every request."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.bodies = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.calls.append((url, dict(req.header_items())))
        self.bodies.append(req.data)
        for prefix, answer in self.routes.items():
            if url.startswith(prefix):
                if callable(answer):  # answer from the request (e.g. a GraphQL body)
                    answer = answer(json.loads(req.data.decode("utf-8")) if req.data else None)
                if isinstance(answer, Exception):
                    raise answer
                body, ctype = answer
                return FakeResponse(body, ctype)
        raise urllib.error.HTTPError(url, 404, "not found", {}, None)


GITHUB = {"kind": "github", "base": "https://api.github.com", "path": "acme/app"}
GITLAB = {"kind": "gitlab", "base": "https://gitlab.example.org", "path": "group/app"}


def lookups(web):
    """The requests about authors (without the one-off "who owns the token" ones)."""
    return [(u, h, b) for (u, h), b in zip(web.calls, web.bodies) if "/api/v4/user" not in u]


def service(tmp_path, host, routes, **kw):
    web = FakeWeb(routes)
    return avatars.AvatarService(host, str(tmp_path), token=kw.pop("token", ""), opener=web, **kw), web


@pytest.mark.parametrize("url,expected", [
    ("git@github.com:acme/app.git", ("github", "acme/app")),
    ("https://github.com/acme/app", ("github", "acme/app")),
    ("ssh://git@github.com/acme/app.git", ("github", "acme/app")),
    ("https://gitlab.com/group/sub/app.git", ("gitlab", "group/sub/app")),
    ("git@code.gitlab.host:team/app.git", ("gitlab", "team/app")),
    ("ssh://git@gitlab.example.org:2222/g/app.git", ("gitlab", "g/app")),
    ("git@github.com-work:acme/app.git", ("github", "acme/app")),  # ~/.ssh/config alias
    ("https://bitbucket.org/acme/app.git", None),
    ("/srv/git/app.git", None),
])
def test_parse_remote(url, expected):
    info = avatars.parse_remote(url)
    assert (info and (info["kind"], info["path"])) == (expected or None)


def test_detect_host_uses_origin(repo):
    assert avatars.detect_host(str(repo.path)) is None  # no remotes: no lookups at all
    repo.git("remote", "add", "upstream", "https://example.com/x.git")
    repo.git("remote", "add", "origin", "git@github.com:acme/app.git")
    assert avatars.detect_host(str(repo.path))["kind"] == "github"


def test_github_noreply_needs_no_api(tmp_path):
    svc, web = service(tmp_path, GITHUB, {"https://avatars.githubusercontent.com/u/42": (png(), "image/png")})
    data, ctype = svc.get("42+alice@users.noreply.github.com", "a" * 40)
    assert ctype == "image/png" and data.startswith(b"\x89PNG")
    assert [u for u, _ in web.calls] == ["https://avatars.githubusercontent.com/u/42?s=80&v=4"]
    assert svc.get("42+alice@users.noreply.github.com") == (data, ctype)  # from the disk cache
    assert len(web.calls) == 1


def test_github_api_resolves_other_emails(tmp_path):
    api = json.dumps({"author": {"avatar_url": "https://avatars.githubusercontent.com/u/7?v=4"}}).encode()
    svc, web = service(tmp_path, GITHUB, {
        "https://api.github.com/repos/acme/app/commits/" + "b" * 40: (api, "application/json"),
        "https://avatars.githubusercontent.com/u/7": (png(), "image/jpeg"),
    }, token="t0ken")
    assert svc.get("bob@example.com", "b" * 40)[1] == "image/jpeg"
    assert web.calls[0][1].get("Authorization") == "Bearer t0ken"
    assert svc.get("nobody@example.com") is None  # no commit to ask about: no lookup


def test_github_rate_limit_pauses_api_and_is_not_cached(tmp_path):
    limited = urllib.error.HTTPError("u", 403, "rate limited", {"X-RateLimit-Reset": str(time.time() + 3600)}, None)
    svc, web = service(tmp_path, GITHUB, {"https://api.github.com/": limited})
    assert svc.get("carol@example.com", "c" * 40) is None
    assert svc.get("dan@example.com", "d" * 40) is None
    assert len(web.calls) == 1  # paused until the reset
    assert not any(n.endswith(".json") for n in os.listdir(svc.cache_dir)) if os.path.isdir(svc.cache_dir) else True


def test_gitlab_ignores_gravatar_and_caches_the_miss(tmp_path):
    svc, web = service(tmp_path, GITLAB, {
        "https://gitlab.example.org/api/v4/avatar?email=erin": (
            json.dumps({"avatar_url": "https://secure.gravatar.com/avatar/abc?s=80"}).encode(), "application/json"),
        "https://gitlab.example.org/api/v4/avatar?email=frank": (
            json.dumps({"avatar_url": "/uploads/-/system/user/avatar/9/a.png"}).encode(), "application/json"),
        "https://gitlab.example.org/uploads/": (png(), "image/png"),
    })
    assert svc.get("erin@example.com") is None
    assert not any("gravatar" in u for u, _ in web.calls)  # never contacted
    calls = len(web.calls)
    assert svc.get("erin@example.com") is None and len(web.calls) == calls  # the miss is cached
    assert svc.get("frank@example.com")[1] == "image/png"


GRAPHQL = "https://gitlab.example.org/api/graphql"


def commit_answer(sha, avatar=None, email="x@example.com", project=True):
    """A GitLab GraphQL answer for the commit-author query."""
    if not project:
        return json.dumps({"data": {"project": None}}).encode(), "application/json"
    author = {"avatarUrl": avatar} if avatar else None
    commit = {"sha": sha, "authorEmail": email, "author": author}
    return (json.dumps({"data": {"project": {"repository": {"tree": {"lastCommit": commit}}}}}).encode(),
            "application/json")


def test_gitlab_finds_the_author_of_the_commit(tmp_path):
    sha = "e" * 40
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: lambda q: commit_answer(q["variables"]["sha"], "/uploads/-/system/user/avatar/3/me.png"),
        "https://gitlab.example.org/uploads/": (png(), "image/png"),
    }, token="gl-t0ken")
    assert svc.get("private-commit-email@example.com", sha)[1] == "image/png"
    query = json.loads(lookups(web)[0][2].decode("utf-8"))
    assert query["variables"] == {"project": "group/app", "sha": sha}
    assert [u for u, _, _ in lookups(web)] == [GRAPHQL, "https://gitlab.example.org/uploads/-/system/user/avatar/3/me.png"]
    assert all(h.get("Authorization") == "Bearer gl-t0ken" for _, h in web.calls)  # same server only


def test_gitlab_commit_without_a_user_is_a_cached_miss(tmp_path):
    svc, web = service(tmp_path, GITLAB, {GRAPHQL: lambda q: commit_answer(q["variables"]["sha"])})
    assert svc.get("stranger@example.com", "f" * 40) is None
    assert [u for u, _ in web.calls] == [GRAPHQL]  # GitLab answered: no email lookup
    assert svc.get("stranger@example.com", "f" * 40) is None and len(web.calls) == 1


def test_gitlab_falls_back_to_the_public_email_lookup(tmp_path):
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: lambda q: commit_answer("", project=False),  # private project, no token
        "https://gitlab.example.org/api/v4/avatar?email=gina": (
            json.dumps({"avatar_url": "/uploads/-/system/user/avatar/5/g.png"}).encode(), "application/json"),
        "https://gitlab.example.org/uploads/": (png(), "image/png"),
    })
    assert svc.get("gina@example.com", "1" * 40)[1] == "image/png"
    assert [u.split("?")[0] for u, _ in web.calls] == [
        GRAPHQL, "https://gitlab.example.org/api/v4/avatar", "https://gitlab.example.org/uploads/-/system/user/avatar/5/g.png"]
    assert not any("Authorization" in h for _, h in web.calls)


def test_gitlab_rejected_token_is_dropped(tmp_path):
    rejected = urllib.error.HTTPError(GRAPHQL, 401, "unauthorized", {}, None)
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: rejected,
        "https://gitlab.example.org/api/v4/avatar": (json.dumps({"avatar_url": None}).encode(), "application/json"),
    }, token="expired")
    assert svc.get("hal@example.com", "2" * 40) is None
    calls = lookups(web)
    assert calls[0][1].get("Authorization") == "Bearer expired"
    assert "Authorization" not in calls[1][1]  # the email lookup ran without it
    assert svc.get("ida@example.com", "3" * 40) is None
    assert "Authorization" not in lookups(web)[2][1]  # and so does everything after


def test_gitlab_empty_commit_is_not_taken_for_another(tmp_path):
    # GitLab names the last commit that changed files: for an empty commit, an older one
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: lambda q: commit_answer("9" * 40, "/uploads/other.png", email="someone-else@example.com"),
        "https://gitlab.example.org/api/v4/avatar": (json.dumps({"avatar_url": None}).encode(), "application/json"),
    })
    assert svc.get("jo@example.com", "4" * 40) is None
    assert not any("/uploads/" in u for u, _ in web.calls)



def test_gitlab_asks_about_a_pushed_commit_of_the_author(tmp_path, repo):
    # the newest commit shown (a local merge) is unknown to GitLab; origin/main has m2
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: lambda q: commit_answer(q["variables"]["sha"], "/uploads/a.png", email="alice@example.com"),
        "https://gitlab.example.org/uploads/": (png(), "image/png"),
    }, repo=str(repo.path))
    assert svc.get("Alice@Example.com", repo.shas["merge"])[1] == "image/png"
    assert json.loads(web.bodies[0].decode("utf-8"))["variables"]["sha"] == repo.shas["m2"]


def test_gitlab_tries_the_shown_commit_when_gitlab_does_not_know_the_pushed_one(tmp_path, repo):
    asked = []

    def answer(q):
        asked.append(q["variables"]["sha"])
        if q["variables"]["sha"] == repo.shas["m2"]:  # e.g. the remote was force-pushed since
            return json.dumps({"data": {"project": {"repository": {"tree": None}}}}).encode(), "application/json"
        return commit_answer(q["variables"]["sha"], "/uploads/a.png")
    svc, _ = service(tmp_path, GITLAB, {GRAPHQL: answer, "https://gitlab.example.org/uploads/": (png(), "image/png")},
                     repo=str(repo.path))
    assert svc.get("alice@example.com", repo.shas["w1"])
    assert asked == [repo.shas["m2"], repo.shas["w1"]]


@pytest.mark.parametrize("failure", [
    urllib.error.URLError(TimeoutError("timed out")),
    TimeoutError("timed out"),
    urllib.error.HTTPError(GRAPHQL, 502, "bad gateway", {}, None),
    urllib.error.HTTPError(GRAPHQL, 429, "too many", {}, None),
], ids=["urlerror-timeout", "timeout", "http-502", "http-429"])  # Python 3.9: pytest can't name an HTTPError
def test_gitlab_graphql_trouble_falls_back_to_the_email_lookup(tmp_path, failure):
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: failure,
        "https://gitlab.example.org/api/v4/avatar": (
            json.dumps({"avatar_url": "/uploads/k.png"}).encode(), "application/json"),
        "https://gitlab.example.org/uploads/": (png(), "image/png"),
    })
    assert svc.get("kim@example.com", "5" * 40)[1] == "image/png"
    assert svc.retry_after("kim@example.com") == 0


def test_network_trouble_asks_again_later(tmp_path, monkeypatch):
    svc, web = service(tmp_path, GITLAB, {"https://": urllib.error.URLError("offline")})
    now = [1000.0]
    monkeypatch.setattr(avatars.time, "time", lambda: now[0])
    assert svc.get("lee@example.com") is None
    assert svc.retry_after("lee@example.com") == avatars.RETRY_S
    calls = len(web.calls)
    assert svc.get("lee@example.com") is None and len(web.calls) == calls  # not hammered
    now[0] += avatars.RETRY_S + 1
    assert svc.retry_after("lee@example.com") == 0
    svc.get("lee@example.com")
    assert len(web.calls) > calls


def test_gitlab_token_owner_gets_their_own_picture(tmp_path):
    # e.g. your newest commits are not pushed yet: GitLab cannot name their author
    svc, web = service(tmp_path, GITLAB, {
        "https://gitlab.example.org/api/v4/user/emails": (json.dumps([
            {"email": "Me@Old-Job.example", "confirmed_at": "2020-01-01"},
            {"email": "unverified@example.com", "confirmed_at": None}]).encode(), "application/json"),
        "https://gitlab.example.org/api/v4/user": (json.dumps({
            "email": "me@example.com", "commit_email": None, "public_email": "",
            "avatar_url": "https://gitlab.example.org/uploads/-/system/user/avatar/1/me.png"}).encode(),
            "application/json"),
        "https://gitlab.example.org/uploads/": (png(), "image/png"),
        GRAPHQL: lambda q: commit_answer("", project=False),
        "https://gitlab.example.org/api/v4/avatar": (json.dumps({"avatar_url": None}).encode(), "application/json"),
    }, token="gl-t0ken")
    assert svc.get("ME@example.com", "6" * 40)[1] == "image/png"
    assert svc.get("me@old-job.example", "7" * 40)[1] == "image/png"
    assert not any(u == GRAPHQL for u, _ in web.calls)  # no commit lookup needed for you
    assert svc.get("unverified@example.com", "8" * 40) is None
    assert sum(u.endswith("/api/v4/user") for u, _ in web.calls) == 1  # asked once


def test_gitlab_without_token_does_not_ask_who_you_are(tmp_path):
    svc, web = service(tmp_path, GITLAB, {
        GRAPHQL: lambda q: commit_answer(q["variables"]["sha"]),
    })
    assert svc.get("me@example.com", "9" * 40) is None
    assert not any("/api/v4/user" in u for u, _ in web.calls)

def test_gitlab_token_sources(tmp_path, monkeypatch):
    from conftest import make_program
    glab = make_program(tmp_path, "glab", (
        "import os, sys\n"
        "assert 'GITLAB_TOKEN' not in os.environ\n"  # gitgraph must not let glab echo the variable
        "if sys.argv[1:] == ['config', 'get', 'token', '--host', 'gitlab.example.org']:\n"
        "    print('from-glab')\n"))
    monkeypatch.setenv("PATH", str(glab.parent))
    for var in ("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN", "GITLAB_HOST", "GL_HOST"):
        monkeypatch.delenv(var, raising=False)
    assert avatars._gitlab_token("gitlab.example.org") == "from-glab"
    assert avatars._gitlab_token("other.example.org") is None
    monkeypatch.setenv("GITLAB_TOKEN", "from-env")
    assert avatars._gitlab_token("gitlab.example.org") == "from-env"
    monkeypatch.setenv("GITLAB_HOST", "https://gitlab.com")  # the variable belongs to another server
    assert avatars._gitlab_token("gitlab.example.org") == "from-glab"
    assert avatars._gitlab_token("gitlab.com") == "from-env"


def test_rejects_non_images_and_huge_files(tmp_path):
    svc, _ = service(tmp_path, GITHUB, {
        "https://avatars.githubusercontent.com/u/1": (b"<svg onload=alert(1)>", "image/svg+xml"),
        "https://avatars.githubusercontent.com/u/2": (b"x" * (avatars.MAX_BYTES + 1), "image/png"),
    })
    assert svc.get("1+a@users.noreply.github.com") is None
    assert svc.get("2+b@users.noreply.github.com") is None


def test_offline_is_not_remembered_on_disk(tmp_path):
    svc, _ = service(tmp_path, GITLAB, {"https://": urllib.error.URLError("offline")})
    assert svc.get("gina@example.com") is None
    assert not os.path.isdir(svc.cache_dir) or os.listdir(svc.cache_dir) == []


def test_session_lookup_budget(tmp_path):
    svc, web = service(tmp_path, GITHUB, {"https://avatars.githubusercontent.com/": (png(), "image/png")})
    svc.max_lookups = 2
    assert svc.get("1+a@users.noreply.github.com")
    assert svc.get("2+b@users.noreply.github.com")
    assert svc.get("3+c@users.noreply.github.com") is None  # budget spent
    assert len(web.calls) == 2
    assert svc.get("1+a@users.noreply.github.com")  # cached ones still show


def test_cache_size_is_capped(tmp_path):
    big = png() + b"\0" * 20000  # ~20 KB "image"
    svc, _ = service(tmp_path, GITHUB, {"https://avatars.githubusercontent.com/": (big, "image/png")})
    svc.max_cache_bytes = 100 * 1024
    for i in range(30):  # ~600 KB worth of pictures
        assert svc.get("%d+u%d@users.noreply.github.com" % (i, i))
    svc.prune()
    total = sum(os.path.getsize(os.path.join(svc.cache_dir, n)) for n in os.listdir(svc.cache_dir))
    assert total <= svc.max_cache_bytes
    assert svc.get("29+u29@users.noreply.github.com")  # the most recent ones are kept


class StubService:
    def __init__(self):
        self.asked = []

    def get(self, email, sha=None):
        self.asked.append((email, sha))
        return (png(), "image/png") if email == "alice@example.com" else None

    def retry_after(self, email):
        return 42.0 if email == "offline@example.com" else 0.0


def test_server_avatar_endpoint(repo):
    import http.client
    import threading

    from gitgraph.server import GitGraphServer

    stub = StubService()
    srv = GitGraphServer(str(repo.path), auto_exit=False, avatar_service=stub)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    try:
        def get(path):
            conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
            conn.request("GET", "/%s/%s" % (srv.token, path), headers={"Host": "127.0.0.1:%d" % srv.port})
            res = conn.getresponse()
            out = res.status, res.getheader("Content-Type"), res.read()
            conn.close()
            return out
        assert json.loads(get("api/meta")[2])["avatars"] is True
        status, ctype, body = get("api/avatar?email=alice%40example.com&sha=" + repo.shas["m1"])
        assert status == 200 and ctype == "image/png" and body.startswith(b"\x89PNG")
        assert get("api/avatar?email=nobody%40example.com")[0] == 204
        assert get("api/avatar?email=offline%40example.com")[0] == 503  # the page asks again later
        assert get("api/avatar?email=alice%40example.com&sha=--evil")[0] == 400
        assert stub.asked[0] == ("alice@example.com", repo.shas["m1"])
    finally:
        srv.shutdown()
        t.join(5)


def test_no_remote_means_no_avatars(repo):
    from gitgraph.server import GitGraphServer
    srv = GitGraphServer(str(repo.path), auto_exit=False)
    try:
        assert srv.avatar_service() is None  # no GitHub/GitLab remote: nothing is contacted
    finally:
        srv.server_close()
    off = GitGraphServer(str(repo.path), auto_exit=False, avatars=False)
    try:
        repo.git("remote", "add", "origin", "git@github.com:acme/app.git")
        assert off.avatar_service() is None  # --no-avatars
    finally:
        off.server_close()


def test_old_or_tokenless_misses_are_asked_again(tmp_path):
    sha = "5" * 40
    routes = {GRAPHQL: lambda q: commit_answer(q["variables"]["sha"])}  # "no user"
    svc, web = service(tmp_path, GITLAB, routes)  # no token
    assert svc.get("kim@example.com", sha) is None and len(web.calls) == 1
    assert service(tmp_path, GITLAB, routes)[0].get("kim@example.com", sha) is None  # trusted: still no token
    svc, web = service(tmp_path, GITLAB, routes, token="new-login")
    assert svc.get("kim@example.com", sha) is None and len(lookups(web)) == 1  # made without a token: asked again
    svc, web = service(tmp_path, GITLAB, routes, token="new-login")
    assert svc.get("kim@example.com", sha) is None and web.calls == []  # made with one: trusted
    meta = [n for n in os.listdir(svc.cache_dir) if n.endswith(".json")][0]
    with open(os.path.join(svc.cache_dir, meta), "w") as fh:
        json.dump({"t": time.time(), "type": ""}, fh)  # a miss saved by gitgraph 1.1.0 or older
    svc, web = service(tmp_path, GITLAB, routes, token="new-login")
    assert svc.get("kim@example.com", sha) is None and len(lookups(web)) == 1

from collections.abc import AsyncIterator
from typing import cast

import pytest

from fake_http import FakeHttp
from quality_guard.platforms.base import Platform, PlatformError, PrState, StatusState
from quality_guard.platforms.factory import build_platform

SHA = "c" * 40
LONG = "x" * 200

# kind -> (API prefix of the repository, commit lookup path, its body, status path)
CASES = {
    "github": (
        "/repos/acme/app",
        "/repos/acme/app/commits/v1.0",
        {"sha": SHA},
        f"/repos/acme/app/statuses/{SHA}",
    ),
    "gitlab": (
        "/api/v4/projects/acme%2Fapp",
        "/api/v4/projects/acme%2Fapp/repository/commits/v1.0",
        {"id": SHA},
        f"/api/v4/projects/acme%2Fapp/statuses/{SHA}",
    ),
    "forgejo": (
        "/api/v1/repos/acme/app",
        "/api/v1/repos/acme/app/commits",
        [{"sha": SHA}],
        f"/api/v1/repos/acme/app/statuses/{SHA}",
    ),
}
BASE_URLS = {
    "github": "https://api.github.com",
    "gitlab": "https://gitlab.example",
    "forgejo": "https://git.example",
}


@pytest.fixture(params=sorted(CASES))
def kind(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture
def http() -> FakeHttp:
    return FakeHttp()


@pytest.fixture
async def platform(kind: str, http: FakeHttp) -> AsyncIterator[Platform]:
    client = build_platform(
        kind, BASE_URLS[kind], "acme/app", token="tok", transport=http.transport()
    )
    yield client
    await client.aclose()


async def test_resolve_gives_the_commit_of_an_annotated_tag(
    kind: str, http: FakeHttp, platform: Platform
) -> None:
    _, path, body, _ = CASES[kind]
    http.on("GET", path, body)
    assert await platform.resolve("v1.0") == SHA


async def test_resolve_of_an_unknown_ref_is_an_error(kind: str, platform: Platform) -> None:
    with pytest.raises(PlatformError):
        await platform.resolve("nope")


@pytest.mark.parametrize(
    ("state", "names"),
    [
        ("pending", {"github": "pending", "gitlab": "pending", "forgejo": "pending"}),
        ("success", {"github": "success", "gitlab": "success", "forgejo": "success"}),
        ("failure", {"github": "failure", "gitlab": "failed", "forgejo": "failure"}),
        ("error", {"github": "error", "gitlab": "failed", "forgejo": "error"}),
    ],
)
async def test_set_status_uses_the_platforms_words_and_cuts_the_description(
    kind: str, http: FakeHttp, platform: Platform, state: str, names: dict[str, str]
) -> None:
    path = CASES[kind][3]
    http.on("POST", path, {})
    await platform.set_status(
        SHA, "quality-guard/check", cast(StatusState, state), LONG, "https://qg/runs/1"
    )
    sent = http.sent_json("POST", path)
    assert sent["state"] == names[kind]
    assert sent["target_url"] == "https://qg/runs/1"
    assert len(sent["description"]) == 140
    assert sent["name" if kind == "gitlab" else "context"] == "quality-guard/check"


async def test_pull_request_carries_head_and_base(
    kind: str, http: FakeHttp, platform: Platform
) -> None:
    prefix = CASES[kind][0]
    if kind == "gitlab":
        http.on(
            "GET",
            f"{prefix}/merge_requests/7",
            {
                "iid": 7,
                "title": "feat: x",
                "web_url": "u",
                "state": "opened",
                "source_branch": "topic",
                "target_branch": "main",
                "sha": "h" * 40,
                "diff_refs": {"base_sha": "b" * 40},
            },
        )
    else:
        http.on(
            "GET",
            f"{prefix}/pulls/7",
            {
                "number": 7,
                "title": "feat: x",
                "html_url": "u",
                "state": "open",
                "merged": False,
                "head": {"ref": "topic", "sha": "h" * 40},
                "base": {"ref": "main", "sha": "b" * 40},
            },
        )
    found = await platform.pull_request(7)
    assert (found.number, found.title, found.branch, found.base) == (7, "feat: x", "topic", "main")
    assert (found.head_sha, found.base_sha, found.state) == ("h" * 40, "b" * 40, PrState.OPEN)


async def test_head_ref_and_credential(kind: str, platform: Platform) -> None:
    expected = "refs/merge-requests/7/head" if kind == "gitlab" else "refs/pull/7/head"
    assert platform.head_ref(7) == expected
    assert (await platform.credential()).token == "tok"


async def test_repository(kind: str, http: FakeHttp, platform: Platform) -> None:
    prefix = CASES[kind][0]
    if kind == "gitlab":
        body = {
            "path_with_namespace": "acme/app",
            "default_branch": "main",
            "http_url_to_repo": "https://gitlab.example/acme/app.git",
            "web_url": "https://gitlab.example/acme/app",
        }
    else:
        body = {
            "full_name": "acme/app",
            "default_branch": "main",
            "clone_url": "https://x/acme/app.git",
            "html_url": "https://x/acme/app",
        }
    http.on("GET", prefix, body)
    info = await platform.repository()
    assert info.full_name == "acme/app"
    assert info.default_branch == "main"
    assert info.clone_url.endswith("/acme/app.git")


def test_an_unknown_kind_is_refused() -> None:
    with pytest.raises(ValueError, match="bitbucket"):
        build_platform("bitbucket", "https://x", "a/b", token="t")

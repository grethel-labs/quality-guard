"""The runner's Git, against a real Git server over HTTP."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from git_server import TOKEN, USERNAME, GitServer, git
from quality_guard.detect import sort_files
from quality_guard.runner.git import Git, GitError
from quality_guard.wire import GitCredential


@pytest.fixture
def server(tmp_path: Path) -> Iterator[GitServer]:
    made = GitServer(tmp_path / "server")
    made.create("demo", {"a.py": "x = 1\n", "old.py": "y = 1\n", "gone.py": "z = 1\n"})
    yield made
    made.stop()


def make_git(server: GitServer, work: Path, token: str = TOKEN) -> Git:
    return Git(
        work / "git",
        work / "tree",
        server.url("demo"),
        GitCredential(username=USERNAME, token=token),
        home=work / "home",
    )


def fork_pull_request(server: GitServer) -> str:
    """A commit that only a pull request ref carries, as with a pull request from a fork."""
    sha = server.commit("demo", "fork-topic", {"b.py": "b = 2\n"}, "feat: from a fork")
    server.set_ref("demo", "refs/pull/7/head", sha)
    server.delete_branch("demo", "fork-topic")
    return sha


async def test_a_fork_pull_request_is_checked_out_without_git_data_in_the_tree(
    server: GitServer, tmp_path: Path
) -> None:
    sha = fork_pull_request(server)
    repository = make_git(server, tmp_path / "work")
    await repository.checkout("refs/pull/7/head", sha)
    tree = tmp_path / "work" / "tree"
    assert (tree / "b.py").read_text() == "b = 2\n"
    assert not (tree / ".git").exists()
    assert sorted(await repository.tracked()) == ["a.py", "b.py", "gone.py", "old.py"]
    for path in (tmp_path / "work").rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


async def test_a_commit_that_is_not_on_the_ref_is_refused(
    server: GitServer, tmp_path: Path
) -> None:
    other = server.commit("demo", "other", {"c.py": "c\n"}, "feat: elsewhere")
    with pytest.raises(GitError, match="not on refs/heads/main"):
        await make_git(server, tmp_path / "work").checkout("refs/heads/main", other)


async def test_a_commit_can_be_fetched_by_its_id(server: GitServer, tmp_path: Path) -> None:
    sha = server.head("demo", "main")
    repository = make_git(server, tmp_path / "work")
    await repository.checkout("", sha)
    assert (tmp_path / "work" / "tree" / "a.py").is_file()
    with pytest.raises(GitError):
        await make_git(server, tmp_path / "work2").checkout("", "f" * 40)


async def test_changed_names_deleted_and_both_names_of_a_rename(
    server: GitServer, tmp_path: Path
) -> None:
    base = server.head("demo", "main")
    clone = tmp_path / "clone"
    git("clone", "--quiet", str(server.repositories / "demo.git"), str(clone), cwd=tmp_path)
    git("checkout", "--quiet", "-b", "topic", cwd=clone)
    git("mv", "old.py", "new.py", cwd=clone)
    git("rm", "--quiet", "gone.py", cwd=clone)
    git("commit", "--quiet", "-m", "refactor: move", cwd=clone)
    (clone / "a.py").write_text("x = 2\n")
    git("commit", "--quiet", "-am", "fix: change a", cwd=clone)
    git("push", "--quiet", "origin", "topic", cwd=clone)
    sha = git("rev-parse", "HEAD", cwd=clone)
    server.commit("demo", "main", {"later.py": "l\n"}, "feat: later on main")
    repository = make_git(server, tmp_path / "work")
    await repository.checkout("refs/heads/topic", sha)
    merge_base, names = await repository.changed("main")
    assert merge_base == base
    assert sorted(names) == ["a.py", "gone.py", "new.py", "old.py"]
    assert await repository.titles(merge_base) == ["fix: change a", "refactor: move"]
    assert await repository.file(base, "old.py") == b"y = 1\n"
    assert await repository.file(sha, "old.py") is None


async def test_a_fetch_that_fails_once_is_retried_with_the_same_refspec(
    server: GitServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = fork_pull_request(server)
    repository = make_git(server, tmp_path / "work")

    real = repository._fetch
    tried: set[tuple[str, ...]] = set()

    async def blip(*refspecs: str, check: bool = False) -> bool:
        if refspecs not in tried:
            tried.add(refspecs)
            return False  # as if the network dropped the first attempt
        return await real(*refspecs, check=check)

    monkeypatch.setattr(repository, "_fetch", blip)
    await repository.checkout("refs/pull/7/head", sha)
    merge_base, names = await repository.changed("main")
    assert merge_base == server.head("demo", "main")
    assert names == ["b.py"]


async def test_a_wrong_token_fails_without_showing_it(server: GitServer, tmp_path: Path) -> None:
    repository = make_git(server, tmp_path / "work", token="wrong-token-123")
    with pytest.raises(GitError) as raised:
        await repository.checkout("refs/heads/main", server.head("demo", "main"))
    assert "wrong-token-123" not in str(raised.value)


async def test_a_link_to_a_host_file_is_never_read(server: GitServer, tmp_path: Path) -> None:
    clone = tmp_path / "clone"
    git("clone", "--quiet", str(server.repositories / "demo.git"), str(clone), cwd=tmp_path)
    (clone / "host.py").symlink_to("/etc/hostname")
    (clone / "dir").symlink_to("/etc")
    git("add", "-A", cwd=clone)
    git("commit", "--quiet", "-m", "feat: links", cwd=clone)
    git("push", "--quiet", "origin", "HEAD:refs/pull/9/head", cwd=clone)
    sha = git("rev-parse", "HEAD", cwd=clone)
    repository = make_git(server, tmp_path / "work")
    await repository.checkout("refs/pull/9/head", sha)
    listing = sort_files(tmp_path / "work" / "tree", await repository.tracked())
    assert "host.py" not in listing.files
    assert "dir" not in listing.files
    assert "host.py" in listing.tracked


@pytest.mark.parametrize("ref", ["main", "refs/heads/../x", "--upload-pack=x", "refs/heads/a b"])
async def test_a_ref_that_is_not_a_plain_ref_is_refused(
    server: GitServer, tmp_path: Path, ref: str
) -> None:
    with pytest.raises(GitError, match="not a ref"):
        await make_git(server, tmp_path / "work").checkout(ref, "a" * 40)

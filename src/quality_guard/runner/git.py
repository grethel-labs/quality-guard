"""Git for a runner, set up so that a foreign repository cannot use it against us.

Copied from repo-guard 568ca0f (runner/git.py) and changed to fetch a commit by its ref.
Git's own data lives outside the checkout the tools see. The credential is handed to
Git through the environment for the one command that needs it; it is never written to
a file or a command line. Hooks and the user's and the system's configuration are off.
"""

from __future__ import annotations

import asyncio
import base64
import os
import re
from pathlib import Path

from quality_guard.detect import git_command
from quality_guard.wire import GitCredential

GIT_SECONDS = 900
_REF = re.compile(r"^refs/[A-Za-z0-9][A-Za-z0-9._/-]{0,240}$")
_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,240}$")
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")
_HEAD = "refs/quality-guard/head"
_BASE = "refs/quality-guard/base"


class GitError(Exception):
    """A Git command failed; the text is Git's own, with secrets removed."""


def _check_ref(ref: str) -> str:
    if not _REF.match(ref) or ".." in ref or ref.endswith(("/", ".lock")):
        raise GitError(f"not a ref this runner accepts: {ref!r}")
    return ref


def _check_branch(name: str) -> str:
    if not _BRANCH.match(name) or ".." in name or name.endswith(("/", ".lock")):
        raise GitError(f"not a ref this runner accepts: {name!r}")
    return name


def _check_sha(sha: str) -> str:
    if not _SHA.match(sha):
        raise GitError(f"not a commit id: {sha!r}")
    return sha


class Git:
    def __init__(
        self,
        git_dir: Path,
        tree: Path,
        url: str,
        credential: GitCredential,
        *,
        ca_file: Path | None = None,
        home: Path,
    ) -> None:
        if not url.startswith(("https://", "http://")):
            raise GitError("only repositories reached over HTTP(S) are supported")
        self._git_dir = git_dir
        self._tree = tree
        self._url = url
        self._credential = credential
        self._ca_file = ca_file
        self._home = home

    @property
    def tree(self) -> Path:
        return self._tree

    def _environment(self, *, remote: bool) -> dict[str, str]:
        settings = {
            "core.hooksPath": os.devnull,
            "core.fsmonitor": "false",
            "protocol.file.allow": "never",
            "credential.helper": "",
            "advice.detachedHead": "false",
            "gc.auto": "0",
            "fetch.recurseSubmodules": "false",
            "submodule.recurse": "false",
        }
        if self._ca_file:
            settings["http.sslCAInfo"] = str(self._ca_file)
        if remote:
            pair = f"{self._credential.username}:{self._credential.token}".encode()
            settings["http.extraHeader"] = "Authorization: Basic " + base64.b64encode(pair).decode()
        environment = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self._home),
            "GIT_DIR": str(self._git_dir),
            "GIT_WORK_TREE": str(self._tree),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": str(len(settings)),
            "LC_ALL": "C",
        }
        for index, (key, value) in enumerate(settings.items()):
            environment[f"GIT_CONFIG_KEY_{index}"] = key
            environment[f"GIT_CONFIG_VALUE_{index}"] = value
        return environment

    async def _run(
        self, *arguments: str, remote: bool = False, check: bool = True
    ) -> tuple[int, bytes]:
        process = await asyncio.create_subprocess_exec(
            git_command(),
            *arguments,
            cwd=self._tree,
            env=self._environment(remote=remote),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            output, errors = await asyncio.wait_for(process.communicate(), GIT_SECONDS)
        except TimeoutError as error:
            process.kill()
            await process.wait()
            raise GitError(f"git {arguments[0]} did not finish in {GIT_SECONDS} seconds") from error
        if check and process.returncode != 0:
            text = errors.decode(errors="replace").replace(self._credential.token, "***")
            raise GitError(f"git {arguments[0]} failed: {text.strip()[-2000:]}")
        return process.returncode or 0, output

    async def _text(self, *arguments: str) -> str:
        return (await self._run(*arguments))[1].decode("utf-8", "replace").strip()

    async def _fetch(self, *refspecs: str) -> bool:
        code, _ = await self._run(
            "fetch",
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            self._url,
            *refspecs,
            remote=True,
            check=False,
        )
        return code == 0

    async def checkout(self, fetch_ref: str, sha: str) -> None:
        """Fetches the history of ``sha`` through ``fetch_ref`` and checks the commit out.

        Without a ref the commit is fetched by its id; when the server refuses that,
        every branch and tag is fetched and the commit has to be among them.
        """
        _check_sha(sha)
        if fetch_ref:
            _check_ref(fetch_ref)
        for folder in (self._tree, self._home, self._git_dir.parent):
            folder.mkdir(parents=True, exist_ok=True)
        await self._run("init", "--quiet", "--initial-branch", "work")
        if fetch_ref:
            if not await self._fetch(f"+{fetch_ref}:{_HEAD}"):
                await self._run("fetch", "--quiet", self._url, fetch_ref, remote=True)
            code, _ = await self._run("merge-base", "--is-ancestor", sha, _HEAD, check=False)
            if code != 0:
                raise GitError(f"the commit {sha[:12]} is not on {fetch_ref}")
        elif not await self._fetch(f"+{sha}:{_HEAD}"):
            everything = ("+refs/heads/*:refs/quality-guard/heads/*", "+refs/tags/*:refs/tags/*")
            if not await self._fetch(*everything):
                await self._run("fetch", "--quiet", self._url, *everything, remote=True)
            code, _ = await self._run("cat-file", "-e", f"{sha}^{{commit}}", check=False)
            if code != 0:
                raise GitError(f"the commit {sha[:12]} is on no branch and no tag")
        await self._run("checkout", "--quiet", "--force", "--detach", sha)

    async def tracked(self) -> list[str]:
        _, output = await self._run("ls-files", "-z")
        return [n.decode("utf-8", "surrogateescape") for n in output.split(b"\0") if n]

    async def changed(self, base: str) -> tuple[str, list[str]]:
        """Where HEAD parted from ``base``, and the files changed since, under every name."""
        _check_branch(base)
        if not await self._fetch(f"+refs/heads/{base}:{_BASE}"):
            await self._run("fetch", "--quiet", self._url, f"refs/heads/{base}", remote=True)
        merge_base = await self._text("merge-base", "HEAD", _BASE)
        _, output = await self._run(
            "diff", "--name-only", "--no-renames", "-z", merge_base, "HEAD", "--"
        )
        names = [n.decode("utf-8", "surrogateescape") for n in output.split(b"\0") if n]
        return merge_base, names

    async def titles(self, base_sha: str) -> list[str]:
        """The subjects of the commits since ``base_sha``, newest first."""
        _check_sha(base_sha)
        _, output = await self._run("log", "-z", "--format=%s", f"{base_sha}..HEAD", "--")
        return [t.decode("utf-8", "replace") for t in output.split(b"\0") if t]

    async def file(self, sha: str, path: str) -> bytes | None:
        """A file as it is in a commit; None when it is not there."""
        _check_sha(sha)
        code, output = await self._run("cat-file", "blob", f"{sha}:{path}", check=False)
        return output if code == 0 else None

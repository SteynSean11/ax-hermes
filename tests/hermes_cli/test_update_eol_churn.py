"""Regression: ``hermes update`` should take a managed checkout off autocrlf=true.

Git for Windows ships ``core.autocrlf=true`` in its system config, which
renormalizes this repo's LF text files to CRLF in the working tree and breaks
``git checkout`` on update. ``install.ps1`` pins ``core.autocrlf=false`` on new
installs, but checkouts created before that landed cannot receive the fix, so
``hermes update`` has to repair them.

The pin and the cleanup are one operation: under ``autocrlf=true`` git compares
normalized content, so the CRLF tree reads clean and pinning alone would expose
the whole tree as modified. These tests pin down that coupling.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from hermes_cli.update_cmd import _normalize_managed_eol

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs git")

GIT_CMD = ["git"]


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def _managed_repo(tmp_path: Path, files: dict[str, bytes]) -> Path:
    """A checkout in the broken state: LF in the index, CRLF in the worktree,
    ``core.autocrlf=true`` still set — i.e. what Git for Windows leaves behind.

    The CRLF is written by git's own checkout rather than by hand, which is how a
    real managed install gets there. It matters: git's stat cache then records the
    CRLF size, so the churn reads *clean* under ``autocrlf=true`` and is only
    visible once the pin is evaluated.
    """
    repo = tmp_path / "managed"
    repo.mkdir()
    _git(repo, "init")
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    _git(repo, "-c", "core.autocrlf=false", "add", "-A")
    _git(repo, "commit", "-m", "init")
    _git(repo, "config", "core.autocrlf", "true")
    for name in files:
        (repo / name).unlink()
    _git(repo, "checkout", "--", ".")
    return repo


def _dirty(repo: Path) -> set[str]:
    out = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "diff", "--name-only"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return {line for line in out.stdout.splitlines() if line}


def _autocrlf(repo: Path) -> str:
    out = subprocess.run(
        ["git", "config", "--local", "--get", "core.autocrlf"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def test_churn_invisible_under_autocrlf_true_is_still_found(tmp_path: Path) -> None:
    """The reason the pin and the cleanup are one operation.

    A managed install's CRLF churn reads clean while ``autocrlf=true`` is set, so
    an implementation that only looked at ``git status`` would pin the config and
    hand the update a whole-tree autostash. Evaluating the tree as it would look
    pinned is what makes the churn visible in time to clear it.
    """
    repo = _managed_repo(tmp_path, {"a.py": b"x = 1\ny = 2\n"})
    as_git_sees_it = subprocess.run(
        ["git", "status", "--porcelain"], cwd=repo, capture_output=True, text=True, check=True
    )
    assert as_git_sees_it.stdout.strip() == ""
    assert b"\r\n" in (repo / "a.py").read_bytes()

    _normalize_managed_eol(GIT_CMD, repo)

    assert _dirty(repo) == set()
    assert b"\r\n" not in (repo / "a.py").read_bytes()
    assert _autocrlf(repo) == "false"


def test_churn_is_cleared_and_the_pin_is_persisted(tmp_path: Path) -> None:
    repo = _managed_repo(tmp_path, {"a.py": b"x = 1\n", "b.md": b"# Title\n\nbody\n"})

    _normalize_managed_eol(GIT_CMD, repo)

    assert _dirty(repo) == set()
    assert b"\r\n" not in (repo / "a.py").read_bytes()
    assert _autocrlf(repo) == "false"


def test_real_edits_survive_even_when_line_endings_also_flipped(tmp_path: Path) -> None:
    repo = _managed_repo(tmp_path, {"churn.py": b"y = 2\n", "both.py": b"z = 3\n"})
    # A genuine edit that ALSO got renormalized must not be discarded.
    (repo / "both.py").write_bytes(b"z = 3\r\nz += 1\r\n")

    _normalize_managed_eol(GIT_CMD, repo)

    assert _dirty(repo) == {"both.py"}
    assert (repo / "both.py").read_bytes() == b"z = 3\r\nz += 1\r\n"
    assert _autocrlf(repo) == "false"


def test_pin_alone_is_written_when_there_is_no_churn(tmp_path: Path) -> None:
    repo = _managed_repo(tmp_path, {"a.py": b"x = 1\n"})
    (repo / "a.py").write_bytes(b"x = 1\n")

    _normalize_managed_eol(GIT_CMD, repo)

    assert _dirty(repo) == set()
    assert _autocrlf(repo) == "false"


@pytest.mark.skipif(sys.platform == "win32", reason="shim needs a POSIX shell")
def test_pin_is_withheld_when_the_churn_cannot_be_cleared(tmp_path: Path) -> None:
    """If normalization can't finish, the checkout is left as found — pinning
    anyway would surface churn we failed to clear."""
    repo = _managed_repo(tmp_path, {"a.py": b"x = 1\n"})
    # Real git everywhere except the restore, which fails. Stands in for any
    # reason it cannot finish: a git too old for --pathspec-from-file, an
    # unwritable working tree, a file locked by a running process.
    shim = tmp_path / "git-no-checkout"
    shim.write_text(
        '#!/bin/sh\nfor a in "$@"; do [ "$a" = checkout ] && exit 1; done\nexec git "$@"\n'
    )
    shim.chmod(0o755)

    _normalize_managed_eol([str(shim)], repo)

    assert _autocrlf(repo) == "true"
    assert b"\r\n" in (repo / "a.py").read_bytes()


def test_already_pinned_checkout_is_untouched(tmp_path: Path) -> None:
    repo = _managed_repo(tmp_path, {"a.py": b"x = 1\n"})
    _git(repo, "config", "core.autocrlf", "false")

    _normalize_managed_eol(GIT_CMD, repo)

    # Nothing to repair from this function's perspective: autocrlf is not true,
    # so it must not start restoring files behind the user's back.
    assert _dirty(repo) == {"a.py"}


def test_autocrlf_input_is_left_alone(tmp_path: Path) -> None:
    repo = _managed_repo(tmp_path, {"a.py": b"x = 1\n"})
    _git(repo, "config", "core.autocrlf", "input")

    _normalize_managed_eol(GIT_CMD, repo)

    assert _autocrlf(repo) == "input"


def test_churn_across_more_files_than_fit_in_one_argv(tmp_path: Path) -> None:
    """The pathspec goes over stdin, so a fully renormalized tree fits.

    Passing thousands of paths as arguments overflows the Windows command-line
    limit; this asserts the batch is not argv-bound.
    """
    files = {f"pkg/mod_{i:04d}.py": f"VALUE = {i}\n".encode() for i in range(1200)}
    repo = _managed_repo(tmp_path, files)
    assert len(_dirty(repo)) == len(files)

    _normalize_managed_eol(GIT_CMD, repo)

    assert _dirty(repo) == set()
    assert _autocrlf(repo) == "false"


def test_non_repo_is_ignored(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    _normalize_managed_eol(GIT_CMD, tmp_path)

    assert capsys.readouterr().out == ""


def _age_checkout(repo: Path) -> None:
    """Make the checkout look like a real install that has been sitting for a while.

    Files predate the index by far more than a clock second and the index has been rewritten since
    (any later ``git status`` does that), so every entry's recorded stat matches its file and none
    is racily clean. Git then trusts the stat data and never looks at file content.
    """
    old = time.time() - 3600
    for name in filter(None, _git(repo, "ls-files", "-z").stdout.split("\0")):
        if (repo / name).exists():  # a sparse checkout lists paths it never wrote
            os.utime(repo / name, (old, old))
    _git(repo, "status", "--porcelain")  # refresh: records the aged stat data, rewrites the index now


def test_churn_is_repaired_even_when_git_trusts_stat_and_sees_nothing(tmp_path: Path) -> None:
    """A long-lived install's churn is invisible to a stat-trusting ``git diff``.

    Under ``autocrlf=false`` a stat-matching entry is assumed clean without reading the file, so
    ``git diff`` reports nothing for a tree whose files are all CRLF. An implementation that asks
    ``git diff`` what is dirty then sees no churn, pins ``autocrlf=false`` and leaves the CRLF
    files on disk. The probe has to look at content.
    """
    files = {f"pkg/mod_{i:02d}.py": f"VALUE = {i}\n".encode() for i in range(20)}
    repo = _managed_repo(tmp_path, files)
    _age_checkout(repo)

    # Precondition: this really is the stat-blind state, otherwise the test proves nothing.
    assert _dirty(repo) == set()
    assert all(b"\r\n" in (repo / name).read_bytes() for name in files)

    _normalize_managed_eol(GIT_CMD, repo)

    assert not any(b"\r\n" in (repo / name).read_bytes() for name in files)
    assert _dirty(repo) == set()
    assert _autocrlf(repo) == "false"
    # The probe works on a throwaway index copy: the real index keeps its content, and stale stat
    # data for the rewritten files is harmless (git refreshes it), so nothing reads as modified.
    assert _git(repo, "status", "--porcelain").stdout == ""
    assert _git(repo, "diff", "--cached", "--name-only").stdout == ""


def test_sparse_checkout_excluded_files_are_not_restored(tmp_path: Path) -> None:
    """The index copy carries no skip-worktree flag, so excluded paths look deleted to ``git diff``.
    They must not be mistaken for churn and written into a sparse working tree."""
    files = {"keep/a.py": b"a = 1\n", "skip/b.py": b"b = 2\n"}
    repo = _managed_repo(tmp_path, files)
    # Git only removes a file from a sparse tree if its stat still matches the index (it does not
    # compare content), so refresh first in case the fixture left the stat data stale.
    _git(repo, "status", "--porcelain")
    _git(repo, "sparse-checkout", "set", "--cone", "keep")
    assert not (repo / "skip" / "b.py").exists()
    _age_checkout(repo)

    _normalize_managed_eol(GIT_CMD, repo)

    assert not (repo / "skip").exists()
    assert b"\r\n" not in (repo / "keep" / "a.py").read_bytes()
    assert _autocrlf(repo) == "false"


def test_real_edits_survive_when_git_trusts_stat(tmp_path: Path) -> None:
    """The content-based probe must still leave a file with a genuine local edit alone.

    Same contract as ``test_real_edits_survive_even_when_line_endings_also_flipped``, but on an
    aged checkout where the churn is stat-blind.
    """
    repo = _managed_repo(tmp_path, {"churn.py": b"y = 2\n", "edited.py": b"z = 3\n"})
    _age_checkout(repo)
    edited = repo / "edited.py"
    edited.write_bytes(b"z = 3\r\nz2 = 4\r\n")  # a real change, CRLF too

    _normalize_managed_eol(GIT_CMD, repo)

    assert b"\r\n" not in (repo / "churn.py").read_bytes()
    assert edited.read_bytes() == b"z = 3\r\nz2 = 4\r\n"
    assert _dirty(repo) == {"edited.py"}
    assert _autocrlf(repo) == "false"

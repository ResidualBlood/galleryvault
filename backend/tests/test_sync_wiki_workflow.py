from __future__ import annotations

import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

WORKFLOW_PATH = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "sync-wiki.yml"


def _commit_and_push_script() -> str:
    lines = WORKFLOW_PATH.read_text(encoding="utf-8").splitlines()
    in_step = False
    in_run = False
    script_lines: list[str] = []
    run_indent = 0
    for line in lines:
        if not in_step:
            if line.strip() == "- name: Commit and push":
                in_step = True
            continue
        if not in_run:
            if line.strip() == "run: |":
                in_run = True
                run_indent = len(line) - len(line.lstrip(" "))
            continue
        if line.strip() and (len(line) - len(line.lstrip(" "))) <= run_indent:
            break
        script_lines.append(line)
    script = textwrap.dedent("\n".join(script_lines)).strip()
    assert script, "Commit and push step run script not found"
    return script


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


def test_sync_wiki_workflow_stages_all_before_cached_diff() -> None:
    script = _commit_and_push_script()
    add_pos = script.find("git add -A")
    diff_pos = script.find("git diff --cached --quiet")
    assert add_pos != -1
    assert diff_pos != -1
    assert add_pos < diff_pos


@pytest.mark.skipif(shutil.which("git") is None, reason="git executable not available")
def test_sync_wiki_workflow_commits_and_pushes_untracked_new_page(tmp_path: Path) -> None:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "--bare", "-b", "master", str(origin))

    wiki = tmp_path / "wiki"
    _git(tmp_path, "clone", str(origin), str(wiki))
    _git(wiki, "config", "user.name", "test")
    _git(wiki, "config", "user.email", "test@example.com")
    (wiki / "Home.md").write_text("home\n", encoding="utf-8")
    _git(wiki, "add", "-A")
    _git(wiki, "commit", "-m", "init")
    _git(wiki, "push", "-u", "origin", "master")

    (wiki / "New-Page.md").write_text("# New Page\n", encoding="utf-8")

    script = _commit_and_push_script()
    run = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "no changes" not in run.stdout

    remote_files = _git(origin, "ls-tree", "-r", "--name-only", "master").stdout.splitlines()
    assert "New-Page.md" in remote_files

    repeat = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert "no changes" in repeat.stdout

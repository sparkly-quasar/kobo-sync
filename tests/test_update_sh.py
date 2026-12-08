"""update.sh against real git repositories: a GitHub stand-in and an install."""
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.fixture
def repos(tmp_path):
    """origin (bare), dev (where new versions are made) and install (the Mac)."""
    origin, dev, install = tmp_path / "origin.git", tmp_path / "dev", tmp_path / "install"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "clone", "-q", str(origin), str(dev))
    for k, v in (("user.email", "t@example.com"), ("user.name", "t")):
        git(dev, "config", k, v)
    subprocess.run(["cp", "-r", os.path.join(ROOT, "kobosync"), os.path.join(ROOT, "update.sh"),
                    os.path.join(ROOT, "requirements.txt"), os.path.join(ROOT, ".gitignore"), str(dev)],
                   check=True)
    git(dev, "add", "-A")
    git(dev, "commit", "-qm", "v1")
    git(dev, "push", "-q", "origin", "HEAD:main")
    git(tmp_path, "clone", "-q", str(origin), str(install))
    (install / ".venv" / "bin").mkdir(parents=True)
    py = install / ".venv" / "bin" / "python"      # stands in for the real .venv
    py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')
    py.chmod(0o755)
    # config.json pointing at a port nothing listens on: never busy
    (install / "config.json").write_text('{"host": "127.0.0.1", "port": 9}')
    return dev, install


def release(dev, change):
    path = dev / "kobosync" / "__init__.py"
    path.write_text(change)
    git(dev, "commit", "-qam", "next")
    git(dev, "push", "-q", "origin", "HEAD:main")
    return git(dev, "rev-parse", "HEAD")


def run_update(install, *args):
    env = {**os.environ, "KOBOSYNC_RESTART": "echo restarted", "KOBOSYNC_HEALTH_SECONDS": "0"}
    return subprocess.run(["/bin/sh", str(install / "update.sh"), *args], cwd=install, env=env,
                          capture_output=True, text=True, timeout=120)


def test_up_to_date(repos):
    _, install = repos
    r = run_update(install, "--manual")
    assert "already up to date" in r.stdout and r.returncode == 0


def test_fast_forwards_to_a_new_version(repos):
    dev, install = repos
    new = release(dev, "# v2\n")
    r = run_update(install)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "restarted" in r.stdout and "updated" in r.stdout
    assert git(install, "rev-parse", "HEAD") == new
    assert (install / "config.json").exists()       # untracked config survives


def test_rolls_back_a_version_that_does_not_import(repos):
    dev, install = repos
    old = git(install, "rev-parse", "HEAD")
    release(dev, "raise ImportError('broken release')\n")
    r = run_update(install)
    assert r.returncode == 1
    assert "does not import; rolling back" in r.stdout
    assert "restarted" not in r.stdout
    assert git(install, "rev-parse", "HEAD") == old


def test_local_edits_block_the_update(repos):
    dev, install = repos
    old = git(install, "rev-parse", "HEAD")
    release(dev, "# v2\n")
    (install / "kobosync" / "__init__.py").write_text("# my edit\n")
    r = run_update(install)
    assert "local changes" in r.stdout
    assert git(install, "rev-parse", "HEAD") == old


def test_rolls_back_when_the_new_version_never_answers(repos):
    dev, install = repos
    old = git(install, "rev-parse", "HEAD")
    release(dev, "# v2\n")
    env = {**os.environ, "KOBOSYNC_RESTART": "echo restarted", "KOBOSYNC_HEALTH_SECONDS": "2"}
    r = subprocess.run(["/bin/sh", str(install / "update.sh")], cwd=install, env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 1 and "did not start; rolling back" in r.stdout
    assert r.stdout.count("restarted") == 2          # once into v2, once back
    assert git(install, "rev-parse", "HEAD") == old

"""scripts/deploy-host.sh: сбой до миграций не оставляет хост на новом коммите (A15-18).

Раньше `git merge` шёл до сборки: сборка падала, HEAD уже новый, и следующая
выкатка не видела миграций между коммитами — применяла их без флага и без дампа.
Сценарий гоняется целиком на временном репозитории; docker, doppler и age — заглушки.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deploy-host.sh"

pytestmark = pytest.mark.skipif(
    not SCRIPT.exists() or any(shutil.which(tool) is None for tool in ("git", "bash")),
    reason="нет сценария или git — гейт гоняется там, где они есть",
)

DOCKER = r"""#!/bin/bash
echo "docker $*" >> "$STUB_LOG"
case "$*" in
  *" build "*) [ -z "$FAIL_BUILD" ] || exit 1 ;;
  *"config --services"*) echo api ;;
  *version_num*) echo 045 ;;
  *EXPECTED_ALEMBIC_HEAD*) echo 045 ;;
  "exec uk-management-api env") echo A=1 ;;
  *pg_dump*) echo DUMP; [ -z "$FAIL_DUMP" ] || exit 1 ;;
  *pg_restore*) cat > /dev/null ;;
  "inspect uk-management-api --format"*Labels*) echo uk ;;
  "inspect -f"*Running*) echo false ;;
  "ps --filter"*) echo api ;;
esac
exit 0
"""
DOPPLER = '#!/bin/bash\nwhile [ "$1" != "--" ]; do shift; done; shift; exec "$@"\n'
AGE = '#!/bin/bash\nwhile [ "$1" != "-o" ]; do shift; done; cp "$3" "$2"\n'
# Настоящий pgrep на машине разработчика может увидеть чужой docker compose.
PGREP = "#!/bin/bash\nexit 1\n"


def _git(cwd: Path, *args: str) -> str:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null"}
    ident = ("-c", "user.name=t", "-c", "user.email=t@example.com")
    return subprocess.run(["git", *ident, *args], cwd=cwd, env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


class Host:
    """Хост infrasafe: ~/uk на старом коммите, origin/main — с миграцией."""

    def __init__(self, tmp_path: Path):
        origin, self.home = tmp_path / "origin", tmp_path / "home"
        origin.mkdir()
        _git(origin, "init", "-q", "-b", "main")
        (origin / "a.txt").write_text("1")
        self.old = self._commit(origin, "old")
        self.home.mkdir()
        _git(tmp_path, "clone", "-q", str(origin), str(self.home / "uk"))
        for name in ("alembic/versions/0046_x.py", "media_service/app/x.py"):
            (origin / name).parent.mkdir(parents=True)
            (origin / name).write_text("x = 1\n")
        self.new = self._commit(origin, "new")
        (self.home / ".backup").mkdir()
        (self.home / ".backup" / "backup.conf").write_text("PEER_AGE_RECIPIENT=age1test\n")
        # Сценарий сам ставит ~/.local/bin первым в PATH.
        stubs = self.home / ".local" / "bin"
        stubs.mkdir(parents=True)
        for name, body in (("docker", DOCKER), ("doppler", DOPPLER), ("age", AGE), ("pgrep", PGREP)):
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.log = tmp_path / "docker.log"
        self.log.touch()

    @staticmethod
    def _commit(repo: Path, message: str) -> str:
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", message)
        return _git(repo, "rev-parse", "HEAD")

    def run(self, *flags: str, **env: str) -> subprocess.CompletedProcess:
        base = {"HOME": str(self.home), "PATH": os.environ["PATH"], "STUB_LOG": str(self.log),
                "FAIL_BUILD": "", "FAIL_DUMP": "", "GIT_CONFIG_SYSTEM": "/dev/null"}
        return subprocess.run(["bash", str(SCRIPT), "infrasafe", self.new, *flags],
                              env={**base, **env}, capture_output=True, text=True, timeout=60)

    def head(self) -> str:
        return _git(self.home / "uk", "rev-parse", "HEAD")

    def dumps(self) -> list[str]:
        return sorted(p.name for p in (self.home / "db-backups").glob("*"))


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_failed_build_returns_checkout_and_next_run_still_requires_flag(host):
    failed = host.run("--with-migrations", FAIL_BUILD="1")
    assert failed.returncode != 0
    assert host.head() == host.old, failed.stdout
    assert "чекаут возвращён" in failed.stdout
    assert "--name uk-migrate" not in host.log.read_text()

    without_flag = host.run()
    assert without_flag.returncode == 3 and "--with-migrations" in without_flag.stdout

    again = host.run("--with-migrations")
    assert again.returncode == 0, again.stdout + again.stderr
    assert "DEPLOY_DONE" in again.stdout and host.head() == host.new
    assert any(name.endswith(".dump.age") for name in host.dumps())


def test_plain_dump_never_survives_failure(host):
    failed = host.run("--with-migrations", FAIL_DUMP="1")
    assert failed.returncode != 0
    assert host.dumps() == []
    assert host.head() == host.old


def test_services_outside_script_are_reported(host):
    done = host.run("--with-migrations")
    assert "ОСТАЛОСЬ ВРУЧНУЮ (шаги SKILL): media_service" in done.stdout

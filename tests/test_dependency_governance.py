# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

"""Evidence for uv dependency groups, the universal lock, and audit policy."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from tools import dependency_audit, dependency_policy

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "tools/dependency_policy.py"
AUDIT = ROOT / "tools/dependency_audit.py"
UV_REQUIREMENTS = ROOT / "tools/uv/requirements.txt"
LOWER_BOUND = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?>=[0-9][^\s;,<=]*$"
)


def run(*arguments: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, *(str(argument) for argument in arguments)],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "GITHUB_ACTIONS": "false"},
    )


def copy_owners(destination: Path) -> None:
    for name in ("pyproject.toml", "uv.lock", "tools/uv/requirements.txt"):
        (destination / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, destination / name)


def replace(path: Path, old: str, new: str) -> None:
    content = path.read_text(encoding="utf-8")
    assert old in content, old
    path.write_text(content.replace(old, new, 1), encoding="utf-8")


def test_dependency_groups_are_lower_bounded_disjoint_and_scoped() -> None:
    document = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = document["project"]

    assert project["dependencies"] == []
    assert "optional-dependencies" not in project
    assert "resolver-bootstrap" not in document["dependency-groups"]
    assert document["build-system"]["requires"] == ["setuptools>=84"]
    assert document["tool"]["uv"]["default-groups"] == []
    groups = document["dependency-groups"]
    assert set(groups) == {"dev", "test", "package", "docs"}
    assert all(
        items and all(LOWER_BOUND.fullmatch(item) for item in items)
        for items in groups.values()
    )
    names = {
        group: {re.split(r"[\[>]", item, maxsplit=1)[0] for item in items}
        for group, items in groups.items()
    }
    assert sum(len(items) for items in names.values()) == len(
        set().union(*names.values())
    )
    assert names["package"] == {"build", "setuptools", "wheel"}
    assert "mypy" in names["dev"] and "mypy" not in names["package"]
    assert not tuple(ROOT.glob("requirements*.in"))
    assert not tuple(ROOT.glob("requirements*.txt"))
    assert not (ROOT / "tools/lint/pyproject.toml").exists()

    completed = run(POLICY, "validate")
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith(
        "Dependency policy validated: dev=4, test=3, package=3, docs=1 direct"
    )


@pytest.mark.parametrize(
    ("old", "new", "message"),
    (
        ('"ruff>=', '"ruff==', "is not one lower bound"),
        ('"pytest>=9.2"', '"pytest>=9.2,<10"', "is not one lower bound"),
        ('"wheel>=0.48"', "\"wheel>=0.48; python_version >= '3'\"", "lower bound"),
        ('"wheel>=0.48",', '"wheel>=0.48",\n    "ruff>=0.1",', "must be disjoint"),
        ('"build>=1.6.1",\n', "", "must contain exactly"),
        ("dependencies = []", 'dependencies = ["ruff>=0.1"]', "must be empty"),
        ("default-groups = []", 'default-groups = ["dev"]', "default-groups"),
        ('docs = ["mkdocs-material', 'lint = ["mkdocs-material', "exactly dev"),
        (
            "dependencies = []",
            'dependencies = []\noptional-dependencies = { dev = ["ruff>=0.1"] }',
            "must not be extras",
        ),
    ),
)
def test_dependency_policy_rejects_invalid_group_ownership(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    copy_owners(tmp_path)
    replace(tmp_path / "pyproject.toml", old, new)

    completed = run(POLICY, "--root", tmp_path, "validate")

    assert completed.returncode == 1
    assert message in completed.stderr


def test_universal_lock_pins_hashed_pypi_wheels() -> None:
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    assert lock["version"] == 1
    assert (
        lock["requires-python"].replace(" ", "")
        == (project["project"]["requires-python"])
    )
    entries = {entry["name"]: entry for entry in lock["package"]}
    assert entries["ssh-wrapper"]["source"] == {"editable": "."}
    # The dynamic project version lives only in .version, never in the lock.
    assert "version" not in entries["ssh-wrapper"]
    third_party = [entry for name, entry in entries.items() if name != "ssh-wrapper"]
    assert third_party
    for entry in third_party:
        assert entry["source"] == {"registry": "https://pypi.org/simple"}
        assert entry["wheels"]
        for artifact in [*entry["wheels"], entry.get("sdist", entry["wheels"][0])]:
            assert re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["hash"])
    locked = dependency_policy.locked_packages(ROOT)
    for items in project["dependency-groups"].values():
        for item in items:
            assert dependency_policy.normalize(re.split(r"[\[>]", item)[0]) in locked
    assert (
        dependency_policy.locked_version(ROOT, "setuptools")
        == (entries["setuptools"]["version"])
    )


@pytest.mark.parametrize(
    ("old", "new", "message"),
    (
        ('hash = "sha256:', 'hash = "md5:', "unhashed artifact"),
        (
            'source = { registry = "https://pypi.org/simple" }',
            'source = { registry = "https://example.invalid/simple" }',
            "is not resolved from PyPI",
        ),
        ('requires-python = ">=3.13, <3.15"', 'requires-python = ">=3.12"', "differs"),
        ('source = { editable = "." }', 'source = { path = "." }', "this checkout"),
    ),
)
def test_lock_validation_rejects_unhashed_or_foreign_entries(
    tmp_path: Path, old: str, new: str, message: str
) -> None:
    copy_owners(tmp_path)
    replace(tmp_path / "uv.lock", old, new)

    completed = run(POLICY, "--root", tmp_path, "validate")

    assert completed.returncode == 1
    assert message in completed.stderr


def test_lock_validation_rejects_sdist_only_and_forked_versions(
    tmp_path: Path,
) -> None:
    copy_owners(tmp_path)
    lock = tmp_path / "uv.lock"
    content = lock.read_text(encoding="utf-8")
    sdist_only = re.sub(
        r'(name = "wheel"\n(?:.*\n)*?)wheels = \[\n(?:    .*\n)+\]\n',
        r"\1",
        content,
        count=1,
    )
    assert sdist_only != content
    lock.write_text(sdist_only, encoding="utf-8")
    completed = run(POLICY, "--root", tmp_path, "validate")
    assert completed.returncode == 1
    assert "wheel==" in completed.stderr and "no published wheel" in completed.stderr

    entry = re.search(r'\[\[package\]\]\nname = "wheel"\n(?:.+\n)+', content)
    assert entry is not None
    lock.write_text(content + "\n" + entry.group(), encoding="utf-8")
    completed = run(POLICY, "--root", tmp_path, "validate")
    assert completed.returncode == 1
    assert "more than one version" in completed.stderr


def test_uv_pin_is_one_exact_hashed_requirement(tmp_path: Path) -> None:
    pins = [
        line
        for line in UV_REQUIREMENTS.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith(("#", " "))
    ]
    assert len(pins) == 1 and re.fullmatch(r"uv==[0-9][^\s]* \\", pins[0])
    assert dependency_policy.uv_pin(ROOT) == pins[0].split("==")[1].split()[0]

    copy_owners(tmp_path)
    requirements = tmp_path / "tools/uv/requirements.txt"
    original = requirements.read_text(encoding="utf-8")
    for tampered in (
        re.sub(r"(?m)^    --hash=.*\n", "", original).replace(" \\\n", "\n"),
        original.replace("uv==", "uv>="),
        original + "ruff==0.1.0 \\\n    --hash=sha256:" + "0" * 64 + "\n",
    ):
        requirements.write_text(tampered, encoding="utf-8")
        completed = run(POLICY, "--root", tmp_path, "validate")
        assert completed.returncode == 1
        assert "tools/uv/requirements.txt" in completed.stderr


def test_make_installs_every_environment_from_the_locked_graph() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert "UV_REQUIREMENTS := tools/uv/requirements.txt" in makefile
    uv_recipe = makefile.split("$(UV_STAMP): $(UV_REQUIREMENTS)", 1)[1].split(
        "\nvenv-uv:", 1
    )[0]
    assert "--require-hashes" in uv_recipe
    assert "--only-binary=:all: --no-deps" in uv_recipe
    assert "UV_SYNC = $(UV) sync --quiet --locked --no-build" in makefile
    assert "export UV_PYTHON := $(shell $(PY) -I -c" in makefile
    assert "export UV_PYTHON_DOWNLOADS := never" in makefile
    assert "export UV_PYTHON_PREFERENCE := only-system" in makefile
    for group in ("dev", "test", "package", "docs"):
        assert (
            f"venv-{group}: venv-uv ##" in makefile
            and f"$(UV_SYNC) --only-group {group}\n" in makefile
        )
    for retired in ("pip-compile", "piptools", "requirements-", "resolver-bootstrap"):
        assert retired not in makefile
    assert "--editable" not in makefile


def test_lock_targets_rewrite_only_on_request_and_validate_ownership() -> None:
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert re.search(
        r"^lock-check: venv-uv ##[^\n]*\n\t@\$\(UV\) lock --quiet --check$",
        makefile,
        re.MULTILINE,
    )
    for target, command in (
        ("lock", "$(UV) lock --quiet\n"),
        ("refresh-dependencies", "$(UV) lock --quiet --upgrade\n"),
    ):
        recipe = makefile.split(f"\n{target}: venv-uv", 1)[1].split("\n\n", 1)[0]
        assert command in recipe + "\n"
        assert recipe.rstrip().endswith(
            "@$(MAKE) --no-print-directory dependency-validate"
        )
    policy = re.search(r"^policy: ([^#\n]+)", makefile, re.MULTILINE)
    assert policy is not None and policy.group(1).split() == [
        "lock-check",
        "validate-actions",
    ]


def test_dependency_graph_is_read_natively_from_the_lock() -> None:
    workflows = "\n".join(
        path.read_text(encoding="utf-8")
        for path in sorted((ROOT / ".github/workflows").glob("*.yml"))
    )
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")

    assert (ROOT / "uv.lock").is_file()
    assert not (ROOT / ".github/scripts/dependency_snapshot.py").exists()
    assert not (ROOT / ".github/workflows/dependency-submission.yml").exists()
    assert "dependency-graph/snapshots" not in workflows
    assert not re.search(r"^dependency-snapshot:", makefile, re.MULTILINE)


def write_report(path: Path, version: str, vulnerabilities: list[str]) -> Path:
    path.write_text(
        json.dumps(
            {
                "dependencies": [
                    {
                        "name": "Example_Pkg",
                        "version": version,
                        "vulns": [{"id": item} for item in vulnerabilities],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


def write_exceptions(path: Path, vulnerabilities: list[str]) -> Path:
    exceptions = (
        [
            {
                "package": "example-pkg",
                "version": "1.2",
                "vulnerabilities": vulnerabilities,
                "reason": "Reviewed",
            }
        ]
        if vulnerabilities
        else []
    )
    path.write_text(json.dumps({"exceptions": exceptions}), encoding="utf-8")
    return path


def test_audit_accepts_only_the_exact_reviewed_set(tmp_path: Path) -> None:
    report = write_report(tmp_path / "report.json", "1.2", ["ADV-1"])
    reviewed = write_exceptions(tmp_path / "reviewed.json", ["ADV-1"])
    completed = run(AUDIT, "--report", report, "--exceptions", reviewed)
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == "Dependency audit accepted 1 exact reviewed findings\n"

    empty = write_exceptions(tmp_path / "empty.json", [])
    unexpected = run(AUDIT, "--report", report, "--exceptions", empty)
    assert unexpected.returncode == 1
    assert "unexpected vulnerabilities:\n- example-pkg==1.2: ADV-1" in (
        unexpected.stderr
    )

    moved = write_report(tmp_path / "moved.json", "1.3", ["ADV-1"])
    other_version = run(AUDIT, "--report", moved, "--exceptions", reviewed)
    assert other_version.returncode == 1
    assert "- example-pkg==1.3: ADV-1" in other_version.stderr

    clean = write_report(tmp_path / "clean.json", "1.2", [])
    stale = run(AUDIT, "--report", clean, "--exceptions", reviewed)
    assert stale.returncode == 0, stale.stderr
    assert (
        "warning: stale vulnerability exception: example-pkg==1.2: ADV-1"
        in stale.stderr
    )

    duplicate = tmp_path / "duplicate.json"
    duplicate.write_text(
        json.dumps(
            {
                "exceptions": [
                    {
                        "package": "example-pkg",
                        "version": "1.2",
                        "vulnerabilities": ["ADV-1", "ADV-1"],
                        "reason": "Reviewed",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    rejected = run(AUDIT, "--report", report, "--exceptions", duplicate)
    assert rejected.returncode == 1 and "duplicate exception" in rejected.stderr


def test_base_relative_audit_reports_inherited_findings_as_warnings(
    tmp_path: Path,
) -> None:
    report = write_report(tmp_path / "report.json", "1.3", ["ADV-1"])
    base = write_report(tmp_path / "base.json", "1.2", ["ADV-1", "ADV-2"])
    empty = write_exceptions(tmp_path / "empty.json", [])

    completed = run(
        AUDIT, "--report", report, "--base-report", base, "--exceptions", empty
    )

    assert completed.returncode == 0, completed.stderr
    assert (
        "warning: known vulnerability inherited from the base: "
        "example-pkg==1.3: ADV-1" in completed.stderr
    )
    assert completed.stdout == (
        "Dependency audit accepted 0 exact reviewed findings "
        "and 1 inherited from the base\n"
    )


def test_base_relative_audit_rejects_introduced_vulnerability(
    tmp_path: Path,
) -> None:
    report = write_report(tmp_path / "report.json", "1.2", ["ADV-1", "ADV-3"])
    base = write_report(tmp_path / "base.json", "1.2", ["ADV-1"])
    empty = write_exceptions(tmp_path / "empty.json", [])

    completed = run(
        AUDIT, "--report", report, "--base-report", base, "--exceptions", empty
    )

    assert completed.returncode == 1
    introduced = completed.stderr.split("vulnerabilities introduced by this change")
    assert len(introduced) == 2
    assert "- example-pkg==1.2: ADV-3" in introduced[1]
    assert "ADV-1" not in introduced[1]


class FakeTools:
    """Record audit subprocesses and serve committed base files."""

    def __init__(self, base_files: dict[str, bytes]) -> None:
        self.base_files = base_files
        self.commands: list[list[str]] = []

    def __call__(
        self, command: list[str], **_options: object
    ) -> subprocess.CompletedProcess[object]:
        self.commands.append(command)
        if command[:3] == ["git", "-C", str(ROOT)] and command[3] == "show":
            name = command[4].split(":", 1)[1]
            data = self.base_files.get(name)
            return subprocess.CompletedProcess(command, 0 if data else 128, data or b"")
        if command[0] == "git":
            return subprocess.CompletedProcess(command, 0, b"", b"")
        if command[0] == "uv":
            return subprocess.CompletedProcess(command, 0, "", "")
        return subprocess.CompletedProcess(
            command, 0, stdout='{"dependencies": []}', stderr=""
        )


@pytest.mark.parametrize(
    ("stdout", "stderr", "message"),
    (
        ("", "ERROR: Connection to vulnerability service failed\n", "service failed"),
        ("not json", "", "invalid JSON report"),
    ),
)
def test_live_audit_reports_fatal_pip_audit_diagnostics(
    monkeypatch: pytest.MonkeyPatch, stdout: str, stderr: str, message: str
) -> None:
    fake = FakeTools({})

    def fatal(
        command: list[str], **options: object
    ) -> subprocess.CompletedProcess[object]:
        if command[0] == sys.executable:
            fake.commands.append(command)
            return subprocess.CompletedProcess(command, 1, stdout, stderr)
        return fake(command, **options)

    monkeypatch.setattr(dependency_audit.subprocess, "run", fatal)
    with pytest.raises(dependency_audit.AuditError) as raised:
        dependency_audit.live_findings(ROOT, "uv", None)
    assert str(raised.value).startswith("pip-audit failed for uv.lock: ")
    assert message in str(raised.value)


@pytest.mark.parametrize("comparable", (True, False))
def test_live_audit_exports_the_universal_lock_and_uv_pin(
    monkeypatch: pytest.MonkeyPatch, comparable: bool
) -> None:
    files = {name: (ROOT / name).read_bytes() for name in dependency_audit.BASE_FILES}
    if not comparable:
        files.pop("uv.lock")
    fake = FakeTools(files)
    monkeypatch.setattr(dependency_audit.subprocess, "run", fake)

    proposed, base = dependency_audit.live_findings(ROOT, "uv", "a" * 40)

    assert proposed == frozenset()
    assert base == (frozenset() if comparable else None)
    exports = [command for command in fake.commands if command[0] == "uv"]
    audits = [command for command in fake.commands if command[0] == sys.executable]
    assert len(exports) == (2 if comparable else 1)
    for export, mode in zip(exports, ("--locked", "--frozen"), strict=False):
        assert export[export.index("--project") + 2] == mode
        assert "--all-groups" in export and "--no-emit-project" in export
        assert export[export.index("--format") + 1] == "pylock.toml"
    assert len(audits) == 2 * len(exports)
    assert all("--strict" in command for command in audits)
    assert sum("--locked" in command for command in audits) == len(exports)
    pins = [command for command in audits if "--require-hashes" in command]
    assert len(pins) == len(exports)
    assert all(
        command[command.index("--requirement") + 1].endswith(
            "tools/uv/requirements.txt"
        )
        and "--disable-pip" in command
        for command in pins
    )


def test_live_audit_is_strict_without_a_usable_base(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = FakeTools({})
    monkeypatch.setattr(dependency_audit.subprocess, "run", fake)
    exceptions = write_exceptions(tmp_path / "empty.json", [])
    for base_ref in ("", "0" * 40):
        dependency_audit.run(
            dependency_audit.parser().parse_args(
                ["--uv", "uv", "--exceptions", str(exceptions), "--base-ref", base_ref]
            )
        )
    assert not any(command[0] == "git" for command in fake.commands)
    assert capsys.readouterr().out == (
        "Dependency audit accepted 0 exact reviewed findings\n" * 2
    )

    def missing(
        command: list[str], **options: object
    ) -> subprocess.CompletedProcess[object]:
        if command[:4] == ["git", "-C", str(ROOT), "cat-file"]:
            return subprocess.CompletedProcess(command, 128, b"", b"")
        return fake(command, **options)

    monkeypatch.setattr(dependency_audit.subprocess, "run", missing)
    with pytest.raises(dependency_audit.AuditError, match="is not available"):
        dependency_audit.live_findings(ROOT, "uv", "b" * 40)

    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "$(if $(AUDIT_BASE_REF),--base-ref '$(AUDIT_BASE_REF)')" in makefile

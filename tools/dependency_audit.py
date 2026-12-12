# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

"""Audit the locked dependency graph and uv against exact reviewed exceptions.

Without a base the audit is strict: every advisory that affects a locked
package or the hash-pinned uv must have an exact reviewed exception. With a
base commit only the advisories a change introduces fail; advisories already
present in the base graph are reported as warnings, because the change neither
caused them nor can be expected to fix them. Stale exceptions are warnings in
both modes, so an update that removes a vulnerable package is never blocked by
a file only a human can edit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EXCEPTIONS = ROOT / ".github" / "dependency-audit-exceptions.json"
UV_REQUIREMENTS = "tools/uv/requirements.txt"
BASE_FILES = ("pyproject.toml", "uv.lock", UV_REQUIREMENTS)
ZERO_COMMIT = re.compile(r"^0+$")
Finding = tuple[str, str, str]


class AuditError(ValueError):
    """Audit data or its exception contract is invalid."""


def normalize(name: str) -> str:
    """Normalize one distribution name."""
    return re.sub(r"[-_.]+", "-", name).casefold()


def load_json(path: Path, *, source: str) -> object:
    """Load JSON with a concise source-specific error."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise AuditError(f"cannot read {source}: {error}") from error


def findings(report: object) -> frozenset[Finding]:
    """Extract unique package, version, and advisory findings."""
    if not isinstance(report, dict) or not isinstance(report.get("dependencies"), list):
        raise AuditError("pip-audit report must contain a dependencies list")
    result: set[Finding] = set()
    for dependency in report["dependencies"]:
        if not isinstance(dependency, dict):
            raise AuditError("pip-audit dependency entry must be an object")
        name, version, vulnerabilities = (
            dependency.get("name"),
            dependency.get("version"),
            dependency.get("vulns"),
        )
        if (
            not isinstance(name, str)
            or not isinstance(version, str)
            or not isinstance(vulnerabilities, list)
        ):
            raise AuditError("pip-audit dependency entry has an invalid shape")
        for vulnerability in vulnerabilities:
            if not isinstance(vulnerability, dict) or not isinstance(
                vulnerability.get("id"), str
            ):
                raise AuditError("pip-audit vulnerability entry has an invalid shape")
            result.add((normalize(name), version, vulnerability["id"]))
    return frozenset(result)


def allowed(config: object) -> frozenset[Finding]:
    """Expand an exact reviewed exception configuration."""
    if (
        not isinstance(config, dict)
        or set(config) != {"exceptions"}
        or not isinstance(config.get("exceptions"), list)
    ):
        raise AuditError("exception config must contain only an exceptions list")
    result: set[Finding] = set()
    for exception in config["exceptions"]:
        if not isinstance(exception, dict) or set(exception) != {
            "package",
            "version",
            "vulnerabilities",
            "reason",
        }:
            raise AuditError("exception entry has an invalid shape")
        package = exception["package"]
        version = exception["version"]
        vulnerabilities = exception["vulnerabilities"]
        reason = exception["reason"]
        if (
            not isinstance(package, str)
            or not package
            or not isinstance(version, str)
            or not version
            or not isinstance(vulnerabilities, list)
            or not vulnerabilities
            or not isinstance(reason, str)
            or not reason.strip()
        ):
            raise AuditError("exception entry has an invalid shape")
        for identifier in vulnerabilities:
            if not isinstance(identifier, str) or not identifier:
                raise AuditError("exception advisory ID must be non-empty")
            item = (normalize(package), version, identifier)
            if item in result:
                raise AuditError(f"duplicate exception for {format_finding(item)}")
            result.add(item)
    return frozenset(result)


def format_finding(item: Finding) -> str:
    """Format a deterministic diagnostic."""
    return f"{item[0]}=={item[1]}: {item[2]}"


def export_lock(uv: str, project: Path, output: Path, *, frozen: bool) -> None:
    """Export every locked group of one project without running package code."""
    completed = subprocess.run(
        [
            uv,
            "export",
            "--quiet",
            "--project",
            str(project),
            "--frozen" if frozen else "--locked",
            "--all-groups",
            "--no-emit-project",
            "--format",
            "pylock.toml",
            "--output-file",
            str(output / "pylock.toml"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        raise AuditError(
            f"uv export failed: {completed.stderr.strip() or 'no diagnostic'}"
        )


def pip_audit(label: str, arguments: list[str]) -> frozenset[Finding]:
    """Run one strict pip-audit pass and return its findings."""
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip_audit",
            "--strict",
            "--progress-spinner",
            "off",
            "--format",
            "json",
            *arguments,
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    if completed.returncode not in (0, 1):
        raise AuditError(
            f"pip-audit failed for {label}: "
            f"{completed.stderr.strip() or 'no diagnostic'}"
        )
    try:
        report = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        # pip-audit also exits 1 for fatal errors, reported only on stderr.
        raise AuditError(
            f"pip-audit failed for {label}: "
            f"{completed.stderr.strip() or f'invalid JSON report: {error}'}"
        ) from error
    return findings(report)


def project_findings(
    uv: str, project: Path, workspace: Path, *, frozen: bool
) -> frozenset[Finding]:
    """Audit one project's exported universal lock and its uv pin."""
    workspace.mkdir()
    export_lock(uv, project, workspace, frozen=frozen)
    requirement = str(project / UV_REQUIREMENTS)
    return pip_audit("uv.lock", ["--locked", str(workspace)]) | pip_audit(
        UV_REQUIREMENTS,
        ["--disable-pip", "--require-hashes", "--requirement", requirement],
    )


def base_file(root: Path, ref: str, name: str) -> bytes | None:
    """Read one committed file from the base, or None when it is absent."""
    completed = subprocess.run(
        ["git", "-C", str(root), "show", f"{ref}:{name}"],
        check=False,
        capture_output=True,
    )
    return completed.stdout if completed.returncode == 0 else None


def live_findings(
    root: Path, uv: str, base_ref: str | None
) -> tuple[frozenset[Finding], frozenset[Finding] | None]:
    """Audit the proposed graph and, when comparable, its base graph."""
    with tempfile.TemporaryDirectory(prefix="ssh-wrapper-audit-") as temporary:
        workspace = Path(temporary)
        proposed = project_findings(uv, root, workspace / "proposed", frozen=False)
        if base_ref is None:
            return proposed, None
        commit = subprocess.run(
            ["git", "-C", str(root), "cat-file", "-e", f"{base_ref}^{{commit}}"],
            check=False,
            capture_output=True,
        )
        if commit.returncode != 0:
            raise AuditError(f"base commit {base_ref} is not available in this clone")
        base = workspace / "base"
        for name in BASE_FILES:
            data = base_file(root, base_ref, name)
            if data is None:
                # A base that predates the uv lock has no comparable graph.
                print(
                    f"Base {base_ref} has no {name}; auditing strictly", file=sys.stderr
                )
                return proposed, None
            (base / name).parent.mkdir(parents=True, exist_ok=True)
            (base / name).write_bytes(data)
        return proposed, project_findings(uv, base, workspace / "export", frozen=True)


def warn(message: str) -> None:
    """Report a non-blocking finding, as an annotation inside GitHub Actions."""
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning title=Dependency audit::{message}")
    else:
        print(f"warning: {message}", file=sys.stderr)


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--exceptions", type=Path, default=DEFAULT_EXCEPTIONS)
    value.add_argument("--root", type=Path, default=ROOT)
    value.add_argument("--uv", default="uv", help="uv executable for lock export")
    value.add_argument(
        "--base-ref", help="fail only on vulnerabilities absent from this commit"
    )
    value.add_argument("--report", type=Path, help="read pip-audit JSON for tests")
    value.add_argument(
        "--base-report", type=Path, help="read base pip-audit JSON for tests"
    )
    return value


def run(arguments: argparse.Namespace) -> None:
    """Compare findings with reviewed exceptions and the optional base graph."""
    base_ref = arguments.base_ref or None
    if base_ref is not None and ZERO_COMMIT.fullmatch(base_ref):
        base_ref = None
    if arguments.report is not None:
        actual = findings(load_json(arguments.report, source="audit report"))
        base = (
            findings(load_json(arguments.base_report, source="base audit report"))
            if arguments.base_report is not None
            else None
        )
    else:
        actual, base = live_findings(arguments.root.resolve(), arguments.uv, base_ref)

    accepted = allowed(load_json(arguments.exceptions, source="exception config"))
    unexpected = actual - accepted
    inherited: frozenset[Finding] = frozenset()
    if base is not None:
        # An advisory already affecting the same package in the base is not
        # caused by this change, even when it moves to another affected version.
        known = {(package, advisory) for package, _version, advisory in base}
        inherited = frozenset(
            item for item in unexpected if (item[0], item[2]) in known
        )
    introduced = sorted(unexpected - inherited)

    for item in sorted(inherited):
        warn(f"known vulnerability inherited from the base: {format_finding(item)}")
    for item in sorted(accepted - actual):
        warn(f"stale vulnerability exception: {format_finding(item)}")
    if introduced:
        label = (
            "vulnerabilities introduced by this change"
            if base is not None
            else "unexpected vulnerabilities"
        )
        raise AuditError(
            f"{label}:\n"
            + "\n".join(f"- {format_finding(item)}" for item in introduced)
        )
    summary = (
        f"Dependency audit accepted {len(actual & accepted)} exact reviewed findings"
    )
    if base is not None:
        summary += f" and {len(inherited)} inherited from the base"
    print(summary)


def main() -> int:
    """Run the helper and return its process status."""
    try:
        run(parser().parse_args())
    except AuditError as error:
        print(f"dependency audit error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

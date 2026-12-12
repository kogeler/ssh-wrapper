# Copyright (c) 2026 kogeler
# SPDX-License-Identifier: MIT

"""Validate uv dependency groups, the universal lock, and the hash-pinned uv.

uv itself decides whether ``uv.lock`` satisfies ``pyproject.toml``
(``make lock-check``). This helper only enforces the ownership shape that uv
does not: empty runtime metadata, four disjoint lower-bounded maintainer
groups, a lock that contains only hashed PyPI wheels, and one exact uv pin.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCK = "uv.lock"
UV_REQUIREMENTS = Path("tools/uv/requirements.txt")
GROUPS = ("dev", "test", "package", "docs")
PACKAGE_TOOLS = frozenset({"build", "setuptools", "wheel"})
PROJECT = "ssh-wrapper"
REGISTRY = "https://pypi.org/simple"
LOWER_BOUND = re.compile(
    r"^([A-Za-z0-9][A-Za-z0-9._-]*)"
    r"(?:\[[A-Za-z0-9._-]+(?:,[A-Za-z0-9._-]+)*\])?>=([0-9][A-Za-z0-9.!+_-]*)$"
)
UV_PIN = re.compile(r"^uv==([0-9][A-Za-z0-9.!+_-]*) \\$")
UV_HASH = re.compile(r"^    --hash=sha256:([0-9a-f]{64})(?: \\)?$")
SHA256 = re.compile(r"^sha256:[0-9a-f]{64}$")


class PolicyError(ValueError):
    """Dependency metadata violates the project contract."""


def normalize(name: str) -> str:
    """Normalize a Python distribution name according to PEP 503."""
    return re.sub(r"[-_.]+", "-", name).casefold()


def _load_toml(path: Path) -> dict[str, object]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
        raise PolicyError(f"cannot read {path.name}: {error}") from error


def dependency_groups(root: Path) -> dict[str, dict[str, str]]:
    """Return the lower bound of every direct maintainer tool by group."""
    document = _load_toml(root / "pyproject.toml")
    project = document.get("project")
    if not isinstance(project, dict):
        raise PolicyError("pyproject.toml: missing [project] table")
    if project.get("dependencies") != []:
        raise PolicyError("pyproject.toml: the runtime dependency array must be empty")
    if "optional-dependencies" in project:
        raise PolicyError("pyproject.toml: maintainer groups must not be extras")
    tool = document.get("tool")
    uv = tool.get("uv") if isinstance(tool, dict) else None
    if not isinstance(uv, dict) or uv.get("default-groups") != []:
        raise PolicyError("pyproject.toml: [tool.uv] default-groups must be empty")

    groups = document.get("dependency-groups")
    if not isinstance(groups, dict) or set(groups) != set(GROUPS):
        raise PolicyError(
            "pyproject.toml: dependency groups must be exactly " + ", ".join(GROUPS)
        )
    result: dict[str, dict[str, str]] = {}
    owners: dict[str, str] = {}
    for group in GROUPS:
        requirements = groups[group]
        if (
            not isinstance(requirements, list)
            or not requirements
            or not all(isinstance(item, str) for item in requirements)
        ):
            raise PolicyError(f"group {group}: must be a non-empty array of strings")
        bounds: dict[str, str] = {}
        for requirement in requirements:
            match = LOWER_BOUND.fullmatch(requirement)
            if match is None:
                raise PolicyError(
                    f"group {group}: requirement is not one lower bound: {requirement}"
                )
            name = normalize(match.group(1))
            if name in owners:
                raise PolicyError(
                    f"groups must be disjoint: {name} is in {owners[name]} and {group}"
                )
            owners[name] = group
            bounds[name] = match.group(2)
        result[group] = bounds
    if set(result["package"]) != PACKAGE_TOOLS:
        raise PolicyError(
            "group package: must contain exactly " + ", ".join(sorted(PACKAGE_TOOLS))
        )
    if "mypy" not in result["dev"]:
        raise PolicyError("group dev: installed-package smoke requires mypy")
    return result


def locked_packages(root: Path) -> dict[str, str]:
    """Return every exact third-party version in the universal lock."""
    document = _load_toml(root / LOCK)
    if document.get("version") != 1:
        raise PolicyError(f"{LOCK}: unsupported lock format version")
    project = _load_toml(root / "pyproject.toml").get("project")
    expected_python = (
        str(project.get("requires-python", "")) if isinstance(project, dict) else ""
    )
    if str(document.get("requires-python", "")).replace(" ", "") != (
        expected_python.replace(" ", "")
    ):
        raise PolicyError(f"{LOCK}: requires-python differs from pyproject.toml")
    entries = document.get("package")
    if not isinstance(entries, list) or not entries:
        raise PolicyError(f"{LOCK}: lock contains no packages")

    versions: dict[str, str] = {}
    found_project = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise PolicyError(f"{LOCK}: package entry has an invalid shape")
        name = normalize(entry["name"])
        source = entry.get("source")
        if name == PROJECT:
            if source not in ({"editable": "."}, {"virtual": "."}):
                raise PolicyError(f"{LOCK}: {PROJECT} must be this checkout")
            found_project = True
            continue
        if source != {"registry": REGISTRY}:
            raise PolicyError(f"{LOCK}: {name} is not resolved from PyPI")
        version = entry.get("version")
        if not isinstance(version, str) or not version:
            raise PolicyError(f"{LOCK}: {name} has no exact version")
        if name in versions:
            raise PolicyError(f"{LOCK}: {name} is locked at more than one version")
        wheels = entry.get("wheels")
        if not isinstance(wheels, list) or not wheels:
            raise PolicyError(f"{LOCK}: {name}=={version} has no published wheel")
        artifacts = [*wheels, *([entry["sdist"]] if "sdist" in entry else [])]
        if not all(
            isinstance(item, dict) and SHA256.fullmatch(str(item.get("hash", "")))
            for item in artifacts
        ):
            raise PolicyError(f"{LOCK}: {name}=={version} has an unhashed artifact")
        versions[name] = version
    if not found_project:
        raise PolicyError(f"{LOCK}: {PROJECT} itself is missing")
    return versions


def locked_version(root: Path, name: str) -> str:
    """Return the single exact version that the lock pins for one package."""
    version = locked_packages(root).get(normalize(name))
    if version is None:
        raise PolicyError(f"{LOCK}: {name} is not locked")
    return version


def uv_pin(root: Path) -> str:
    """Return the exact uv version from its hash-pinned owner file."""
    path = root / UV_REQUIREMENTS
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError) as error:
        raise PolicyError(f"cannot read {UV_REQUIREMENTS}: {error}") from error
    pins: list[str] = []
    hashes: set[str] = set()
    for line in lines:
        if not line or line.startswith("#"):
            continue
        if (match := UV_PIN.fullmatch(line)) is not None:
            pins.append(match.group(1))
        elif (match := UV_HASH.fullmatch(line)) is not None and pins:
            if match.group(1) in hashes:
                raise PolicyError(f"{UV_REQUIREMENTS}: duplicate SHA-256 hash")
            hashes.add(match.group(1))
        else:
            raise PolicyError(f"{UV_REQUIREMENTS}: unsupported line: {line}")
    if len(pins) != 1 or not hashes:
        raise PolicyError(f"{UV_REQUIREMENTS}: expected one hash-pinned uv")
    return pins[0]


def validate(root: Path) -> str:
    """Validate every owner and return a deterministic summary."""
    groups = dependency_groups(root)
    locked = locked_packages(root)
    missing = sorted(
        name for bounds in groups.values() for name in bounds if name not in locked
    )
    if missing:
        raise PolicyError(f"{LOCK}: direct tools are not locked: {', '.join(missing)}")
    version = uv_pin(root)
    return (
        "Dependency policy validated: "
        + ", ".join(f"{group}={len(groups[group])}" for group in GROUPS)
        + f" direct, {len(locked)} locked, uv=={version}"
    )


def parser() -> argparse.ArgumentParser:
    """Build the command-line parser."""
    value = argparse.ArgumentParser(description=__doc__)
    value.add_argument("--root", type=Path, default=ROOT)
    commands = value.add_subparsers(dest="command", required=True)
    commands.add_parser("validate", help="validate dependency owners and uv.lock")
    return value


def main() -> int:
    """Run the helper and return its process status."""
    arguments = parser().parse_args()
    try:
        print(validate(arguments.root.resolve()))
    except PolicyError as error:
        print(f"dependency policy error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

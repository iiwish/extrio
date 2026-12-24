import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
SECURITY_RANGES = {
    "filelock": SpecifierSet(">=4.2.1,<5"),
    "pypdf": SpecifierSet(">=7.2.0,<8"),
    "soupsieve": SpecifierSet(">=4.0.0,<5"),
}


def project_metadata():
    return tomllib.loads((ROOT / "backend/pyproject.toml").read_text())


def locked_package(name, packages=None):
    if packages is None:
        packages = tomllib.loads((ROOT / "backend/uv.lock").read_text())["package"]
    matches = [package for package in packages if canonicalize_name(package["name"]) == name]
    assert len(matches) == 1, f"Missing or duplicate lock entries for {name}"
    return matches[0]


def assert_declared_security_floor(project, name):
    dependencies = project["project"]["dependencies"]
    if name == "filelock":
        assert all(canonicalize_name(Requirement(item).name) != name for item in dependencies)
        dependencies = project.get("tool", {}).get("uv", {}).get("constraint-dependencies", [])
    matches = [Requirement(item) for item in dependencies if canonicalize_name(Requirement(item).name) == name]
    assert len(matches) == 1, f"Missing or duplicate security requirement for {name}"
    assert matches[0].marker is None
    assert not matches[0].extras
    assert matches[0].specifier == SECURITY_RANGES[name]


def assert_secure_locked_version(name, raw_version):
    resolved = Version(raw_version)
    assert not resolved.is_prerelease and not resolved.is_devrelease
    assert resolved in SECURITY_RANGES[name], f"Unpatched or unsupported {name} version: {resolved}"


@pytest.mark.parametrize("name", SECURITY_RANGES)
def test_project_persists_security_floor(name):
    assert_declared_security_floor(project_metadata(), name)


@pytest.mark.parametrize("name", SECURITY_RANGES)
def test_locked_dependency_is_patched(name):
    assert_secure_locked_version(name, locked_package(name)["version"])


@pytest.mark.parametrize("name", SECURITY_RANGES)
def test_installed_dependency_matches_secure_lock(name):
    locked_version = locked_package(name)["version"]
    assert_secure_locked_version(name, locked_version)
    assert Version(version(name)) == Version(locked_version), f"Installed {name} differs from uv.lock"


@pytest.mark.parametrize("name", SECURITY_RANGES)
@pytest.mark.parametrize("change", ["missing", "old"])
def test_security_floor_rejects_missing_or_vulnerable_declarations(name, change):
    project = project_metadata()
    dependencies = (project["tool"]["uv"]["constraint-dependencies"] if name == "filelock"
                    else project["project"]["dependencies"])
    dependencies[:] = [item for item in dependencies if canonicalize_name(Requirement(item).name) != name]
    if change == "old":
        dependencies.append({"filelock": "filelock>=3.32.4,<5", "pypdf": "pypdf>=6,<7", "soupsieve": "soupsieve>=2,<3"}[name])
    with pytest.raises(AssertionError):
        assert_declared_security_floor(project, name)


@pytest.mark.parametrize("name", SECURITY_RANGES)
def test_duplicate_security_lock_entries_are_rejected(name):
    packages = [{"name": name.upper(), "version": "0"}, locked_package(name)]
    with pytest.raises(AssertionError, match="duplicate lock entries"):
        locked_package(name, packages)


@pytest.mark.parametrize(
    ("name", "old_version"), [("filelock", "3.32.4"), ("pypdf", "6.21.1"), ("pypdf", "6.21.2"), ("pypdf", "6.21.4"), ("soupsieve", "2.9.2")]
)
def test_security_version_gate_rejects_vulnerable_versions(name, old_version):
    with pytest.raises(AssertionError, match="Unpatched or unsupported"):
        assert_secure_locked_version(name, old_version)

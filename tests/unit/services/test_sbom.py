"""
Unit tests for listing what is in a build's output.
Source: app/services/sbom

A wrong SBOM raises nothing: it is a file that says a package is not there.
"""

import json
from pathlib import Path

import pytest

from app.services import sbom

REPORT = """<?xml version='1.0' encoding='utf8'?>
<nuitka-compilation-report nuitka_version="4.3.5" mode="standalone" completion="yes">
  <module name="requests" kind="CompiledPythonModule" distribution="requests" />
  <module name="requests.api" kind="CompiledPythonModule" distribution="requests" />
  <module name="cryptography" kind="CompiledPythonModule" distribution="cryptography" />
  <module name="os" kind="UncompiledPythonModule" />
  <included_dll name="libpython3.13.so.1.0" package="" ignored="no" />
  <included_dll name="libssl.so.3" package="" ignored="no" />
  <included_dll name="libowned.so" package="numpy" ignored="no" />
  <included_dll name="libskipped.so" package="" ignored="yes" />
  <distributions>
    <distribution name="cryptography" version="50.0.2" installer="uv" />
    <distribution name="only-mentioned" version="1.0" installer="uv" />
    <distribution name="requests" version="2.34.2" installer="uv" />
  </distributions>
  <python python_version="3.13.13" />
</nuitka-compilation-report>
"""


def _dist_info(folder: Path, name: str, version: str, extra: str = "", direct_url: dict | None = None) -> None:
    info = folder / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n{extra}\n")
    if direct_url:
        (info / "direct_url.json").write_text(json.dumps(direct_url))


def _package(folder: Path, name: str, version: str = "1.0.0", **fields) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "package.json").write_text(json.dumps({"name": name, "version": version, **fields}))
    return folder


def _purls(components) -> set[str]:
    return {c.get("purl", c["name"]) for c in components}


class TestCompiled:
    @pytest.mark.unit
    def test_tc_sbom_001_lists_what_was_compiled_in(self, tmp_path):
        """TC-SBOM-001: the packages that own an included module, the interpreter and the
        system libraries copied from the build machine; not a package only mentioned."""
        (tmp_path / "r.xml").write_text(REPORT)
        result = sbom.compiled_components(tmp_path / "r.xml", [])
        assert _purls(result.components) == {
            "pkg:pypi/requests@2.34.2", "pkg:pypi/cryptography@50.0.2", "pkg:generic/python@3.13.13", "libssl.so.3",
        }
        assert (result.nuitka_version, result.python_version) == ("4.3.5", "3.13.13")

    @pytest.mark.unit
    def test_tc_sbom_002_licences_come_from_the_installed_metadata(self, tmp_path):
        """TC-SBOM-002: matched on name and version; another version's licence is not used."""
        (tmp_path / "r.xml").write_text(REPORT)
        site = tmp_path / "site"
        _dist_info(site, "requests", "2.34.2", "License-Expression: Apache-2.0")
        _dist_info(site, "cryptography", "1.0", "License: BSD")
        by_name = {c["name"]: c for c in sbom.compiled_components(tmp_path / "r.xml", [site]).components}
        assert by_name["requests"]["licenses"] == [{"expression": "Apache-2.0"}]
        assert "licenses" not in by_name["cryptography"]


class TestShipped:
    @pytest.mark.unit
    @pytest.mark.parametrize("folder", ["libs", "main.dist"])
    def test_tc_sbom_003_lists_packages_beside_the_binary(self, tmp_path, folder):
        """TC-SBOM-003: one-file (libs/) and folder (.dist) builds; the project's own
        editable install is not a dependency of itself."""
        _dist_info(tmp_path / folder, "PyYAML", "6.0.5", "License: MIT")
        _dist_info(tmp_path / folder, "shop", "1.0", direct_url={"url": "file:///x", "dir_info": {"editable": True}})
        components = sbom.shipped_components(tmp_path)
        assert _purls(components) == {"pkg:pypi/pyyaml@6.0.5"}
        assert components[0]["licenses"] == [{"license": {"name": "MIT"}}]


class TestNode:
    @pytest.mark.unit
    def test_tc_sbom_004_follows_production_dependencies(self, tmp_path):
        """TC-SBOM-004: nested versions are both listed, dev dependencies and optional
        peers are not, and a missing required package is named."""
        _package(tmp_path, "web", dependencies={"a": "1", "@s/b": "1", "gone": "1"}, devDependencies={"vite": "1"})
        modules = tmp_path / "node_modules"
        _package(modules / "a", "a", license="MIT", dependencies={"c": "2"}, peerDependencies={"@types/x": "*", "p": "*"},
                 peerDependenciesMeta={"@types/x": {"optional": True}})
        _package(modules / "a" / "node_modules" / "c", "c", "2.0.0")
        _package(modules / "@s" / "b", "@s/b", dependencies={"c": "1"}, optionalDependencies={"fsevents": "1"})
        for name in ("c", "p", "vite", "@types/x"):
            _package(modules / name, name)
        components, missing = sbom.node_components(tmp_path)
        assert _purls(components) == {
            "pkg:npm/a@1.0.0", "pkg:npm/%40s/b@1.0.0", "pkg:npm/c@1.0.0", "pkg:npm/c@2.0.0", "pkg:npm/p@1.0.0",
        }
        assert missing == ["gone"]

    @pytest.mark.unit
    def test_tc_sbom_005_follows_pnpm_links(self, tmp_path):
        """TC-SBOM-005: pnpm links a package into its store, where its own dependencies are."""
        _package(tmp_path, "web", dependencies={"a": "1"})
        store = tmp_path / "node_modules" / ".pnpm" / "a@1" / "node_modules"
        _package(store / "a", "a", dependencies={"b": "1"})
        _package(store / "b", "b")
        (tmp_path / "node_modules" / "a").symlink_to(store / "a")
        components, missing = sbom.node_components(tmp_path)
        assert _purls(components) == {"pkg:npm/a@1.0.0", "pkg:npm/b@1.0.0"} and missing == []

    @pytest.mark.unit
    def test_tc_sbom_006_reads_a_package_lock(self, tmp_path):
        """TC-SBOM-006: production entries only, nested paths named by their last package."""
        lock = tmp_path / "package-lock.json"
        lock.write_text(json.dumps({"packages": {
            "": {"name": "web", "version": "1.0.0"},
            "node_modules/a": {"version": "1.0.0"},
            "node_modules/a/node_modules/@s/b": {"version": "2.0.0", "license": "MIT"},
            "node_modules/vite": {"version": "7.0.0", "dev": True},
        }}))
        assert _purls(sbom.lockfile_components(lock)) == {"pkg:npm/a@1.0.0", "pkg:npm/%40s/b@2.0.0"}


class TestDocument:
    @pytest.mark.unit
    def test_tc_sbom_007_one_entry_per_package(self):
        """TC-SBOM-007: Syft's spelling of a package Packwright already listed is not a second one."""
        ours = [{"name": "typing-extensions", "version": "4.1", "purl": "pkg:pypi/typing-extensions@4.1"}]
        syft = [{"name": "typing_extensions", "version": "4.1", "purl": "pkg:pypi/typing_extensions@4.1?x=y"},
                {"name": "zlib1g", "version": "1", "purl": "pkg:deb/debian/zlib1g@1?arch=amd64"}]
        merged = sbom.merge(ours, syft)
        assert merged == [ours[0], syft[1]]

    @pytest.mark.unit
    def test_tc_sbom_008_says_when_it_is_incomplete(self):
        """TC-SBOM-008: a gap is in the document, so a reader of the file alone sees it."""
        args = dict(task_id="6f1c3f0e-2f0b-4b52-9f43-0f8a8f1f7d10", name="shop", version="1.2",
                    timestamp="2026-12-23T00:00:00Z", tools=[("Packwright", "1")], components=[])
        gap = sbom.document(**args, notes=["no system packages"])
        assert gap["compositions"][0]["aggregate"] == "incomplete"
        assert gap["metadata"]["properties"][0]["value"] == "no system packages"
        assert "compositions" not in sbom.document(**args, notes=[])

    @pytest.mark.unit
    def test_tc_sbom_009_leaves_out_syfts_file_entries(self, tmp_path):
        """TC-SBOM-009: Syft adds one component per file (3205 for a slim Python image)."""
        path = tmp_path / "s.json"
        path.write_text(json.dumps({"components": [{"type": "file", "name": "/etc/x"}, {"type": "library", "name": "z"}]}))
        assert [c["name"] for c in sbom.image_components(path)] == ["z"]

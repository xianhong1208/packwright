"""What a build put into its output, as a CycloneDX 1.6 SBOM.

Nothing that scans the finished output can list a Nuitka build's packages: the
compile leaves no package metadata behind (Syft finds only "python"). Listing
the project's .venv is wrong both ways: it names packages that were not compiled
in, and misses ones Nuitka took from its own environment. So the list comes from
what each step knows:

* compiled in: Nuitka's compilation report, which names every module's package;
* shipped beside the binary (External mode): the .dist-info folders in the output;
* frontend: the package's production dependencies, followed through node_modules.
  Bundlers keep no record of what survived tree-shaking, so this is what may be
  in the bundle, not proof that it is;
* Docker: Syft's scan of the image, for the system packages of the base image.

The functions here read files and return components; build_records.py decides
which apply to a build and writes the result.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from importlib.metadata import Distribution, distributions
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree

SPEC_VERSION = "1.6"  # Dependency-Track accepts 1.7 only since late 2026

Component = dict


@dataclass
class ReportContents:
    """What Nuitka's compilation report says went into the binary."""

    components: list[Component] = field(default_factory=list)
    nuitka_version: str = ""
    python_version: str = ""


def _pypi_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _component(name: str, version: str, purl: str, source: str, licenses: list[dict] | None = None) -> Component:
    component: Component = {
        "type": "library", "bom-ref": purl, "name": name, "version": version, "purl": purl,
        "properties": [{"name": "packwright:source", "value": source}],
    }
    if licenses:
        component["licenses"] = licenses
    return component


def _python_component(name: str, version: str, source: str, licenses: list[dict] | None) -> Component:
    return _component(name, version, f"pkg:pypi/{_pypi_name(name)}@{quote(version, safe='')}", source, licenses)


def _python_licenses(dist: Distribution) -> list[dict]:
    meta = dist.metadata
    expression = (meta.get("License-Expression") or "").strip()
    if expression:
        return [{"expression": expression}]
    text = (meta.get("License") or "").strip()
    # Some packages paste the whole licence text into this field.
    if text and "\n" not in text and len(text) <= 100 and text.upper() != "UNKNOWN":
        return [{"license": {"name": text}}]
    names = [c.rsplit("::", 1)[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    return [{"license": {"name": n}} for n in names if n != "OSI Approved"]


def compiled_components(report: Path, site_packages: Iterable[Path]) -> ReportContents:
    """The Python packages, the interpreter and the system libraries in a Nuitka binary.

    ``site_packages`` are only read for licences; the names and versions are the report's.
    """
    root = ElementTree.parse(report).getroot()
    # A distribution can be listed because an included module refers to it; only
    # the ones that own an included module are in the binary.
    owners = {m.get("distribution") for m in root.iter("module")} - {None, ""}
    licenses = {
        (_pypi_name(d.metadata["Name"]), d.version): _python_licenses(d)
        for d in distributions(path=[str(p) for p in site_packages])
        if d.metadata["Name"]
    }
    result = ReportContents(nuitka_version=root.get("nuitka_version", ""))
    for dist in root.iter("distribution"):
        name, version = dist.get("name", ""), dist.get("version", "")
        if name in owners:
            result.components.append(
                _python_component(name, version, "compiled", licenses.get((_pypi_name(name), version)))
            )
    python = root.find("python")
    if python is not None:
        result.python_version = python.get("python_version", "")
        result.components.append(
            _component("python", result.python_version, f"pkg:generic/python@{result.python_version}", "compiled")
        )
    for dll in root.iter("included_dll"):
        # A library with a package came inside that package. The rest were copied
        # from the build machine; the report has no version for them.
        name = dll.get("name", "")
        if dll.get("package") or dll.get("ignored") == "yes" or name.startswith("libpython"):
            continue
        result.components.append({
            "type": "library", "bom-ref": f"file:{name}", "name": name,
            "properties": [{"name": "packwright:source", "value": "build machine"}],
        })
    return result


def shipped_components(output_dir: Path) -> list[Component]:
    """The packages copied beside the binary: libs/, or the standalone .dist folder."""
    folders = [f for f in (output_dir / "libs", *sorted(output_dir.glob("*.dist"))) if f.is_dir()]
    components = []
    for dist in distributions(path=[str(f) for f in folders]):
        name = dist.metadata["Name"]
        if not name:
            continue
        # The project itself, installed in editable mode, is not a dependency.
        if json.loads(dist.read_text("direct_url.json") or "{}").get("dir_info", {}).get("editable"):
            continue
        components.append(_python_component(name, dist.version, "libs", _python_licenses(dist)))
    return components


def _npm_component(name: str, version: str, license_: object, source: str) -> Component:
    if isinstance(license_, dict):  # the old {"type": "MIT", "url": …} form
        license_ = license_.get("type")
    licenses = None
    if isinstance(license_, str) and license_:
        is_expression = re.fullmatch(r"[A-Za-z0-9.+()\- ]+", license_) and not license_.startswith(("SEE ", "UNLICENSED"))
        licenses = [{"expression": license_}] if is_expression else [{"license": {"name": license_}}]
    return _component(name, version, f"pkg:npm/{quote(name, safe='/')}@{quote(version, safe='')}", source, licenses)


def _read_package(folder: Path) -> dict:
    try:
        data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _resolve_package(start: Path, name: str) -> Path | None:
    """Node's own lookup: node_modules of this folder, then of each one above."""
    for folder in (start, *start.parents):
        candidate = folder / "node_modules" / name
        if (candidate / "package.json").is_file():
            return candidate.resolve()  # pnpm links into its store, where the package's own dependencies are
    return None


def node_components(frontend_dir: Path) -> tuple[list[Component], list[str]]:
    """Production dependencies as installed, and the names of required ones not found.

    Read from node_modules rather than a lock file, so npm, yarn, pnpm and bun
    installs are all read the same way.
    """
    found: dict[Path, Component] = {}
    missing: set[str] = set()
    todo = [(frontend_dir.resolve(), _read_package(frontend_dir))]
    while todo:
        folder, package = todo.pop()
        required = package.get("dependencies") or {}
        # An optional peer is only used when something else brings it, and is found
        # there then; counting it here listed dev-only packages such as @types/react.
        meta = package.get("peerDependenciesMeta") or {}
        peers = [n for n in package.get("peerDependencies") or {} if not (meta.get(n) or {}).get("optional")]
        optional = {**(package.get("optionalDependencies") or {}), **dict.fromkeys(peers)}
        for name in {**required, **optional}:
            target = _resolve_package(folder, name)
            if target is None:
                if name not in optional:
                    missing.add(name)
                continue
            if target in found:
                continue
            data = _read_package(target)
            found[target] = _npm_component(
                data.get("name") or name, str(data.get("version") or ""), data.get("license"), "frontend"
            )
            todo.append((target, data))
    return list(found.values()), sorted(missing)


def lockfile_components(lockfile: Path) -> list[Component]:
    """Production dependencies in a package-lock.json, for a frontend that is
    installed inside `docker build` and so leaves no node_modules here."""
    packages = json.loads(lockfile.read_text(encoding="utf-8")).get("packages") or {}
    return [
        _npm_component(entry.get("name") or path.rpartition("node_modules/")[2], entry["version"],
                       entry.get("license"), "frontend")
        for path, entry in packages.items()
        if "node_modules/" in path and entry.get("version") and not entry.get("dev")
    ]


def image_components(syft_json: Path) -> list[Component]:
    """What Syft found in the image, without its one entry per file."""
    data = json.loads(syft_json.read_text(encoding="utf-8"))
    return [c for c in data.get("components") or [] if c.get("type") != "file"]


def _identity(component: Component) -> str:
    """Two entries with the same identity are the same package. Syft adds
    qualifiers to its purls (?arch=…), and the same package can be found twice."""
    purl = component.get("purl", "").partition("?")[0]
    if purl.startswith("pkg:pypi/"):
        name, _, version = purl.removeprefix("pkg:pypi/").partition("@")
        return f"pkg:pypi/{_pypi_name(name)}@{version}"
    return purl or component.get("bom-ref", "") or component.get("name", "")


def merge(*groups: Iterable[Component]) -> list[Component]:
    """One entry per package; the first group that names it wins."""
    merged: dict[str, Component] = {}
    for group in groups:
        for component in group:
            merged.setdefault(_identity(component), component)
    return sorted(merged.values(), key=lambda c: (c.get("name", "").lower(), c.get("version", "")))


def document(
    *, task_id: str, name: str, version: str, timestamp: str,
    tools: list[tuple[str, str]], components: list[Component], notes: list[str],
) -> dict:
    """The CycloneDX document. ``notes`` say what the list does not cover."""
    root: Component = {"type": "application", "bom-ref": "build", "name": name}
    if version:
        root["version"] = version
    bom = {
        "$schema": f"http://cyclonedx.org/schema/bom-{SPEC_VERSION}.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": SPEC_VERSION,
        "serialNumber": f"urn:uuid:{uuid.UUID(task_id)}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": {"components": [{"type": "application", "name": n, "version": v} for n, v in tools]},
            "component": root,
        },
        "components": components,
    }
    if notes:
        bom["metadata"]["properties"] = [{"name": "packwright:note", "value": n} for n in notes]
        bom["compositions"] = [{"aggregate": "incomplete", "assemblies": ["build"]}]
    return bom

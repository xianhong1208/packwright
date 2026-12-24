"""A Python environment that holds Nuitka and nothing else.

Nuitka follows an import to wherever the interpreter running it can find the
module. Run in Packwright's own environment, it compiled Packwright's packages
into the user's program: an optional import the project's .venv could not satisfy
(``try: import bcrypt``) was satisfied by Packwright's copy (#53).

The per-version venvs (scripts/setup_nuitka_venvs.sh) do not have that problem.
When there is none for the wanted version, this builds the equivalent for the
service's own Python by linking to the Nuitka already installed: no download.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import sys
import tempfile
import venv
from importlib import metadata
from pathlib import Path

# zstandard compresses onefile binaries (nuitka[onefile]).
_PACKAGES = ("nuitka", "zstandard")

# Every toolchain venv has these besides Nuitka, so a program that tries to import
# one would find it there. Left out unless the project installs it.
TOOLCHAIN_PACKAGES = ("zstandard",)


def _usable(folder: Path) -> bool:
    # exists() follows the links: Packwright moved, or its Python was replaced.
    entries = [folder / "bin" / "python", *folder.glob("lib/python*/site-packages/*")]
    return all(e.exists() for e in entries)


def isolated_python(cache_dir: Path) -> str:
    """The interpreter of a venv with only Nuitka in it, created on first use.

    It stays at one path per installed version: ccache keys on the paths of
    Nuitka's C headers, so a new directory for each build would never hit.
    """
    installed = {}
    for name in _PACKAGES:
        with contextlib.suppress(metadata.PackageNotFoundError):
            installed[name] = metadata.distribution(name)
    identity = [sys.prefix, sys.version, *(f"{n}={d.version}" for n, d in installed.items())]
    key = hashlib.sha256("\0".join(identity).encode()).hexdigest()[:12]
    folder = cache_dir / f"packwright-toolchain-{key}"
    python = folder / "bin" / "python"
    if _usable(folder):
        return str(python)

    cache_dir.mkdir(parents=True, exist_ok=True)
    # Built aside and renamed, so a build starting now never sees half of it.
    staging = Path(tempfile.mkdtemp(prefix="packwright-toolchain-", dir=cache_dir))
    try:
        venv.create(staging, symlinks=True, with_pip=False)
        site_packages = next(staging.glob("lib/python*/site-packages"))
        for dist in installed.values():
            for top in sorted({f.parts[0] for f in dist.files or []} - {"..", "__pycache__"}):
                (site_packages / top).symlink_to(Path(str(dist.locate_file(top))).absolute())
        staging.chmod(0o755)  # mkdtemp's 0700 would keep an isolated build out
        if folder.exists() and not _usable(folder):
            shutil.rmtree(folder)
        try:
            os.rename(staging, folder)
        except OSError:
            if not _usable(folder):  # otherwise another build made it first
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return str(python)

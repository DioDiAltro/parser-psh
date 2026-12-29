"""Resolve local paths or GitHub owner/repo references for plugin inspection/conversion."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_GITHUB_SLUG_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_GITHUB_URL_RE = re.compile(r"^https?://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$")


def parse_github_slug(src: str) -> str | None:
    """Return 'owner/repo' if `src` is a GitHub slug or URL, else None."""
    cleaned = src.strip()
    if _GITHUB_SLUG_RE.match(cleaned) and not Path(cleaned).exists():
        return cleaned
    m = _GITHUB_URL_RE.match(cleaned)
    if m:
        return m.group(1)
    return None


@contextmanager
def resolve_plugin_source(src: str) -> Iterator[Path]:
    """Yield a local Path for `src`, cloning from GitHub into a temp dir if needed."""
    local_path = Path(src)
    if local_path.exists():
        yield local_path.resolve()
        return

    slug = parse_github_slug(src)
    if slug is None:
        raise FileNotFoundError(f"Plugin source not found: {src}")

    with tempfile.TemporaryDirectory(prefix="ppsh-clone-") as tmp:
        dest = Path(tmp) / slug.split("/")[-1]
        gh_bin = shutil.which("gh")
        if gh_bin:
            cmd = [gh_bin, "repo", "clone", slug, str(dest), "--", "--depth", "1"]
        else:
            git_bin = shutil.which("git")
            if not git_bin:
                raise RuntimeError("Neither 'gh' nor 'git' is available to clone GitHub repositories.")
            cmd = [git_bin, "clone", "--depth", "1", f"https://github.com/{slug}.git", str(dest)]

        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"Failed to clone '{slug}': {proc.stderr.strip() or proc.stdout.strip()}")
        yield dest

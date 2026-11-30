"""Standing checks for apps_common app.conf cache extract.

Live ES verify failed with tar Permission denied when re-extracting into a
cache tree whose directories were 0555 from a prior (become) extract.
"""

from __future__ import annotations

import os
import subprocess
import tarfile

import pytest

pytestmark = pytest.mark.local


def test_extract_into_readonly_archive_dirs_needs_chmod(tmp_path):
    src = tmp_path / "src"
    (src / "Suite" / "default").mkdir(parents=True)
    (src / "Suite" / "default" / "app.conf").write_text("[launcher]\nversion=1.0\n")
    archive = tmp_path / "es.tgz"
    with tarfile.open(archive, "w:gz") as handle:
        def reset(tarinfo):
            tarinfo.mode = 0o555 if tarinfo.isdir() else 0o644
            return tarinfo
        handle.add(src / "Suite", arcname="Suite", filter=reset)

    dest = tmp_path / "dest"
    (dest / "Suite").mkdir(parents=True)
    os.chmod(dest / "Suite", 0o555)
    plain = subprocess.run(
        ["tar", "-xzf", str(archive), "-C", str(dest), "Suite/default/app.conf"],
        capture_output=True,
        text=True,
    )
    assert plain.returncode != 0
    assert "Permission denied" in (plain.stderr or "")
    assert not (dest / "Suite" / "default" / "app.conf").is_file()

    fixed = subprocess.run(
        [
            "bash",
            "-lc",
            "chmod -R u+rwX '%s' && tar --no-same-owner --no-same-permissions "
            "-xzf '%s' -C '%s' Suite/default/app.conf" % (dest, archive, dest),
        ],
        capture_output=True,
        text=True,
    )
    assert fixed.returncode == 0, fixed.stderr
    assert (dest / "Suite" / "default" / "app.conf").is_file()

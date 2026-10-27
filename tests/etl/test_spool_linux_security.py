"""Linux scratch security; choose a trusted writable parent via the environment."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
from uuid import uuid4

import pytest

from supply_chain_analytics.etl import spool
from supply_chain_analytics.etl.models import ETLTechnicalError

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux security contract")


@pytest.fixture
def scratch_parent():
    # /tmp is commonly world-writable and must not be treated as a trusted parent.
    parent = Path(os.environ.get("SCA_LINUX_SCRATCH_TEST_PARENT", str(Path.home())))
    spool._verify_ntfs(parent)
    spool._acl(parent, parent=True)
    with tempfile.TemporaryDirectory(prefix="sca-security-", dir=parent) as directory:
        yield Path(directory)


def _create(parent: Path):
    run = uuid4()
    root = parent / "scratch"
    source = dict(run_id=run, archive_identity="archive/source.csv",
                  archive_sha256="a" * 64, archive_size_bytes=0)
    workspace = spool.ScratchWorkspace.create(root=root, **source)
    return workspace, root, source


def test_private_create_reopen_and_guarded_cleanup(scratch_parent):
    workspace, root, source = _create(scratch_parent)
    path = workspace.path
    assert root.stat().st_mode & 0o7777 == 0o700
    assert path.parent.stat().st_mode & 0o7777 == 0o700
    assert path.stat().st_mode & 0o7777 == 0o600
    workspace.close()
    reopened = spool.ScratchWorkspace.open_existing(path, root=root, **source)
    reopened.discard_owned(require_incomplete=True)
    assert not path.exists()
    assert not path.parent.exists()


def test_existing_unsafe_root_and_parent_are_rejected(scratch_parent):
    root = scratch_parent / "scratch"
    root.mkdir(mode=0o755)
    with pytest.raises(ETLTechnicalError):
        spool._prepare_root(root)
    root.chmod(0o700)
    unsafe = scratch_parent / "unsafe"
    unsafe.mkdir(mode=0o777)
    unsafe.chmod(0o777)
    with pytest.raises(ETLTechnicalError):
        spool._prepare_root(unsafe / "scratch")


def test_wrong_owner_and_unverifiable_acl_fail_closed(scratch_parent, monkeypatch):
    root = scratch_parent / "scratch"
    root.mkdir(mode=0o700)
    monkeypatch.setattr(spool.os, "geteuid", lambda: 0x7ffffffe)
    with pytest.raises(ETLTechnicalError):
        spool._acl(root)


def test_symlinks_and_hard_links_are_rejected(scratch_parent):
    workspace, _, _ = _create(scratch_parent)
    path = workspace.path
    link = scratch_parent / "link"
    link.symlink_to(path.parent, target_is_directory=True)
    with pytest.raises(ETLTechnicalError):
        spool._acl(link / path.name)
    link.unlink()
    extra = scratch_parent / "hardlink"
    os.link(path, extra)
    try:
        with pytest.raises(ETLTechnicalError):
            workspace._verify_files()
    finally:
        extra.unlink()
    workspace.discard_owned()


def test_sidecar_rejects_unsafe_mode_and_foreign_entry(scratch_parent):
    workspace, _, _ = _create(scratch_parent)
    sidecar = Path(str(workspace.path) + "-journal")
    sidecar.write_bytes(b"")
    sidecar.chmod(0o644)
    try:
        with pytest.raises(ETLTechnicalError):
            workspace._verify_files()
        sidecar.chmod(0o600)
        foreign = workspace.path.parent / "foreign"
        foreign.write_bytes(b"")
        with pytest.raises(ETLTechnicalError):
            workspace._verify_files()
        foreign.unlink()
    finally:
        sidecar.unlink()
    workspace.discard_owned()


def test_file_substitution_is_detected(scratch_parent):
    workspace, _, _ = _create(scratch_parent)
    path = workspace.path
    moved = scratch_parent / "original"
    path.rename(moved)
    path.write_bytes(b"substituted")
    path.chmod(0o600)
    try:
        with pytest.raises(ETLTechnicalError):
            workspace._verify_files()
    finally:
        path.unlink()
        moved.rename(path)
    workspace.discard_owned()


def test_interrupted_workspace_reopens_only_with_matching_identity(scratch_parent):
    workspace, root, source = _create(scratch_parent)
    path = workspace.path
    workspace.close()
    with pytest.raises(ETLTechnicalError):
        spool.ScratchWorkspace.open_existing(path, root=root, **{**source, "archive_sha256": "b" * 64})
    reopened = spool.ScratchWorkspace.open_existing(path, root=root, **source)
    reopened.discard_owned(require_incomplete=True)


@pytest.mark.parametrize("records", [
    "1 0 0:1 / / rw - nfs server rw\n",
    "1 0 0:1 / / ro - ext4 /dev/test ro\n",
    "1 0 0:1 / / rw - ext4 /dev/test rw,noacl\n",
])
def test_unapproved_or_readonly_filesystem_fails_closed(monkeypatch, records):
    from io import StringIO
    monkeypatch.setattr("builtins.open", lambda *args, **kwargs: StringIO(records))
    with pytest.raises(ETLTechnicalError):
        spool._linux_verify_mount(Path("/"))


def test_extended_acl_is_rejected(scratch_parent):
    import shutil
    import subprocess

    tool = shutil.which("setfacl")
    if not tool:
        pytest.skip("setfacl is required for the real extended-ACL case")
    root = scratch_parent / "scratch"
    root.mkdir(mode=0o700)
    result = subprocess.run([tool, "-m", "u:65534:r--", str(root)], capture_output=True)
    if result.returncode:
        pytest.skip("filesystem cannot create a POSIX ACL for this case")
    with pytest.raises(ETLTechnicalError):
        spool._acl(root)


def test_unreadable_acl_fails_closed(scratch_parent, monkeypatch):
    import errno

    root = scratch_parent / "scratch"
    root.mkdir(mode=0o700)

    def denied(*args, **kwargs):
        raise OSError(errno.EACCES, "ACL unavailable")

    monkeypatch.setattr(spool.os, "getxattr", denied)
    with pytest.raises(ETLTechnicalError) as caught:
        spool._acl(root)
    assert caught.value.code == "SCRATCH_ACL_UNAVAILABLE"

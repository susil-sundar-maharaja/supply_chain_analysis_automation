"""Bounded CSV reader and disposable, run-owned SQLite workspace.

Used by the opt-in SQLite processor; application defaults remain unchanged.
The archived CSV remains the recovery source.
"""

from __future__ import annotations

import ctypes
import errno
import sys
from ctypes import wintypes
from contextlib import contextmanager
from functools import lru_cache
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
from typing import Iterator
from uuid import UUID, uuid4

import pandas as pd

from supply_chain_analytics.etl.models import ETLBatchError, ETLTechnicalError
from supply_chain_analytics.etl.schemas import (
    BOOLEAN_COLUMNS,
    CANONICAL_COLUMNS,
    CoercionResult,
    DATE_COLUMNS,
    INTEGER_COLUMNS,
    NUMERIC_COLUMNS,
    TIMESTAMP_COLUMNS,
    validate_csv_header,
)


DEFAULT_CHUNK_ROWS = 5_000
MAX_V2_RECORD_BYTES = 64 * 1024
_SCHEMA_VERSION = 4
_MIN_FREE_BYTES = 512 * 1024 * 1024
_SIDECARS = ("-journal", "-wal", "-shm")
_MASK_COLUMNS = INTEGER_COLUMNS | NUMERIC_COLUMNS | BOOLEAN_COLUMNS | DATE_COLUMNS | TIMESTAMP_COLUMNS


def iter_raw_csv(path: Path, *, chunksize: int = DEFAULT_CHUNK_ROWS) -> Iterator[pd.DataFrame]:
    """Yield legacy-compatible raw records with logical source-row indexes.

    Parsing errors are translated while advancing the iterator, not merely while
    constructing pandas' lazy TextFileReader.
    """
    if isinstance(chunksize, bool) or not isinstance(chunksize, int) or chunksize <= 0:
        raise ValueError("chunksize must be a positive integer")
    validate_csv_header(path)
    next_source_row = 2
    try:
        with pd.read_csv(
            path,
            dtype="string",
            keep_default_na=False,
            na_filter=False,
            encoding="utf-8-sig",
            on_bad_lines="error",
            chunksize=chunksize,
        ) as reader:
            for frame in reader:
                if frame.empty:
                    continue
                frame = frame.loc[:, CANONICAL_COLUMNS]
                frame.index = pd.Index(
                    range(next_source_row, next_source_row + len(frame)),
                    name="source_row_number",
                )
                next_source_row += len(frame)
                yield frame
    except (OSError, UnicodeError, pd.errors.ParserError, KeyError, ValueError) as exc:
        raise ETLBatchError("CSV_PARSE_FAILED", "CSV body could not be parsed") from exc
    if next_source_row == 2:
        raise ETLBatchError("CSV_ZERO_BUSINESS_ROWS", "CSV contains no business rows")


def validate_v2_csv_record_bytes(
    path: Path, *, max_record_bytes: int = MAX_V2_RECORD_BYTES,
) -> None:
    """Bound logical CSV records before the v2 Pandas reader materializes them.

    Counts encoded bytes, including a record's CR, LF, or CRLF terminator. The
    state machine follows the reader's default comma, quote and doubled-quote
    rules; quoted newlines do not end a record. Only fixed-size binary reads are
    used, and no record contents are retained.
    """
    if (
        isinstance(max_record_bytes, bool)
        or not isinstance(max_record_bytes, int)
        or not 0 < max_record_bytes <= MAX_V2_RECORD_BYTES
    ):
        raise ValueError("v2 logical-record limit must be between 1 and 65536 bytes")

    record_number = 1
    record_bytes = 0
    in_quotes = False
    quote_pending = False
    field_start = True
    pending_cr = False

    def add_byte() -> None:
        nonlocal record_bytes
        record_bytes += 1
        if record_bytes > max_record_bytes:
            raise ETLTechnicalError(
                "CSV_RECORD_TOO_LARGE",
                f"CSV logical record {record_number} exceeds the configured "
                f"{max_record_bytes}-byte v2 limit; review the source before retrying",
            )

    def finish_record() -> None:
        nonlocal record_number, record_bytes, field_start
        record_number += 1
        record_bytes = 0
        field_start = True

    try:
        with path.open("rb") as source:
            while block := source.read(64 * 1024):
                for byte in block:
                    if pending_cr:
                        if byte == 10:
                            add_byte()
                            finish_record()
                            pending_cr = False
                            continue
                        finish_record()
                        pending_cr = False
                    add_byte()
                    if in_quotes:
                        if quote_pending:
                            if byte == 34:
                                quote_pending = False
                                continue
                            in_quotes = False
                            quote_pending = False
                        else:
                            if byte == 34:
                                quote_pending = True
                            continue
                    if byte == 34 and field_start:
                        in_quotes = True
                        field_start = False
                    elif byte == 44:
                        field_start = True
                    elif byte == 13:
                        pending_cr = True
                    elif byte == 10:
                        finish_record()
                    else:
                        field_start = False
    except OSError as exc:
        raise ETLTechnicalError(
            "CSV_PREFLIGHT_FAILED", "Archived CSV could not be read for v2 size validation"
        ) from exc


def _safe_component(path: Path) -> None:
    """Reject reparse points in every existing component of a Windows path."""
    if not path.is_absolute() or ".." in path.parts:
        raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch path is not absolute and safe")
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current /= part
        try:
            item = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(item.st_mode) or (
            getattr(item, "st_file_attributes", 0)
            & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        ):
            raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch path contains a reparse point")


def _linux_verify_mount(path: Path) -> None:
    """Allow only local filesystems with Linux permission and ACL semantics."""
    try:
        probe = path
        while not probe.exists():
            if probe == probe.parent:
                raise OSError("No existing scratch ancestor")
            probe = probe.parent
        selected = None
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            for line in mounts:
                left, right = line.rstrip("\n").split(" - ", 1)
                fields, details = left.split(), right.split()
                mount = fields[4]
                for escape, char in ((r"\040", " "), (r"\011", "\t"),
                                     (r"\012", "\n"), (r"\134", chr(92))):
                    mount = mount.replace(escape, char)
                mount_path = Path(mount)
                if probe == mount_path or probe.is_relative_to(mount_path):
                    if selected is None or len(mount_path.parts) > len(selected[0].parts):
                        selected = (mount_path, fields[5].split(","), details[0], details[2].split(","))
        if selected is None or selected[2] not in {"ext4", "xfs", "btrfs"}:
            raise ETLTechnicalError("SCRATCH_VOLUME_UNSAFE", "Scratch filesystem is unsupported")
        if ("rw" not in selected[1] or "ro" in selected[1] or "ro" in selected[3]
                or "noacl" in selected[1] or "noacl" in selected[3]):
            raise ETLTechnicalError("SCRATCH_VOLUME_UNSAFE", "Scratch filesystem is not writable")
    except ETLTechnicalError:
        raise
    except (OSError, ValueError, IndexError) as exc:
        raise ETLTechnicalError("SCRATCH_VOLUME_UNSAFE", "Scratch mount cannot be verified") from exc


def _linux_open_checked(path: Path, action: str) -> int:
    """Walk without following links and verify each descriptor and its directory entry."""
    if not path.is_absolute() or ".." in path.parts:
        raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch path is not absolute and safe")
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW | os.O_NONBLOCK
    directory_flags = flags | os.O_DIRECTORY
    fd = -1
    try:
        fd = os.open("/", directory_flags)
        parts = path.parts[1:]
        for index in range(len(parts) + 1):
            info = os.fstat(fd)
            final = index == len(parts)
            parent = not final or action == "parent"
            is_dir = stat.S_ISDIR(info.st_mode)
            if not (is_dir or (final and stat.S_ISREG(info.st_mode))):
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch entry has an unsafe type")
            if parent:
                if not is_dir or info.st_uid not in {0, os.geteuid()} or info.st_mode & 0o022:
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch parent ownership or permissions are unsafe")
            elif (info.st_uid != os.geteuid() or
                  stat.S_IMODE(info.st_mode) != (0o700 if is_dir else 0o600)):
                raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch ownership or permissions are unsafe")
            if not is_dir and info.st_nlink != 1:
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch file has multiple hard links")
            for name in ("system.posix_acl_access", "system.posix_acl_default"):
                try:
                    os.getxattr(fd, name)
                except OSError as exc:
                    if exc.errno != errno.ENODATA:
                        raise ETLTechnicalError("SCRATCH_ACL_UNAVAILABLE", "Scratch ACL cannot be verified") from exc
                else:
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Extended scratch ACL is not permitted")
            if final:
                return fd
            child = parts[index]
            before = os.stat(child, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(before.st_mode):
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch path contains a symbolic link")
            next_fd = os.open(child, flags if index == len(parts) - 1 else directory_flags, dir_fd=fd)
            opened = os.fstat(next_fd)
            if (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino):
                os.close(next_fd)
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch path changed while opening")
            os.close(fd)
            fd = next_fd
    except ETLTechnicalError:
        if fd >= 0:
            os.close(fd)
        raise
    except OSError as exc:
        if fd >= 0:
            os.close(fd)
        raise ETLTechnicalError("SCRATCH_ACL_UNAVAILABLE", "Scratch security cannot be verified") from exc


def _linux_acl(path: Path, action: str) -> None:
    fd = _linux_open_checked(path, action)
    try:
        opened = os.fstat(fd)
        current = path.lstat()
        if (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino):
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch path changed during verification")
    finally:
        os.close(fd)


def _verify_ntfs(path: Path) -> None:
    """Require local NTFS so Windows ACL and ownership checks have expected semantics."""
    if sys.platform == "linux":
        _linux_verify_mount(path)
        return
    if os.name != "nt" or not path.drive or str(path.anchor).startswith("\\\\"):
        raise ETLTechnicalError("SCRATCH_VOLUME_UNSAFE", "Scratch requires a local NTFS volume")
    filesystem = ctypes.create_unicode_buffer(32)
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        volume_information = kernel.GetVolumeInformationW
        volume_information.argtypes = (
            ctypes.c_wchar_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint32,
        )
        volume_information.restype = ctypes.c_int
        result = volume_information(
            str(path.anchor), None, 0, None, None, None, filesystem, len(filesystem)
        )
    except (OSError, AttributeError) as exc:
        raise ETLTechnicalError("SCRATCH_VOLUME_UNSAFE", "Scratch volume cannot be verified") from exc
    if not result or filesystem.value.upper() != "NTFS":
        raise ETLTechnicalError("SCRATCH_VOLUME_UNSAFE", "Scratch requires a local NTFS volume")


def _require_free(path: Path, minimum: int) -> None:
    try:
        available = shutil.disk_usage(path).free
    except OSError as exc:
        raise ETLTechnicalError("SCRATCH_DISK_UNKNOWN", "Scratch free space cannot be verified") from exc
    if available < minimum:
        raise ETLTechnicalError("SCRATCH_DISK_LOW", "Scratch volume has insufficient free space")


_ACL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$checks = ConvertFrom-Json -InputObject $env:SCA_SCRATCH_ACL_CHECKS
if ($checks.Count -eq 0) { throw 'Scratch ACL checks are missing' }
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$allowed = @($user.Value, $system.Value, $admins.Value)
foreach ($check in $checks) {
$target = [string]$check.path
$action = [string]$check.action
if (-not $target -or $action -notin @('verify', 'parent', 'secure')) {
    throw 'Scratch ACL check is invalid'
}
$attributes = [IO.File]::GetAttributes($target)
if ($attributes.HasFlag([IO.FileAttributes]::ReparsePoint)) { throw 'Reparse point refused' }
$isDirectory = $attributes.HasFlag([IO.FileAttributes]::Directory)
$sections = [Security.AccessControl.AccessControlSections]'Access,Owner'
if ($isDirectory) {
    $acl = [IO.Directory]::GetAccessControl($target, $sections)
} else {
    $acl = [IO.File]::GetAccessControl($target, $sections)
}
$owner = $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value
if ($action -eq 'parent') {
    if ($owner -notin $allowed) { throw 'Scratch parent owner is unexpected' }
} elseif ($owner -ne $user.Value) {
    throw 'Scratch owner is not the application user'
}
if ($action -eq 'secure') {
    if (-not $isDirectory) { throw 'Only a directory may be secured' }
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($rule in @($acl.GetAccessRules($true, $false, [Security.Principal.SecurityIdentifier]))) {
        [void]$acl.RemoveAccessRuleSpecific($rule)
    }
    $inherit = [Security.AccessControl.InheritanceFlags]'ContainerInherit,ObjectInherit'
    $propagate = [Security.AccessControl.PropagationFlags]::None
    foreach ($sid in @($user, $system, $admins)) {
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $sid, [Security.AccessControl.FileSystemRights]::FullControl,
            $inherit, $propagate, [Security.AccessControl.AccessControlType]::Allow
        )
        [void]$acl.AddAccessRule($rule)
    }
    [IO.Directory]::SetAccessControl($target, $acl)
    $acl = [IO.Directory]::GetAccessControl($target, $sections)
}
if ($action -ne 'parent' -and
    $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -ne $user.Value) {
    throw 'Scratch owner changed'
}
if ($action -ne 'parent' -and $isDirectory -and -not $acl.AreAccessRulesProtected) {
    throw 'Scratch directory still inherits permissions'
}
$rules = @($acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
$userFull = $false
foreach ($rule in $rules) {
    $sid = $rule.IdentityReference.Value
    if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) {
        throw 'Scratch ACL has a deny entry'
    }
    $nonWrite = [Security.AccessControl.FileSystemRights]::Synchronize -bor [Security.AccessControl.FileSystemRights]::Traverse
    if ($sid -notin $allowed -and
        ($action -ne 'parent' -or ($rule.FileSystemRights -band (-bnot $nonWrite)) -ne 0)) {
        throw 'Scratch ACL contains an unexpected principal or deny entry'
    }
    if ($sid -eq $user.Value -and
        ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl) {
        $userFull = $true
    }
}
if (-not $userFull) { throw 'Application user lacks full scratch access' }
}
"""


@lru_cache(maxsize=1)
def _windows_acl_api():
    """Bind Win32 entry points once; no security decision is cached."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)

    def bind(library, name, arguments, result):
        function = getattr(library, name)
        function.argtypes = arguments
        function.restype = result
        return function

    pointer = ctypes.c_void_p
    dword = wintypes.DWORD
    bind(kernel, "CreateFileW", (wintypes.LPCWSTR, dword, dword, pointer,
                                 dword, dword, pointer), pointer)
    bind(kernel, "CloseHandle", (pointer,), wintypes.BOOL)
    bind(kernel, "GetFileInformationByHandle", (pointer, pointer), wintypes.BOOL)
    bind(kernel, "GetCurrentProcess", (), pointer)
    bind(kernel, "LocalFree", (pointer,), pointer)
    bind(security, "OpenProcessToken", (pointer, dword, ctypes.POINTER(pointer)), wintypes.BOOL)
    bind(security, "GetTokenInformation", (pointer, dword, pointer, dword,
                                            ctypes.POINTER(dword)), wintypes.BOOL)
    bind(security, "ConvertSidToStringSidW", (pointer, ctypes.POINTER(pointer)), wintypes.BOOL)
    bind(security, "IsValidSid", (pointer,), wintypes.BOOL)
    bind(security, "GetLengthSid", (pointer,), dword)
    bind(security, "GetSecurityInfo", (pointer, dword, dword,
                                      ctypes.POINTER(pointer), ctypes.POINTER(pointer),
                                      ctypes.POINTER(pointer), ctypes.POINTER(pointer),
                                      ctypes.POINTER(pointer)), dword)
    bind(security, "GetSecurityDescriptorControl", (pointer, ctypes.POINTER(wintypes.WORD),
                                                     ctypes.POINTER(dword)), wintypes.BOOL)
    bind(security, "GetSecurityDescriptorDacl", (pointer, ctypes.POINTER(wintypes.BOOL),
                                                  ctypes.POINTER(pointer),
                                                  ctypes.POINTER(wintypes.BOOL)), wintypes.BOOL)
    bind(security, "GetAclInformation", (pointer, pointer, dword, dword), wintypes.BOOL)
    bind(security, "IsValidAcl", (pointer,), wintypes.BOOL)
    bind(security, "GetAce", (pointer, dword, ctypes.POINTER(pointer)), wintypes.BOOL)
    return kernel, security


def _win32_error(message: str) -> ETLTechnicalError:
    return ETLTechnicalError("SCRATCH_ACL_UNAVAILABLE", message)


def _win32_sid(sid: int, kernel, security) -> str:
    if not sid or not security.IsValidSid(sid):
        raise _win32_error("Windows security identifier could not be verified")
    string = ctypes.c_void_p()
    if not security.ConvertSidToStringSidW(sid, ctypes.byref(string)) or not string.value:
        raise _win32_error("Windows security identifier could not be read")
    try:
        return ctypes.wstring_at(string.value)
    finally:
        kernel.LocalFree(string)


def _win32_user_sid(kernel, security) -> str:
    class SidAndAttributes(ctypes.Structure):
        _fields_ = (("sid", ctypes.c_void_p), ("attributes", wintypes.DWORD))

    token = ctypes.c_void_p()
    # The previous PowerShell child ran with the process primary token.
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise _win32_error("Windows process identity could not be read")
    try:
        size = wintypes.DWORD()
        security.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        if size.value < ctypes.sizeof(SidAndAttributes) or size.value > 64 * 1024:
            raise _win32_error("Windows process identity has an invalid size")
        buffer = ctypes.create_string_buffer(size.value)
        if not security.GetTokenInformation(token, 1, buffer, size.value, ctypes.byref(size)):
            raise _win32_error("Windows process identity could not be read")
        sid = ctypes.cast(buffer, ctypes.POINTER(SidAndAttributes)).contents.sid
        return _win32_sid(sid, kernel, security)
    finally:
        kernel.CloseHandle(token)


def _verify_acl_handle(target: Path, action: str) -> None:
    """Read the owner and DACL from one non-following NTFS handle."""
    class FileTime(ctypes.Structure):
        _fields_ = (("low", wintypes.DWORD), ("high", wintypes.DWORD))

    class FileInformation(ctypes.Structure):
        _fields_ = (("attributes", wintypes.DWORD), ("created", FileTime),
                    ("accessed", FileTime), ("written", FileTime),
                    ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
                    ("size_low", wintypes.DWORD), ("links", wintypes.DWORD),
                    ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD))

    class AclInformation(ctypes.Structure):
        _fields_ = (("ace_count", wintypes.DWORD), ("bytes_used", wintypes.DWORD),
                    ("bytes_free", wintypes.DWORD))

    try:
        kernel, security = _windows_acl_api()
        user = _win32_user_sid(kernel, security)
        allowed = {user, "S-1-5-18", "S-1-5-32-544"}
        flags = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS | OPEN_REPARSE_POINT
        handle = kernel.CreateFileW(str(target), 0x00020000, 0x7, None, 3, flags, None)
        if handle == ctypes.c_void_p(-1).value or not handle:
            raise _win32_error("Scratch Windows handle could not be opened")
        try:
            info = FileInformation()
            if not kernel.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise _win32_error("Scratch file identity could not be read")
            if info.attributes & 0x400:
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch path contains a reparse point")
            is_directory = bool(info.attributes & 0x10)
            owner = ctypes.c_void_p()
            dacl = ctypes.c_void_p()
            descriptor = ctypes.c_void_p()
            error = security.GetSecurityInfo(handle, 1, 0x5, ctypes.byref(owner), None,
                                             ctypes.byref(dacl), None, ctypes.byref(descriptor))
            if error or not descriptor.value:
                raise _win32_error("Scratch Windows security descriptor could not be read")
            try:
                owner_sid = _win32_sid(owner.value, kernel, security)
                if action == "parent":
                    if owner_sid not in allowed:
                        raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch parent owner is unsafe")
                elif owner_sid != user:
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch owner is unsafe")

                control = wintypes.WORD()
                revision = wintypes.DWORD()
                if not security.GetSecurityDescriptorControl(
                    descriptor, ctypes.byref(control), ctypes.byref(revision)
                ):
                    raise _win32_error("Scratch ACL inheritance could not be read")
                if action != "parent" and is_directory and not (control.value & 0x1000):
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch directory inherits permissions")
                present = wintypes.BOOL()
                defaulted = wintypes.BOOL()
                checked_dacl = ctypes.c_void_p()
                if not security.GetSecurityDescriptorDacl(
                    descriptor, ctypes.byref(present), ctypes.byref(checked_dacl),
                    ctypes.byref(defaulted)
                ):
                    raise _win32_error("Scratch DACL could not be read")
                if not present.value or not checked_dacl.value or checked_dacl.value != dacl.value:
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch DACL is absent or null")
                if not security.IsValidAcl(dacl):
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch DACL is malformed")
                acl_info = AclInformation()
                if not security.GetAclInformation(dacl, ctypes.byref(acl_info),
                                                   ctypes.sizeof(acl_info), 2):
                    raise _win32_error("Scratch DACL entries could not be read")
                user_full = False
                for index in range(acl_info.ace_count):
                    ace = ctypes.c_void_p()
                    if not security.GetAce(dacl, index, ctypes.byref(ace)) or not ace.value:
                        raise _win32_error("Scratch DACL entry could not be read")
                    ace_type = ctypes.c_ubyte.from_address(ace.value).value
                    ace_size = ctypes.c_uint16.from_address(ace.value + 2).value
                    if ace_type != 0 or ace_size < 12:
                        raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch DACL has an unsupported entry")
                    rights = ctypes.c_uint32.from_address(ace.value + 4).value
                    ace_sid = ace.value + 8
                    if not security.IsValidSid(ace_sid) or security.GetLengthSid(ace_sid) > ace_size - 8:
                        raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch DACL has an invalid principal")
                    principal = _win32_sid(ace_sid, kernel, security)
                    if principal not in allowed and (
                        action != "parent" or rights & ~0x00100020
                    ):
                        raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch DACL has an unexpected principal")
                    if principal == user and rights & 0x001F01FF == 0x001F01FF:
                        user_full = True
                if not user_full:
                    raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Application user lacks full scratch access")
                reopened = kernel.CreateFileW(str(target), 0x00020000, 0x7, None, 3,
                                              flags, None)
                if reopened == ctypes.c_void_p(-1).value or not reopened:
                    raise _win32_error("Scratch path identity could not be rechecked")
                try:
                    after = FileInformation()
                    if not kernel.GetFileInformationByHandle(reopened, ctypes.byref(after)):
                        raise _win32_error("Scratch path identity could not be read")
                finally:
                    kernel.CloseHandle(reopened)
                identity = lambda item: (item.volume, item.index_high, item.index_low)
                if identity(info) != identity(after) or after.attributes & 0x400:
                    raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed during ACL check")
            finally:
                kernel.LocalFree(descriptor)
        finally:
            kernel.CloseHandle(handle)
    except ETLTechnicalError:
        raise
    except (AttributeError, OSError, ValueError, ctypes.ArgumentError) as exc:
        raise _win32_error("Windows ACL verification failed") from exc


def _secure_new_directory(target: Path) -> None:
    """PowerShell is retained only for applying a new protected directory DACL."""
    environment = os.environ.copy()
    environment["SCA_SCRATCH_ACL_CHECKS"] = json.dumps(
        [{"path": str(target), "action": "secure"}], separators=(",", ":"),
    )
    windows_root = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    powershell = windows_root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    _safe_component(powershell)
    if not powershell.is_file():
        raise _win32_error("Windows ACL tool is unavailable")
    try:
        result = subprocess.run(
            [str(powershell), "-NoProfile", "-NonInteractive", "-Command", _ACL_SCRIPT],
            env=environment, capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _win32_error("Windows ACL protection failed") from exc
    if result.returncode:
        raise ETLTechnicalError("SCRATCH_ACL_UNSAFE", "Scratch ownership or ACL is unsafe")


def _acl(
    path: Path | tuple[tuple[Path, str], ...], *,
    secure: bool = False, parent: bool = False,
) -> None:
    """Verify every trust boundary in-process; secure only new directories."""
    if os.name != "nt" and sys.platform != "linux":
        raise ETLTechnicalError("SCRATCH_ACL_UNAVAILABLE", "Scratch security is unavailable on this platform")
    if isinstance(path, Path):
        checks = ((path, "secure" if secure else ("parent" if parent else "verify")),)
    else:
        if secure or parent:
            raise ValueError("Batch ACL checks supply their own actions")
        checks = path
    if not checks or any(action not in {"verify", "parent", "secure"} for _, action in checks):
        raise ETLTechnicalError("SCRATCH_ACL_UNAVAILABLE", "Scratch ACL checks are invalid")
    for target, _ in checks:
        _safe_component(target)
    for target, action in checks:
        if sys.platform == "linux":
            _linux_acl(target, "verify" if action == "secure" else action)
        else:
            if action == "secure":
                _secure_new_directory(target)
            _verify_acl_handle(target, "verify" if action == "secure" else action)


def _prepare_root(root: Path) -> Path:
    """Create only new private directories; never adjust an existing ACL."""
    if os.name != "nt" and sys.platform != "linux":
        raise ETLTechnicalError("SCRATCH_ACL_UNAVAILABLE", "Scratch security is unavailable on this platform")
    root = Path(root)
    _safe_component(root)
    _verify_ntfs(root)
    if not root.parent.is_dir():
        raise ETLTechnicalError("SCRATCH_PARENT_INVALID", "Scratch parent must already exist")
    _acl(root.parent, parent=True)
    folders = (root,)
    for folder in folders:
        _safe_component(folder)
        try:
            folder.mkdir(mode=0o700 if sys.platform == "linux" else 0o777)
        except FileExistsError:
            if not folder.is_dir():
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch path is not a directory")
            _acl(folder)
        except OSError as exc:
            raise ETLTechnicalError("SCRATCH_CREATE_FAILED", "Scratch directory could not be created") from exc
        else:
            _acl(folder, secure=True)
        _safe_component(folder)
        _acl(folder)
    _require_free(root, _MIN_FREE_BYTES)
    return root


def _quoted(column: str) -> str:
    return '"' + column.replace('"', '""') + '"'


def _sql_type(column: str) -> str:
    if column in INTEGER_COLUMNS or column in BOOLEAN_COLUMNS:
        return "INTEGER"
    if column in NUMERIC_COLUMNS:
        return "REAL"
    return "TEXT"


_RAW_COLUMNS_SQL = ", ".join(f"{_quoted(column)} TEXT NOT NULL" for column in CANONICAL_COLUMNS)
_TYPED_COLUMNS_SQL = ", ".join(f"{_quoted(column)} {_sql_type(column)}" for column in CANONICAL_COLUMNS)
_COLUMN_NAMES = ", ".join(_quoted(column) for column in CANONICAL_COLUMNS)
_INSERT_NAMES = "source_row_number, " + _COLUMN_NAMES
_PLACEHOLDERS = ", ".join("?" for _ in range(len(CANONICAL_COLUMNS) + 1))
_DQ_LOOKUP_COLUMNS = (
    "order_line_id", "production_order_id", "shipment_id", "customer_id",
    "carrier_id", "supplier_id", "plant_id", "warehouse_id",
    "product_id", "vehicle_id", "order_id",
)


def _typed_scalar(column: str, value: object) -> object:
    if value is None or value is pd.NA or value is pd.NaT or bool(pd.isna(value)):
        return None
    if column in INTEGER_COLUMNS:
        return int(value)
    if column in NUMERIC_COLUMNS:
        return float(value)
    if column in BOOLEAN_COLUMNS:
        return int(bool(value))
    if column in DATE_COLUMNS:
        return pd.Timestamp(value).date().isoformat()
    if column in TIMESTAMP_COLUMNS:
        return pd.Timestamp(value).isoformat(timespec="microseconds")
    return str(value)


def _workspace_entries(path: Path) -> tuple[Path, ...]:
    """Reject foreign entries before any SQLite access or batched ACL check."""
    allowed = {path.name, *(path.name + suffix for suffix in _SIDECARS)}
    found_database = False
    entries: list[Path] = []
    try:
        for entry in path.parent.iterdir():
            if entry.name not in allowed:
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Unexpected scratch directory entry")
            _safe_component(entry)
            if not entry.is_file():
                raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch entry is not a regular file")
            entries.append(entry)
            found_database |= entry == path
    except OSError as exc:
        raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch directory cannot be inspected") from exc
    if not found_database:
        raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch database is missing")
    return tuple(sorted(entries, key=lambda entry: entry.name))


def _verify_workspace_files(path: Path) -> None:
    """Check every run-directory entry before SQLite can inspect its sidecars."""
    _acl(tuple((entry, "verify") for entry in _workspace_entries(path)))


def _security_snapshot(path: Path) -> tuple[tuple[str, int, int], ...]:
    targets = (path.parent.parent.parent, path.parent.parent, path.parent, *_workspace_entries(path))
    snapshot: list[tuple[str, int, int]] = []
    try:
        for target in targets:
            identity = target.stat()
            snapshot.append((str(target), identity.st_dev, identity.st_ino))
    except OSError as exc:
        raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch path identity is unavailable") from exc
    return tuple(snapshot)


def _verify_security_tree(path: Path) -> tuple[int, int]:
    """Verify the whole path and entries in one process, rejecting substitutions."""
    _safe_component(path)
    _verify_ntfs(path)
    before = _security_snapshot(path)
    _acl(tuple(
        (Path(name), "parent" if index == 0 else "verify")
        for index, (name, _, _) in enumerate(before)
    ))
    if _security_snapshot(path) != before:
        raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch path changed during verification")
    return next((device, inode) for name, device, inode in before if name == str(path))


def _linux_discard_verified(path: Path, identity: tuple[int, int]) -> None:
    """Remove checked entries relative to verified directory descriptors."""
    _acl(path.parent.parent)
    _acl(path.parent)
    flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW
    root_fd = os.open(path.parent.parent, flags | os.O_DIRECTORY)
    run_fd = -1
    try:
        run_fd = os.open(path.parent.name, flags | os.O_DIRECTORY, dir_fd=root_fd)
        run_info = os.fstat(run_fd)
        actual_run = path.parent.lstat()
        if (run_info.st_dev, run_info.st_ino) != (actual_run.st_dev, actual_run.st_ino):
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch directory changed during cleanup")
        for entry in _workspace_entries(path):
            _acl(entry)
            entry_fd = os.open(entry.name, flags | os.O_NONBLOCK, dir_fd=run_fd)
            try:
                opened = os.fstat(entry_fd)
                current = os.stat(entry.name, dir_fd=run_fd, follow_symlinks=False)
                entry_identity = (opened.st_dev, opened.st_ino)
                if entry_identity != (current.st_dev, current.st_ino):
                    raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch entry changed during cleanup")
                if entry == path and entry_identity != identity:
                    raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed during cleanup")
                os.unlink(entry.name, dir_fd=run_fd)
            finally:
                os.close(entry_fd)
        current_run = os.stat(path.parent.name, dir_fd=root_fd, follow_symlinks=False)
        if (run_info.st_dev, run_info.st_ino) != (current_run.st_dev, current_run.st_ino):
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch directory changed during cleanup")
        os.rmdir(path.parent.name, dir_fd=root_fd)
    except OSError as exc:
        raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch cleanup could not be verified") from exc
    finally:
        if run_fd >= 0:
            os.close(run_fd)
        os.close(root_fd)


class ScratchWorkspace:
    """One disposable SQLite workspace with chunk-atomic writes and bounded reads."""

    def __init__(self, path: Path, connection: sqlite3.Connection, chunk_rows: int) -> None:
        self.path = path
        self._connection = connection
        self.chunk_rows = chunk_rows
        self._closed = False
        identity = path.stat()
        self._file_identity = (identity.st_dev, identity.st_ino)

    @classmethod
    def create(
        cls,
        *,
        root: Path,
        run_id: UUID,
        archive_identity: str,
        archive_sha256: str,
        archive_size_bytes: int,
        chunk_rows: int = DEFAULT_CHUNK_ROWS,
    ) -> "ScratchWorkspace":
        if isinstance(chunk_rows, bool) or not isinstance(chunk_rows, int) or chunk_rows <= 0:
            raise ValueError("chunk_rows must be a positive integer")
        if not archive_identity or len(archive_sha256) != 64 or archive_size_bytes < 0:
            raise ValueError("Archive identity, checksum, and size are required")
        root = _prepare_root(root)
        _require_free(root, max(_MIN_FREE_BYTES, archive_size_bytes * 4))
        run_dir = root / f"{run_id}-{uuid4().hex}"
        try:
            run_dir.mkdir(mode=0o700 if sys.platform == "linux" else 0o777)
            _acl(run_dir, secure=True)
            _acl(run_dir)
            path = run_dir / "workspace.sqlite3"
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            try:
                created = os.fstat(descriptor)
                created_identity = (created.st_dev, created.st_ino)
            finally:
                os.close(descriptor)
            _acl(path)
            _verify_workspace_files(path)
            connection = sqlite3.connect(path, isolation_level=None, timeout=5)
            if sys.platform == "linux" and _verify_security_tree(path) != created_identity:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed before SQLite access")
            connection.execute("PRAGMA journal_mode=DELETE")
            connection.execute("PRAGMA cache_size=-2048")
            connection.execute("PRAGMA mmap_size=0")
            connection.execute("PRAGMA temp_store=FILE")
            if connection.execute("PRAGMA temp_store").fetchone()[0] != 1:
                raise ETLTechnicalError("SCRATCH_TEMP_UNSAFE", "SQLite file-backed temp store is unavailable")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.executescript(
                "CREATE TABLE workspace_meta ("
                "schema_version INTEGER NOT NULL, run_id TEXT NOT NULL, "
                "archive_identity TEXT NOT NULL, archive_sha256 TEXT NOT NULL, "
                "archive_size_bytes INTEGER NOT NULL, state TEXT NOT NULL, "
                "row_count INTEGER NOT NULL);"
                f"CREATE TABLE raw_rows (source_row_number INTEGER PRIMARY KEY, {_RAW_COLUMNS_SQL});"
                f"CREATE TABLE typed_rows (source_row_number INTEGER PRIMARY KEY "
                f"REFERENCES raw_rows(source_row_number), {_TYPED_COLUMNS_SQL});"
                "CREATE TABLE mask_chunks (first_source_row INTEGER NOT NULL "
                "REFERENCES raw_rows(source_row_number), last_source_row INTEGER NOT NULL, "
                "column_name TEXT NOT NULL, dtype TEXT NOT NULL "
                "CHECK (dtype IN ('bool', 'boolean')), "
                "PRIMARY KEY (first_source_row, column_name));"
                "CREATE TABLE invalid_types (source_row_number INTEGER NOT NULL "
                "REFERENCES raw_rows(source_row_number), column_name TEXT NOT NULL, "
                "flag_value INTEGER CHECK (flag_value = 1 OR flag_value IS NULL), "
                "PRIMARY KEY (source_row_number, column_name));"
                "CREATE TABLE dq_meta (state TEXT NOT NULL, source_rows INTEGER, "
                "accepted_rows INTEGER, quarantined_rows INTEGER, duplicate_rows INTEGER, "
                "raw_exact_duplicates INTEGER, warning_count INTEGER, error_count INTEGER, "
                "correction_count INTEGER, outlier_count INTEGER, batch_status TEXT);"
                "CREATE TABLE dq_mask_order (ordinal INTEGER PRIMARY KEY, "
                "column_name TEXT NOT NULL UNIQUE);"
                "CREATE TABLE checkpoint_evidence (sequence_id INTEGER PRIMARY KEY, "
                "record_kind TEXT NOT NULL CHECK (record_kind IN ('event', 'quarantine')), "
                "canonical_bytes BLOB NOT NULL);"
                "CREATE INDEX checkpoint_evidence_order ON checkpoint_evidence "
                "(record_kind, canonical_bytes, sequence_id);"
                "CREATE TABLE dq_state (source_row_number INTEGER PRIMARY KEY "
                "REFERENCES raw_rows(source_row_number), disposition TEXT NOT NULL "
                "DEFAULT 'ACTIVE', reason_code TEXT, reason_message TEXT);"
                f"CREATE TABLE dq_work (source_row_number INTEGER PRIMARY KEY "
                f"REFERENCES raw_rows(source_row_number), {_TYPED_COLUMNS_SQL});"
                "CREATE TABLE dq_raw_representatives (fingerprint TEXT NOT NULL, "
                "source_row_number INTEGER NOT NULL PRIMARY KEY "
                "REFERENCES raw_rows(source_row_number));"
                "CREATE INDEX dq_raw_fingerprint ON dq_raw_representatives "
                "(fingerprint, source_row_number);"
                "CREATE TABLE dq_typed_representatives (fingerprint TEXT NOT NULL, "
                "source_row_number INTEGER NOT NULL PRIMARY KEY "
                "REFERENCES raw_rows(source_row_number));"
                "CREATE INDEX dq_typed_fingerprint ON dq_typed_representatives "
                "(fingerprint, source_row_number);"
                "CREATE TABLE dq_events (event_id INTEGER PRIMARY KEY, phase INTEGER NOT NULL, "
                "rule INTEGER NOT NULL, source_row_number INTEGER, rule_code TEXT NOT NULL, "
                "severity TEXT NOT NULL, payload TEXT NOT NULL);"
                "CREATE INDEX dq_event_order ON dq_events "
                "(phase, rule, source_row_number, event_id);"
                "CREATE TABLE dq_peers (rule INTEGER NOT NULL, group_a TEXT NOT NULL, "
                "group_b TEXT NOT NULL, value REAL NOT NULL, "
                "source_row_number INTEGER NOT NULL);"
                "CREATE INDEX dq_peer_order ON dq_peers "
                "(rule, group_a, group_b, value, source_row_number);"
                "CREATE TABLE dq_peer_counts (rule INTEGER NOT NULL, group_a TEXT NOT NULL, "
                "group_b TEXT NOT NULL, peer_count INTEGER NOT NULL, "
                "PRIMARY KEY (rule, group_a, group_b));"
            )
            for column in _DQ_LOOKUP_COLUMNS:
                connection.execute(
                    f"CREATE INDEX dq_work_{column} ON dq_work "
                    f"({_quoted(column)}, source_row_number)"
                )
            connection.execute(
                "INSERT INTO workspace_meta VALUES (?, ?, ?, ?, ?, 'INCOMPLETE', 0)",
                (_SCHEMA_VERSION, str(run_id), archive_identity, archive_sha256.lower(), archive_size_bytes),
            )
            connection.execute("INSERT INTO dq_meta (state) VALUES ('EMPTY')")
            workspace = cls(path, connection, chunk_rows)
            workspace._verify_files()
            return workspace
        except (OSError, sqlite3.Error, ETLTechnicalError) as exc:
            if "connection" in locals():
                connection.close()
            # An unverified or partially created file is left for guarded review.
            raise ETLTechnicalError("SCRATCH_CREATE_FAILED", "Secure scratch creation failed") from exc

    @classmethod
    def open_existing(
        cls,
        path: Path,
        *,
        root: Path,
        run_id: UUID,
        archive_identity: str,
        archive_sha256: str,
        archive_size_bytes: int,
        chunk_rows: int = DEFAULT_CHUNK_ROWS,
    ) -> "ScratchWorkspace":
        if isinstance(chunk_rows, bool) or not isinstance(chunk_rows, int) or chunk_rows <= 0:
            raise ValueError("chunk_rows must be a positive integer")
        root = Path(root)
        path = Path(path)
        _safe_component(root)
        _safe_component(path)
        _verify_ntfs(root)
        if path.name != "workspace.sqlite3" or path.parent.parent != root or not path.is_file():
            raise ETLTechnicalError("SCRATCH_PATH_INVALID", "Scratch file is outside its run directory")
        if not path.parent.name.startswith(f"{run_id}-"):
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch run identity differs")
        verified_identity = _verify_security_tree(path)
        try:
            connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, isolation_level=None)
            connection.execute("PRAGMA cache_size=-2048")
            connection.execute("PRAGMA mmap_size=0")
            connection.execute("PRAGMA temp_store=FILE")
            if connection.execute("PRAGMA temp_store").fetchone()[0] != 1:
                raise ETLTechnicalError("SCRATCH_TEMP_UNSAFE", "SQLite file-backed temp store is unavailable")
            connection.execute("PRAGMA foreign_keys=ON")
            workspace = cls(path, connection, chunk_rows)
            if workspace._file_identity != verified_identity:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed before reopening")
            if connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
                raise ETLTechnicalError("SCRATCH_JOURNAL_UNSAFE", "Scratch journal mode changed")
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("Scratch integrity check failed")
            metadata = connection.execute(
                "SELECT schema_version, run_id, archive_identity, archive_sha256, "
                "archive_size_bytes, state, row_count FROM workspace_meta"
            ).fetchall()
            expected = (
                _SCHEMA_VERSION, str(run_id), archive_identity,
                archive_sha256.lower(), archive_size_bytes,
            )
            if len(metadata) != 1 or tuple(metadata[0][:5]) != expected:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch metadata differs")
            if metadata[0][5] not in {"INCOMPLETE", "COMPLETE"}:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch state is invalid")
            if metadata[0][6] != connection.execute("SELECT COUNT(*) FROM raw_rows").fetchone()[0]:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch row count differs")
            if metadata[0][6] != connection.execute("SELECT COUNT(*) FROM typed_rows").fetchone()[0]:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Typed row count differs")
            if metadata[0][6] != connection.execute("SELECT COUNT(*) FROM dq_work").fetchone()[0]:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "DQ work row count differs")
            if metadata[0][6] != connection.execute("SELECT COUNT(*) FROM dq_state").fetchone()[0]:
                raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "DQ disposition row count differs")
            if metadata[0][5] == "COMPLETE":
                from supply_chain_analytics.etl.batch_checkpoint import validate_mask_order
                try:
                    validate_mask_order(workspace.mask_order())
                except ValueError as exc:
                    raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch mask order is invalid") from exc
            workspace._verify_files()
            return workspace
        except (sqlite3.Error, ETLTechnicalError) as exc:
            if "connection" in locals():
                connection.close()
            raise ETLTechnicalError("SCRATCH_OPEN_FAILED", "Scratch cannot be verified safely") from exc

    def append_chunk(self, raw: pd.DataFrame, normalized: CoercionResult) -> None:
        """Commit one contiguous, at-most-configured source chunk atomically."""
        typed = normalized.dataframe
        if self._closed or not 0 < len(raw) <= self.chunk_rows:
            raise ValueError("Workspace is closed or chunk size is invalid")
        if tuple(raw.columns) != CANONICAL_COLUMNS or tuple(typed.columns) != CANONICAL_COLUMNS:
            raise ValueError("Chunk columns differ from the canonical schema")
        if raw.index.name != "source_row_number" or not raw.index.equals(typed.index):
            raise ValueError("Raw and typed source-row identities differ")
        self._verify_files()
        start = self.row_count + 2
        if raw.index.tolist() != list(range(start, start + len(raw))):
            raise ValueError("Chunk source rows are not contiguous")
        if any(
            mask.index.name != "source_row_number" or not mask.index.equals(raw.index)
            for mask in normalized.invalid_type_masks.values()
        ):
            raise ValueError("Invalid-type masks have different source rows")
        if set(normalized.invalid_type_masks) != _MASK_COLUMNS:
            raise ValueError("Invalid-type masks do not match the typed schema")
        mask_dtypes = {column: str(mask.dtype) for column, mask in normalized.invalid_type_masks.items()}
        if any(
            mask.name != column or mask_dtypes[column] not in {"bool", "boolean"}
            for column, mask in normalized.invalid_type_masks.items()
        ):
            raise ValueError("Invalid-type masks have unsupported names or dtypes")
        _require_free(self.path.parent, _MIN_FREE_BYTES)

        def raw_values() -> Iterator[tuple[object, ...]]:
            for source_row, values in raw.iterrows():
                row = tuple(values)
                if any(not isinstance(value, str) for value in row):
                    raise ValueError("Raw CSV values must be strings")
                yield (int(source_row), *row)

        def typed_values() -> Iterator[tuple[object, ...]]:
            for source_row, values in typed.iterrows():
                yield (int(source_row), *(
                    _typed_scalar(column, value)
                    for column, value in zip(CANONICAL_COLUMNS, values, strict=True)
                ))

        def invalid_values() -> Iterator[tuple[int, str, int | None]]:
            for column in CANONICAL_COLUMNS:
                mask = normalized.invalid_type_masks.get(column)
                if mask is not None:
                    for source_row, flag in mask.items():
                        if pd.isna(flag):
                            yield int(source_row), column, None
                        elif bool(flag):
                            yield int(source_row), column, 1

        try:
            self._connection.execute("BEGIN IMMEDIATE")
            if self.state != "INCOMPLETE":
                raise ValueError("Completed scratch cannot be appended")
            mask_order = tuple(normalized.invalid_type_masks)
            saved_order = tuple(
                row[0] for row in self._connection.execute(
                    "SELECT column_name FROM dq_mask_order ORDER BY ordinal"
                )
            )
            if saved_order and saved_order != mask_order:
                raise ValueError("Invalid-mask column order changed between chunks")
            if not saved_order:
                self._connection.executemany(
                    "INSERT INTO dq_mask_order VALUES (?, ?)",
                    ((ordinal, column) for ordinal, column in enumerate(mask_order)),
                )
            self._connection.executemany(
                f"INSERT INTO raw_rows ({_INSERT_NAMES}) VALUES ({_PLACEHOLDERS})", raw_values()
            )
            self._connection.executemany(
                f"INSERT INTO typed_rows ({_INSERT_NAMES}) VALUES ({_PLACEHOLDERS})", typed_values()
            )
            self._connection.executemany(
                f"INSERT INTO dq_work ({_INSERT_NAMES}) VALUES ({_PLACEHOLDERS})", typed_values()
            )
            self._connection.executemany(
                "INSERT INTO dq_state (source_row_number) VALUES (?)",
                ((int(row),) for row in raw.index),
            )
            self._connection.executemany(
                "INSERT INTO mask_chunks VALUES (?, ?, ?, ?)",
                ((start, start + len(raw) - 1, column, mask_dtypes[column])
                 for column in sorted(_MASK_COLUMNS)),
            )
            self._connection.executemany(
                "INSERT INTO invalid_types VALUES (?, ?, ?)", invalid_values()
            )
            self._connection.execute(
                "UPDATE workspace_meta SET row_count = row_count + ?", (len(raw),)
            )
            self._connection.commit()
        except sqlite3.Error as exc:
            try:
                self._connection.rollback()
            except sqlite3.Error:
                pass
            raise ETLTechnicalError("SCRATCH_WRITE_FAILED", "Scratch chunk could not be committed") from exc
        except Exception:
            self._connection.rollback()
            raise
        self._verify_files()

    @property
    def state(self) -> str:
        self._verify_files()
        return self._connection.execute("SELECT state FROM workspace_meta").fetchone()[0]

    @property
    def row_count(self) -> int:
        self._verify_files()
        return int(self._connection.execute("SELECT row_count FROM workspace_meta").fetchone()[0])

    def set_mask_order(self, order: tuple[str, ...]) -> None:
        """Pin the complete run order, including an empty structural rejection."""
        from supply_chain_analytics.etl.batch_checkpoint import validate_mask_order

        order = validate_mask_order(order)
        if self._closed or self.state != "INCOMPLETE":
            raise ValueError("Mask order requires an incomplete workspace")
        _require_free(self.path.parent, _MIN_FREE_BYTES)
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            saved = self.mask_order()
            if saved and saved != order:
                raise ValueError("Invalid-mask order conflicts with saved metadata")
            if not saved:
                self._connection.executemany(
                    "INSERT INTO dq_mask_order VALUES (?, ?)",
                    ((ordinal, column) for ordinal, column in enumerate(order)),
                )
            self._connection.commit()
        except Exception:
            self._connection.rollback()
            raise
        self._verify_files()

    def mask_order(self) -> tuple[str, ...]:
        self._verify_files()
        return tuple(row[0] for row in self._connection.execute(
            "SELECT column_name FROM dq_mask_order ORDER BY ordinal"
        ))

    def finish(self, *, allow_empty: bool = False) -> None:
        if self._closed:
            raise ValueError("An empty or closed workspace cannot be completed")
        self._verify_files()
        if self.row_count == 0 and not allow_empty:
            raise ValueError("An empty or closed workspace cannot be completed")
        from supply_chain_analytics.etl.batch_checkpoint import validate_mask_order
        validate_mask_order(self.mask_order())
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            if self.state != "INCOMPLETE":
                raise ValueError("Workspace is already complete")
            self._connection.execute("UPDATE workspace_meta SET state = 'COMPLETE'")
            self._connection.commit()
        except sqlite3.Error as exc:
            try:
                self._connection.rollback()
            except sqlite3.Error:
                pass
            raise ETLTechnicalError("SCRATCH_WRITE_FAILED", "Scratch completion could not be committed") from exc
        except Exception:
            self._connection.rollback()
            raise
        self._verify_files()

    def _iter_source_rows(self, *, read_rows: int | None = None) -> Iterator[tuple[list[int], dict[str, str]]]:
        """Read bounded source identities, retaining per-chunk file and layout checks."""
        limit = self.chunk_rows if read_rows is None else read_rows
        if self._closed or isinstance(limit, bool) or not isinstance(limit, int) or not 0 < limit <= self.chunk_rows:
            raise ValueError("read_rows must be positive and at most chunk_rows")
        last = 1
        while True:
            # The first loop check is the same entry boundary as the removed
            # pre-loop check; later iterations still verify every chunk.
            self._verify_files()
            next_source_row = last + 1
            mask_layout = self._connection.execute(
                "SELECT first_source_row, last_source_row, column_name, dtype "
                "FROM mask_chunks WHERE first_source_row <= ? AND last_source_row >= ? "
                "ORDER BY column_name",
                (next_source_row, next_source_row),
            ).fetchall()
            if not mask_layout:
                remaining = self._connection.execute(
                    "SELECT 1 FROM raw_rows WHERE source_row_number > ? LIMIT 1", (last,)
                ).fetchone()
                if remaining:
                    raise ETLTechnicalError("SCRATCH_CORRUPT", "Source rows lack mask metadata")
                return
            first_source_row, last_source_row = mask_layout[0][:2]
            mask_dtypes = {column: dtype for _, _, column, dtype in mask_layout}
            if (
                len(mask_layout) != len(_MASK_COLUMNS)
                or set(mask_dtypes) != _MASK_COLUMNS
                or any(
                    first != first_source_row or end != last_source_row
                    or dtype not in {"bool", "boolean"}
                    for first, end, _, dtype in mask_layout
                )
            ):
                raise ETLTechnicalError("SCRATCH_CORRUPT", "Mask metadata is inconsistent")
            source_rows = self._connection.execute(
                "SELECT source_row_number FROM raw_rows "
                "WHERE source_row_number > ? ORDER BY source_row_number LIMIT ?",
                (last, min(limit, last_source_row - last)),
            ).fetchall()
            if not source_rows:
                raise ETLTechnicalError("SCRATCH_CORRUPT", "Mask metadata has no source rows")
            indexes = [row[0] for row in source_rows]
            if indexes != list(range(next_source_row, next_source_row + len(indexes))):
                raise ETLTechnicalError("SCRATCH_CORRUPT", "Source-row identities are not contiguous")
            last = indexes[-1]
            yield indexes, mask_dtypes

    def iter_work_chunks(self, *, columns: tuple[str, ...] = CANONICAL_COLUMNS) -> Iterator[pd.DataFrame]:
        """Read working values without reconstructing unused raw/typed/mask frames.

        Source identities and mask layout still use the original bounded traversal;
        work_chunk independently verifies files and exact source-row membership.
        """
        for indexes, _ in self._iter_source_rows():
            yield self.work_chunk(pd.Index(indexes, name="source_row_number"), columns=columns)

    def iter_chunks(self, *, read_rows: int | None = None) -> Iterator[tuple[pd.DataFrame, CoercionResult]]:
        """Reconstruct raw, typed and invalid-mask chunks without an unbounded fetch."""
        for indexes, mask_dtypes in self._iter_source_rows(read_rows=read_rows):
            last = indexes[-1]
            limit = len(indexes)
            raw_rows = self._connection.execute(
                f"SELECT source_row_number, {_COLUMN_NAMES} FROM raw_rows "
                "WHERE source_row_number BETWEEN ? AND ? ORDER BY source_row_number LIMIT ?",
                (indexes[0], last, limit),
            ).fetchall()
            if [row[0] for row in raw_rows] != indexes:
                raise ETLTechnicalError("SCRATCH_CORRUPT", "Raw source rows changed")
            raw = pd.DataFrame(
                [row[1:] for row in raw_rows], columns=CANONICAL_COLUMNS,
                index=pd.Index(indexes, name="source_row_number"),
            ).astype("string")
            typed_rows = self._connection.execute(
                f"SELECT source_row_number, {_COLUMN_NAMES} FROM typed_rows "
                "WHERE source_row_number >= ? AND source_row_number <= ? "
                "ORDER BY source_row_number LIMIT ?",
                (indexes[0], last, limit),
            ).fetchall()
            if [row[0] for row in typed_rows] != indexes:
                raise ETLTechnicalError("SCRATCH_CORRUPT", "Typed source rows differ from raw rows")
            typed = pd.DataFrame(
                [row[1:] for row in typed_rows], columns=CANONICAL_COLUMNS,
                index=pd.Index(indexes, name="source_row_number"),
            )
            for column in CANONICAL_COLUMNS:
                if column in INTEGER_COLUMNS:
                    typed[column] = typed[column].astype("Int64")
                elif column in NUMERIC_COLUMNS:
                    typed[column] = typed[column].astype("Float64")
                elif column in BOOLEAN_COLUMNS:
                    typed[column] = typed[column].astype("boolean")
                elif column in DATE_COLUMNS or column in TIMESTAMP_COLUMNS:
                    typed[column] = pd.to_datetime(typed[column], errors="raise")
                else:
                    typed[column] = typed[column].astype("string")
            flags = self._connection.execute(
                "SELECT source_row_number, column_name, flag_value FROM invalid_types "
                "WHERE source_row_number >= ? AND source_row_number <= ? "
                "ORDER BY source_row_number, column_name",
                (indexes[0], last),
            ).fetchall()
            mask_order = tuple(
                row[0] for row in self._connection.execute(
                    "SELECT column_name FROM dq_mask_order ORDER BY ordinal"
                )
            )
            if len(mask_order) != len(_MASK_COLUMNS) or set(mask_order) != _MASK_COLUMNS:
                raise ETLTechnicalError("SCRATCH_CORRUPT", "Invalid-mask order is incomplete")
            masks = {
                column: pd.Series(False, index=raw.index, dtype=mask_dtypes[column], name=column)
                for column in mask_order
            }
            for source_row, column, flag in flags:
                if column not in masks or source_row not in raw.index:
                    raise ETLTechnicalError("SCRATCH_CORRUPT", "Invalid-type flag is inconsistent")
                if flag is None and mask_dtypes[column] == "bool":
                    raise ETLTechnicalError("SCRATCH_CORRUPT", "Nonnullable mask contains null")
                if flag not in (None, 1):
                    raise ETLTechnicalError("SCRATCH_CORRUPT", "Invalid-type flag has an invalid value")
                masks[column].at[source_row] = pd.NA if flag is None else True
            yield raw, CoercionResult(typed, masks)

    def work_chunk(self, source_rows: pd.Index, *, columns: tuple[str, ...] = CANONICAL_COLUMNS) -> pd.DataFrame:
        """Read at most one source chunk of mutable DQ values with legacy dtypes."""
        if self._closed or not 0 < len(source_rows) <= self.chunk_rows:
            raise ValueError("DQ work read exceeds the source chunk bound")
        indexes = [int(row) for row in source_rows]
        if indexes != list(range(indexes[0], indexes[0] + len(indexes))):
            raise ValueError("DQ work source rows must be contiguous")
        if not columns or len(set(columns)) != len(columns) or any(column not in CANONICAL_COLUMNS for column in columns):
            raise ValueError("DQ work columns must be unique canonical columns")
        self._verify_files()
        rows = self._connection.execute(
            f"SELECT source_row_number, {', '.join(_quoted(column) for column in columns)} FROM dq_work "
            "WHERE source_row_number BETWEEN ? AND ? "
            "ORDER BY source_row_number LIMIT ?",
            (indexes[0], indexes[-1], len(indexes)),
        ).fetchall()
        if [row[0] for row in rows] != indexes:
            raise ETLTechnicalError("SCRATCH_CORRUPT", "DQ work rows differ from source rows")
        frame = pd.DataFrame(
            [row[1:] for row in rows], columns=columns,
            index=pd.Index(indexes, name="source_row_number"),
        )
        for column in columns:
            if column in INTEGER_COLUMNS:
                frame[column] = frame[column].astype("Int64")
            elif column in NUMERIC_COLUMNS:
                frame[column] = frame[column].astype("Float64")
            elif column in BOOLEAN_COLUMNS:
                frame[column] = frame[column].astype("boolean")
            elif column in DATE_COLUMNS or column in TIMESTAMP_COLUMNS:
                frame[column] = pd.to_datetime(frame[column], errors="raise")
            else:
                frame[column] = frame[column].astype("string")
        return frame

    @contextmanager
    def dq_session(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Expose the verified run-owned connection to the inactive DQ stage."""
        if self._closed or self.state != "COMPLETE":
            raise ETLTechnicalError("SCRATCH_STATE_INVALID", "DQ requires complete scratch input")
        self._verify_files()
        if self._connection.execute("PRAGMA temp_store").fetchone()[0] != 1:
            raise ETLTechnicalError("SCRATCH_TEMP_UNSAFE", "SQLite file-backed temp store changed")
        if self._connection.execute("PRAGMA journal_mode").fetchone()[0].lower() != "delete":
            raise ETLTechnicalError("SCRATCH_JOURNAL_UNSAFE", "Scratch journal mode changed")
        if write:
            _require_free(self.path.parent, _MIN_FREE_BYTES)
            self._connection.execute("BEGIN IMMEDIATE")
        try:
            yield self._connection
            if write:
                self._connection.commit()
        except Exception:
            if write:
                self._connection.rollback()
            raise
        finally:
            self._verify_files()

    def stage_checkpoint_bytes(self, kind: str, rows: Iterator[bytes]) -> int:
        """Append canonical records in small transactions; never sort in RAM."""
        from supply_chain_analytics.etl.batch_checkpoint import MAX_CANONICAL_RECORD_BYTES

        if kind not in {"event", "quarantine"}:
            raise ValueError("Unknown checkpoint evidence kind")
        count = 0
        page: list[tuple[str, bytes]] = []
        size = 0

        def flush() -> None:
            nonlocal count, size
            if not page:
                return
            with self.dq_session(write=True) as db:
                db.executemany(
                    "INSERT INTO checkpoint_evidence (record_kind, canonical_bytes) VALUES (?, ?)",
                    page,
                )
            count += len(page)
            page.clear()
            size = 0

        with self.dq_session() as db:
            existing = db.execute(
                "SELECT 1 FROM checkpoint_evidence WHERE record_kind = ? LIMIT 1", (kind,)
            ).fetchone()
        if existing:
            raise ETLTechnicalError("CHECKPOINT_EVIDENCE_CONFLICT", "Canonical evidence was already staged")
        for row in rows:
            if not isinstance(row, bytes):
                raise TypeError("Canonical evidence must be bytes")
            if len(row) > MAX_CANONICAL_RECORD_BYTES:
                raise ETLTechnicalError(
                    "CHECKPOINT_RECORD_TOO_LARGE",
                    "V2 checkpoint record exceeds the safe serialization limit",
                )
            if page and (len(page) == 256 or size + len(row) > 1024 * 1024):
                flush()
            page.append((kind, row))
            size += len(row)
            if size >= 1024 * 1024:
                flush()
        flush()
        return count

    def iter_checkpoint_bytes(self, kind: str) -> Iterator[bytes]:
        """The covering BLOB index gives Python-compatible lexicographic order."""
        if kind not in {"event", "quarantine"}:
            raise ValueError("Unknown checkpoint evidence kind")
        with self.dq_session() as db:
            cursor = db.execute(
                "SELECT canonical_bytes FROM checkpoint_evidence INDEXED BY checkpoint_evidence_order "
                "WHERE record_kind = ? ORDER BY record_kind, canonical_bytes, sequence_id",
                (kind,),
            )
            # One canonical payload at a time: a 256-record page could otherwise
            # retain up to 1 GiB at the 4-MiB per-record safety limit.
            for (value,) in cursor:
                yield bytes(value)

    def _verify_files(self) -> None:
        if _verify_security_tree(self.path) != self._file_identity:
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed")

    def close(self) -> None:
        if not self._closed:
            self._verify_files()
            self._connection.close()
            self._closed = True

    def discard_owned(self, *, require_incomplete: bool = False) -> None:
        """Remove only this verified workspace and its exact SQLite sidecars."""
        if self._closed:
            raise ValueError("Closed scratch must be reopened and verified before cleanup")
        self._verify_files()
        if require_incomplete and self.state != "INCOMPLETE":
            raise ETLTechnicalError("SCRATCH_STATE_INVALID", "Completed scratch cannot be discarded as incomplete")
        self._verify_files()
        identity = self.path.stat()
        if (identity.st_dev, identity.st_ino) != self._file_identity:
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed before cleanup")
        self.close()
        _verify_workspace_files(self.path)
        if sys.platform == "linux":
            _linux_discard_verified(self.path, self._file_identity)
            return
        for suffix in _SIDECARS:
            sidecar = Path(str(self.path) + suffix)
            if sidecar.exists():
                _safe_component(sidecar)
                _acl(sidecar)
                sidecar.unlink()
        identity = self.path.stat()
        if (identity.st_dev, identity.st_ino) != self._file_identity:
            raise ETLTechnicalError("SCRATCH_IDENTITY_MISMATCH", "Scratch file changed during cleanup")
        self.path.unlink()
        self.path.parent.rmdir()

    def __enter__(self) -> "ScratchWorkspace":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

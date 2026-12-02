"""Make a file that holds a key readable by its owner only.

Mac and Linux: mode 0600. Windows has no mode bits, so the file gets an access list that names the
current user and nobody else (icacls, which ships with Windows; a file made new by `create_owner_only` gets
the list as it is made, with no moment in which it has the folder's). The user is named by security identifier
(whoami /user), which resolves on a domain, Azure AD and Microsoft-account login alike; where whoami
cannot say, by DOMAIN\\name. The key is never on icacls's command line; only the file's path and the
user are.
"""
import csv
import getpass
import io
import os
import re
import subprocess


def _windows() -> bool:
    return os.name == "nt"


def windows_user() -> str:
    """DOMAIN\\name of the current user as icacls wants it, else just the name."""
    name = os.environ.get("USERNAME") or getpass.getuser()
    domain = os.environ.get("USERDOMAIN") or ""
    return f"{domain}\\{name}" if domain else name


_SID = re.compile(r"S-1-\d+(-\d+)+")


def windows_sid(*, run=None) -> str | None:
    """The current user's security identifier from `whoami /user /fo csv /nh` (second column), else None."""
    run = run or subprocess.run
    try:
        r = run(["whoami", "/user", "/fo", "csv", "/nh"], stdin=subprocess.DEVNULL, capture_output=True,
                timeout=30)
        if r.returncode != 0:
            return None
        out = r.stdout.decode("utf-8", "replace") if isinstance(r.stdout, bytes) else (r.stdout or "")
        row = next(csv.reader(io.StringIO(out.strip().splitlines()[0])))
    except (OSError, subprocess.SubprocessError, StopIteration, IndexError, csv.Error, AttributeError):
        return None
    return row[1].strip() if len(row) > 1 and _SID.fullmatch(row[1].strip()) else None


def windows_grantee(*, run=None) -> str:
    """Who icacls grants: `*S-1-5-...` (the SID), else DOMAIN\\name when the SID cannot be read."""
    sid = windows_sid(run=run)
    return f"*{sid}" if sid else windows_user()


def icacls_command(path, user: str | None = None) -> list[str]:
    """The icacls call that drops every inherited entry and grants the user full control alone. `user` is
    a name or `*SID`; unset, the DOMAIN\\name from the environment."""
    return ["icacls", os.fspath(path), "/inheritance:r", "/grant:r", f"{user or windows_user()}:F"]


def owner_only_sddl(sid: str | None) -> str:
    """The access list `create_owner_only` gives a file on Windows, in SDDL: protected (`P`, nothing inherited from
    the folder), full control (`FA`) for the user `sid`, SYSTEM (`SY`) and Administrators (`BA`), as `owner_only`
    leaves a file and doctor.acl_extras accepts. With no SID, the file's owner (`OW`, OWNER RIGHTS) in its place,
    which is the current user who makes it."""
    return f"D:P(A;;FA;;;{sid or 'OW'})(A;;FA;;;SY)(A;;FA;;;BA)"


def create_owner_only(path, *, run=None) -> int:
    """A new file at `path`, open for writing, that only the current user can read from the moment it exists: its
    descriptor. `owner_only` restricts a file that is already there, and an account that opened it before keeps
    what it opened; here no such moment exists. macOS and Linux: mode 0600 as it is made. Windows: made by
    CreateFileW with `owner_only_sddl`, so the folder's own entries (a crew home in a shared folder) are never on
    it. OSError when the file is there already or cannot be made so."""
    if not _windows():
        return os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return _create_with_sddl(os.fspath(path), owner_only_sddl(windows_sid(run=run)))


def _create_with_sddl(path: str, sddl: str) -> int:
    """CreateFileW(path, GENERIC_WRITE, no sharing, the security descriptor `sddl`, CREATE_NEW): its descriptor."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p),
                    ("bInheritHandle", wintypes.BOOL)]

    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p),
                        ctypes.POINTER(wintypes.ULONG)]
    convert.restype = wintypes.BOOL
    create = kernel32.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(SecurityAttributes),
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    descriptor = ctypes.c_void_p()
    if not convert(sddl, 1, ctypes.byref(descriptor), None):   # 1: SDDL_REVISION_1
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attrs = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        # 0x40000000 GENERIC_WRITE, 0 no sharing, 1 CREATE_NEW, 0x80 FILE_ATTRIBUTE_NORMAL
        handle = create(path, 0x40000000, 0, ctypes.byref(attrs), 1, 0x80, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:   # INVALID_HANDLE_VALUE
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.LocalFree(descriptor)
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY)
    except OSError:
        kernel32.CloseHandle(handle)
        raise


def owner_only(path, *, run=None) -> bool:
    """Restrict `path` to the current user. True when it worked; False when it could not be done (the
    caller decides whether that is fatal)."""
    if not _windows():
        try:
            os.chmod(path, 0o600)
        except OSError:
            return False
        return True
    run = run or subprocess.run
    try:
        r = run(icacls_command(path, windows_grantee(run=run)), stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0

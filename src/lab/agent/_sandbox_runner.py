"""run_code 的 Landlock 启动器：先收紧权限、断网，再 exec 真正的解释器。
必须是独立进程：Landlock 只降不升，在本进程调用会永久降权整个服务；失败一律回 landlock-run: 并 127 退出。
"""

from __future__ import annotations

import ctypes
import os
import resource
import shutil
import sys
from typing import Final

#: 失败签名。父进程靠它区分「这一层不可用」和「脚本自己失败了」。
FAILURE_MARKER: Final[str] = "landlock-run"

#: 内核不支持 / 规则被拒时的退出码（沿用 shell 的 127）。
FAILURE_EXIT: Final[int] = 127

# ---- landlock 的 syscall 编号与访问位（内核 UAPI，不是 libc 常量） ----
SYS_CREATE_RULESET: Final[int] = 444
SYS_ADD_RULE: Final[int] = 445
SYS_RESTRICT_SELF: Final[int] = 446

CREATE_RULESET_VERSION: Final[int] = 1
RULE_PATH_BENEATH: Final[int] = 1

ACCESS_EXECUTE: Final[int] = 1 << 0
ACCESS_WRITE_FILE: Final[int] = 1 << 1
ACCESS_READ_FILE: Final[int] = 1 << 2
ACCESS_READ_DIR: Final[int] = 1 << 3
ACCESS_REMOVE_DIR: Final[int] = 1 << 4
ACCESS_REMOVE_FILE: Final[int] = 1 << 5
ACCESS_MAKE_CHAR: Final[int] = 1 << 6
ACCESS_MAKE_DIR: Final[int] = 1 << 7
ACCESS_MAKE_REG: Final[int] = 1 << 8
ACCESS_MAKE_SOCK: Final[int] = 1 << 9
ACCESS_MAKE_FIFO: Final[int] = 1 << 10
ACCESS_MAKE_BLOCK: Final[int] = 1 << 11
ACCESS_MAKE_SYM: Final[int] = 1 << 12
ACCESS_REFER: Final[int] = 1 << 13  # ABI 2
ACCESS_TRUNCATE: Final[int] = 1 << 14  # ABI 3

#: 只读权限：读文件 + 列目录 + 执行。
READ_ACCESS: Final[int] = ACCESS_READ_FILE | ACCESS_READ_DIR | ACCESS_EXECUTE

#: 可写目录该给的全部权限（按 ABI 裁剪）。
WRITE_ACCESS: Final[int] = (
    ACCESS_WRITE_FILE
    | ACCESS_REMOVE_DIR
    | ACCESS_REMOVE_FILE
    | ACCESS_MAKE_CHAR
    | ACCESS_MAKE_DIR
    | ACCESS_MAKE_REG
    | ACCESS_MAKE_SOCK
    | ACCESS_MAKE_FIFO
    | ACCESS_MAKE_BLOCK
    | ACCESS_MAKE_SYM
)

PR_SET_NO_NEW_PRIVS: Final[int] = 38


class LandlockUnavailable(RuntimeError):
    """这一层用不了。消息会原样写进失败签名后面。"""


def _libc() -> ctypes.CDLL:
    return ctypes.CDLL(None, use_errno=True)


def abi_version() -> int:
    """内核支持的 Landlock ABI 版本；不支持时返回 0（用官方探测入口，不读 /sys/kernel/security/lsm）。"""
    libc = _libc()
    result = libc.syscall(
        ctypes.c_long(SYS_CREATE_RULESET),
        ctypes.c_void_p(None),
        ctypes.c_size_t(0),
        ctypes.c_uint32(CREATE_RULESET_VERSION),
    )
    if result < 0:
        return 0
    return int(result)


def _handled_access(abi: int) -> int:
    """这一版内核认得的全部访问位（塞进它不认识的位会 EINVAL，所以按 ABI 版本裁剪）。"""
    bits = READ_ACCESS | WRITE_ACCESS
    if abi >= 2:
        bits |= ACCESS_REFER
    if abi >= 3:
        bits |= ACCESS_TRUNCATE
    return bits


def _add_rule(libc: ctypes.CDLL, ruleset_fd: int, path: str, access: int) -> None:
    """给 `path` 这棵目录树授权。`path` 必须是目录 —— 单个文件会 `EINVAL`。"""
    try:
        parent_fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    except OSError as exc:
        raise LandlockUnavailable(f"打不开 {path}：{exc.strerror}") from exc
    try:
        # struct landlock_path_beneath_attr { __u64 allowed_access; __s32 parent_fd; }；
        # 内核要求按 8 字节对齐打包（后面还有 4 字节隐式填充）。
        attr = ctypes.create_string_buffer(16)
        ctypes.memmove(attr, ctypes.byref(ctypes.c_uint64(access)), 8)
        ctypes.memmove(ctypes.byref(attr, 8), ctypes.byref(ctypes.c_int32(parent_fd)), 4)
        result = libc.syscall(
            ctypes.c_long(SYS_ADD_RULE),
            ctypes.c_int(ruleset_fd),
            ctypes.c_int(RULE_PATH_BENEATH),
            ctypes.cast(attr, ctypes.c_void_p),
            ctypes.c_size_t(0),
        )
        if result != 0:
            errno = ctypes.get_errno()
            raise LandlockUnavailable(
                f"add_rule({path}) 失败：{os.strerror(errno)}（Landlock 只能按目录授权，"
                "单个文件会 EINVAL）"
            )
    finally:
        os.close(parent_fd)


def apply_landlock(
    *,
    write_roots: list[str],
    read_all: bool = True,
    extra_read_roots: list[str] | None = None,
) -> None:
    """收紧本进程的文件权限（只在启动器里调用，调用后无法撤销）。"""
    abi = abi_version()
    if abi < 1:
        raise LandlockUnavailable("内核不支持 Landlock（需要 Linux 5.13+ 且未在容器里被禁用）")

    handled = _handled_access(abi)
    libc = _libc()
    ruleset = ctypes.create_string_buffer(8)
    ctypes.memmove(ruleset, ctypes.byref(ctypes.c_uint64(handled)), 8)
    fd = libc.syscall(
        ctypes.c_long(SYS_CREATE_RULESET),
        ctypes.cast(ruleset, ctypes.c_void_p),
        ctypes.c_size_t(8),
        ctypes.c_uint32(0),
    )
    if fd < 0:
        errno = ctypes.get_errno()
        raise LandlockUnavailable(f"create_ruleset 失败：{os.strerror(errno)}")

    try:
        if read_all:
            _add_rule(libc, fd, "/", READ_ACCESS)
        else:
            for root in extra_read_roots or ():
                if os.path.isdir(root):
                    _add_rule(libc, fd, root, READ_ACCESS)
        # 可写目录：读权限也一并给（否则进了目录连 ls 都做不了）。
        for root in write_roots:
            if os.path.isdir(root):
                _add_rule(libc, fd, root, READ_ACCESS | WRITE_ACCESS)
        # `/dev` 要单独给写权限：脚本几乎必然会写 /dev/null。
        if os.path.isdir("/dev"):
            _add_rule(libc, fd, "/dev", READ_ACCESS | ACCESS_WRITE_FILE)

        if libc.prctl(ctypes.c_int(PR_SET_NO_NEW_PRIVS), ctypes.c_ulong(1), 0, 0, 0) != 0:
            errno = ctypes.get_errno()
            raise LandlockUnavailable(f"PR_SET_NO_NEW_PRIVS 失败：{os.strerror(errno)}")

        if (
            libc.syscall(ctypes.c_long(SYS_RESTRICT_SELF), ctypes.c_int(fd), ctypes.c_uint32(0))
            != 0
        ):
            errno = ctypes.get_errno()
            raise LandlockUnavailable(f"restrict_self 失败：{os.strerror(errno)}")
    finally:
        os.close(fd)


def apply_rlimits(*, cpu_seconds: int, address_space: int) -> None:
    """给当前进程一身上限，防止一个 while True 把机器跑干。
    RSS 上限取 min(宿主可用, RLIMIT_AS)：两者都设防 mmap 绕过；只影响本进程、不影响宿主。
    """
    limits: list[tuple[int, int]] = [
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 64 * 1024 * 1024),
        (resource.RLIMIT_CPU, max(cpu_seconds, 1)),
    ]
    if address_space > 0:
        limits.append((resource.RLIMIT_AS, address_space))
    for which, value in limits:
        try:
            soft, hard = resource.getrlimit(which)
            # 只往小里调：调大超过 hard limit 会 EPERM，而那不该让整次执行失败。
            if hard != resource.RLIM_INFINITY:
                value = min(value, hard)
            resource.setrlimit(which, (value, hard if hard == resource.RLIM_INFINITY else value))
        except (OSError, ValueError):  # pragma: no cover - 极少数平台拒绝某条 limit
            continue


def _reexec_in_netns(argv: list[str]) -> None:
    """重新 exec 自己，但先套一层 unshare -Urn：断网靠新 netns 里没有任何接口。
    必须先 unshare 再 Landlock：unshare 要写 /proc/self/uid_map，Landlock 生效后 /proc 只读。
    """
    unshare = shutil.which("unshare")
    if unshare is None:
        raise LandlockUnavailable("需要断网，但这台机器上没有 unshare（util-linux）")
    # argv 原样交给 unshare，首元素（python 解释器）就是它要去 exec 的程序；丢掉首元素
    # 会让 unshare 直接 exec 这个 .py 文件（没有可执行位）。
    os.execv(unshare, [unshare, "-Urn", "--", *argv])


def _exec_target(argv: list[str]) -> None:
    os.execv(argv[0], argv)


def main(argv: list[str]) -> int:
    """入口。`argv` 是 `--` 之后的完整命令行。"""
    write_roots: list[str] = []
    read_roots: list[str] = []
    read_all = True
    unshare_net = False
    skip_landlock = False
    inside_netns = False
    cpu_seconds = 30
    address_space = 0

    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--":
            index += 1
            break
        if token == "--inside-netns":
            # 内层调用：netns 已经建好，这次只做 Landlock 再 exec 目标。靠这个标记防无限递归。
            inside_netns = True
            index += 1
        elif token == "--no-landlock":
            # bwrap 档已在挂载命名空间里隔好文件系统，Landlock 反而会因为沙箱内与宿主路径
            # 对不上而误拒正常写入。rlimits 仍然生效 —— 那一层防跑飞，与隔离档位无关。
            skip_landlock = True
            index += 1
        elif token == "--write-root":
            write_roots.append(argv[index + 1])
            index += 2
        elif token == "--no-read-all":
            read_all = False
            index += 1
        elif token == "--read-root":
            read_roots.append(argv[index + 1])
            index += 2
        elif token == "--unshare-net":
            unshare_net = True
            index += 1
        elif token == "--cpu":
            cpu_seconds = int(argv[index + 1])
            index += 2
        elif token == "--address-space":
            address_space = int(argv[index + 1])
            index += 2
        else:  # pragma: no cover - 只有我们自己的代码会拼这个命令行
            print(f"{FAILURE_MARKER}: 未知参数 {token}", file=sys.stderr)
            return FAILURE_EXIT

    command = argv[index:]
    if not command:
        print(f"{FAILURE_MARKER}: 没有要执行的命令", file=sys.stderr)
        return FAILURE_EXIT

    apply_rlimits(cpu_seconds=cpu_seconds, address_space=address_space)

    # 第一步：需要断网就先重新 exec 自己，套进新的 network namespace。
    # 这一步还没有 Landlock，所以写 /proc/self/uid_map 是允许的。
    if unshare_net and not inside_netns:
        forward: list[str] = [sys.executable, os.path.abspath(__file__), "--inside-netns"]
        if skip_landlock:
            forward.append("--no-landlock")
        if not read_all:
            forward.append("--no-read-all")
        for root in write_roots:
            forward.extend(["--write-root", root])
        for root in read_roots:
            forward.extend(["--read-root", root])
        forward.extend(["--cpu", str(cpu_seconds), "--address-space", str(address_space)])
        forward.extend(["--", *command])
        try:
            _reexec_in_netns(forward)
        except LandlockUnavailable as exc:
            print(f"{FAILURE_MARKER}: {exc}", file=sys.stderr)
            return FAILURE_EXIT

    # 第二步（也是最后一步）：减权限。之后不可撤销，所以只能做一次。
    if not skip_landlock:
        try:
            apply_landlock(write_roots=write_roots, read_all=read_all, extra_read_roots=read_roots)
        except LandlockUnavailable as exc:
            print(f"{FAILURE_MARKER}: {exc}", file=sys.stderr)
            return FAILURE_EXIT

    _exec_target(command)
    return 0  # pragma: no cover - execv 成功就不会回来


if __name__ == "__main__":  # pragma: no cover - 由 sandbox 子进程调用
    sys.exit(main(sys.argv[1:]))

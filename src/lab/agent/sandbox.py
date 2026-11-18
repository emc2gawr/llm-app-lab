"""`run_code` 的隔离执行层：探测可用的隔离档位，把命令包进沙箱再跑。

## 两档，按「能拿到多少隔离」降序探测

| 档位 | 手段 | 启动开销 | 挡什么 |
| --- | --- | --- | --- |
| `bwrap` | bubblewrap 挂载命名空间 + 私有 PID + 断网 | ~2 ms | 写、进程可见性、网络 |
| `landlock` | Landlock LSM（内核 5.13+） | ~1 ms | 写（读全部保留） |
| — | 都没有 | — | **拒绝执行** |

实测（WSL2、内核 6.18）bwrap 冷启动 **2.0 ms**、`landlock_create_ruleset` 探测是纯
系统调用 —— 比容器那套 500~1000 ms 的冷启动低三个数量级，所以一次「写 → 跑 → 改
→ 跑」的闭环里几乎感觉不到沙箱存在。

**只有这两档，没有 docker 档。** 早期设计留过「用户自己装了 docker 且配
`LAB_SANDBOX=docker` 才走」的设想，但它从未实现（`available_tier()` 只会返回
`bwrap` / `landlock` / `None`）。与其留一条读起来像能用的死路，不如删掉：真需要
「只读根 + 独立文件系统」的那天，再把它作为一个真实的第三档加进来。

## fail-closed：没有隔离就拒绝，绝不裸跑

这条抄的是 DSH `dsh-bash-sandbox` 的契约 ——「受限策略绝不会出现无隔离直通」。
理由是威镜对比：裸跑一个模型写错的 `shutil.rmtree("~")` 与拒绝执行，代价差三个
数量级；而拒绝执行是可解释的（错误信息里直接说「这台机器上没有可用的隔离机制」），
模型会改用 `write_file` 之类的安全工具继续干活。

**macOS 永久不考虑**（用户 2026-11-17 明确排除）：不探测 Seatbelt、不做
`sandbox-exec` 分支。darwin 上 `available_tier()` 直接返回 `None`。

## 为什么不把命令写进工作区的临时文件再跑

`-c` / `-Command` 直接传代码，省掉「先落盘、跑完再删」的往返 —— 那会让
「写 → 跑」变成「写文件 → 跑文件 → 删文件」三步，而 `max_steps` 是有限的。
真正需要运行文件的场景模型本来就会用 `write_file` 落盘，`run_code` 的 `path`
参数也支持直接跑工作区里已有的脚本。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from lab.agent import _sandbox_runner

#: 单次执行的默认墙钟上限（秒）。
DEFAULT_TIMEOUT_S: Final[float] = 30.0

#: 墙钟上限的天花板。给到 120 秒是因为「装个依赖 / 编译一下」确实会久一点，
#: 再长就不该在对话里做了 —— 用户会以为服务挂了。
MAX_TIMEOUT_S: Final[float] = 120.0

#: 回给模型的输出总字符上限。超了就只留头尾（见 `_clip_output`）。
MAX_OUTPUT_CHARS: Final[int] = 40_000

#: 截断时保留的头 / 尾行数。尾部必须留够：Python 的 traceback 最后一行才是异常本身。
HEAD_LINES: Final[int] = 200
TAIL_LINES: Final[int] = 100

#: 子进程的地址空间上限（字节）。给 2 GB：跑得动 numpy 级别的导入，
#: 又不至于一个 `[0] * 10**10` 把宿主 OOM。
ADDRESS_SPACE_BYTES: Final[int] = 2 * 1024 * 1024 * 1024

#: 能执行的三种语言。键是给模型看的值。
LANGUAGES: Final[tuple[str, ...]] = ("python", "bash", "pwsh")

#: 扩展名 → 语言。`path` 参数没带 `language` 时按它推断。
EXTENSION_LANGUAGES: Final[dict[str, str]] = {
    ".py": "python",
    ".sh": "bash",
    ".bash": "bash",
    ".ps1": "pwsh",
}

#: 转给启动器的脚本文件名。它必须能在沙箱里被读到，所以 bwrap 档会单独 ro-bind 它。
_RUNNER_PATH: Final[str] = os.path.abspath(_sandbox_runner.__file__)

#: bwrap 的只读根。`/etc/ld.so.cache` 是单文件，动态加载器要读它；
#: 不给 `/etc` 整棵树是为了不在沙箱里暴露宿主的 passwd / hosts / 密钥。
_BWRAP_ROOTS: Final[tuple[str, ...]] = (
    "/usr",
    "/lib",
    "/lib64",
    "/bin",
    "/sbin",
    "/etc/ld.so.cache",
    "/etc/alternatives",
    "/etc/localtime",
)

#: 沙箱内的 PATH。最小根里没有 `/usr/local/games` 这类东西，写死一份更好排查。
_SANDBOX_PATH: Final[str] = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

_detected: str | None | bool = False  # False = 还没探测过


class SandboxUnavailable(RuntimeError):
    """这台机器上没有任何可用的隔离机制，因此拒绝执行。

    **不是** `FileAccessError`：它不该被当成「路径写错了」那种可由模型自己纠正的
    错误 —— 模型纠正不了「宿主机没装 bwrap」，它只该换一条路干活。
    """


class SandboxLanguageError(ValueError):
    """语言不支持，或者解释器不在这台机器上（比如没有 `pwsh`）。"""


@dataclass(frozen=True)
class SandboxRun:
    """一次隔离执行的结果。"""

    tier: str
    exit_code: int | None
    stdout: str = ""
    stderr: str = ""
    duration_ms: float = 0.0
    timed_out: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


# --------------------------------------------------------------------- 档位探测


def _bwrap_runs() -> bool:
    """真跑一次最小 bwrap 来判断它可用。

    不用 `shutil.which("bwrap")` 单独判断：装是装了、但内核禁了 user namespace
    （或被 seccomp 挡住）时，`bwrap` 会在启动时直接死掉，那时才知道不能用就晚了 ——
    错误会伪装成「脚本执行失败」。
    """
    if shutil.which("bwrap") is None:
        return False
    argv = [
        "bwrap",
        "--ro-bind",
        "/usr",
        "/usr",
        "--dev",
        "/dev",
        "--proc",
        "/proc",
        "--unshare-pid",
        "--die-with-parent",
        "--chdir",
        "/",
    ]
    for extra in ("/lib", "/lib64", "/bin"):
        if os.path.exists(extra):
            argv.extend(["--ro-bind", extra, extra])
    argv.append("/bin/true")
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def available_tier(*, refresh: bool = False) -> str | None:
    """当前能用的最高档位；没有可用隔离时返回 `None`。

    探测结果会缓存：每次工具调用都去 fork 一个 bwrap 试跑毫无意义。`refresh=True`
    是为了让测试与 `/healthz` 能重新探测。
    """
    global _detected
    if _detected is not False and not refresh:
        return _detected  # type: ignore[return-value]

    tier: str | None = None
    if sys.platform.startswith("linux"):
        if _bwrap_runs():
            tier = "bwrap"
        elif _sandbox_runner.abi_version() >= 1:
            tier = "landlock"
    # darwin / win32：没有实现，就是没有。见模块 docstring「macOS 永久不考虑」。
    _detected = tier
    return tier


def describe_tiers() -> str:
    """给错误信息与 `/healthz` 用的一句话说明。"""
    tier = available_tier()
    if tier == "bwrap":
        return "bwrap（挂载命名空间 + 私有 PID + 断网）"
    if tier == "landlock":
        return "Landlock（内核文件访问控制）"
    return "没有可用的隔离机制"


# ---------------------------------------------------------------- 命令构造


def _interpreter(language: str) -> tuple[list[str], str]:
    """(argv 前缀, 代码参数名)。`pwsh` / `bash` 用 `-c`，PowerShell 用 `-Command`。"""
    if language == "python":
        return [sys.executable], "-c"
    if language == "bash":
        bash = shutil.which("bash") or "/bin/bash"
        if not os.path.exists(bash):
            raise SandboxLanguageError("这台机器上没有 bash。")
        return [bash], "-c"
    if language == "pwsh":
        pwsh = shutil.which("pwsh") or shutil.which("powershell")
        if pwsh is None:
            raise SandboxLanguageError(
                "这台机器上没有 pwsh（PowerShell 7）。要用 bash 或 python 执行。"
            )
        return [pwsh, "-NoLogo", "-NoProfile", "-NonInteractive"], "-Command"
    raise SandboxLanguageError(f"不支持的语言 {language!r}。可选：{'、'.join(LANGUAGES)}。")


def _language_for(path: str, language: str) -> str:
    """决定这次用哪个解释器。

    三条优先级，最后一条是实测补的：

    1. 显式 `language` 优先（模型知道自己在写什么）。
    2. 有 `path` 时按扩展名推断。
    3. **没有 `path`（直接给代码块）时默认 Python。**

    第 3 条是踩出来的：模型写 `run_code({"code": "print(1+1)"})` 时压根没有
    扩展名，原实现抛「没法从扩展名推断语言」，白烧一步 + 一次审批，下一轮它
    才补上 `language`。而代码块里写的几乎总是 Python —— 它是模型最熟的语言，
    也是这个仓的主要语言。

    `path` 非空时**不**套用默认值：那个文件真有扩展名，推断不出来说明它不是
    这三种脚本（比如 `.txt`），静默当 Python 跑会给出误导性的报错。
    """
    if language:
        if language not in LANGUAGES:
            raise SandboxLanguageError(f"不支持的语言 {language!r}。可选：{'、'.join(LANGUAGES)}。")
        return language
    if not path:
        return "python"
    suffix = Path(path).suffix.lower()
    guessed = EXTENSION_LANGUAGES.get(suffix)
    if guessed is None:
        raise SandboxLanguageError(
            f"没法从扩展名 {suffix or '（没有）'} 推断语言，请显式传 language。"
        )
    return guessed


def _interpreter_roots() -> list[str]:
    """解释器需要被 ro-bind 进沙箱的目录。

    venv 里的 `python` 是**符号链接**，指向 uv 管的真实解释器
    （`~/.local/share/uv/python/cpython-3.x-.../bin/python3.12`）。只 bind venv
    的话沙箱里 `execvp` 会报 `No such file or directory`：链接目标根本不在沙箱的
    文件系统里。所以两处都要 bind，Landlock 档同理（实测只授权 venv 时 `execv`
    直接 `EACCES`）。
    """
    roots: list[str] = []
    candidates = [Path(sys.prefix)]
    try:
        real = Path(sys.executable).resolve()
        candidates.extend([real.parent.parent.parent, real.parent.parent])
    except OSError:  # pragma: no cover - 正常安装不会有解析失败
        pass
    for candidate in candidates:
        text = str(candidate)
        if text and text not in ("/", ".") and os.path.isdir(text) and text not in roots:
            roots.append(text)
    return roots


def _bwrap_argv(
    *,
    workspace: Path,
    command: list[str],
    tier: str,
    net: bool,
    timeout_s: float,
) -> list[str]:
    argv = ["bwrap"]
    # `--tmpfs /tmp` **必须排在所有落在 /tmp 下的绑定之前**。bwrap 按参数顺序
    # 应用挂载：tmpfs 一旦挂上，之前往 /tmp 里绑的东西就全被盖掉，后面 exec
    # 那个路径会得到 `No such file or directory`。
    #
    # 这条是装 wheel 时踩出来的：验收用的 venv 在 `/tmp/wheelcheck/venv`，
    # 解释器就在 `/tmp` 下，于是 `run_code` 在「本地能跑、装出来跑不动」——
    # 最糟的一类 bug，因为开发机上的路径恰好不在 /tmp。
    #
    # 反过来把 tmpfs 放最后也不对：那样 `/tmp` 就是**宿主的 /tmp**，沙箱里的
    # 代码能读到宿主临时文件（也能写），隔离等于破了一个口。
    argv.extend(["--tmpfs", "/tmp"])
    for root in _BWRAP_ROOTS:
        if os.path.exists(root):
            argv.extend(["--ro-bind", root, root])
    for root in _interpreter_roots():
        argv.extend(["--ro-bind", root, root])
    # 启动器本身要能读到（它负责 rlimits）。只 bind 这一个文件，不 bind 整个源码树。
    argv.extend(["--ro-bind", _RUNNER_PATH, _RUNNER_PATH])
    # 工作区：可写，且是唯一可写的地方。
    argv.extend(["--bind", str(workspace), "/work"])
    argv.extend(["--dev", "/dev", "--proc", "/proc"])
    argv.extend(["--unshare-pid", "--die-with-parent", "--chdir", "/work"])
    if not net:
        argv.extend(["--unshare-net"])
    argv.extend(["--clearenv"])
    for key, value in (
        ("PATH", _SANDBOX_PATH),
        ("HOME", "/work"),
        ("TMPDIR", "/tmp"),
        ("LANG", "C.UTF-8"),
        ("LC_ALL", "C.UTF-8"),
        ("PYTHONIOENCODING", "utf-8"),
        ("PYTHONDONTWRITEBYTECODE", "1"),
    ):
        argv.extend(["--setenv", key, value])
    argv.extend(
        _runner_argv(
            tier=tier,
            workspace=workspace,
            command=command,
            timeout_s=timeout_s,
            net=net,
            inside_bwrap=True,
        )
    )
    return argv


def _runner_argv(
    *,
    tier: str,
    workspace: Path,
    command: list[str],
    timeout_s: float,
    net: bool,
    inside_bwrap: bool,
) -> list[str]:
    """包一层启动器：设 rlimits，Landlock 档再收紧权限，然后 `exec` 真正命令。"""
    argv = [sys.executable, _RUNNER_PATH]
    if tier == "landlock":
        argv.extend(["--write-root", str(workspace)])
        if not net:
            argv.append("--unshare-net")
    else:
        # bwrap 已经提供了隔离，启动器这边只负责 rlimits。
        argv.append("--no-landlock")
    argv.extend(["--cpu", str(int(timeout_s) + 5), "--address-space", str(ADDRESS_SPACE_BYTES)])
    argv.append("--")
    argv.extend(command)
    return argv


def _target_command(
    *,
    language: str,
    code: str,
    file_path: str | None,
    workspace: Path,
    inside_bwrap: bool,
) -> list[str]:
    prefix, code_flag = _interpreter(language)
    if file_path is None:
        return [*prefix, code_flag, code]

    # 沙箱里工作区被挂到 /work，命令行上必须换成沙箱内的路径。
    relative = Path(file_path).resolve().relative_to(workspace)
    sandbox_path = f"/work/{relative.as_posix()}" if inside_bwrap else str(relative)
    if language == "python":
        return [*prefix, sandbox_path]
    if language == "bash":
        return [*prefix, sandbox_path]
    return [*prefix, "-File", sandbox_path]


# ---------------------------------------------------------------- 输出裁剪


def _clip_output(text: str) -> tuple[str, bool]:
    """头 200 行 + 尾 100 行，中间写「省略 N 行」。

    为什么必须留尾部：Python 的 traceback **最后一行**才是异常本身，`pytest` 的
    失败摘要也在末尾。只留头部会得到一个「看起来没报错」的结果，模型据此得出
    「跑通了」的结论，比直接报错更糟。
    """
    if len(text) <= MAX_OUTPUT_CHARS:
        lines = text.splitlines()
        if len(lines) <= HEAD_LINES + TAIL_LINES:
            return text, False
        head = lines[:HEAD_LINES]
        tail = lines[-TAIL_LINES:]
        omitted = len(lines) - HEAD_LINES - TAIL_LINES
        return "\n".join([*head, f"...（省略 {omitted} 行）...", *tail]), True

    head_chars = text[: MAX_OUTPUT_CHARS // 2]
    tail_chars = text[-(MAX_OUTPUT_CHARS // 2) :]
    omitted_chars = len(text) - len(head_chars) - len(tail_chars)
    return (
        f"{head_chars}\n...（省略 {omitted_chars} 个字符）...\n{tail_chars}",
        True,
    )


# ---------------------------------------------------------------- 执行入口


def run(
    *,
    workspace: Path,
    language: str = "",
    code: str = "",
    path: str = "",
    timeout_s: float = DEFAULT_TIMEOUT_S,
    net: bool = False,
    tier: str | None = None,
) -> SandboxRun:
    """在沙箱里执行代码或脚本，返回 stdout / stderr / 退出码。

    `tier` 只给测试用（可以钉死某一档或 `None` 表示强制失败路径）；生产一律走
    `available_tier()` 的自动探测。

    这个函数是**同步**的：调用方（工具）用 `asyncio.to_thread` 把它丢到线程池，
    否则 `subprocess.run` 会卡住整个事件循环 —— 同进程的心跳、其他请求全停摆。
    """
    if not code and not path:
        raise SandboxLanguageError("要么给 code（直接执行的代码），要么给 path（脚本文件）。")

    effective_tier = available_tier() if tier is None else tier
    if effective_tier is None:
        raise SandboxUnavailable(
            f"这台机器上{describe_tiers()}，所以不会执行代码 —— "
            "不做 OS 级隔离就直接跑模型写的代码，风险远大于收益。"
            "文件操作请改用 write_file / read_file / edit_file。"
        )

    workspace = workspace.resolve()
    if not workspace.is_dir():
        raise SandboxUnavailable(f"工作目录 {workspace} 不存在，先到设置里指定一个。")

    # 先解析路径再推断语言：传了越界路径时，模型该看到「路径在工作目录之外」，
    # 而不是「推断不出语言」——后者会让它加个 language 再来一次，白烧一轮。
    resolved_path: str | None = None
    if path:
        from lab.agent.file_tools import resolve_in_root

        resolved_path = str(resolve_in_root(workspace, path))
    language = _language_for(path, language)

    started = time.perf_counter()
    # bwrap 档的 `--chdir /work` 已经在沙箱内经手，宿主这边不必再设 cwd；
    # Landlock 档没有 chdir，得靠 `cwd=` 把相对路径落到工作区。
    cwd: str | None = None
    if effective_tier == "bwrap":
        command = _target_command(
            language=language,
            code=code,
            file_path=resolved_path,
            workspace=workspace,
            inside_bwrap=True,
        )
        argv = _bwrap_argv(
            workspace=workspace, command=command, tier="bwrap", net=net, timeout_s=timeout_s
        )
    else:
        command = _target_command(
            language=language,
            code=code,
            file_path=resolved_path,
            workspace=workspace,
            inside_bwrap=False,
        )
        argv = _runner_argv(
            tier="landlock",
            workspace=workspace,
            command=command,
            timeout_s=timeout_s,
            net=net,
            inside_bwrap=False,
        )
        cwd = str(workspace)

    env = _clean_env(workspace)
    timed_out = False
    try:
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            encoding="utf-8",
            # 必须用 replace：Windows 上的 pwsh 报错走本地代码页，
            # `text=True` 严格解码会抛 UnicodeDecodeError，用户只看到「解码失败」。
            errors="replace",
            timeout=timeout_s,
            check=False,
            stdin=subprocess.DEVNULL,
            cwd=cwd,
            env=env,
        )
        exit_code = completed.returncode
        stdout, stderr = completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        exit_code = None
        stdout = _as_text(exc.stdout)
        stderr = _as_text(exc.stderr)
    duration_ms = (time.perf_counter() - started) * 1000

    notes: list[str] = []
    tier_name = effective_tier
    # 启动器的失败签名：这一层其实用不了，而不是脚本自己失败。
    if exit_code == _sandbox_runner.FAILURE_EXIT and _sandbox_runner.FAILURE_MARKER in stderr:
        detail = _extract_marker(stderr)
        notes.append(f"{tier_name} 不可用（{detail}），本次没有执行。")
        raise SandboxUnavailable(
            f"隔离机制临时不可用：{detail}。为避免无隔离执行，本次调用被拒绝。"
        )

    # Landlock 档请求了断网，但 unshare 自己失败 —— 同上，属于「这一层用不了」。
    # 必须判「非零退出」：脚本正常跑完（exit 0）却恰好往 stderr 打了一行以 `unshare: `
    # 开头的文本是完全可能的，那不该被当成沙箱故障。
    if effective_tier == "landlock" and not net and not timed_out and exit_code != 0:
        unshare_error = _unshare_failure(stderr)
        if unshare_error is not None:
            raise SandboxUnavailable(
                f"Landlock 档要断网就必须用 unshare，而它在这台机器上失败了（{unshare_error}）。"
                "请求了断网却没断成，等同于没有隔离，所以本次没有执行。"
                "要么放开网络（run_code 传 net=true，界面里会有提示），要么改用 bwrap 那一档。"
            )

    return SandboxRun(
        tier=tier_name,
        exit_code=exit_code,
        stdout=stdout,
        stderr=stderr,
        duration_ms=duration_ms,
        timed_out=timed_out,
        notes=notes,
    )


def _as_text(value: bytes | str | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _unshare_failure(stderr: str) -> str | None:
    """Landlock 档断网失败时，从 stderr 里认出「是 unshare 挂了」。

    Landlock 这一档的断网靠 `unshare -Urn` 重新 exec 自己（见 `_sandbox_runner`）。
    `unshare` 在两种情况下会先于真正的命令失败：这台机器没有 util-linux（那种情况
    启动器会自己打 `landlock-run:` 标记），或者**内核禁止非特权 user namespace**
    （容器里常见，`/proc/sys/user/max_user_namespaces` 为 0 或 seccomp 挡了
    `unshare(CLONE_NEWUSER)`）。后一种里 `unshare` 是**以 1 退出并自己往 stderr 写
    `unshare: …`**，不经过我们的标记协议 —— 父进程如果照直返回，模型会看到「退出码
    1 + 一段它没写过的报错」，然后去改自己的代码，改多少轮都改不对。

    所以这里把它认出来并升级成 `SandboxUnavailable`：请求了断网却没断成，属于
    「这一层用不了」，不是「脚本失败」。
    """
    for line in stderr.splitlines():
        if line.startswith("unshare: "):
            return line
    return None


def _extract_marker(stderr: str) -> str:
    for line in stderr.splitlines():
        if line.startswith(f"{_sandbox_runner.FAILURE_MARKER}:"):
            return line.split(":", 1)[1].strip()
    return stderr.strip().splitlines()[-1] if stderr.strip() else "未知原因"


def _clean_env(workspace: Path) -> dict[str, str]:
    """给子进程一份干净的环境。

    不能直接继承 `os.environ`：里面有 `http_proxy` / `HTTP_PROXY`，脚本里随便一个
    `requests.get` 就会走宿主代理；还有各种 `LAB_*` 密钥类变量，没必要让沙箱里的
    代码看得见。只留语言运行时真正需要的几个，外加一个空白的 `HOME`。
    """
    env = {
        "PATH": _SANDBOX_PATH,
        "HOME": str(workspace),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    # 让 venv 的解释器仍然认自己是 venv（否则 `sys.prefix` 会变，装过的包装不上）。
    if sys.prefix != sys.base_prefix:
        env["VIRTUAL_ENV"] = sys.prefix
    return env


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "EXTENSION_LANGUAGES",
    "HEAD_LINES",
    "LANGUAGES",
    "MAX_OUTPUT_CHARS",
    "MAX_TIMEOUT_S",
    "TAIL_LINES",
    "SandboxLanguageError",
    "SandboxRun",
    "SandboxUnavailable",
    "available_tier",
    "describe_tiers",
    "run",
]

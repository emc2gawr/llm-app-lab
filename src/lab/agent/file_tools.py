"""W8-B2：内置文件工具的沙箱与 IO 实现（列目录 / 读 / 搜 / 写 / 改 / 删）。

## 为什么内置一套，而不是「装个 MCP filesystem server 就够了」

MCP 是**用户可选**接的能力，不是所有人都有 node、有网、愿意配一份
`mcp-servers.json`。把基础能力挂在一个可选扩展上，等于告诉一半用户
「你没有文件功能」。所以这里在进程内实现，MCP 版本是额外的。

## 威胁模型（决定了这里为什么不需要 OS 级沙箱）

**这一段只对文件工具成立。** 文件工具收到的输入是**路径**，而路径能在进程内被判死：
进程内 `pathlib` + 一次 `resolve()` 后的包含性判断就足够，多一层 OS 沙箱只是多一处
「在 Windows 上不生效」的分支。

同一个包里还有 `run_code`（见 `sandbox.py`），那一个收到的输入是**代码** ——
它可以 `os.chdir("/")`、可以 `while True`、可以开一堆线程。同一个进程里没有任何
路径判断能约束一段代码，所以那条路必须交给内核（bubblewrap / Landlock），
并且两者都不可用时拒绝执行。**不要把这里的结论外推到 `run_code`。**

判断顺序是「先解析、后包含」，不能反过来做字符串前缀匹配：
`/root/../../etc/passwd` 的字面前缀是 `/root/`，但它解析之后在 `/etc` 下。
`Path.resolve()` 会把 `..` 与符号链接一起抹平，接着 `is_relative_to(root)` 就可靠了。

## 为什么 `search_content` 是纯 Python 实现的

原来这里写的是「为什么没有 `grep_files`」。改掉它的直接原因是真实用法：模型要查
「这个函数在哪儿被调用」，只能 `read_file` 一个个翻，翻到第三个文件上下文就满了；
而用 `run_code` 跑 `grep -rn` 每条命令都要过一次审批，一个五步任务弹五次卡。

但**没有**引入 ripgrep：那意味着发布包里多一个二进制、多三套平台的下载与校验，
而 `run_code` 的沙箱是内核给的隔离，跟「在宿主进程里读一个文件」是两件事（见上面
那段威胁模型）。纯 Python 的 `re` + `os.walk` 在几万个文件上确实慢一些，但慢的
地方有明确的截止时刻兜底，而且**它在任何平台都同样工作** —— 和路径那套防线的理由
是同一条。

代价要写清楚：它没有上下文行（`grep -C`），不做 `.gitignore` 解析（固定剪
`IGNORED_DIR_NAMES` 那十三个目录），也不做大小写折叠之外的语言相关处理。真需要
这些的时候，用 `run_code` 跑一次 `grep` 仍然是一条路。

## 慢操作要能自己停下来

`asyncio.wait_for` 只能放弃**等待**，停不掉已经跑起来的线程：文件工具全走
`asyncio.to_thread`，过去「超时」只意味着我们不再等它，那个线程还在扫目录。共享
默认线程池只有 `min(32, cpu+4)` 条，被几个这样的调用占满之后，进程里所有
`to_thread` 都会排队，症状是「服务整体变慢」，而没有任何一处日志说得出原因。

所以遍历型工具现在认一个 `CALL_DEADLINE`：到点就收尾，并在正文里明说「结果不
完整」。这是**能做到**的事；「强制杀死」做不到，也就不假装做到。

## 上限的由来

所有上限都朝「宁可拒绝也别卡死」偏：读一个 10 MB 的日志会把上下文窗口烧掉，
列一个 20 万文件的目录会让这一轮对话超时到用户以为服务崩了。拒绝时把
「怎么继续」写清楚（用 `offset` 翻页、用 `root` 缩小范围），模型照做就行。
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import re
import stat
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from lab.agent.deadline import passed as _deadline_passed

#: 单次读取的文件大小上限。超过就让模型换个方式（翻页/搜索），不截断返回：
#: 截断后模型会以为「文件就到这儿」，据此给出错误结论 —— 这比读不到更糟。
MAX_FILE_BYTES: Final[int] = 1_000_000

#: 单次读取的行数上限（`read_file` 的 `limit` 参数上限）。
MAX_READ_LINES: Final[int] = 2000

#: `list_directory` 的深度上限。目录树是指数展开的，5 层已经能刷出几万行。
MAX_LIST_DEPTH: Final[int] = 5

#: `list_directory` 单次最多列多少个条目。
MAX_LIST_ENTRIES: Final[int] = 500

#: `search_files` 单次最多返回多少个匹配。
MAX_SEARCH_RESULTS: Final[int] = 500

#: 默认返回的匹配数（文档 6.2 定的 100）。
DEFAULT_SEARCH_RESULTS: Final[int] = 100

#: `search_content` 单次最多返回多少处匹配。
MAX_GREP_RESULTS: Final[int] = 500

#: `search_content` 默认返回多少处匹配。
DEFAULT_GREP_RESULTS: Final[int] = 100

#: `search_content` 单个文件的大小上限。**故意和 `MAX_FILE_BYTES` 不同**：
#: `read_file` 那 1 MB 是**上下文预算**（读进来的正文要塞给模型），而 grep 的
#: 上限是**单文件解析时间**（读进来只吐几行匹配）。用同一个数会逼着模型为了搜
#: 一个大日志先切片，反而更慢。
MAX_GREP_FILE_BYTES: Final[int] = 5_000_000

#: 判定「这是二进制文件」的探测字节数：前 8 KB 里有 NUL 就跳过。
#: 用 NUL 而不是「解码失败」：GBK 的中文文件解码会失败，但它显然是文本。
GREP_SNIFF_BYTES: Final[int] = 8192

#: 单行渲染上限。超过就截断并标 `…` —— 压缩过的 JS 一行能有几万字符。
MAX_GREP_LINE_CHARS: Final[int] = 300

#: 遍历时跳过的目录名。全是「放了几万个文件、但和用户的问题无关」的熟客：
#: 列一遍 `node_modules` 既慢又没信息量，还会把真正相关的文件挤出名额。
IGNORED_DIR_NAMES: Final[frozenset[str]] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".idea",
        ".vscode",
    }
)

#: 工具的墙钟上限（秒）。文件 IO 本身不设超时（见 DSH `filesystem.md`
#: `## No timeouts on file IO`），但**遍历**可能超：网络盘上列一个深目录
#: 会卡几十秒，用户那边看到的是「服务没反应」。所以按操作给不同预算。
LIST_TIMEOUT_S: Final[float] = 10.0
READ_TIMEOUT_S: Final[float] = 15.0
SEARCH_TIMEOUT_S: Final[float] = 20.0
GREP_TIMEOUT_S: Final[float] = 15.0


class FileAccessError(Exception):
    """路径被拒或 IO 失败。

    故意**不是** `AppError`：这类错误只会在工具内部产生并转成
    `ToolResult(ok=False)`，不会走到 HTTP 错误映射。如果它漏到了路由层，
    那说明我们漏了转换 —— 让它变成 500 比伪装成「用户输入错误」更好查。
    """


@dataclass(frozen=True)
class FileOutcome:
    """一个文件工具的产出：给模型看的正文 + 只进 SSE 轨迹的结构化信息。"""

    content: str
    data: dict[str, Any] = field(default_factory=dict)


# ------------------------------------------------------------------ 路径沙箱


def resolve_in_root(root: Path, user_path: str) -> Path:
    """把模型给的路径解析成 `root` 下的**真实**路径；越界一律抛 `FileAccessError`。

    接受相对路径与绝对路径两种写法：模型经常把「刚才列出来的绝对路径」直接
    塞回来，只认相对路径会让它反复失败。但两种写法都要过同一道包含性检查，
    所以绝对路径不会成为后门。
    """
    base = root.resolve()
    text = (user_path or "").strip()
    if not text:
        text = "."
    if "\x00" in text:
        raise FileAccessError("路径里有空字节，不是合法路径。")

    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise FileAccessError(f"路径无法解析：{text}（{exc}）") from exc

    if not _is_within(resolved, base):
        raise FileAccessError(
            f"{text} 不在工作目录 {base} 内。只能访问这个目录里的文件，不要尝试目录之外的路径。"
        )
    return resolved


def _is_within(path: Path, base: Path) -> bool:
    """`path` 是 `base` 或它的后代。

    用 `is_relative_to`（3.9+）而不是 `str(path).startswith(str(base))`：
    后者会把 `/data/work2` 当成 `/data/work` 的子路径。
    """
    try:
        return path == base or path.is_relative_to(base)
    except (OSError, ValueError):  # pragma: no cover - 不同盘符在 Windows 上会抛
        return False


def _relative_display(path: Path, root: Path) -> str:
    """展示用的相对路径，统一用 `/` 分隔（Windows 上也一样，回答里更好读）。"""
    try:
        rel = path.relative_to(root.resolve())
    except ValueError:  # pragma: no cover - 理论上不会发生，包含性已保证
        return path.as_posix()
    return rel.as_posix()


def _human_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB"):
        value /= 1024.0
        if value < 1024.0 or unit == "GB":
            return f"{value:.1f} {unit}"
    return f"{value:.1f} GB"  # pragma: no cover - 循环总会 return


def _decode(raw: bytes) -> tuple[str, bool]:
    """按 UTF-8 解码；不是合法 UTF-8 时替换并**返回标记**。

    静默替换是最坏的一种：模型读到的内容里夹着 `\ufffd`，它会以为原文就是这样，
    从而引用出一个不存在的字符。所以这里必须把「替换过」这件事传出去，
    由调用方在正文里明确写一句提示。
    """
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace"), True


def _require_regular_file(path: Path, display: str) -> None:
    """只允许普通文件。

    没有这一条，`read_file("/root/dev/zero")` 会无限返回、`/root/fifo` 会一直阻塞
    到超时 —— 两者都表现为「服务卡住」，而根因和「路径」这件事毫无关系，最难查。
    """
    try:
        info = path.stat()
    except FileNotFoundError as exc:
        raise FileAccessError(f"文件不存在：{display}") from exc
    except OSError as exc:
        raise FileAccessError(f"读不了 {display}：{type(exc).__name__}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise FileAccessError(f"{display} 不是普通文件（可能是目录、设备或管道），不读它。")


def _read_bytes(path: Path, display: str) -> bytes:
    """读文件内容。

    带 `O_NOFOLLOW`：`resolve()` 与 `open()` 之间有一小段时间，符号链接可以被换掉
    （TOCTOU）。单用户本机应用基本碰不到，但加一个 flag 就挡掉了，而且失败时
    报的错能直接说明是「变成了符号链接」，不必去猜。
    """
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise FileAccessError(f"打不开 {display}：{type(exc).__name__}: {exc}") from exc
    try:
        with os.fdopen(fd, "rb") as handle:
            return handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise FileAccessError(f"读 {display} 时出错：{type(exc).__name__}: {exc}") from exc


# ------------------------------------------------------------------ 工具 1：列表


def list_directory(root: Path, path: str = ".", depth: int = 1) -> FileOutcome:
    """列目录树，每行「类型 + 大小 + 名字」，最多 `depth` 层。"""
    target = resolve_in_root(root, path)
    if not target.is_dir():
        raise FileAccessError(f"{path or '.'} 不是目录。想知道它是什么内容，请用 read_file。")

    level_limit = max(1, min(int(depth), MAX_LIST_DEPTH))
    lines: list[str] = [f"{_relative_display(target, root) or '.'}/"]
    count = 0
    truncated = False

    stack: list[tuple[Path, int]] = [(target, 1)]
    while stack:
        # 列一个巨大的目录树是这一层最慢的操作（比读文件慢得多），所以它也要能停。
        if _deadline_passed():
            lines.append(f"{chr(0x2026)} 到时间上限就停了，剩下的目录没有列出。")
            break
        directory, level = stack.pop(0)
        try:
            entries = sorted(directory.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError as exc:
            lines.append(f"{'  ' * level}! 读不了这个目录：{type(exc).__name__}")
            continue
        for entry in entries:
            if count >= MAX_LIST_ENTRIES:
                truncated = True
                break
            if entry.name in IGNORED_DIR_NAMES:
                continue
            indent = "  " * level
            if entry.is_symlink() and not _is_within(entry.resolve(), root.resolve()):
                # 指向外面的链接：既不列进去，也不悄悄当普通文件。
                lines.append(f"{indent}[LINK] {entry.name}（指向工作目录之外，已跳过）")
                count += 1
                continue
            if entry.is_dir():
                lines.append(f"{indent}[DIR] {entry.name}/")
                count += 1
                if level < level_limit:
                    stack.append((entry, level + 1))
            else:
                try:
                    size = entry.stat().st_size
                except OSError:
                    size = 0
                lines.append(f"{indent}[FILE] {_human_size(size)} {entry.name}")
                count += 1
        if truncated:
            break

    if truncated:
        lines.append(
            f"（只列了前 {MAX_LIST_ENTRIES} 个条目。目录太大，用 path 指定子目录，"
            "或把 depth 调小。）"
        )
    return FileOutcome(
        content="\n".join(lines),
        data={
            "path": _relative_display(target, root) or ".",
            "entries": count,
            "depth": level_limit,
            "truncated": truncated,
        },
    )


# ------------------------------------------------------------------ 工具 2：读取


def read_file(
    root: Path,
    path: str,
    offset: int = 1,
    limit: int = MAX_READ_LINES,
) -> FileOutcome:
    """按行读文件，正文带行号（`行号<TAB>内容`），支持 `offset` / `limit` 翻页。

    正文最后一条说明里带**整份文件**的 sha256 前 12 位：`write_file` 的
    `mode="overwrite"` 要用它当 `expected_hash`。写在正文而不是 `data` 里，
    是因为模型只能看到正文。
    """
    target = resolve_in_root(root, path)
    display = _relative_display(target, root) or path
    _require_regular_file(target, display)

    if offset < 1:
        raise FileAccessError(f"offset 从 1 开始计数，收到的是 {offset}。")
    if limit < 1:
        raise FileAccessError(f"limit 必须大于 0，收到的是 {limit}。")
    line_limit = min(int(limit), MAX_READ_LINES)

    raw = _read_bytes(target, display)
    if len(raw) > MAX_FILE_BYTES:
        raise FileAccessError(
            f"{display} 超过单次读取上限（{_human_size(MAX_FILE_BYTES)}）。"
            "请改用 search_files 找到相关位置，或用 offset/limit 分段读。"
        )

    text, replaced = _decode(raw)
    lines = text.splitlines()
    total = len(lines)
    start = offset - 1
    if start >= total:
        raise FileAccessError(
            f"{display} 只有 {total} 行，offset={offset} 已经超出末尾。"
            "改成 1 从头读，或先 list_directory 确认文件大小。"
        )
    end = min(start + line_limit, total)
    numbered = [f"{index}\t{lines[index - 1]}" for index in range(start + 1, end + 1)]

    notes: list[str] = []
    # 哈希必须出现在**正文**里，不能只放进 `data`：`data` 不会进入给模型的
    # `role="tool"` 消息（见 `ToolResult.to_tool_message()`），于是
    # `write_file(mode="overwrite")` 要的 `expected_hash` 就成了模型永远拿不到
    # 的东西 —— 那条路径会对任何已存在的文件必然失败。放第一行是因为它是整份
    # 文件的属性，与「读到第几行」无关，跟着正文尾巴会让人以为只对这几行有效。
    notes.append(f"（整份文件的 sha256：{_digest(raw)}，整份覆盖它时作为 expected_hash 传入）")
    remaining = total - end
    if remaining > 0:
        notes.append(f"（还有 {remaining} 行未显示，用 offset={end + 1} 继续读）")
    if replaced:
        notes.append("（该文件含非 UTF-8 字节，无法解码的部分已用 \ufffd 代替）")

    content = "\n".join(numbered + notes)
    return FileOutcome(
        content=content,
        data={
            "path": display,
            "total_lines": total,
            "offset": offset,
            "returned_lines": end - start,
            "remaining_lines": remaining,
            "bytes": len(raw),
            "encoding_replaced": replaced,
        },
    )


# ------------------------------------------------------------------ 工具 3：搜索


def _validate_pattern(pattern: str) -> str:
    """`glob` 模式本身也能越界（`../../**/*.md`），所以它也要过一遍检查。"""
    text = (pattern or "").strip()
    if not text:
        raise FileAccessError("pattern 不能是空的。例如 **/*.md 或 *.pdf。")
    if "\x00" in text:
        raise FileAccessError("pattern 里有空字节，不是合法模式。")
    if text.startswith(("/", "\\")) or (len(text) > 1 and text[1] == ":"):
        raise FileAccessError(f"pattern 只能是相对模式，不要带盘符或开头的斜杠：{text}")
    parts = text.replace("\\", "/").split("/")
    if any(part == ".." for part in parts):
        raise FileAccessError(f"pattern 里不能用 ..：{text}。用 root 参数指定子目录。")
    return text


def search_files(
    root: Path,
    pattern: str,
    path: str = ".",
    max_results: int = DEFAULT_SEARCH_RESULTS,
) -> FileOutcome:
    """按 glob 模式找文件，返回匹配的**相对路径**列表。"""
    text = _validate_pattern(pattern)
    base = resolve_in_root(root, path)
    if not base.is_dir():
        raise FileAccessError(f"{path or '.'} 不是目录，没法在它下面搜索。")

    limit = max(1, min(int(max_results), MAX_SEARCH_RESULTS))
    matches: list[str] = []
    truncated = False
    try:
        for candidate in base.glob(text):
            if len(matches) >= limit:
                truncated = True
                break
            if candidate.name in IGNORED_DIR_NAMES:
                continue
            try:
                if candidate.is_symlink() and not _is_within(candidate.resolve(), root.resolve()):
                    continue
                if not candidate.is_file():
                    continue
            except OSError:
                continue
            relative = candidate.relative_to(base)
            if any(part in IGNORED_DIR_NAMES for part in relative.parts[:-1]):
                continue
            matches.append(_relative_display(candidate, root))
    except OSError as exc:
        raise FileAccessError(f"搜索 {text} 时出错：{type(exc).__name__}: {exc}") from exc

    matches.sort()
    if not matches:
        return FileOutcome(
            content=f"在 {_relative_display(base, root) or '.'}/ 下没有匹配 {text} 的文件。",
            data={"pattern": text, "root": _relative_display(base, root) or ".", "count": 0},
        )

    lines = [f"匹配 {text} 的文件（{len(matches)} 个）："]
    lines.extend(matches)
    if truncated:
        lines.append(f"（只返回了前 {limit} 个，用 max_results 或 root 缩小范围）")
    return FileOutcome(
        content="\n".join(lines),
        data={
            "pattern": text,
            "root": _relative_display(base, root) or ".",
            "count": len(matches),
            "truncated": truncated,
        },
    )


# --------------------------------------------------------------- 工具 3b：搜内容


def _validate_regex(pattern: str) -> re.Pattern[str]:
    """把模型给的 pattern 编译成正则，失败时给一句能照着改的话。

    这里的报错文案值钱：`re.error` 原文是 `missing ), unterminated subpattern`，
    模型看到它不一定能联想到「你想搜 `(aaa)` 这种普通文本，得转义」。所以除了原文
    还附一条最常见的成因 —— 想搜普通文本却带上了元字符。
    """
    raw = (pattern or "").strip()
    if not raw:
        raise FileAccessError("pattern 不能是空的。想找某个词就直接写那个词，例如 TODO。")
    if "\x00" in raw:
        raise FileAccessError("pattern 里有空字节，不是合法正则。")
    try:
        return re.compile(raw)
    except re.error as exc:
        raise FileAccessError(
            f"正则写错了：{exc}。如果只是想搜一段普通文本，记得转义这几个字符："
            f". * + ? ( ) [ ] {{ }} | ^ $ \\"
        ) from exc


def _validate_glob(glob: str) -> str:
    """`search_content` 的 `glob` 过滤，空串表示「不筛」。

    复用 `_validate_pattern` 的越界检查：`../../*.md` 这种模式同样能绕出工作目录。
    """
    raw = (glob or "").strip()
    if not raw:
        return ""
    return _validate_pattern(raw)


def _read_text_for_grep(path: Path) -> str | None:
    """读一个待搜文件并解码；判定是二进制时返回 `None`。

    **只开一次文件**：先读 8 KB 嗅探、判定是文本再读剩下的。反过来做（先整份读
    进来再看有没有 NUL）会把时间浪费在图片和 `.pyc` 上 —— 工作目录里这类文件
    不少，而且往往正是最大的那几个。

    判定二进制为什么用 NUL 而不是「UTF-8 解码失败」：GBK 存的中文文件解码会抛，
    但它是文本，跳过它等于**搜不到还不说**。NUL 更可靠，代价只是漏掉极少数恰好
    前 8 KB 没有 NUL 的二进制文件 —— 它们随后解码成含 U+FFFD 的文本，匹配照样
    能发生，只是显示难看。

    超上限的文件返回 `None` 之外的信息由调用方从 `data` 里区分，这里不管：
    它只负责「能读就读，读不了就明说读不了」。
    """
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        raise FileAccessError(f"打不开 {path.name}：{type(exc).__name__}: {exc}") from exc
    try:
        with os.fdopen(fd, "rb") as handle:
            head = handle.read(GREP_SNIFF_BYTES)
            if b"\x00" in head:
                return None
            rest = handle.read(MAX_GREP_FILE_BYTES + 1)
    except OSError as exc:
        raise FileAccessError(f"读 {path.name} 时出错：{type(exc).__name__}: {exc}") from exc
    raw = head + rest
    if len(raw) > MAX_GREP_FILE_BYTES:
        raise FileAccessError(f"{path.name} 超过 {_human_size(MAX_GREP_FILE_BYTES)} 了。")
    body, _replaced = _decode(raw)
    return body


def _clip_line(line: str) -> str:
    """去掉行尾空白（含 `\r`），超长截断。

    只去掉行尾、不去掉行首：缩进在代码里是有信息的（看得出在哪个块里），
    而压缩过的 JS 一行几万字符才是真问题。
    """
    body = line.rstrip()
    if len(body) <= MAX_GREP_LINE_CHARS:
        return body
    return body[:MAX_GREP_LINE_CHARS] + "…"


def _iter_files(base: Path, root: Path) -> Iterator[tuple[Path, Path]]:
    """遍历 `base` 下的普通文件，产出 `(显示用路径, 实际打开路径)`。

    用 `os.walk` 而不是 `base.rglob("*")`：`rglob` 没法剪枝，工作目录里有一个
    `node_modules` 就会把里面几万个文件全枚举出来再逐个过滤 —— 慢，而且白白
    把线程占着。`os.walk` 的 `dirnames` 是**原地修改生效**的，这是它剪枝的方式。

    `followlinks=False` 顺带解决了一件事：符号链接指向的目录不会被展开，
    所以「`root` 里放一个指向 `/` 的软链」不会让搜索跑遍整个文件系统。

    ## 为什么要把两个路径分开

    `_read_text_for_grep` 用 `O_NOFOLLOW` 打开，防的是「校验完到打开之间被换成
    链接」这类竞态。代价是拿链接本身去 `open` 会直接 ELOOP —— 而指向工作目录
    **内部**的链接是正常用法（`alias.md -> notes.md`），不该被当成越界丢掉。
    所以内部链接拆成「显示 `alias.md`、打开 `notes.md`」两件事：显示的那个是
    目录里真实存在的名字，模型拿它去 `read_file` 也读得到；打开的那个是真实
    路径，`O_NOFOLLOW` 依然守得住。指向外面的链接在遍历阶段就丢掉，走不到打开。
    """
    root_resolved = root.resolve()
    for current, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIR_NAMES)
        for filename in sorted(filenames):
            walked = Path(current) / filename
            try:
                if walked.is_symlink():
                    target = walked.resolve()
                    if not _is_within(target, root_resolved) or not target.is_file():
                        continue
                    yield walked, target
                    continue
                if not walked.is_file():
                    continue
            except OSError:
                continue
            yield walked, walked


def search_content(
    root: Path,
    pattern: str,
    path: str = ".",
    glob: str = "",
    max_results: int = DEFAULT_GREP_RESULTS,
) -> FileOutcome:
    """在文本文件里按正则搜内容，按文件分组返回「行号: 行内容」。

    ## 为什么是「先按文件名分组」而不是 `path:line: text`

    `path:line: text` 是 grep 的默认格式，人熟悉，但它有一个真实的二义性：
    路径里本来就可以有冒号（Windows 的 `C:\a`、Unix 文件名里带 `:`），模型读到
    `a:b:3: x` 时没法可靠地切回去。而模型接下来要做的事是「照这个路径去
    `read_file`」—— 切错了就是一次注定的失败调用。分组写法没有这个问题，顺带
    也好读：同一个文件里的多行挨在一起。

    ## 结果不完整时必须说出来

    三条路会让结果不完整：到 `max_results` 上限、到截止时刻、跳过了一些文件。
    每一条都在正文里单独写一句 —— 模型看到「搜了 12 个文件、没有匹配」会得出
    「这个仓库里没有」的结论，而如果实际只搜了 12 个里的 3 个，那就是一个会被
    用户当成事实的错误答案。
    """
    regex = _validate_regex(pattern)
    base = resolve_in_root(root, path)
    if not base.is_dir():
        raise FileAccessError(f"{path or '.'} 不是目录，没法在它下面搜内容。")
    glob_pattern = _validate_glob(glob)
    limit = max(1, min(int(max_results), MAX_GREP_RESULTS))

    # (相对路径, 行号, 行内容) —— 保持遍历顺序，渲染时再按文件分组。
    hits: list[tuple[str, int, str]] = []
    files_scanned = 0
    files_skipped_binary = 0
    files_skipped_large = 0
    truncated = False
    timed_out = False

    for walked, candidate in _iter_files(base, root):
        if len(hits) >= limit:
            truncated = True
            break
        if _deadline_passed():
            timed_out = True
            break
        if glob_pattern and not fnmatch.fnmatch(walked.name, glob_pattern):
            continue
        try:
            if candidate.stat().st_size > MAX_GREP_FILE_BYTES:
                # 先看大小再读：5 MB 以上的文件连打开都不必，直接记一笔跳过。
                files_skipped_large += 1
                continue
            body = _read_text_for_grep(candidate)
        except FileAccessError:
            continue
        if body is None:
            files_skipped_binary += 1
            continue
        files_scanned += 1
        display = _relative_display(walked, root)
        for lineno, line in enumerate(body.splitlines(), start=1):
            if not regex.search(line):
                continue
            hits.append((display, lineno, _clip_line(line)))
            if len(hits) >= limit:
                truncated = True
                break
        if truncated:
            break
        if _deadline_passed():
            timed_out = True
            break

    scope = _relative_display(base, root) or "."
    data: dict[str, Any] = {
        "pattern": regex.pattern,
        "root": scope,
        "count": len(hits),
        "files": files_scanned,
        "truncated": truncated,
        "timed_out": timed_out,
        "skipped_binary": files_skipped_binary,
        "skipped_large": files_skipped_large,
    }

    notes: list[str] = []
    if truncated:
        notes.append(f"只返回了前 {limit} 处，用 glob 或 path 缩小范围")
    if timed_out:
        notes.append("到时间上限就停了，后面的文件没搜，结果可能不完整")
    if files_skipped_binary:
        notes.append(f"跳过 {files_skipped_binary} 个二进制文件")
    if files_skipped_large:
        notes.append(f"跳过 {files_skipped_large} 个超过 {_human_size(MAX_GREP_FILE_BYTES)} 的文件")

    if not hits:
        headline = (
            f"在 {scope}/ 下搜了 {files_scanned} 个文本文件，没有匹配 {regex.pattern} 的内容。"
        )
        body = headline + ("（" + "；".join(notes) + "）" if notes else "")
        return FileOutcome(content=body, data=data)

    # 按文件分组，保持首次出现的顺序（同一文件的行天然连续且有序）。
    grouped: dict[str, list[tuple[int, str]]] = {}
    for display, lineno, line in hits:
        grouped.setdefault(display, []).append((lineno, line))

    lines = [
        f"匹配 {len(hits)} 处，分布在 {len(grouped)} 个文件"
        f"（搜了 {files_scanned} 个文本文件，pattern={regex.pattern}）："
    ]
    for display, entries in grouped.items():
        lines.append(display)
        lines.extend(f"  {lineno}: {line}" for lineno, line in entries)
    if notes:
        lines.append("（" + "；".join(notes) + "）")
    return FileOutcome(content="\n".join(lines), data=data)


__all__ = [
    "DEFAULT_GREP_RESULTS",
    "DEFAULT_SEARCH_RESULTS",
    "GREP_TIMEOUT_S",
    "MAX_GREP_FILE_BYTES",
    "MAX_GREP_LINE_CHARS",
    "MAX_GREP_RESULTS",
    "FileAccessError",
    "FileOutcome",
    "IGNORED_DIR_NAMES",
    "LIST_TIMEOUT_S",
    "MAX_FILE_BYTES",
    "MAX_LIST_DEPTH",
    "MAX_LIST_ENTRIES",
    "MAX_READ_LINES",
    "MAX_SEARCH_RESULTS",
    "READ_TIMEOUT_S",
    "SEARCH_TIMEOUT_S",
    "list_directory",
    "read_file",
    "resolve_in_root",
    "search_content",
    "search_files",
]

# ---------------------------------------------------------------- 工具 4：写入

#: 单次写入的内容上限。和读取用同一个数：能读多大就能写多大，不必记两套规则。
MAX_WRITE_BYTES: Final[int] = MAX_FILE_BYTES

#: 内容哈希在工具参数与结果里只出现前 12 位（48 bit）。碰撞概率远低于「模型抄错一位」，
#: 而完整 64 位十六进制模型几乎必然会抄漏。
HASH_LEN: Final[int] = 12

WRITE_TIMEOUT_S: Final[float] = 10.0
EDIT_TIMEOUT_S: Final[float] = 10.0
DELETE_TIMEOUT_S: Final[float] = 10.0


def _digest(raw: bytes) -> str:
    """内容哈希的前 12 位。写操作的「版本号」就是它。"""
    return hashlib.sha256(raw).hexdigest()[:HASH_LEN]


def _to_lf(text: str) -> str:
    """把 CRLF / CR 归一到 LF。

    **匹配和写入都必须先归一**：Windows 上的文件是 CRLF，而模型传进来的
    `old_string` 是 LF。不归一会得到「文件里明明有这行，工具却说找不到」，
    而根因是行尾 —— 用户和模型都无从判断。写入也统一用 LF：同一份内容在
    Windows 和 Linux 上得到同一个哈希，版本守卫才有意义。
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _existing_digest(target: Path, display: str) -> str | None:
    """目标当前内容的哈希；文件不存在返回 `None`。"""
    if not target.exists():
        return None
    _require_regular_file(target, display)
    return _digest(_read_bytes(target, display))


def _check_parent(target: Path, display: str) -> None:
    """写入前确认父目录存在且是目录。

    不自动 `mkdir -p`：模型传 `a/b/c.txt` 时,到底该建 `a/b` 还是它打错了路径,
    我们猜不出来。让父目录缺失变成一个明确的错误,模型会先 `list_directory` 确认。
    """
    parent = target.parent
    if not parent.exists():
        raise FileAccessError(
            f"目录不存在：{parent.as_posix()}。先确认路径，或用 list_directory 看看有哪些目录。"
        )
    if not parent.is_dir():
        raise FileAccessError(f"{parent.as_posix()} 不是目录，不能在里面建文件。")


def _atomic_write(target: Path, data: bytes, display: str) -> None:
    """先写同目录临时文件再 `os.replace`，避免「写了一半」留下残缺文件。

    临时文件必须和目标同目录（跨盘 `os.replace` 会抛 OSError），并且要在
    `finally` 里清掉 —— 写失败后留下 `.tmp` 残骸，下一次写入就可能读到它。
    """
    tmp = target.with_name(f".{target.name}.tmp")
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
        os.replace(tmp, target)
    except OSError as exc:
        raise FileAccessError(f"写 {display} 失败：{type(exc).__name__}: {exc}") from exc
    finally:
        if tmp.exists():
            with contextlib.suppress(OSError):
                tmp.unlink()


def write_file(
    root: Path,
    path: str,
    content: str,
    mode: str = "create",
    expected_hash: str | None = None,
) -> FileOutcome:
    """写一个文件。`mode="create"` 拒绝覆盖已存在的文件。

    `mode="overwrite"` **必须**带上 `expected_hash`（先 `read_file` 拿到）。
    这不是多此一举的仪式：用户让 agent 改代码时，常见的情况是 agent 读了文件 →
    用户自己又改了一行 → agent 写回，用户的改动被静默覆盖且事后无人知道。
    带上哈希之后变成「工具报错 → 模型重新读 → 模型看到用户的新改动」。
    """
    if mode not in ("create", "overwrite"):
        raise FileAccessError(f"mode 只能是 create 或 overwrite，收到的是 {mode!r}。")

    payload = _to_lf(content).encode("utf-8")
    if len(payload) > MAX_WRITE_BYTES:
        raise FileAccessError(
            f"内容超过单次写入上限（{_human_size(MAX_WRITE_BYTES)}），收到 "
            f"{_human_size(len(payload))}。分几次写，或先用 edit_file 改已有文件。"
        )

    target = resolve_in_root(root, path)
    display = _relative_display(target, root) or path
    _check_parent(target, display)
    previous = _existing_digest(target, display)

    if previous is not None and mode == "create":
        raise FileAccessError(
            f"{display} 已经存在。要改它请用 edit_file 做局部替换；"
            f"确实要整份覆盖就先 read_file 拿到 sha256，再用 mode=overwrite 带上 expected_hash。"
        )
    if previous is not None and expected_hash is None:
        raise FileAccessError(
            f"{display} 已经存在，但你没给 expected_hash。先 read_file 读一遍，"
            f"把正文末尾那句「整份文件的 sha256」里的 12 位原样传进来 —— "
            f"这是为了防止覆盖掉这期间别人对它的修改。"
        )
    if previous is not None and expected_hash != previous:
        raise FileAccessError(
            f"{display} 的内容已经变了（你读的是旧版本）。文件现在的 sha256 是 {previous}，"
            f"你给的是 {expected_hash}。重新 read_file 一次拿到新的哈希，确认最新内容后再改。"
        )

    _atomic_write(target, payload, display)
    return FileOutcome(
        content=(
            f"已{'创建' if previous is None else '覆盖'} {display}"
            f"（{_human_size(len(payload))}，sha256={_digest(payload)}）"
        ),
        data={
            "path": display,
            "operation": "create" if previous is None else "update",
            "bytes": len(payload),
            "sha256": _digest(payload),
        },
    )


def edit_file(
    root: Path,
    path: str,
    old_string: str,
    new_string: str,
    replace_all: bool = False,
) -> FileOutcome:
    """把文件里的 `old_string` 替换成 `new_string`。

    `old_string` 必须**唯一匹配**（除非 `replace_all=True`）：多处命中时拒绝执行，
    让模型带上更多上下文重来。「随便改第一处」在代码里是灾难 —— 改错一行不留痕迹。

    唯一匹配本身就是一层版本校验：内容被改过之后往往就匹配不上了。但它的报错
    会和「你写错了 old_string」混在一起，所以额外把当前内容的 sha256 一起返回，
    让模型能自己判断是哪种情况。
    """
    if not old_string:
        raise FileAccessError("old_string 不能是空的。要新建文件请用 write_file。")

    target = resolve_in_root(root, path)
    display = _relative_display(target, root) or path
    _require_regular_file(target, display)

    raw = _read_bytes(target, display)
    if len(raw) > MAX_FILE_BYTES:
        raise FileAccessError(
            f"{display} 超过单次编辑上限（{_human_size(MAX_FILE_BYTES)}）。"
            "先确认要改的位置，再用更小的文件或分段处理。"
        )
    text, replaced_encoding = _decode(raw)
    normalized = _to_lf(text)
    needle = _to_lf(old_string)
    replacement = _to_lf(new_string)

    hits = normalized.count(needle)
    if hits == 0:
        raise FileAccessError(
            f"{display} 里找不到 old_string。注意它现在的内容哈希是 {_digest(raw)}："
            "如果这个值和上次读到的不一样，说明文件已经被改过，请重新 read_file。"
        )
    if hits > 1 and not replace_all:
        raise FileAccessError(
            f"old_string 在 {display} 里出现了 {hits} 次，无法确定要改哪一处。"
            "多带几行上下文让它唯一，或者设 replace_all=true 全部替换。"
        )

    updated = (
        normalized.replace(needle, replacement)
        if replace_all
        else normalized.replace(needle, replacement, 1)
    )
    payload = updated.encode("utf-8")
    if len(payload) > MAX_WRITE_BYTES:
        raise FileAccessError(
            f"改完之后有 {_human_size(len(payload))}，超过单次写入上限"
            f"（{_human_size(MAX_WRITE_BYTES)}）。"
        )

    _atomic_write(target, payload, display)
    changed = hits if replace_all else 1
    return FileOutcome(
        content=(
            f"已修改 {display}：替换了 {changed} 处"
            f"（{_human_size(len(raw))} → {_human_size(len(payload))}，"
            f"sha256={_digest(payload)}）"
            + ("（原文件含非 UTF-8 字节，重写后已用 \ufffd 代替）" if replaced_encoding else "")
        ),
        data={
            "path": display,
            "replacements": changed,
            "bytes": len(payload),
            "sha256": _digest(payload),
        },
    )


def delete_file(root: Path, path: str) -> FileOutcome:
    """删一个文件。**不删目录。**

    `shutil.rmtree` 的误删范围太大：模型把 `path` 写成工作目录根，就是整棵树没了，
    而且 git 之外无从恢复。要删目录请用户自己动手。
    """
    target = resolve_in_root(root, path)
    display = _relative_display(target, root) or path
    if target.is_dir():
        raise FileAccessError(
            f"{display} 是目录。这个工具只删单个文件，不删目录 —— 删目录请你自己操作。"
        )
    _require_regular_file(target, display)
    size = target.stat().st_size
    try:
        target.unlink()
    except OSError as exc:
        raise FileAccessError(f"删 {display} 失败：{type(exc).__name__}: {exc}") from exc
    return FileOutcome(
        content=f"已删除 {display}（原有 {_human_size(size)}）",
        data={"path": display, "bytes": size, "deleted": True},
    )

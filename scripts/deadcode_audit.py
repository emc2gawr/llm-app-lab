#!/usr/bin/env python3
"""W12-A1：前端死代码复核（只读，不改任何文件）。

## 为什么需要它

`web/src/` 里有大量从 assistant-ui 搬过来的组件，真正被入口引用的只是其中一部分。
只看 `ls` 或凭印象删文件是不可接受的：一个文件可能被**间接**引用（A 引 B、B 引 C），
也可能被动态 `import()` 引用。这个脚本从两个真实入口出发做可达性遍历，把「没人
走得到」的文件列出来，并给出可复跑的量化数字。

## 判定方式

1. 从 `web/src/main.tsx`（聊天）与 `web/src/console/main.tsx`（控制台）出发；
2. 每个文件里的 import 都被解析一次，支持本仓的两种写法：
   - 相对路径 `./x` / `../x`；
   - 别名 `@/x` → `web/src/x`；
   - 目录形式（`./x` 其实指 `./x/index.ts`）；
3. 走不到的模块 = 死代码；
4. 另外两栏输出是为了排查误报：
   - 「只被 1 处引用」：可合并候选（**不等于**可以删）；
   - 「computed 动态 import」：`import(变量)` 这种，人工确认后再删。

## 怎么用它

```bash
python3 scripts/deadcode_audit.py          # 打印报告
python3 scripts/deadcode_audit.py --json   # 机器可读（给 CI / 对比用）
```

脚本**永远返回 0**：它是一份报告，不是门禁。想让它当门禁，自己比对 `--json` 的
`dead` 数量。
"""

from __future__ import annotations

import json
import re
import sys
from collections import deque
from pathlib import Path

#: 入口不止 `src/main.tsx`：控制台是独立 Vite 入口（决策 A1），漏掉它会把
#: 整个控制台误判成死代码。
ENTRIES: tuple[str, ...] = ("main.tsx", "console/main.tsx")

#: 参与遍历的扩展名。`.css` 不在内：它们由 Vite 打包，不参与模块可达性。
EXTS: tuple[str, ...] = (".ts", ".tsx", ".js", ".jsx", ".mjs")

IMPORT_RE = re.compile(
    r"""(?:from\s*|import\s*\(\s*|require\s*\(\s*|^\s*import\s+)['"]([^'"]+)['"]""",
    re.MULTILINE,
)

#: `import(变量)` / `import(表达式)`：无法静态解析，单独告警，人工确认。
COMPUTED_IMPORT_RE = re.compile(r"""import\s*\(\s*([^'")][^)]*)\)""")


def repo_root() -> Path:
    """脚本在 `scripts/` 下，仓库根是它的上一级。"""
    return Path(__file__).resolve().parents[1]


def walk(src: Path) -> list[Path]:
    return sorted(p for p in src.rglob("*") if p.is_file() and p.suffix in EXTS)


def candidates(base: Path):
    yield base
    for ext in EXTS:
        yield Path(str(base) + ext)
    for ext in EXTS:
        yield base / f"index{ext}"


def resolve(spec: str, importer: Path, src: Path, known: set[Path]) -> Path | None:
    """把一条 import 说明符解析成一个已知源文件；第三方包 / css 返回 None。"""
    if spec.startswith("@/"):
        base = (src / spec[2:]).resolve()
    elif spec.startswith("."):
        base = (importer.parent / spec).resolve()
    else:
        return None
    for candidate in candidates(base):
        if candidate in known:
            return candidate
    return None


def line_count(path: Path) -> int:
    with path.open("rb") as fh:
        return sum(1 for _ in fh)


def collect(src: Path) -> tuple[list[Path], dict[Path, set[Path]], dict[Path, set[Path]]]:
    """返回（所有文件, 正向图, 反向图）。"""
    files = walk(src)
    known = set(files)
    graph: dict[Path, set[Path]] = {f: set() for f in files}
    reverse: dict[Path, set[Path]] = {f: set() for f in files}
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        for spec in IMPORT_RE.findall(text):
            target = resolve(spec, f, src, known)
            if target is None:
                continue
            graph[f].add(target)
            if target != f:
                reverse[target].add(f)
    return files, graph, reverse


def reachable(entries: list[Path], graph: dict[Path, set[Path]]) -> set[Path]:
    seen: set[Path] = set()
    queue = deque(entries)
    while queue:
        current = queue.popleft()
        if current in seen or current not in graph:
            continue
        seen.add(current)
        queue.extend(graph[current])
    return seen


def computed_imports(src: Path, files: list[Path]) -> list[tuple[Path, str]]:
    found: list[tuple[Path, str]] = []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        for match in COMPUTED_IMPORT_RE.finditer(text):
            fragment = match.group(1).strip()
            if fragment.startswith(("'", '"', "`")):
                continue
            found.append((f, fragment))
    return found


def main() -> int:
    root = repo_root()
    src = root / "web" / "src"
    if not src.is_dir():
        print(f"找不到 {src}，请在仓库里运行", file=sys.stderr)
        return 2

    files, graph, reverse = collect(src)
    entries = [src / e for e in ENTRIES]
    missing = [e for e in entries if e not in graph]
    if missing:
        print("入口不存在：" + ", ".join(str(m) for m in missing), file=sys.stderr)
        return 2

    live = reachable(entries, graph)
    dead = [f for f in files if f not in live]
    dead_lines = sum(line_count(f) for f in dead)
    single = sorted((f for f in files if len(reverse[f]) == 1 and f not in dead), key=str)
    dynamic = computed_imports(src, files)

    if "--json" in sys.argv[1:]:
        payload = {
            "files": len(files),
            "live": len(live),
            "dead": [str(f.relative_to(src)) for f in dead],
            "dead_lines": dead_lines,
            "single_ref": {
                str(f.relative_to(src)): str(next(iter(reverse[f])).relative_to(src))
                for f in single
            },
            "computed_imports": [
                {"file": str(f.relative_to(src)), "expr": expr} for f, expr in dynamic
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    print(f"## 源文件 {len(files)}；入口可达 {len(live)}；不可达（死代码）{len(dead)}")
    print(f"## 死代码行数 {dead_lines}")

    by_dir: dict[str, list[Path]] = {}
    for f in dead:
        by_dir.setdefault(str(f.parent.relative_to(src)) or ".", []).append(f)
    if by_dir:
        print("\n### 死代码按目录")
        for directory in sorted(by_dir):
            group = sorted(by_dir[directory], key=lambda p: p.name)
            total = sum(line_count(p) for p in group)
            print(f"- {directory}/：{len(group)} 文件 / {total} 行")
            shown = group if len(group) <= 10 else group[:3]
            for path in shown:
                print(f"    {path.name} ({line_count(path)})")
            if len(group) > 10:
                print(f"    …… 其余 {len(group) - 3} 个")

    if single:
        print("\n### 只被 1 处引用（可合并候选，不等于可删）")
        for f in single:
            parent = next(iter(reverse[f]))
            print(f"- {f.relative_to(src)}  <- {parent.relative_to(src)}")

    if dynamic:
        print("\n### computed 动态 import（无法静态解析，删前人工确认）")
        for f, expr in dynamic:
            print(f"- {f.relative_to(src)}: import({expr})")
    else:
        print("\n### computed 动态 import：无")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

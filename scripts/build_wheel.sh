#!/usr/bin/env bash
# W8-A2：构建「带前端产物」的分发包。
#
# 为什么需要这个脚本，而不是直接 `uv build`：
#
#   `web/dist` 是 vite 的构建产物、gitignore 的，`uv build` 打 wheel 时
#   它根本不在包里 —— 于是 pip install 出来的版本后端起得来、`/app/` 却 404，
#   用户看到的是「装好了但页面打不开」。这是最容易被误判成「装错了」的静默失败。
#
#   所以必须在打包**之前**把产物拷进模块目录（`src/lab/web_dist/`），
#   uv_build 会跟着 wheel 一起打进去（已实测：10 个文件一个不少）。
#
# 两件事必须成对做，否则就是白装一次：
#   1. 拷 `web/dist` -> `src/lab/web_dist/`（本脚本做）
#   2. `paths.web_assets_dir()` 在安装版下指 `lab/web_dist`（paths.py 做，已实现）
#
# 用法：
#   scripts/build_wheel.sh                # 重建前端 + 拷产物 + 打包（推荐）
#   scripts/build_wheel.sh --skip-web     # 复用现有 web/dist（CI 里已单独构建过时用）
#   scripts/build_wheel.sh --rebuild-web  # 显式重建（等价于默认行为）
#
# 默认**重建前端**是刻意的：`web/dist` 是 gitignore 的，很容易出现
# 「改了 web/src，忘了 build，然后打出一个装着旧页面的包」—— 而这个包
# 装上去看起来一切正常，只有页面是旧的。宁可多花 10 秒。

set -euo pipefail

cd "$(dirname "$0")/.." || exit 1

SKIP_WEB=0
for arg in "$@"; do
  case "$arg" in
    --skip-web) SKIP_WEB=1 ;;
    --rebuild-web) SKIP_WEB=0 ;;
    -h | --help)
      # 只印文件头的用法注释（第 2 行到最后一个 `# ` 行）。范围写死上下界
      # 会把 `set -euo pipefail` 也印出来 —— 原先 2,28p 就是这样。
      sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "未知参数：$arg（--help 看用法）" >&2
      exit 2
      ;;
  esac
done

# 目录名不在这里写死：从 `lab.paths` 取，避免脚本和 WEB_ASSETS_DIRNAME 漂移。
WEB_ASSETS_DIR="$(uv run --quiet python -c 'import lab.paths; print(lab.paths.WEB_ASSETS_DIRNAME)')"
DEST="src/lab/${WEB_ASSETS_DIR}"

echo "########## 1/4 构建前端 ##########"
if [ "$SKIP_WEB" = "1" ]; then
  echo "已指定 --skip-web，复用现有 web/dist"
  if [ ! -f web/dist/index.html ]; then
    echo "ERROR: web/dist/index.html 不存在，--skip-web 不成立" >&2
    exit 1
  fi
else
  # node 不在默认 PATH 上时（本机 WSL 装在 ~/.local/node）给一次兜底，
  # 避免报一句 "pnpm: 未找到命令" 让人去猜。
  if ! command -v pnpm > /dev/null 2>&1; then
    if [ -x "$HOME/.local/node/bin/pnpm" ]; then
      export PATH="$HOME/.local/node/bin:$PATH"
    else
      echo "ERROR: 找不到 pnpm。装 node 后重试，或用 --skip-web 复用已有的 web/dist。" >&2
      exit 1
    fi
  fi
  # VITE_BASE 必须是 /app/：后端把产物挂在 /app 下（`app.mount("/app", StaticFiles(...))`）。
  # 不设的话 index.html 里资源路径是 `/assets/xxx.js`，浏览器会去根路径找 → 整页白屏。
  # 这不是假设：本仓库现有 web/dist 里就是 `/app/assets/...`，改动它必须同步这里。
  ( cd web && VITE_BASE=/app/ pnpm exec vite build )
fi

# 产物路径自检：base 不对的话，打出来的包能装能起、页面一定白 —— 在构建期拦掉。
if ! grep -q '="/app/' web/dist/index.html; then
  echo "ERROR: web/dist/index.html 里的资源路径不是 /app/ 开头，打出来的包页面会白屏。" >&2
  echo "       构建前端时必须设 VITE_BASE=/app/（本脚本已设，说明 dist 是别的途径产的）。" >&2
  exit 1
fi

echo
echo "########## 2/4 拷贝产物到 ${DEST}/ ##########"
# 先删再拷：只覆盖不删的话，vite 换 hash 文件名后会留下上一版的孤儿文件，
# 打进包里就是 20 个文件、其中一半永远不会被引用。
rm -rf "$DEST"
mkdir -p "$DEST"
cp -R web/dist/. "$DEST/"

src_count="$(find web/dist -type f | wc -l)"
dst_count="$(find "$DEST" -type f | wc -l)"
echo "web/dist 文件数 = ${src_count}；${DEST} 文件数 = ${dst_count}"
if [ "$src_count" != "$dst_count" ]; then
  echo "ERROR: 拷贝前后文件数不一致（${src_count} != ${dst_count}）" >&2
  exit 1
fi

echo
echo "########## 3/4 uv build ##########"
rm -rf dist
uv build

echo
echo "########## 4/4 校验 wheel 内容 ##########"
# 这里刻意不用 `unzip -l`：WSL 默认不装 unzip，命令会失败，
# 而 `grep -c` 在空输入上返回 0 —— 于是「检查失败」被读成「包里没有 web_dist」。
# 用 python 的 zipfile 才没有这个歧义。
uv run --quiet python - "$WEB_ASSETS_DIR" <<'PY'
import glob
import sys
import tarfile
import zipfile
from pathlib import Path

assets_dirname = sys.argv[1]
src = Path("web") / "dist"
expected = {str(p.relative_to(src)) for p in src.rglob("*") if p.is_file()}

wheels = sorted(glob.glob("dist/*.whl"))
if not wheels:
    sys.exit("ERROR: 没有产出 wheel")

ok = True
for wheel in wheels:
    prefix = f"lab/{assets_dirname}/"
    with zipfile.ZipFile(wheel) as zf:
        got = {
            n[len(prefix) :]
            for n in zf.namelist()
            if n.startswith(prefix) and not n.endswith("/")
        }
    missing = sorted(expected - got)
    extra = sorted(got - expected)
    size_kb = Path(wheel).stat().st_size / 1024
    print(f"{wheel}  ({size_kb:.0f} KB)")
    print(f"  期望 {len(expected)} 个前端文件，包里 {len(got)} 个")
    if missing:
        print(f"  ERROR 缺失：{missing}")
        ok = False
    if extra:
        print(f"  ERROR 多余（上一版的孤儿文件）：{extra}")
        ok = False
    if not missing and not extra:
        print("  前端产物集合与 web/dist 完全一致")

for sdist in sorted(glob.glob("dist/*.tar.gz")):
    with tarfile.open(sdist) as tf:
        # 成员信息必须在 with 块内取完：TarFile 关掉之后 getmember() 会抛
        # "TarFile is closed"，而不是返回旧数据。
        inner = [m.name for m in tf.getmembers() if m.isfile() and f"src/lab/{assets_dirname}/" in m.name]
    print(f"{sdist}  前端文件 {len(inner)} 个")
    if len(inner) != len(expected):
        print(f"  ERROR sdist 里的前端文件数与 web/dist 不一致（{len(inner)} != {len(expected)}）")
        ok = False

if not ok:
    sys.exit(1)
print("\n校验通过：wheel 与 sdist 都带上了前端产物。")
PY

echo
echo "########## 完成 ##########"
ls -lh dist/
echo
echo "下一步验收（必须用干净 venv，editable 安装会掩盖路径问题）："
echo "  python -m venv /tmp/a2venv && /tmp/a2venv/bin/pip install dist/*.whl"
echo "  cd /tmp && LLM_API_KEY=sk-test /tmp/a2venv/bin/uvicorn lab.api.main:app --port 8000"
echo "  → http://127.0.0.1:8000/app/  应能看到页面"

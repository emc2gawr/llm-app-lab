#!/usr/bin/env bash
# 构建带前端产物与部署资产的分发包（wheel + sdist）。
# 用法: scripts/build_wheel.sh [--skip-web|--rebuild-web]
#
# 打包约束（缺一项都是静默坏包：装得上、能起服务，但页面 404 或 lab serve 退化成纯聊天）：
#   - web/dist -> src/lab/web_dist/（聊天页，绝对 base /app/）；
#     web/dist-console -> src/lab/web_dist_console/（控制台，相对 base，两者断言不同，不能互相套用）；
#   - compose.yaml + alembic/ -> src/lab/deploy/，目录名取自 lab.paths，脚本里不写死；
#   - wheel 与 sdist 的前端文件集合必须与 web/dist 完全一致；
#   - 构建期校验 index.html 的 base 前缀，base 错了包能装但整页白屏。

set -euo pipefail

cd "$(dirname "$0")/.." || exit 1

SKIP_WEB=0
for arg in "$@"; do
  case "$arg" in
    --skip-web) SKIP_WEB=1 ;;
    --rebuild-web) SKIP_WEB=0 ;;
    -h | --help)
      # 只印文件头注释块（到第一个空行为止）；写死上下界会把 set -euo pipefail 一起印出来。
      sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "未知参数：$arg（--help 看用法）" >&2
      exit 2
      ;;
  esac
done

# 目录名不写死：从 lab.paths 取，避免脚本和 WEB_ASSETS_DIRNAME 漂移。
WEB_ASSETS_DIR="$(uv run --quiet python -c 'import lab.paths; print(lab.paths.WEB_ASSETS_DIRNAME)')"
DEST="src/lab/${WEB_ASSETS_DIR}"
CONSOLE_ASSETS_DIR="$(uv run --quiet python -c 'import lab.paths; print(lab.paths.CONSOLE_ASSETS_DIRNAME)')"
CONSOLE_DEST="src/lab/${CONSOLE_ASSETS_DIR}"

echo "########## 1/5 构建前端 ##########"
if [ "$SKIP_WEB" = "1" ]; then
  echo "已指定 --skip-web，复用现有 web/dist"
  if [ ! -f web/dist/index.html ]; then
    echo "ERROR: web/dist/index.html 不存在，--skip-web 不成立" >&2
    exit 1
  fi
  if [ ! -f web/dist-console/index.html ]; then
    echo "ERROR: web/dist-console/index.html 不存在，--skip-web 不成立" >&2
    exit 1
  fi
else
  # node 不在默认 PATH 上时（本机 WSL 装在 ~/.local/node）兜底一次，避免只报「pnpm 未找到」。
  if ! command -v pnpm > /dev/null 2>&1; then
    if [ -x "$HOME/.local/node/bin/pnpm" ]; then
      export PATH="$HOME/.local/node/bin:$PATH"
    else
      echo "ERROR: 找不到 pnpm。装 node 后重试，或用 --skip-web 复用已有的 web/dist。" >&2
      exit 1
    fi
  fi
  # VITE_BASE 必须是 /app/（后端把产物挂在 /app 下），否则资源路径变 /assets/... → 整页白屏；
  # 现有 web/dist 里就是 /app/assets/...，改这里必须同步。
  ( cd web && VITE_BASE=/app/ pnpm exec vite build )
  # 控制台是独立入口（vite.console.config.ts），base 相对路径写在配置里，这里不递 VITE_BASE（递了不生效）。
  ( cd web && pnpm build:console )
fi

# 产物 base 自检：base 不对的包能装能起、页面一定白，在构建期拦掉。
if ! grep -q '="/app/' web/dist/index.html; then
  echo "ERROR: web/dist/index.html 里的资源路径不是 /app/ 开头，打出来的包页面会白屏。" >&2
  echo "       构建前端时必须设 VITE_BASE=/app/（本脚本已设，说明 dist 是别的途径产的）。" >&2
  exit 1
fi

# 控制台断言相对路径：写成 /assets/... 挂到 /console/ 下会去根路径找，整页白屏。
if ! grep -q '="./' web/dist-console/index.html; then
  echo "ERROR: web/dist-console/index.html 里的资源路径不是相对路径，控制台页面会白屏。" >&2
  echo "       检查 web/vite.console.config.ts 的 base 是否仍为 \"./\"。" >&2
  exit 1
fi

echo
echo "########## 2/5 拷贝前端产物到 ${DEST}/ 与 ${CONSOLE_DEST}/ ##########"
# 先删再拷：只覆盖会留下上一版 hash 的孤儿文件，打进包里一半永远不会被引用。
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

# 控制台同理：先删再拷，再断言文件数。
rm -rf "$CONSOLE_DEST"
mkdir -p "$CONSOLE_DEST"
cp -R web/dist-console/. "$CONSOLE_DEST/"

console_src_count="$(find web/dist-console -type f | wc -l)"
console_dst_count="$(find "$CONSOLE_DEST" -type f | wc -l)"
echo "web/dist-console 文件数 = ${console_src_count}；${CONSOLE_DEST} 文件数 = ${console_dst_count}"
if [ "$console_src_count" != "$console_dst_count" ]; then
  echo "ERROR: 控制台拷贝前后文件数不一致（${console_src_count} != ${console_dst_count}）" >&2
  exit 1
fi

echo
echo "########## 3/5 拷贝部署资产到 src/lab/deploy/ ##########"
# 目录名同样从 lab.paths 取，不写死（漂移后包能装，但 lab serve 说找不到 compose.yaml）。
DEPLOY_DIR="$(uv run --quiet python -c 'import lab.paths; print(lab.paths.DEPLOY_DIRNAME)')"
DEPLOY_DEST="src/lab/${DEPLOY_DIR}"

# 先删再拷：只覆盖会留下改过名的迁移脚本，alembic 会读到一个已不存在的 revision。
rm -rf "$DEPLOY_DEST"
mkdir -p "$DEPLOY_DEST"

cp compose.yaml "$DEPLOY_DEST/compose.yaml"
# alembic/ -> deploy/migrations/，名字必须和 paths.migrations_dir() 一致。
cp -R alembic "$DEPLOY_DEST/migrations"

echo "compose.yaml -> ${DEPLOY_DEST}/compose.yaml"
echo "alembic/     -> ${DEPLOY_DEST}/migrations/（$(find "$DEPLOY_DEST/migrations" -name '*.py' | wc -l) 个 .py）"

echo
echo "########## 4/5 uv build ##########"
rm -rf dist
uv build

echo
echo "########## 5/5 校验 wheel 内容 ##########"
# 不用 unzip -l：WSL 默认没装，而 grep -c 在空输入上返回 0，会把「检查失败」读成「包里没有 web_dist」。
uv run --quiet python - "$WEB_ASSETS_DIR" "$CONSOLE_ASSETS_DIR" "$DEPLOY_DIR" <<'PY'
import glob
import sys
import tarfile
import zipfile
from pathlib import Path

assets_dirname = sys.argv[1]
console_dirname = sys.argv[2]
deploy_dirname = sys.argv[3]
src = Path("web") / "dist"
console_src = Path("web") / "dist-console"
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

    console_prefix = f"lab/{console_dirname}/"
    with zipfile.ZipFile(wheel) as zf:
        got_console = {
            n[len(console_prefix) :]
            for n in zf.namelist()
            if n.startswith(console_prefix) and not n.endswith("/")
        }
    expected_console = {
        str(p.relative_to(console_src)) for p in console_src.rglob("*") if p.is_file()
    }
    missing_console = sorted(expected_console - got_console)
    extra_console = sorted(got_console - expected_console)
    print(f"  控制台：期望 {len(expected_console)} 个文件，包里 {len(got_console)} 个")
    if missing_console:
        print(f"  ERROR 控制台缺失：{missing_console}")
        ok = False
    if extra_console:
        print(f"  ERROR 控制台多余（上一版的孤儿文件）：{extra_console}")
        ok = False
    if not missing_console and not extra_console:
        print("  控制台产物集合与 web/dist-console 完全一致")

    # 部署资产缺失不会让安装失败，只会让 lab serve 退化成纯聊天 —— 最难发现，所以在构建期断言。
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
    deploy_prefix = f"lab/{deploy_dirname}/"
    require = {
        f"{deploy_prefix}compose.yaml": "lab serve 拉数据库要用",
        f"{deploy_prefix}migrations/env.py": "alembic 迁移入口",
        f"{deploy_prefix}migrations/script.py.mako": "alembic 模板（新迁移要用）",
    }
    for name, why in require.items():
        if name in names:
            print(f"  ✓ {name}（{why}）")
        else:
            print(f"  ERROR 包里缺 {name} —— {why}")
            ok = False

    # 迁移脚本数量必须与仓库 alembic/versions/ 对上，否则装完会升到和 wheel 不匹配的 revision。
    local_versions = {p.name for p in Path("alembic/versions").glob("*.py") if p.name != "__init__.py"}
    packed_versions = {
        n.rsplit("/", 1)[-1]
        for n in names
        if n.startswith(f"{deploy_prefix}migrations/versions/") and n.endswith(".py")
    }
    if local_versions == packed_versions:
        print(f"  迁移脚本 {len(local_versions)} 个，与仓库 alembic/versions/ 一致")
    else:
        print(f"  ERROR 迁移脚本不一致：缺 {sorted(local_versions - packed_versions)}，"
              f"多 {sorted(packed_versions - local_versions)}")
        ok = False

for sdist in sorted(glob.glob("dist/*.tar.gz")):
    with tarfile.open(sdist) as tf:
        # 成员信息必须在 with 内取完：TarFile 关闭后 getmember() 抛 "TarFile is closed"。
        inner = [m.name for m in tf.getmembers() if m.isfile() and f"src/lab/{assets_dirname}/" in m.name]
    print(f"{sdist}  前端文件 {len(inner)} 个")
    if len(inner) != len(expected):
        print(f"  ERROR sdist 里的前端文件数与 web/dist 不一致（{len(inner)} != {len(expected)}）")
        ok = False

    with tarfile.open(sdist) as tf:
        inner_console = [
            m.name
            for m in tf.getmembers()
            if m.isfile() and f"src/lab/{console_dirname}/" in m.name
        ]
    if len(inner_console) != len(expected_console):
        print(f"  ERROR sdist 里的控制台文件数与 web/dist-console 不一致（{len(inner_console)} != {len(expected_console)}）")
        ok = False
    else:
        print(f"{sdist}  控制台文件 {len(inner_console)} 个")

    with tarfile.open(sdist) as tf:
        inner_deploy = [
            m.name
            for m in tf.getmembers()
            if m.isfile() and f"/{deploy_dirname}/" in m.name and "src/lab/" in m.name
        ]
    if not any(n.endswith("/compose.yaml") for n in inner_deploy):
        print("  ERROR sdist 里没有 deploy/compose.yaml")
        ok = False
    else:
        print(f"{sdist}  部署资产 {len(inner_deploy)} 个（含 compose.yaml）")

if not ok:
    sys.exit(1)
print("\n校验通过：wheel 与 sdist 都带上了前端产物与部署资产。")
PY

echo
echo "########## 完成 ##########"
ls -lh dist/
echo
echo "下一步验收（必须用干净 venv，editable 安装会掩盖路径问题）："
echo "  python -m venv /tmp/a2venv && /tmp/a2venv/bin/pip install dist/*.whl"
echo "  cd /tmp && LLM_API_KEY=sk-test /tmp/a2venv/bin/uvicorn lab.api.main:app --port 8000"
echo "  → http://127.0.0.1:8000/app/  应能看到页面"
echo "  → http://127.0.0.1:8000/console/  应能看到网关管理台"

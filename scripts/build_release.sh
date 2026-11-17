#!/usr/bin/env bash
# W8-B4：构建「下载下来就能跑」的 GitHub Release 分发包。
#
# 产出：`dist/llm-app-lab-<version>.zip`，解压后目录长这样：
#
#     llm-app-lab-0.3.0/
#     ├── lab-0.3.0-py3-none-any.whl   # 带前端产物与部署资产的 wheel
#     ├── start.sh                     # Linux / macOS：一条命令装好并起服务
#     ├── start.ps1                    # Windows（PowerShell）：同上
#     └── README.md                    # 只读的说明（指向仓库）
#
# 为什么不是「release 里挂一个 wheel」了事：wheel 只解决「包对了」，
# 不解决「拿到手之后先干什么」。第一次用的人会 `pip install` 进系统环境
# （Debian/Ubuntu 直接拒绝、Windows 会撞 PATH），遇到的第一句话
# 和这个产品毫无关系。所以真正要发的是**一条命令能跑起来的一坨**。
#
# 两个必须做对的细节：
#
#   1. **zip 里的目录名要带版本、且只有一层**。GitHub 会自动给下载的包加
#      前缀，但手动下载 / `gh release download` 拿到的就是裸 zip ——
#      不套一层目录，解压到下载文件夹里就是一堆散文件。
#   2. **`start.sh` 必须保留可执行位**。zip 格式能存 Unix 权限（在外部属性里），
#      Python 的 `zipfile` 默认不写；不写的话解压出来是 0644，
#      `./start.sh` 报 Permission denied —— 而 `bash start.sh` 又能跑，
#      于是这个 bug 只有一半用户会撞上。
#
# 用法：
#   scripts/build_release.sh              # 重建前端 → 打 wheel → 组 zip
#   scripts/build_release.sh --skip-web   # 复用现有 web/dist（省 30 秒）
#   scripts/build_release.sh --keep       # 保留中间产物（默认会清理）
#
# 默认清理是有意的：`build_wheel.sh` 会把 `web/dist`、`compose.yaml`、
# `alembic/` 拷进 `src/lab/` 下三个 gitignore 的目录，不清理的话
# `git status` 会多出一堆东西，下次 diff 时没人分得清哪些是真改动。

set -euo pipefail

cd "$(dirname "$0")/.." || exit 1

KEEP=0
WHEEL_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --keep) KEEP=1 ;;
    --skip-web | --rebuild-web) WHEEL_ARGS+=("$arg") ;;
    -h | --help)
      # 只印文件头的用法注释（第 2 行到第一个空行），和 build_wheel.sh 同一套做法。
      sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "未知参数：$arg（--help 看用法）" >&2
      exit 2
      ;;
  esac
done

# 版本号不写死：从 pyproject.toml 取，避免「改了版本忘了改脚本，
# 于是 0.3.0 的包叫 llm-app-lab-0.2.0.zip」。
VERSION="$(uv run --quiet python -c 'import lab; print(lab.__version__)' 2>/dev/null || true)"
if [ -z "$VERSION" ]; then
  # 兜底：直接读 pyproject（`lab.__version__` 万一没导出）
  VERSION="$(grep -m1 '^version *= *"' pyproject.toml | sed 's/.*"\(.*\)".*/\1/')"
fi
if [ -z "$VERSION" ]; then
  echo "ERROR: 读不出项目版本号（pyproject.toml 的 version）" >&2
  exit 1
fi
echo "项目版本：${VERSION}"

# 打包工具：Linux 上常常没有 `zip`（本机 WSL 就没有 unzip 也没有 zip），
# 所以整条链路都用 Python 的 zipfile，和 build_wheel.sh 第 5 步一致。
PY="uv run --quiet python"

echo
echo "########## 1/4 构建 wheel（含前端产物与部署资产）##########"
bash scripts/build_wheel.sh ${WHEEL_ARGS[@]+"${WHEEL_ARGS[@]}"}

WHEEL="$(ls -1 dist/*.whl 2>/dev/null | head -1 || true)"
if [ -z "$WHEEL" ]; then
  echo "ERROR: build_wheel.sh 跑完了但 dist/ 里没有 wheel" >&2
  exit 1
fi
echo "wheel：${WHEEL}"

if [ ! -f scripts/release/start.sh ] || [ ! -f scripts/release/start.ps1 ]; then
  echo "ERROR: 缺少 scripts/release/start.sh 或 scripts/release/start.ps1" >&2
  exit 1
fi

echo
echo "########## 2/4 组装分发包目录 ##########"
# 组装目录放在 dist/ 下：它整个都被 gitignore，不需要额外的忽略规则；
# 而且和 zip 在一起，出问题时一眼能看到「打进去的到底是哪些文件」。
STAGE="dist/llm-app-lab-${VERSION}"
rm -rf "$STAGE"
mkdir -p "$STAGE"

cp "$WHEEL" "$STAGE/"
cp scripts/release/start.sh "$STAGE/"
cp scripts/release/start.ps1 "$STAGE/"
# README 一起发：用户解压之后，手边有一份说明，不用先去 GitHub 找仓库。
# 原文件里指向仓库内相对路径的链接（web/README.md 等）在 zip 里是断的，
# 但这个包本来就是「给不想读源码的人一条命令跑起来」，断链的代价可以接受；
# 真正要读的人会去仓库。
cp README.md "$STAGE/"

echo "组装完成："
ls -1sh "$STAGE" | sed 's/^/  /'

echo
echo "########## 3/4 打 zip（保留 start.sh 的可执行位）##########"
ZIP="dist/llm-app-lab-${VERSION}.zip"
rm -f "$ZIP"

$PY - "$STAGE" "$ZIP" "$VERSION" <<'PY'
"""把组装目录打成 zip。

两个要点：
  1. **保留 Unix 权限位**：`zipfile.ZipInfo.external_attr` 的高 16 位是 st_mode。
     不写它，解压出来的 `start.sh` 是 0644 —— `./start.sh` 直接 Permission denied。
  2. **保证解压后只有一层目录**：绝对路径 / `..` 都要拒绝，避免 zip slip；
     条目名统一以 `<包名>/` 开头。
"""

import sys
import time
import zipfile
from pathlib import Path

stage = Path(sys.argv[1])
out = Path(sys.argv[2])
version = sys.argv[3]
root_name = f"llm-app-lab-{version}"

# 需要可执行的脚本（Windows 上这些位没意义，但 Linux/macOS 上必须有）
EXECUTABLE = {"start.sh"}

files = sorted(p for p in stage.rglob("*") if p.is_file())
if not files:
    sys.exit("ERROR: 组装目录是空的")

count = 0
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for path in files:
        rel = path.relative_to(stage)
        # 安全检查：相对路径里绝不能出现 .. 或绝对路径
        if rel.is_absolute() or ".." in rel.parts:
            sys.exit(f"ERROR: 非法条目 {rel}")
        arcname = f"{root_name}/{rel.as_posix()}"

        info = zipfile.ZipInfo(arcname)
        # ZIP 的时间戳是 DOS 的 6 元组（年/月/日/时/分/秒）；把一个 float 塞进去
        # 会让 zipfile 直接抛 TypeError。
        info.date_time = time.localtime(path.stat().st_mtime)[:6]
        info.compress_type = zipfile.ZIP_DEFLATED
        # st_mode 左移 16 位；0o644 = rw-r--r--，0o755 = rwxr-xr-x。
        # 目录位（0o40000）对文件不适用，这里只放权限位。
        mode = 0o755 if rel.as_posix() in EXECUTABLE else 0o644
        info.external_attr = mode << 16
        zf.writestr(info, path.read_bytes())
        count += 1

size_mb = out.stat().st_size / (1024 * 1024)
print(f"写入 {count} 个文件 -> {out}  ({size_mb:.1f} MB)")
PY

echo
echo "########## 4/4 校验 zip 内容 ##########"
$PY - "$ZIP" "$VERSION" <<'PY'
"""把刚打出来的 zip 重新读一遍，断言四件事。

为什么值得单独验一遍：zip 是最容易「打出来了但装不上」的产物 ——
少一个文件、目录名多一层、脚本丢了执行位，全都不会让打包过程报错。
"""

import sys
import zipfile

zip_path, version = sys.argv[1], sys.argv[2]
root = f"llm-app-lab-{version}/"

ok = True
with zipfile.ZipFile(zip_path) as zf:
    names = [n for n in zf.namelist() if not n.endswith("/")]
    infos = {i.filename: i for i in zf.infolist()}

    print(f"条目数：{len(names)}")

    # 1) 只有一个顶层目录
    top_level = {n.split("/", 1)[0] for n in names}
    if top_level != {root.rstrip("/")}:
        print(f"  ERROR 顶层目录不唯一：{sorted(top_level)}")
        ok = False
    else:
        print(f"  ✓ 只有一个顶层目录：{root.rstrip('/')}/")

    # 2) wheel 在里面且只有一个
    wheels = [n for n in names if n.endswith(".whl")]
    if len(wheels) != 1:
        print(f"  ERROR wheel 数量应为 1，实际 {len(wheels)}：{wheels}")
        ok = False
    else:
        print(f"  ✓ wheel：{wheels[0]}")

    # 3) 两个启动脚本都在，且 start.sh 有可执行位
    for required in ("start.sh", "start.ps1", "README.md"):
        full = f"{root}{required}"
        if full in infos:
            print(f"  ✓ {required}")
        else:
            print(f"  ERROR 缺少 {required}")
            ok = False

    sh_name = f"{root}start.sh"
    if sh_name in infos:
        mode = infos[sh_name].external_attr >> 16
        if mode & 0o111:
            print(f"  ✓ start.sh 有可执行位（{mode:o}）")
        else:
            print(f"  ERROR start.sh 没有可执行位（{mode:o}）——解压后 ./start.sh 会 Permission denied")
            ok = False

    # 4) zip slip：所有条目都必须以顶层目录名开头
    for bad in names:
        if not bad.startswith(root):
            print(f"  ERROR 条目不在 {root} 下：{bad}")
            ok = False

if not ok:
    sys.exit(1)
print("\n校验通过：解压后只有一层目录，wheel + 两个启动脚本 + README 齐全，start.sh 可执行。")
PY

echo
echo "########## 清理构建期产物 ##########"
# 这三个目录都是 `build_wheel.sh` 拷进去的、被 gitignore 的中间产物。
# 不清理的话 `git status` 会多出 `src/lab/web_dist/`、`src/lab/deploy/`，
# 而它们看起来和真实改动没什么区别。
if [ "$KEEP" = "1" ]; then
  echo "已指定 --keep，保留 src/lab/web_dist、src/lab/deploy 与 dist/ 里的 wheel"
else
  rm -rf "src/lab/$(uv run --quiet python -c 'import lab.paths; print(lab.paths.WEB_ASSETS_DIRNAME)')"
  rm -rf "src/lab/$(uv run --quiet python -c 'import lab.paths; print(lab.paths.DEPLOY_DIRNAME)')"
  rm -rf "$STAGE"
  echo "已清理 src/lab/web_dist、src/lab/deploy 与 $STAGE"
fi

echo
echo "########## 完成 ##########"
ls -lh dist/
echo
echo "分发包：${ZIP}"
echo
echo "下一步（发布到 GitHub Release）："
echo "  gh release create v${VERSION} ${ZIP} --title 'v${VERSION}' --generate-notes"
echo "  # 正文用 GitHub 自动生成的提交清单起个头，再在 Release 页面上改成几句话"
echo
echo "本地验收（模拟用户拿到 zip）："
echo "  mkdir -p /tmp/relcheck && cd /tmp/relcheck && rm -rf ./*"
echo "  python3 -c \"import zipfile,os; zipfile.ZipFile('${PWD}/${ZIP}').extractall('.'); os.chmod('llm-app-lab-${VERSION}/start.sh', 0o755)\""
echo "  cd llm-app-lab-${VERSION} && bash start.sh --no-browser"
echo "  # 那条 chmod 不是多余的：zipfile.extractall 不还原外部权限位，解出来是 0644。"
echo "  # 本机没有 unzip（有的话 unzip 会还原成 0755），所以提示里必须自己补。"

#!/usr/bin/env bash
# 构建 GitHub Release 分发包 dist/llm-app-lab-<version>.zip（wheel + start.sh + start.ps1 + README）。
# 用法: scripts/build_release.sh [--skip-web|--rebuild-web] [--keep]
#
# 包结构约束：zip 里只有一个带版本号的顶层目录（手动下载拿到的是裸 zip，
# 不套一层解压出来就是一堆散文件）；start.sh 必须保留 0755，否则 ./start.sh 报
# Permission denied —— 而 bash start.sh 又能跑，只有一半用户会撞上。
# 默认清理 build_wheel.sh 拷进 src/lab/ 的三个 gitignore 目录，否则 git status 全是噪声。

set -euo pipefail

cd "$(dirname "$0")/.." || exit 1

KEEP=0
WHEEL_ARGS=()
for arg in "$@"; do
  case "$arg" in
    --keep) KEEP=1 ;;
    --skip-web | --rebuild-web) WHEEL_ARGS+=("$arg") ;;
    -h | --help)
      # 只印文件头注释块（到第一个空行为止），和 build_wheel.sh 同一套做法。
      sed -n '2,/^$/p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "未知参数：$arg（--help 看用法）" >&2
      exit 2
      ;;
  esac
done

# 版本号不写死：从 lab.__version__ 取，避免「改了版本忘了改脚本」。
VERSION="$(uv run --quiet python -c 'import lab; print(lab.__version__)' 2>/dev/null || true)"
if [ -z "$VERSION" ]; then
  VERSION="$(grep -m1 '^version *= *"' pyproject.toml | sed 's/.*"\(.*\)".*/\1/')"
fi
if [ -z "$VERSION" ]; then
  echo "ERROR: 读不出项目版本号（pyproject.toml 的 version）" >&2
  exit 1
fi
echo "项目版本：${VERSION}"

# Linux 上常常没有 zip（本机 WSL 也没有），整条链路都用 Python zipfile。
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
STAGE="dist/llm-app-lab-${VERSION}"
rm -rf "$STAGE"
mkdir -p "$STAGE"

cp "$WHEEL" "$STAGE/"
cp scripts/release/start.sh "$STAGE/"
cp scripts/release/start.ps1 "$STAGE/"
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

# 需要可执行位的文件（Windows 上无意义，Linux/macOS 必须有）
EXECUTABLE = {"start.sh"}

files = sorted(p for p in stage.rglob("*") if p.is_file())
if not files:
    sys.exit("ERROR: 组装目录是空的")

count = 0
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for path in files:
        rel = path.relative_to(stage)
        # 安全检查：拒绝 .. 与绝对路径（zip slip）
        if rel.is_absolute() or ".." in rel.parts:
            sys.exit(f"ERROR: 非法条目 {rel}")
        arcname = f"{root_name}/{rel.as_posix()}"

        info = zipfile.ZipInfo(arcname)
        # ZIP 时间戳是 DOS 6 元组，塞 float 会抛 TypeError。
        info.date_time = time.localtime(path.stat().st_mtime)[:6]
        info.compress_type = zipfile.ZIP_DEFLATED
        # st_mode 左移 16 位：0o644 / 0o755；目录位对文件不适用。
        mode = 0o755 if rel.as_posix() in EXECUTABLE else 0o644
        info.external_attr = mode << 16
        zf.writestr(info, path.read_bytes())
        count += 1

size_mb = out.stat().st_size / (1024 * 1024)
print(f"写入 {count} 个文件 -> {out}  ({size_mb:.1f} MB)")
PY

echo
echo "########## 4/4 校验 zip 内容 ##########"
# 顶层目录 / wheel / 权限位 / zip slip 四类校验都在 scripts/verify_release_zip.py，这里不重写
# （CI 的 wheel job 也验同一个 zip，两份实现必然漂移）。--expect-version 抓「改了版本忘了重建」。
$PY scripts/verify_release_zip.py "$ZIP" --expect-version "$VERSION"

echo
echo "########## 清理构建期产物 ##########"
# 这三个目录都是 build_wheel.sh 拷进去的 gitignore 中间产物，不清会污染 git status。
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

#!/usr/bin/env bash
# llm-app-lab 分发包启动脚本（Linux / macOS）
#
# 用法：
#   bash start.sh              # 装依赖 → 初始化 → 起服务（自动开浏览器）
#   bash start.sh --no-browser # 同上，但不开浏览器
#   bash start.sh --port 8100  # 换端口（其余参数原样转给 lab serve）
#
# 这个脚本只做四件事，每件都对应一个「不做就会卡住第一次使用」的点：
#
#   1. 找一个能用的 Python（>= 3.11，这是 pyproject.toml 的 requires-python）
#   2. 在脚本旁边建 .venv 并装本目录里的 .whl（含全部依赖，从 PyPI 拉）
#   3. `lab init` 建数据目录 + 写 .env 模板（已存在则跳过，绝不覆盖）
#   4. `lab serve` 起服务
#
# 为什么用脚本而不是让人手打四条命令：第一次用的人不知道要先建 venv，
# 直接 pip install 会装进系统环境（很多系统还不许），遇到的第一句话就是
# "externally-managed-environment" —— 一个和产品毫无关系的报错。

set -euo pipefail

cd "$(dirname "$0")" || exit 1

VENV_DIR=".venv"

say() { printf '%s\n' "$*"; }
warn() { printf '%s\n' "$*" >&2; }
die() {
    warn ""
    warn "ERROR: $*"
    exit 1
}

# ---------------------------------------------------------------- 0) 找 wheel
# 只认本目录下的 wheel：这个脚本和 whl 是一起打进 zip 的，位置固定。
shopt -s nullglob 2>/dev/null || true
wheels=(*.whl)
shopt -u nullglob 2>/dev/null || true

if [ "${#wheels[@]}" -eq 0 ]; then
    die "当前目录里没有 .whl 文件。请把 zip 完整解压后再运行本脚本。"
fi
if [ "${#wheels[@]}" -gt 1 ]; then
    die "当前目录里有多个 .whl（${wheels[*]:-}）。请只保留一个，或解压到空目录里重跑。"
fi
WHEEL="${wheels[0]}"
say "找到安装包：${WHEEL}"

# ---------------------------------------------------------------- 1) 找 Python
# 优先 python3，其次 python。版本必须 >= 3.11（pyproject 的 requires-python）。
PYTHON=""
for candidate in python3 python; do
    if command -v "$candidate" > /dev/null 2>&1; then
        # 用 -c 而不是 `--version | awk`：Python 2 的 --version 走 stderr，
        # 而且老版本 python 会把括号写法当成语法错误，行为不一致。
        if "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' \
            > /dev/null 2>&1; then
            PYTHON="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    warn "找不到 Python 3.11 或更新的版本。"
    warn ""
    warn "装一个再回来："
    warn "  macOS:  brew install python@3.12"
    warn "  Ubuntu: sudo apt install python3.12 python3.12-venv"
    warn "  其他:   https://www.python.org/downloads/"
    die "缺少 Python 3.11+"
fi
say "使用 Python：$("$PYTHON" -c 'import sys; print(sys.version.split()[0])')（$(command -v "$PYTHON")）"

# ---------------------------------------------------------------- 2) 建 venv
# 先试标准库的 venv。它在 Debian/Ubuntu 上经常因为缺 python3-venv 包而失败，
# 报错是一大段 "Failing command: .../bin/python3" —— 用户可以照着装，
# 但更省事的是：如果机器上有 uv，直接用它。
if [ -d "$VENV_DIR" ] && [ ! -x "$VENV_DIR/bin/python" ]; then
    # 上次建到一半（磁盘满、venv 模块缺失）会留下一个没有 bin/python 的目录，
    # 之后的 pip 会用一个半成品解释器。删掉重建比在坏 venv 上打补丁可靠。
    warn "发现不完整的 ${VENV_DIR}/，删掉重建"
    rm -rf "$VENV_DIR"
fi

if [ ! -x "$VENV_DIR/bin/python" ]; then
    say ""
    say "########## 创建虚拟环境 ${VENV_DIR}/ ##########"
    venv_log="$(mktemp)"
    if "$PYTHON" -m venv "$VENV_DIR" > "$venv_log" 2>&1; then
        say "已创建（$("$VENV_DIR/bin/python" -c 'import sys; print(sys.version.split()[0])')）"
    else
        warn "标准库的 venv 创建失败，输出如下："
        sed 's/^/    /' "$venv_log" >&2
        if command -v uv > /dev/null 2>&1; then
            warn ""
            warn "检测到 uv，改用它创建："
            rm -rf "$VENV_DIR"
            if ! uv venv --python "$PYTHON" "$VENV_DIR"; then
                rm -f "$venv_log"
                die "uv venv 也失败了，见上面的输出"
            fi
        else
            rm -f "$venv_log"
            warn ""
            warn "这通常是系统缺 python3-venv 包（Debian / Ubuntu 上很常见）："
            warn "  sudo apt install python3.12-venv"
            warn "或者装一个 uv（它会自己管理解释器）："
            warn "  curl -LsSf https://astral.sh/uv/install.sh | sh"
            die "无法创建虚拟环境"
        fi
    fi
    rm -f "$venv_log"
else
    say "虚拟环境已存在：${VENV_DIR}/"
fi

VENV_PY="${VENV_DIR}/bin/python"

# ---------------------------------------------------------------- 3) 装 wheel
# 判断「装过没有」不看目录在不在，而是问环境里有没有这个包：
# 用户可能删掉了 .venv 里的包、或者上次装到一半断了。
#
# 这里有个真机上才会暴露的坑：**`uv venv` 建出来的环境默认没有 pip**。
# uv 的设计是自己当包管理器，venv 里只放解释器；所以上面那条「标准库 venv
# 失败就用 uv」的兜底一旦走到，接下来 `"$VENV_PY" -m pip` 就是
# "No module named pip"。这不是 uv 的 bug，是我们不能假设 pip 一定在。
# 所以先探一下 pip 在不在，不在就直接让 uv 自己装（它有 `uv pip install
# --python <解释器>`，不需要目标环境里有 pip）。
if "$VENV_PY" -c 'import lab' > /dev/null 2>&1; then
    say "依赖已安装，跳过（要重装就删掉 ${VENV_DIR}/ 再跑一次）"
else
    say ""
    say "########## 安装 ${WHEEL} ##########"
    if "$VENV_PY" -m pip --version > /dev/null 2>&1; then
        # 不用 `pip install *.whl`：glob 在 wheel 名带空格或特殊字符时会拆错，
        # 而且这里已经算出了唯一那个文件名。
        "$VENV_PY" -m pip install --quiet --upgrade pip
        "$VENV_PY" -m pip install "$WHEEL"
    elif command -v uv > /dev/null 2>&1; then
        # 走到这里说明 venv 是 uv 建的（没有 pip）。让 uv 直接往这个环境里装，
        # 它不需要目标环境自带 pip。
        say "环境里没有 pip（uv 建的环境默认不带），改用 uv 安装"
        uv pip install --python "$VENV_PY" "$WHEEL"
    else
        die "环境里没有 pip，也没有 uv，无法安装。删掉 ${VENV_DIR}/ 后重跑本脚本，或先装 uv。"
    fi
    if ! "$VENV_PY" -c 'import lab' > /dev/null 2>&1; then
        die "安装似乎完成了，但环境里 import 不到 lab。请重跑本脚本查看完整输出。"
    fi
fi

# ---------------------------------------------------------------- 4) 初始化
# `lab init` 是幂等的：数据目录已在就复用、.env 已在就跳过（不覆盖用户的 key）。
# 所以每次都跑一遍没有副作用，而且能顺带把新版本的迁移补上。
say ""
say "########## 初始化 ##########"
LAB="${VENV_DIR}/bin/lab"
if [ ! -x "$LAB" ]; then
    die "安装后找不到 ${LAB}。安装可能没成功，请重跑本脚本查看完整输出。"
fi
"$LAB" init || {
    warn ""
    warn "'lab init' 失败了。常见原因：数据库没起来（Docker 没装 / 没启动）。"
    warn "先跑 '${LAB} doctor' 看看是哪一项，修好再回来。"
    exit 1
}

# ---------------------------------------------------------------- 5) 起服务
say ""
say "########## 启动服务 ##########"
say "首次启动要拉 docker 镜像和跑迁移，会慢一些。Ctrl+C 一次干净退出。"
say ""
exec "$LAB" serve "$@"

#!/usr/bin/env bash
set -Eeuo pipefail

cd "$(dirname "$0")/.."

TMP_OUTPUT="$(mktemp)"
trap 'rm -f "$TMP_OUTPUT"' EXIT

PASS=0
FAIL=0

run_check() {
    local name="$1"
    shift

    echo
    echo "===== $name ====="

    if "$@" >"$TMP_OUTPUT" 2>&1; then
        echo "[PASS] $name"
        PASS=$((PASS + 1))
    else
        local status=$?
        echo "[FAIL] $name (exit=$status)"
        cat "$TMP_OUTPUT"
        FAIL=$((FAIL + 1))
    fi
}

# 1. 源码入口帮助
run_check "python main.py --help" \
    uv run --locked python main.py --help

# 2. 安装后的命令入口帮助
run_check "uv run --locked neeman --help" \
    uv run --locked neeman --help

# 3. Rich 交互首页启动检查
echo
echo "===== Rich 首页启动（PTY，限时 3 秒） ====="

set +e
script -q -e -c \
    'timeout --signal=TERM --kill-after=1s 3s uv run --locked python main.py' \
    /dev/null >"$TMP_OUTPUT" 2>&1
status=$?
set -e

if [[ "$status" -eq 124 ]]; then
    echo "[PASS] Rich 首页持续运行至超时，未提前退出"
    PASS=$((PASS + 1))
else
    echo "[FAIL] Rich 首页启动检查 (exit=$status)"
    cat "$TMP_OUTPUT"
    FAIL=$((FAIL + 1))
fi

echo
echo "===== 测试汇总 ====="
echo "通过: $PASS"
echo "失败: $FAIL"

if [[ "$FAIL" -ne 0 ]]; then
    exit 1
fi

echo "所有入口冒烟测试通过。"

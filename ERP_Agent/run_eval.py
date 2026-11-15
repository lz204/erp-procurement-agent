"""评测启动脚本 —— 确保服务端以 EVAL_MODE=1 运行

为什么需要这个脚本：
    评测脚本里设 os.environ["EVAL_MODE"]="1" 只影响客户端进程，
    服务端 chat.py 读的是服务端进程的环境变量。
    如果不这样启动，工具返回会被截断到 2000 字符，
    导致幻觉检测拿到不完整的白名单 → 误报率 100%（实测）。

用法：
    python run_eval.py                    # 全量，并发 4
    python run_eval.py --concurrency 2    # 指定并发
    python run_eval.py --only q001,t001   # 只跑指定用例
    python run_eval.py --no-restart       # 不重启服务（服务已带 EVAL_MODE）
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parent
PY = sys.executable


def kill_port(port: int) -> None:
    """杀掉占用指定端口的进程（Windows）。"""
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True, timeout=15
        ).stdout
        for line in out.splitlines():
            if f":{port}" in line and "LISTENING" in line:
                pid = line.split()[-1]
                subprocess.run(["taskkill", "/F", "/PID", pid],
                               capture_output=True, timeout=10)
                print(f"  已停止端口 {port} 上的进程 {pid}")
                time.sleep(2)
                return
    except Exception as e:
        print(f"  停止端口 {port} 失败: {e}")


def start_service(module: str, port: int, env: dict) -> subprocess.Popen:
    """后台启动一个 Python 服务。"""
    out = open(ROOT / f"{module.split('.')[-1]}.out.log", "w",
               encoding="utf-8")
    err = open(ROOT / f"{module.split('.')[-1]}.err.log", "w",
               encoding="utf-8")
    p = subprocess.Popen(
        [PY, "-m", module],
        cwd=str(ROOT),
        stdout=out, stderr=err,
        env=env,
        creationflags=subprocess.CREATE_NO_WINDOW
        if os.name == "nt" else 0,
    )
    return p


def wait_port(port: int, timeout: int = 40,
              path: str = "/health") -> bool:
    """等待服务就绪。

    ⚠️ MCP Server（9000）没有 /health 端点，探测 /sse 会返回 200 或 4xx
    但关键是"端口能连上"。所以对 MCP 用宽松判定：能建立连接即视为就绪。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}{path}", timeout=3):
                return True
        except urllib.error.HTTPError:
            # 有 HTTP 响应（即使是 404/405）说明服务已起来
            return True
        except Exception:
            time.sleep(1.5)
    return False


def port_open(port: int) -> bool:
    """只检查端口是否有监听。"""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(2)
        return s.connect_ex(("127.0.0.1", port)) == 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--only", default="")
    ap.add_argument("--no-restart", action="store_true",
                    help="不重启服务（假设服务已带 EVAL_MODE=1）")
    args = ap.parse_args()

    if not args.no_restart:
        print("[1/3] 以 EVAL_MODE=1 重启服务…")
        kill_port(9000)
        kill_port(8000)

        env = os.environ.copy()
        env["EVAL_MODE"] = "1"          # ★ 关键：传给服务端进程
        env["PYTHONIOENCODING"] = "utf-8"

        print("  启动 MCP Server (9000)…")
        start_service("src.mcp_server.server_main", 9000, env)
        # MCP Server 没有 /health，只检查端口
        ok_mcp = False
        for _ in range(40):
            if port_open(9000):
                ok_mcp = True
                break
            time.sleep(1.5)
        if not ok_mcp:
            print("  [ERROR] MCP Server 未就绪")
            return 2

        print("  启动 Agent API (8000)…")
        start_service("src.api_view.web_main", 8000, env)
        if not wait_port(8000, 50):
            print("  [ERROR] Agent API 未就绪")
            return 2
        print("  服务就绪（EVAL_MODE=1）")
    else:
        print("[1/3] 跳过重启（--no-restart）")

    print("\n[2/3] 检查服务端 EVAL_MODE 是否生效…")
    # 间接验证：调一个返回大数据量的工具，看是否截断
    # 这里只做端口检查，实际验证靠评测中的幻觉率
    for port in (9000, 8000):
        if not wait_port(port, 10):
            print(f"  [ERROR] 端口 {port} 不可用")
            return 2
    print("  两个服务均在线")

    print(f"\n[3/3] 开始评测（并发 {args.concurrency}）…\n")
    cmd = [PY, "-m", "eval.run", "--concurrency", str(args.concurrency)]
    if args.only:
        cmd += ["--only", args.only]

    env = os.environ.copy()
    env["EVAL_MODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.call(cmd, cwd=str(ROOT), env=env)


if __name__ == "__main__":
    sys.exit(main())

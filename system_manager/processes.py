"""管理项目环境、服务进程和演示数据库。"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
from pathlib import Path


def project_root() -> Path:
    """打包后以 EXE 所在目录为项目根目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


ROOT = project_root()
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
DEMO = ROOT / "data" / "demo_supply.db"
LOGS = ROOT / "log" / "manager"
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def port_busy(port: int) -> bool:
    """检查本机端口是否已被占用。"""
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def environment(demo: bool = False) -> dict[str, str]:
    """为子进程设置项目路径和可选的演示库。"""
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT)
    if demo:
        env["SUPPLY_DATABASE_PATH"] = str(DEMO)
    return env


def run_command(args: list[str], log_name: str) -> int:
    """运行初始化任务并把输出写入项目日志。"""
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / f"{log_name}.log").open("a", encoding="utf-8") as log:
        result = subprocess.run(args, cwd=ROOT, env=environment(), stdout=log,
                                stderr=subprocess.STDOUT, creationflags=HIDDEN)
    return result.returncode


def bootstrap() -> None:
    """创建虚拟环境、安装依赖并初始化数据库和邮箱浏览器。"""
    if not PYTHON.exists():
        launcher = shutil.which("py")
        command = [launcher, "-3"] if launcher else [shutil.which("python") or ""]
        if not command[0] or run_command(command + ["-m", "venv", str(ROOT / ".venv")], "初始化") != 0:
            raise RuntimeError("无法创建环境，请先安装 Python 3 并勾选加入 PATH。")
    commands = [
        [str(PYTHON), "-m", "pip", "install", "-r", "requirements.txt"],
        [str(PYTHON), "init_db.py"],
        [str(PYTHON.with_name("rfbrowser.exe")), "init"],
    ]
    if not (ROOT / ".env").exists():
        shutil.copyfile(ROOT / ".env.example", ROOT / ".env")
    # 首次初始化生成本机管理员令牌，供登录页创建首个管理员。
    env_file = ROOT / ".env"
    content = env_file.read_text(encoding="utf-8-sig")
    token_line = re.search(r"(?m)^SUPPLY_ADMIN_TOKEN[ \t]*=(.*)$", content)
    if not token_line or not token_line.group(1).strip().strip(chr(39) + chr(34)):
        value = "SUPPLY_ADMIN_TOKEN=" + secrets.token_urlsafe(32)
        content = (content[:token_line.start()] + value + content[token_line.end():]
                   if token_line else content.rstrip() + "\n" + value + "\n")
        env_file.write_text(content, encoding="utf-8")
    for command in commands:
        if run_command(command, "初始化") != 0:
            raise RuntimeError("初始化失败，请查看 log/manager/初始化.log。")


def start_service(name: str, demo: bool = False) -> subprocess.Popen:
    """启动服务并将输出写入独立日志。"""
    if not PYTHON.exists():
        raise RuntimeError("请先初始化环境。")
    if demo and not DEMO.exists():
        raise RuntimeError("请先生成演示库。")
    args = ([str(PYTHON), "-m", "uvicorn", "app.api:app", "--host", "127.0.0.1", "--port", "9000"]
            if name == "业务服务" else [str(PYTHON), "-m", "app.mcp.rpa_mail_server"])
    LOGS.mkdir(parents=True, exist_ok=True)
    with (LOGS / f"{name}.log").open("a", encoding="utf-8") as log:
        return subprocess.Popen(args, cwd=ROOT, env=environment(demo), stdout=log,
                                stderr=subprocess.STDOUT, creationflags=HIDDEN)


def stop_service(process: subprocess.Popen) -> None:
    """只停止控制器启动的进程及其子进程。"""
    if process.poll() is not None:
        return
    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=HIDDEN)


def generate_demo() -> None:
    """生成独立演示库，已有文件由生成器拒绝覆盖。"""
    if not PYTHON.exists():
        raise RuntimeError("请先初始化环境。")
    if run_command([str(PYTHON), "data/demo_generator/generate.py"], "生成演示库") != 0:
        raise RuntimeError("生成失败，请查看 log/manager/生成演示库.log。")


def admin_token() -> str:
    """从本机配置读取首次管理员令牌。"""
    env_file = ROOT / ".env"
    if not env_file.exists():
        raise RuntimeError("请先初始化环境。")
    content = env_file.read_text(encoding="utf-8-sig")
    match = re.search(r"(?m)^SUPPLY_ADMIN_TOKEN[ \t]*=(.*)$", content)
    token = match.group(1).strip().strip(chr(39) + chr(34)) if match else ""
    if not token:
        raise RuntimeError("请先初始化环境以生成管理员令牌。")
    return token

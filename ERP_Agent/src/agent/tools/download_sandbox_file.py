"""
沙箱文件下载工具（Harness — 真实 Docker 文件提取）
从沙箱容器中下载文件到宿主机 src/download/ 目录，供用户通过 HTTP 访问。

P0 安全加固：
1. 移除"读取本机任意路径"的回退逻辑 —— 沙箱不可用时直接拒绝，
   不能把宿主机任意文件（如 .env、/etc/passwd）复制到下载目录
2. remote_path 必须是沙箱内允许的路径（/workspace/ 或 /tmp/ 下）
3. filename 做净化（basename + 拒绝穿越/隐藏文件）
4. 落盘到【当前用户】的专属下载目录（download/users/<scope>/）
"""
import os
import base64
from pathlib import Path
from langchain_core.tools import tool

from ..log_utils import agent_logger
from ..download_signing import build_download_url
from ..backends.sandbox_holder import (
    get_sandbox,
    sandbox_labels_for_user,
    sandbox_name_for_user,
)
from ..request_context import get_user_id
from ..path_safety import (
    UnsafePathError,
    resolve_user_download_path,
    sanitize_filename,
    validate_sandbox_path,
)

MAX_DOWNLOAD_BYTES = int(os.getenv("MAX_DOWNLOAD_BYTES", str(50 * 1024 * 1024)))


def _shell_exec(container, command: str, **kwargs):
    """Docker SDK 的 exec_run 传字符串时不会走 shell，必须显式 /bin/sh -c。"""
    return container.exec_run(["/bin/sh", "-c", command], **kwargs)


def _get_docker_container():
    """获取【当前用户】的 Docker 沙箱容器（P0：按用户隔离）。

    只连接当前请求用户的沙箱，并核对容器归属标签：
      1. 优先用 sandbox_holder 里属于该用户的实例
      2. 否则按 user_id 推导带哈希的容器名
      3. 标签不匹配一律拒绝（防止容器名碰撞/被替换）
    """
    try:
        import docker
        client = docker.from_env()

        user_id = get_user_id()
        if not user_id:
            client.close()
            return None, None

        container_name = None
        sb = get_sandbox(user_id)
        if sb is not None:
            container_name = getattr(sb, "container_name", None)
        if not container_name:
            container_name = sandbox_name_for_user(user_id)

        try:
            container = client.containers.get(container_name)
        except docker.errors.NotFound:
            client.close()
            return None, None

        labels = getattr(container, "labels", None) or {}
        expected_labels = sandbox_labels_for_user(user_id)
        if any(labels.get(k) != v for k, v in expected_labels.items()):
            agent_logger.warning(
                "Refusing sandbox container %s: ownership labels do not match",
                container_name,
            )
            client.close()
            return None, None

        if container.status == "running":
            return container, client

        client.close()
        return None, None
    except Exception as e:
        agent_logger.warning(f"Cannot connect to Docker: {e}")
        return None, None


@tool
def download_sandbox_file(remote_path: str, filename: str = "") -> str:
    """从沙箱容器中下载文件到宿主机，生成 HTTP 下载链接。

    工作原理：
    - 通过 Docker SDK 连接到沙箱容器
    - 读取容器内文件（支持文本和二进制）
    - 保存到宿主机 download 目录
    - 返回 HTTP 下载链接

    ⚠️ P0：只允许下载沙箱内 /workspace/ 或 /tmp/ 下的文件；
    沙箱不可用时直接失败，不会读取宿主机本地文件。

    Args:
        remote_path: 沙箱内的文件路径（如 /workspace/report.md, /tmp/chart.png）
        filename: 下载后的文件名（默认使用原文件名）

    Returns:
        下载链接和本地路径，或错误信息
    """
    # P0：必须有认证用户；文件只能落到该用户自己的下载目录
    user_id = get_user_id()
    if not user_id:
        return "❌ 未认证用户，无法下载沙箱文件。"

    # P0：校验沙箱内路径，拒绝越界
    try:
        remote_path = validate_sandbox_path(remote_path)
    except UnsafePathError as e:
        return f"❌ 拒绝访问：{e}"

    # P0：净化文件名
    if not filename:
        filename = Path(remote_path).name
    try:
        safe_name = sanitize_filename(filename)
        target = resolve_user_download_path(
            user_id, safe_name, create_dir=True)
    except UnsafePathError as e:
        return f"❌ 非法文件名：{e}"

    # P0：沙箱不可用时直接失败 —— 不再回退到读取宿主机任意文件
    container, docker_client = _get_docker_container()
    if container is None:
        return (
            "❌ 沙箱不可用，无法下载文件。\n"
            "出于安全考虑，不会从宿主机读取本地文件。\n"
            "请确认 Docker 沙箱容器已启动后重试。"
        )

    try:
        # 检查文件是否存在
        check = _shell_exec(
            container, f"test -f '{remote_path}' && echo EXISTS || echo NOT_FOUND")
        if check.exit_code != 0 or b"NOT_FOUND" in (check.output or b""):
            docker_client.close()
            return f"文件不存在于沙箱中: {remote_path}"

        # 防止沙箱内的符号链接把 /etc/passwd 之类伪装成 /workspace/xxx
        real_check = _shell_exec(container, f"realpath '{remote_path}'")
        real_path = (
            real_check.output.decode("utf-8", errors="replace").strip()
            if real_check.exit_code == 0 and real_check.output
            else ""
        )
        try:
            real_path = validate_sandbox_path(real_path)
        except UnsafePathError:
            docker_client.close()
            return f"❌ 拒绝访问：目标文件真实路径越界（{real_path or 'unknown'}）"

        # 获取文件大小
        size_check = _shell_exec(container, f"stat -c %s '{real_path}'")
        try:
            file_size = (
                int(size_check.output.decode().strip())
                if size_check.exit_code == 0 else 0
            )
        except (TypeError, ValueError):
            file_size = 0
        if file_size > MAX_DOWNLOAD_BYTES:
            docker_client.close()
            return (
                f"❌ 文件过大（{file_size} bytes），超过下载上限 "
                f"{MAX_DOWNLOAD_BYTES} bytes。"
            )

        # 使用 base64 读取文件（支持二进制）
        read_result = _shell_exec(
            container,
            f"base64 '{real_path}'",
            demux=True,
        )

        if read_result.exit_code != 0:
            docker_client.close()
            return f"无法读取沙箱文件: {remote_path}"

        stdout = read_result.output[0] if isinstance(read_result.output, tuple) else read_result.output
        if not stdout:
            docker_client.close()
            return f"文件内容为空: {remote_path}"

        # 解码 base64
        content = base64.b64decode(stdout.strip())
        if len(content) > MAX_DOWNLOAD_BYTES:
            docker_client.close()
            return f"❌ 文件过大，超过下载上限 {MAX_DOWNLOAD_BYTES} bytes。"

        # 写入当前用户专属下载目录（target 已校验在该用户目录内）
        target.write_bytes(content)

        docker_client.close()

        # 浏览器直接点击不会带 Authorization 头，因此返回短期签名 URL
        download_url = build_download_url(user_id, safe_name)
        agent_logger.info(
            f"File downloaded from sandbox: {remote_path} -> {target} ({len(content)} bytes)"
        )
        return (
            f"✅ 文件已从沙箱下载!\n"
            f"沙箱路径: {remote_path}\n"
            f"文件大小: {file_size / 1024:.1f} KB\n"
            f"下载链接: {download_url}\n"
            f"本地路径: {target}"
        )

    except Exception as e:
        if docker_client:
            docker_client.close()
        agent_logger.error(f"Sandbox download error: {e}")
        return f"❌ 沙箱文件下载失败: {e}"


@tool
def list_sandbox_files(path: str = "/workspace") -> str:
    """列出沙箱内指定目录的文件。

    Args:
        path: 沙箱内的目录路径（默认 /workspace，必须位于 /workspace/ 或 /tmp/ 下）

    Returns:
        文件列表
    """
    # P0：同样校验沙箱路径
    try:
        path = validate_sandbox_path(path)
    except UnsafePathError as e:
        return f"❌ 拒绝访问：{e}"

    if not get_user_id():
        return "❌ 未认证用户，无法列出沙箱文件。"

    container, docker_client = _get_docker_container()
    if container is None:
        return "沙箱不可用"

    try:
        result = _shell_exec(container, f"ls -lah '{path}'")
        output = result.output.decode("utf-8", errors="replace") if result.output else ""
        if docker_client:
            docker_client.close()
        return f"沙箱目录 {path}:\n{output}" if output else f"目录为空: {path}"
    except Exception as e:
        if docker_client:
            docker_client.close()
        return f"列出目录失败: {e}"

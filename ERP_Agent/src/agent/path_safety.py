"""路径安全工具（P0：防路径穿越）

所有"把用户/模型给的字符串当文件名或路径用"的地方都必须经过这里：
- /api/download/{filename}      —— HTTP 下载接口
- download_sandbox_file 工具    —— 沙箱文件落盘到宿主机
- generate_document 工具        —— 文档落盘
- generate_chart / chart 输出   —— 图表文件名

攻击面：
    filename = "../../.env"                 读取项目密钥
    filename = "/etc/passwd"                绝对路径
    filename = "..\\..\\..\\Windows\\..."   Windows 分隔符
    remote_path = "/etc/shadow"             沙箱内任意路径
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

# 允许的文件名字符：字母数字中文、下划线、连字符、点
# （点不允许出现在开头，避免 .env / .. 之类）
_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9\u4e00-\u9fff][A-Za-z0-9\u4e00-\u9fff._-]{0,127}$")

# 明确禁止的文件名（大小写不敏感）
_FORBIDDEN_NAMES = {
    ".env", ".env.local", ".env.production", ".dev_token",
    "id_rsa", "id_ed25519", ".netrc", ".npmrc", ".pypirc",
}

# 宿主机上的输出目录（与旧版共享的 src/download 分开）：
# - download/users/<user_scope>/   当前用户的 HTTP 下载文件
# - var/user_skills/<user_scope>/  当前用户通过 install_skill 安装的技能
_SRC_DIR = Path(__file__).resolve().parent.parent
DOWNLOAD_ROOT = _SRC_DIR / "download"
USER_SKILLS_ROOT = Path(__file__).resolve().parent.parent.parent / "var" / "user_skills"


class UnsafePathError(ValueError):
    """路径不合法（尝试穿越或使用了非法字符）。"""


def sanitize_filename(filename: str, *, default_ext: str = "") -> str:
    """净化一个文件名（只取文件名，不允许任何路径成分）。

    - 去掉任何目录部分（/ 与 \\ 之后的内容）
    - 拒绝 ".."、以 "." 开头的隐藏文件、空名
    - 拒绝超长名
    - 非法字符替换为下划线，保证结果仍是安全的单层文件名
    """
    if not filename or not isinstance(filename, str):
        raise UnsafePathError("文件名为空")

    # 1) 取 basename：同时处理 / 和 \（Windows 风格穿越）
    name = filename.replace("\\", "/").split("/")[-1].strip()

    if not name or name in (".", ".."):
        raise UnsafePathError("文件名不合法")

    # 2) 明确禁止的敏感文件名
    if name.lower() in _FORBIDDEN_NAMES:
        raise UnsafePathError(f"禁止访问的文件名: {name}")

    # 3) 隐藏文件 / 以点开头一律拒绝
    if name.startswith("."):
        raise UnsafePathError("不允许以点开头的文件名")

    # 4) 非法字符替换为下划线，保留扩展名
    if not _SAFE_NAME_RE.match(name):
        stem, dot, ext = name.rpartition(".")
        if not dot:
            stem, ext = name, ""
        stem = re.sub(r"[^A-Za-z0-9\u4e00-\u9fff._-]", "_", stem)[:100]
        ext = re.sub(r"[^A-Za-z0-9]", "", ext)[:16]
        name = f"{stem}.{ext}" if ext else stem
        if not name or name.startswith("."):
            raise UnsafePathError("文件名净化后不合法")

    # 5) 扩展名约束
    if default_ext and not name.lower().endswith(default_ext.lower()):
        name = f"{name}{default_ext}"

    return name


def safe_join(base_dir: Path, filename: str) -> Path:
    """把 filename 安全地拼到 base_dir 下，并保证结果仍位于 base_dir 内。

    这是最后一道防线：即使前面的校验被绕过，
    解析后的真实路径（resolve 后）也必须仍在 base_dir 内。
    """
    base = Path(base_dir).resolve()
    safe_name = sanitize_filename(filename)
    target = (base / safe_name).resolve()

    try:
        target.relative_to(base)
    except ValueError:
        raise UnsafePathError(f"路径越界: {filename}")

    return target


def is_within(base_dir: Path, candidate: Path) -> bool:
    """判断 candidate（解析后）是否位于 base_dir 内。"""
    try:
        Path(candidate).resolve().relative_to(Path(base_dir).resolve())
        return True
    except ValueError:
        return False


def user_scope_key(user_id: str) -> str:
    """把用户 ID 映射成安全的单层目录名。

    同时附加完整 user_id 的 SHA-256 前缀，避免 "a/b" 与 "a_b" 之类的
    净化碰撞导致两个用户共用目录。
    """
    if not user_id or not isinstance(user_id, str):
        raise UnsafePathError("缺少用户身份")
    prefix = re.sub(r"[^A-Za-z0-9_-]", "_", user_id).strip("_")[:24] or "user"
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


def user_storage_dir(root: Path, user_id: str, *, create: bool = True) -> Path:
    """返回 root/users/<user_scope> 目录（同时防止符号链接逃逸）。"""
    users_root = Path(root).resolve() / "users"
    if create:
        users_root.mkdir(parents=True, exist_ok=True)
    directory = safe_join(users_root, user_scope_key(user_id))
    if not is_within(users_root, directory):
        raise UnsafePathError("用户目录越界")
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    return directory


def user_download_dir(
    user_id: str,
    *,
    root: Path | None = None,
    create: bool = True,
) -> Path:
    """当前用户的专属下载目录。不存在共享目录回退。"""
    base = Path(root) if root is not None else DOWNLOAD_ROOT
    return user_storage_dir(base, user_id, create=create)


def resolve_user_download_path(
    user_id: str,
    filename: str,
    *,
    root: Path | None = None,
    create_dir: bool = False,
) -> Path:
    """在用户专属下载目录内解析文件名（basename + resolve 双重校验）。"""
    directory = user_download_dir(user_id, root=root, create=create_dir)
    safe_name = sanitize_filename(filename)
    target = safe_join(directory, safe_name)
    if not is_within(directory, target):
        raise UnsafePathError(f"路径越界: {filename}")
    return target


def user_skills_dir(user_id: str, *, create: bool = True) -> Path:
    """当前用户通过 install_skill 安装的技能目录（不与公共技能目录混用）。"""
    return user_storage_dir(USER_SKILLS_ROOT, user_id, create=create)


def safe_subpath(base_dir: Path, relative_path: str) -> Path:
    """安全拼接多级相对路径，拒绝绝对路径与任何 ``..`` 段。"""
    if not relative_path or not isinstance(relative_path, str):
        raise UnsafePathError("路径为空")
    raw = relative_path.replace("\\", "/")
    if "\x00" in raw or raw.startswith("/"):
        raise UnsafePathError("不允许绝对路径")
    segments = raw.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise UnsafePathError("路径含非法片段")
    base = Path(base_dir).resolve()
    target = (base / raw).resolve()
    if target == base or not is_within(base, target):
        raise UnsafePathError(f"路径越界: {relative_path}")
    return target


# 沙箱内允许访问的根目录（download_sandbox_file / list_sandbox_files 用）
SANDBOX_ALLOWED_ROOTS = ("/workspace/", "/tmp/")

# 沙箱内明确禁止的路径片段
_SANDBOX_FORBIDDEN = (
    "/proc", "/sys", "/etc", "/root", "/home", "/var", "/dev",
    "docker.sock", ".env", "id_rsa", ".ssh",
)


def validate_sandbox_path(
    path: str,
    *,
    allowed_roots: tuple[str, ...] = SANDBOX_ALLOWED_ROOTS,
) -> str:
    """校验沙箱内路径：必须位于允许的根目录下，且不含危险片段。

    返回规范化后的路径（去掉 .. 与重复斜杠）。
    """
    if not path or not isinstance(path, str):
        raise UnsafePathError("路径为空")

    p = path.strip()

    # 不允许包含空字节
    if "\x00" in p:
        raise UnsafePathError("路径含非法字符")

    # P0：路径会被拼进 shell 命令（docker exec 用 '...' 包裹），
    # 必须拒绝 shell 元字符，防止命令注入（如 /workspace/a'; rm -rf / #）
    _SHELL_META = set("'\"`$\\;&|<>(){}[]*?!~\n\r\t")
    if any(ch in _SHELL_META for ch in p):
        raise UnsafePathError("路径含非法 shell 字符")

    # 规范化：折叠 .. 与 . 与重复斜杠
    parts: list[str] = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if parts:
                parts.pop()
            continue
        parts.append(seg)
    norm = "/" + "/".join(parts)

    # 必须以允许的根目录开头（根目录本身也允许，供 list_sandbox_files 使用）
    exact_root = norm in {root.rstrip("/") for root in allowed_roots}
    if not exact_root and not any(
        norm.startswith(root) for root in allowed_roots
    ):
        raise UnsafePathError(
            f"沙箱路径必须位于 {', '.join(allowed_roots)} 下"
        )

    # 禁止的路径片段
    low = norm.lower()
    for bad in _SANDBOX_FORBIDDEN:
        if bad in low:
            raise UnsafePathError(f"沙箱路径含禁止片段: {bad}")

    return norm

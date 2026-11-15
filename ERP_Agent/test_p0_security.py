"""P0 安全加固测试

覆盖：
1. 路径穿越防护（sanitize_filename / safe_join / validate_sandbox_path）
2. 认证（Bearer token 解析、dev token、资源归属）
3. 审批令牌（一次性、过期、工具名不匹配、未审批）
4. 沙箱边界（无 LocalShell 回退、无 .env 上传、按用户隔离）
5. 多租户（Agent 按用户隔离、成本按用户隔离）
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

PASS = 0
FAIL = 0
ISSUES: list[str] = []


def ok(name: str, cond: bool, detail: str = "") -> None:
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        ISSUES.append(f"{name} {detail}")
        print(f"  FAIL {name} {detail}")


# ============================================================
# 1. 路径穿越
# ============================================================
def test_path_traversal() -> None:
    print("\n[1] 路径穿越防护")
    from src.agent.path_safety import (
        UnsafePathError,
        safe_join,
        sanitize_filename,
        validate_sandbox_path,
    )

    # --- 危险文件名必须被拒绝 ---
    for bad in ["../../.env", "../secret", "..\\..\\Windows\\win.ini",
                "/etc/passwd", ".env", "..", "."]:
        try:
            r = sanitize_filename(bad)
            # 若返回了，结果必须不是危险名
            ok(f"拒绝/净化 {bad!r} -> {r!r}",
               ".." not in r and not r.startswith(".") and "/" not in r
               and "\\" not in r)
        except UnsafePathError:
            ok(f"拒绝 {bad!r}", True)

    # --- 正常文件名保留 ---
    ok("正常文件名保留", sanitize_filename("report_2026.md") == "report_2026.md")
    ok("中文文件名保留", sanitize_filename("采购报告.md") == "采购报告.md")
    ok("非法字符替换", "_" in sanitize_filename("a b<c>.md"))

    # --- safe_join 必须保证结果在目录内 ---
    base = Path("/tmp/test_download_base")
    target = safe_join(base, "report.md")
    ok("safe_join 在 base 内", str(target).startswith(str(base.resolve())))
    try:
        safe_join(base, "../../.env")
        ok("safe_join 拒绝穿越", False, "未抛异常")
    except UnsafePathError:
        ok("safe_join 拒绝穿越", True)

    # --- 沙箱路径 ---
    ok("允许 /workspace 下", validate_sandbox_path("/workspace/report.md")
       == "/workspace/report.md")
    ok("允许 /tmp 下", validate_sandbox_path("/tmp/chart.png")
       == "/tmp/chart.png")
    for bad in ["/etc/passwd", "/workspace/../../etc/passwd",
                "/workspace/a; rm -rf /", "/root/.env",
                "/workspace/$(id)"]:
        try:
            validate_sandbox_path(bad)
            ok(f"拒绝沙箱路径 {bad!r}", False, "未抛异常")
        except UnsafePathError:
            ok(f"拒绝沙箱路径 {bad!r}", True)

    # --- 规范化 ---
    ok("规范化 ..", validate_sandbox_path("/workspace/a/../b.md")
       == "/workspace/b.md")


# ============================================================
# 2. 认证
# ============================================================
def test_auth() -> None:
    print("\n[2] 认证与资源归属")
    from src.api_view.auth import (
        AuthUser,
        get_current_user,
        get_dev_token,
        is_dev_mode,
        require_owner,
        resolve_token,
    )
    import asyncio

    # dev 模式：未配 AUTH_TOKENS 时生成 token
    token = get_dev_token()
    ok("dev 模式可用", is_dev_mode(), str(is_dev_mode()))
    ok("dev token 存在", bool(token))
    ok("dev token 可解析", resolve_token(token) is not None)

    # get_current_user 校验
    async def call(auth_header):
        return await get_current_user(authorization=auth_header)

    try:
        asyncio.run(call(None))
        ok("无 header 返回 401", False, "未抛异常")
    except Exception as e:
        ok("无 header 返回 401", "401" in str(e) or "401" in type(e).__name__
           or hasattr(e, "status_code"))

    try:
        asyncio.run(call("Bearer wrong-token"))
        ok("错误 token 返回 401", False, "未抛异常")
    except Exception as e:
        ok("错误 token 返回 401", True)

    u = asyncio.run(call(f"Bearer {token}"))
    ok("正确 token 通过", isinstance(u, AuthUser))

    # require_owner
    me = AuthUser("u1", "Alice")
    require_owner("u1", me)  # 不抛即通过
    ok("本人资源通过", True)
    try:
        require_owner("u2", me)
        ok("他人资源 404", False, "未抛异常")
    except Exception as e:
        ok("他人资源 404", "404" in str(e) or hasattr(e, "status_code"))


# ============================================================
# 3. 审批令牌（mock-erp）
# ============================================================
def test_approval() -> None:
    print("\n[3] 审批令牌（一次性/过期/匹配）")
    import sqlite3
    import sys as _sys
    sys.path.insert(0, str(Path(__file__).parent.parent / "mock-erp"))

    # 用内存库建 approvals 表
    from app.db import SCHEMA
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)

    from app.approvals import create_approval, require_approval

    # 缺 approval_id → 403
    r = require_approval(conn, None, "order_create")
    ok("缺审批令牌被拒", r.get("code") == 403, str(r))

    # 正常签发
    rec = create_approval(conn, "order_create", "u1", "approved")
    aid = rec["approval_id"]
    ok("签发 approval_id", bool(aid))

    # 工具名不匹配 → 403
    r = require_approval(conn, aid, "order_update")
    ok("工具名不匹配被拒", r.get("code") == 403, str(r))

    # 正常消费
    r = require_approval(conn, aid, "order_create")
    ok("审批通过并消费", "code" not in r and r.get("approver") == "u1",
       str(r))

    # 一次性：二次使用被拒
    r = require_approval(conn, aid, "order_create")
    ok("审批一次性（重复使用被拒）", r.get("code") == 403, str(r))

    # rejected 的审批不能用
    rec2 = create_approval(conn, "alt_save", "u1", "rejected")
    r = require_approval(conn, rec2["approval_id"], "alt_save")
    ok("rejected 审批被拒", r.get("code") == 403, str(r))

    # 过期的审批不能用
    rec3 = create_approval(conn, "inventory_inbound", "u1", "approved")
    conn.execute(
        "UPDATE approvals SET expires_at='2000-01-01 00:00:00' WHERE approval_id=?",
        (rec3["approval_id"],))
    conn.commit()
    r = require_approval(conn, rec3["approval_id"], "inventory_inbound")
    ok("过期审批被拒", r.get("code") == 403, str(r))

    # 审批消费必须立即提交：即使写接口后续校验失败/关闭连接，
    # 也不能回滚 used 标记后把同一审批令牌再次拿来用。
    import tempfile as _tempfile
    fd, db_path = _tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        c1 = sqlite3.connect(db_path)
        c1.row_factory = sqlite3.Row
        c1.executescript(SCHEMA)
        rec4 = create_approval(c1, "order_create", "u1", "approved")
        c1.close()
        c2 = sqlite3.connect(db_path)
        c2.row_factory = sqlite3.Row
        r = require_approval(c2, rec4["approval_id"], "order_create")
        ok("首次消费审批成功", "code" not in r, str(r))
        c2.close()  # 模拟后续校验失败/关闭连接
        c3 = sqlite3.connect(db_path)
        c3.row_factory = sqlite3.Row
        r = require_approval(c3, rec4["approval_id"], "order_create")
        ok("连接关闭后仍不可复用审批", r.get("code") == 403, str(r))
        c3.close()
    finally:
        os.unlink(db_path)


# ============================================================
# 4. 沙箱边界
# ============================================================
def test_sandbox_boundary() -> None:
    print("\n[4] 沙箱边界")
    from src.agent.backends.no_code_backend import NoCodeExecutionBackend

    nb = NoCodeExecutionBackend()
    r = nb.write("/workspace/x.md", "hi")
    ok("NoCodeExecution 拒绝写入", r.error is not None)
    r = nb.read("/workspace/x.md")
    ok("NoCodeExecution 拒绝读取", r.error is not None)
    r = nb.ls("/workspace")
    ok("NoCodeExecution 拒绝列目录", r.error is not None)

    # 源码确认：main_agent 不再回退 LocalShell
    src = Path("src/agent/main_agent.py").read_text(encoding="utf-8")
    ok("main_agent 不使用 LocalShellBackend",
       "LocalShellBackend(" not in src)
    ok("main_agent 使用 NoCodeExecutionBackend",
       "NoCodeExecutionBackend()" in src)

    # 源码确认：上传排除 .env
    ok("上传排除 .env", '".env"' in src and '".env.*"' in src)
    ok("上传排除 db/log", '"*.db"' in src and '"*.log"' in src)

    # 源码确认：沙箱创建不回退基础模式
    setup_src = Path("src/agent/backends/sandbox_setup.py").read_text(
        encoding="utf-8")
    ok("安全沙箱失败不回退基础容器",
       "refusing to fall back to an unhardened container" in setup_src)

    # 源码确认：默认 network none
    ok("沙箱默认网络隔离", 'network_mode: str = os.getenv("SANDBOX_NETWORK_MODE", "none")'
       in setup_src)


# ============================================================
# 5. 多租户
# ============================================================
def test_multitenant() -> None:
    print("\n[5] 多租户隔离")

    # sandbox_holder 按用户隔离
    from src.agent.backends.sandbox_holder import (
        clear_all_sandboxes,
        get_sandbox,
        set_sandbox,
    )
    clear_all_sandboxes()

    class FakeSB:
        def __init__(self, name):
            self.container_name = name

    set_sandbox(FakeSB("sb-a"), user_id="u-a")
    set_sandbox(FakeSB("sb-b"), user_id="u-b")
    ok("A 拿到自己的沙箱", get_sandbox("u-a").container_name == "sb-a")
    ok("B 拿到自己的沙箱", get_sandbox("u-b").container_name == "sb-b")
    ok("未注册用户拿到 None（不串用）", get_sandbox("u-c") is None)
    clear_all_sandboxes()

    # agent_loader 按用户隔离
    src = Path("src/api_view/agent_loader.py").read_text(encoding="utf-8")
    ok("AgentLoader 有 _agents 字典", "_agents" in src)
    ok("AgentLoader 有 get_agent(user_id)",
       "async def get_agent" in src)
    ok("AgentLoader 有 get_thread_owner",
       "async def get_thread_owner" in src)

    # 成本按用户隔离
    from src.agent.token_cost import CostTracker, TokenUsage
    t = CostTracker()
    t.record(TokenUsage(model="qwen-plus", role="executor",
                        prompt_tokens=100, completion_tokens=50,
                        total_tokens=150, latency_ms=10, cost=0.001,
                        thread_id="t1", user_id="u-a"))
    t.record(TokenUsage(model="qwen-plus", role="executor",
                        prompt_tokens=200, completion_tokens=100,
                        total_tokens=300, latency_ms=10, cost=0.002,
                        thread_id="t2", user_id="u-b"))
    ok("A 只看到自己的成本",
       len(t.all_summaries(user_id="u-a")) == 1)
    ok("B 只看到自己的成本",
       len(t.all_summaries(user_id="u-b")) == 1)
    ok("无过滤返回全部", len(t.all_summaries()) == 2)


# ============================================================
# 6. 接口认证覆盖
# ============================================================
def test_endpoint_auth() -> None:
    print("\n[6] 接口认证覆盖（源码检查）")
    web = Path("src/api_view/web_main.py").read_text(encoding="utf-8")
    ok("下载接口需要认证",
       'async def download_file(filename: str,\n                        user: AuthUser = Depends(get_current_user))'
       in web or "download_file" in web and "get_current_user" in web)
    ok("CORS 白名单", 'allow_origins=["*"]' not in web)
    ok("默认绑定 127.0.0.1", '"127.0.0.1"' in web)

    hist = Path("src/api_view/api/history.py").read_text(encoding="utf-8")
    ok("history 列表需认证", "get_current_user" in hist)
    ok("history 删除需认证", "Depends(get_current_user)" in hist)
    ok("history 删除有归属校验", "get_thread_owner" in hist)

    chat = Path("src/api_view/api/chat.py").read_text(encoding="utf-8")
    ok("chat stream 需认证", "get_current_user" in chat)
    ok("chat resume 需认证", "Depends(get_current_user)" in chat)
    ok("chat 有审批令牌签发", "issue_approval" in chat)

    # 写工具全覆盖
    from src.agent.config import WRITE_TOOLS
    expected = {"order_create", "order_update", "order_update_status",
                "alt_save", "inventory_inbound", "inventory_outbound",
                "supplier_create", "supplier_update_status", "part_create"}
    ok("INTERRUPT_ON_TOOLS 覆盖全部 9 个写工具",
       expected <= WRITE_TOOLS, f"缺 {expected - WRITE_TOOLS}")

    # mock-erp 写接口都要审批
    for fname, tool in [("orders.py", "order_create"),
                        ("orders.py", "order_update"),
                        ("orders.py", "order_update_status"),
                        ("inventory.py", "inventory_inbound"),
                        ("inventory.py", "inventory_outbound"),
                        ("alternatives.py", "alt_save"),
                        ("suppliers.py", "supplier_create"),
                        ("suppliers.py", "supplier_update_status"),
                        ("parts.py", "part_create")]:
        p = Path("../mock-erp/app/routers") / fname
        txt = p.read_text(encoding="utf-8")
        ok(f"mock-erp {tool} 有审批校验",
           f'require_approval(conn, x_approval_id, "{tool}")' in txt,
           "缺失")

    # 前端不再硬编码 user-001
    fe = Path("frontend/src/hooks/useChat.ts").read_text(encoding="utf-8")
    ok("前端不再硬编码 user-001", "user-001" not in fe)
    ok("前端不再硬编码采购管理员", "采购管理员" not in fe)


# ============================================================
# 7. 用户级输出/技能隔离、成本按线程查询
# ============================================================
def test_user_output_isolation() -> None:
    print("\n[7] 用户级输出/技能隔离")
    from src.agent.path_safety import (
        UnsafePathError,
        resolve_user_download_path,
        safe_subpath,
        user_download_dir,
        user_scope_key,
    )
    from src.agent.tools.web_fetch import _safe_archive_path

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        a_dir = user_download_dir("alice", root=root)
        b_dir = user_download_dir("bob", root=root)
        ok("不同用户下载目录不同", a_dir != b_dir)
        ok("用户目录都在指定根内", a_dir.is_relative_to(root)
           and b_dir.is_relative_to(root))
        ok("用户名净化防碰撞",
           user_scope_key("a/b") != user_scope_key("a_b"))

        p = resolve_user_download_path("alice", "../../x.md", root=root,
                                       create_dir=True)
        ok("穿越路径只会落在本人目录", p.parent == a_dir)
        try:
            resolve_user_download_path("alice", ".env", root=root)
            ok("下载拒绝 .env", False, "未抛异常")
        except UnsafePathError:
            ok("下载拒绝 .env", True)
        try:
            safe_subpath(a_dir, "../bob/x.md")
            ok("safe_subpath 拒绝 ..", False, "未抛异常")
        except UnsafePathError:
            ok("safe_subpath 拒绝 ..", True)
        ok("safe_subpath 允许嵌套", safe_subpath(a_dir, "skill/SKILL.md")
           == (a_dir / "skill" / "SKILL.md").resolve())

    for bad in ["../evil.md", "/etc/passwd", "a/../../b", "a//b", "a\\..\\b"]:
        ok(f"压缩包拒绝危险路径 {bad!r}", not _safe_archive_path(bad))
    ok("压缩包允许正常路径", _safe_archive_path("my-skill/SKILL.md"))

    # 源码检查：下载只看用户目录、删除会清理 checkpoint、技能按用户隔离
    web = Path("src/api_view/web_main.py").read_text(encoding="utf-8")
    ok("下载接口使用用户专属目录", "user_download_dir" in web
       and "sanitize_filename" in web and "safe_join" in web
       and "is_within" in web)
    ok("dev token 只发给回环客户端", "_is_loopback_client" in web)
    ok("CORS 禁止通配符", 'CORS_ORIGINS 不允许通配符' in web)

    loader_src = Path("src/api_view/agent_loader.py").read_text(encoding="utf-8")
    ok("首次请求即绑定线程归属", "claim_conversation" in loader_src)
    ok("删除会话清理 checkpoints", "delete_thread" in loader_src)
    ok("展示消息读写校验归属", "save_display_messages" in loader_src
       and "get_thread_owner" in loader_src)
    ok("不再保留全局 agent 兼容属性", "def agent(self)" not in loader_src)

    store_src = Path("src/api_view/mongodb_store.py").read_text(encoding="utf-8")
    ok("Store 不对 namespace 数组建错误唯一索引",
       'create_index([("namespace", 1), ("key", 1)], unique=True)' not in store_src)
    ok("Store 按 namespace 数组前缀查询", "_ns_prefix_query" in store_src)

    main_src = Path("src/agent/main_agent.py").read_text(encoding="utf-8")
    ok("持久化技能命名空间按用户隔离",
       "*SKILLS_STORE_NAMESPACE, user_context.user_id" in main_src)
    ok("沙箱上传使用源码白名单", "src/agent/" in main_src
       and "src/__init__.py" in main_src)
    ok("沙箱容器标签按用户设置", "labels=sandbox_labels_for_user" in main_src)
    ok("用户技能目录按用户解析", "user_skills_dir" in main_src)

    wf = Path("src/agent/tools/web_fetch.py").read_text(encoding="utf-8")
    ok("install_skill 不写公共技能库",
       "host_skills_dir = Path(SKILLS_DIR)" not in wf
       and "user_skills_dir(user_id, create=True)" in wf)
    ok("压缩包含路径净化", "_safe_archive_path" in wf)

    # Token 成本按 用户+线程 聚合
    from src.agent.token_cost import CostTracker, TokenUsage
    t = CostTracker()
    for uid, tid, cost in [("u-a", "t1", 0.001), ("u-a", "t2", 0.002),
                           ("u-b", "t1", 0.004)]:
        t.record(TokenUsage(model="qwen-plus", role="executor",
                            prompt_tokens=1, completion_tokens=1,
                            total_tokens=2, latency_ms=1, cost=cost,
                            thread_id=tid, user_id=uid))
    ok("成本按用户+线程可查", t.summary("t1", user_id="u-a")["calls"] == 1)
    ok("A 查不到 B 的同名线程成本",
       t.summary("t1", user_id="u-a")["cost"] == 0.001)
    ok("成本按用户过滤", len(t.all_summaries(user_id="u-a")) == 2)


# ============================================================
# 8. 订单服务端校验（EOL/NRND/金额/类型）
# ============================================================
def test_order_server_validation() -> None:
    print("\n[8] 订单服务端校验")
    import sqlite3
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).parent.parent / "mock-erp"))
    from app.db import SCHEMA
    from app.routers.orders import _validate_order_details

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    now = "2026-01-01 00:00:00"
    for pid, code, lifecycle in [(1, "P-OK", "量产"),
                                 (2, "P-EOL", "EOL"),
                                 (3, "P-NRND", "NRND")]:
        conn.execute(
            "INSERT INTO parts (id,partCode,name,lifecycle,deleted,createTime,updateTime) "
            "VALUES (?,?,?,?,0,?,?)", (pid, code, code, lifecycle, now, now))
    conn.commit()

    r = _validate_order_details(conn, [{"partId": 1, "quantity": 2,
                                        "unitPrice": 3.5}])
    ok("正常订单通过", "code" not in r, str(r))
    ok("金额服务端用 Decimal 重算", r.get("total") == 7.0, str(r.get("total")))
    r = _validate_order_details(conn, [{"partId": 2, "quantity": 1,
                                        "unitPrice": 1}])
    ok("EOL 物料被服务端拒绝", r.get("code") == 400 and "EOL" in r.get("message", ""),
       str(r))
    r = _validate_order_details(conn, [{"partId": 3, "quantity": 1,
                                        "unitPrice": 1}])
    ok("NRND 物料返回警告", "code" not in r and r.get("warnings"), str(r))
    for bad in [
        [{"partId": 1, "quantity": "abc", "unitPrice": 1}],
        [{"partId": 1, "quantity": 1, "unitPrice": "NaN"}],
        [{"partId": 999, "quantity": 1, "unitPrice": 1}],
        [],
    ]:
        r = _validate_order_details(conn, bad)
        ok(f"非法明细返回 400: {bad!r}", r.get("code") == 400, str(r))

    # 订单更新不能只改 totalAmount（源码检查：safe_payload 只接收服务端重算值）
    orders_src = Path("../mock-erp/app/routers/orders.py").read_text(
        encoding="utf-8")
    ok("update 忽略客户端 totalAmount",
       "safe_payload[\"totalAmount\"] = v[\"total\"]" in orders_src
       and "args.append(payload[col])" not in orders_src)


# ============================================================
# 8.5 短期签名下载 URL（浏览器直接点击不再 401）
# ============================================================
def test_signed_download() -> None:
    print("\n[8.5] 短期签名下载 URL")
    import time
    from urllib.parse import parse_qs, urlparse
    from fastapi.testclient import TestClient
    from src.agent import path_safety
    from src.agent.download_signing import (
        build_download_url,
        verify_download_token,
    )
    from src.agent.path_safety import resolve_user_download_path
    from src.api_view import web_main
    from src.api_view.auth import AuthUser

    old_secret = os.environ.get("DOWNLOAD_URL_SECRET")
    old_root = path_safety.DOWNLOAD_ROOT
    os.environ["DOWNLOAD_URL_SECRET"] = "unit-test-download-secret-32chars!"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path_safety.DOWNLOAD_ROOT = root
            alice_file = resolve_user_download_path(
                "alice", "report.md", root=root, create_dir=True)
            alice_file.write_text("alice report", encoding="utf-8")
            bob_file = resolve_user_download_path(
                "bob", "report.md", root=root, create_dir=True)
            bob_file.write_text("bob report", encoding="utf-8")

            now = int(time.time())
            url = build_download_url(
                "alice", "report.md", base_url="http://testserver",
                ttl=60, now=now)
            parsed = urlparse(url)
            q = parse_qs(parsed.query)
            ok("URL 含 exp/uid/sig", set(q) >= {"exp", "uid", "sig"})
            uid, exp, sig = q["uid"][0], int(q["exp"][0]), q["sig"][0]
            ok("签名可验证并返回用户",
               verify_download_token("report.md", uid=uid, expires=exp,
                                     signature=sig, now=now) == "alice")
            ok("篡改文件名签名失效",
               verify_download_token("other.md", uid=uid, expires=exp,
                                     signature=sig, now=now) is None)
            ok("签名过期失效",
               verify_download_token("report.md", uid=uid, expires=exp,
                                     signature=sig, now=exp + 1) is None)

            client = TestClient(web_main.app)
            r = client.get(f"{parsed.path}?{parsed.query}")
            ok("无 Authorization 也可用签名 URL 下载",
               r.status_code == 200 and r.content == b"alice report",
               f"status={r.status_code} body={r.content[:40]!r}")
            bad = f"{parsed.path}?" + parsed.query.replace(
                f"sig={sig}", "sig=" + ("0" if sig[0] != "0" else "1") + sig[1:], 1)
            r = client.get(bad)
            ok("篡改签名返回 401", r.status_code == 401, str(r.status_code))
            r = client.get(parsed.path)
            ok("无签名且无登录返回 401", r.status_code == 401, str(r.status_code))

            # Bearer 路径仍然可用
            current = {"user": AuthUser("alice", "Alice")}
            web_main.app.dependency_overrides[web_main.get_optional_user] = (
                lambda: current["user"])
            try:
                r = client.get("/api/download/report.md")
                ok("Bearer 路由仍按用户目录鉴权",
                   r.status_code == 200 and r.content == b"alice report",
                   f"status={r.status_code}")
                current["user"] = AuthUser("bob", "Bob")
                r = client.get("/api/download/report.md")
                ok("Bearer 用户不会串读他人文件",
                   r.status_code == 200 and r.content == b"bob report",
                   f"status={r.status_code}")
            finally:
                web_main.app.dependency_overrides.clear()
    finally:
        path_safety.DOWNLOAD_ROOT = old_root
        if old_secret is None:
            os.environ.pop("DOWNLOAD_URL_SECRET", None)
        else:
            os.environ["DOWNLOAD_URL_SECRET"] = old_secret


# ============================================================
# 9. 新增边界：MCP / mock-erp / 沙箱 / Compose 源码检查
# ============================================================
def test_new_boundaries_source() -> None:
    print("\n[9] MCP / mock-erp / 沙箱 / Compose 边界")
    mock_main = Path("../mock-erp/app/main.py").read_text(encoding="utf-8")
    ok("mock-erp CORS 白名单", 'allow_origins=["*"]' not in mock_main
       and "CORS_ORIGINS" in mock_main)
    ok("mock-erp 非回环拒绝默认服务令牌",
       "using_default_service_token" in mock_main)
    appr = Path("../mock-erp/app/routers/approvals.py").read_text(encoding="utf-8")
    ok("审批签发校验服务令牌", "verify_service_token" in appr)
    ok("默认服务令牌只允许本机回环", "using_default_service_token" in appr)
    mock_orders = Path("../mock-erp/app/routers/orders.py").read_text(encoding="utf-8")
    ok("订单校验使用 EOL 大小写无关", ".strip().upper()" in mock_orders)
    ok("订单金额 Decimal", "from decimal import Decimal" in mock_orders)

    mcp = Path("src/mcp_server/server_main.py").read_text(encoding="utf-8")
    ok("MCP 非回环必须认证", "_validate_bind_security" in mcp
       and "MCP_AUTH_TOKEN" in mcp)
    scfg = Path("src/mcp_server/server_config.py").read_text(encoding="utf-8")
    ok("MCP 默认只监听 127.0.0.1",
       'MCP_HOST = os.getenv("MCP_HOST", "127.0.0.1")' in scfg)

    setup = Path("src/agent/backends/sandbox_setup.py").read_text(encoding="utf-8")
    ok("沙箱以非 root 运行", '"user": config.run_as_user' in setup)
    ok("沙箱丢弃全部 capability",
       'host_config_kwargs["cap_drop"] = ["ALL"]' in setup)
    ok("沙箱只读根文件系统", '"read_only": config.read_only' in setup)
    ok("沙箱默认禁网", 'network_mode: str = os.getenv("SANDBOX_NETWORK_MODE", "none")'
       in setup)
    ok("沙箱容器归属标签", '"labels": dict(config.labels or {})' in setup)
    ok("seccomp 以内联 JSON 传给 Docker", 'f"seccomp={seccomp_json}"' in setup)

    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    ok("compose 不再定义固定共享 erp-sandbox 服务",
       "container_name: erp-sandbox\n" not in compose)
    ok("compose 不发布 MCP 9000 端口", '"9000:9000"' not in compose
       and "9000:9000" not in compose)
    ok("compose 强制 MCP_AUTH_TOKEN", "MCP_AUTH_TOKEN:?请在 .env 中配置" in compose)
    ok("compose 强制 AUTH_TOKENS", "AUTH_TOKENS:?请在 .env 中配置" in compose)
    ok("compose 数据面/控制面网络分离", "data-net" in compose
       and "mcp-net" in compose and "internal: true" in compose)
    ok("compose 宿主机端口只绑定回环", '"127.0.0.1:8000:8000"' in compose
       and '"127.0.0.1:3000:3000"' in compose)
    ok("compose 内置 mock-erp 容器", "container_name: erp-mock-erp" in compose
       and "context: ../mock-erp" in compose)
    ok("compose 不依赖 host.docker.internal", "host.docker.internal" not in compose)
    ok("沙箱镜像运行时降权", "USER 1000:1000" in Path(
        "docker/sandbox.Dockerfile").read_text(encoding="utf-8"))

    # 前端认证门卫 + 不硬编码 user_id
    auth_gate = Path("frontend/src/components/auth/AuthGate.tsx")
    ok("前端有 token 登录门卫", auth_gate.exists()
       and "getAuthToken" in auth_gate.read_text(encoding="utf-8"))
    fe_api = Path("frontend/src/lib/api.ts").read_text(encoding="utf-8")
    ok("前端 401 清理 token", "response.status === 401" in fe_api)

    # 审批上下文显式传入 SSE 任务，避免 contextvars 丢失
    chat = Path("src/api_view/api/chat.py").read_text(encoding="utf-8")
    ok("resume 显式传审批到生成器", "approvals=approvals" in chat
       and "set_approvals(approvals or {})" in chat)
    ok("resume 仅对服务端 pending 写工具签发",
       "tool_name not in WRITE_TOOLS" in chat)
    ok("resume 拒绝决策也登记审计", '"rejected"' in chat)
    appr_src = Path("../mock-erp/app/approvals.py").read_text(encoding="utf-8")
    ok("审批一次性消费立即提交", "cur.rowcount != 1" in appr_src
       and "WHERE approval_id=? AND used=0" in appr_src)
    main_src = Path("src/agent/main_agent.py").read_text(encoding="utf-8")
    ok("AGENTS.md 不交给沙箱 backend 读取",
       "memory=[str(MEMORY_DIR" not in main_src
       and "_load_memory_prompt" in main_src)
    from src.agent.main_agent import _load_memory_prompt, MEMORY_DIR
    memory_prompt = _load_memory_prompt(MEMORY_DIR)
    ok("AGENTS.md 宿主机侧注入成功",
       "<agent_memory>" in memory_prompt and "禁止" in memory_prompt)

    web = Path("src/api_view/web_main.py").read_text(encoding="utf-8")
    ok("下载接口支持短期签名 URL", "verify_download_token" in web
       and "get_optional_user" in web)
    for tool_file in ("src/agent/tools/download_sandbox_file.py",
                      "src/agent/tools/document_generator.py"):
        tool_src = Path(tool_file).read_text(encoding="utf-8")
        ok(f"{Path(tool_file).name} 生成签名下载链接",
           "build_download_url" in tool_src)


def main() -> int:
    test_path_traversal()
    test_auth()
    test_approval()
    test_sandbox_boundary()
    test_multitenant()
    test_endpoint_auth()
    test_user_output_isolation()
    test_order_server_validation()
    test_signed_download()
    test_new_boundaries_source()

    print(f"\n{'=' * 55}")
    print(f"通过 {PASS} / 失败 {FAIL}")
    if ISSUES:
        print("\n失败详情:")
        for i in ISSUES:
            print(f"  [FAIL] {i}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())

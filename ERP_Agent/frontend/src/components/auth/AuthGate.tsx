"use client";

import { useEffect, useState } from "react";
import { ensureDevToken, getAuthToken, setAuthToken } from "@/lib/api";

/**
 * 认证门卫。
 *
 * 前端不再自带 user_id；身份只能由后端根据 Bearer token 解析。
 * - 本地开发（后端未配置 AUTH_TOKENS）会自动向后端换取 dev token；
 * - 生产模式（后端配置了 AUTH_TOKENS）需要用户输入管理员发放的登录 token，
 *   仅保存在 sessionStorage，不写入代码或请求体。
 */
export default function AuthGate({ children }: { children: React.ReactNode }) {
  const [status, setStatus] = useState<"checking" | "ready" | "need-token">("checking");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    let alive = true;
    (async () => {
      if (getAuthToken()) {
        if (alive) setStatus("ready");
        return;
      }
      const ok = await ensureDevToken();
      if (alive) setStatus(ok ? "ready" : "need-token");
    })();
    return () => {
      alive = false;
    };
  }, []);

  if (status === "checking") {
    return (
      <div className="flex h-screen items-center justify-center text-sm text-gray-500">
        正在验证登录状态…
      </div>
    );
  }

  if (status === "need-token") {
    return (
      <div className="flex h-screen items-center justify-center bg-gray-50">
        <form
          className="w-full max-w-md rounded-xl border border-gray-200 bg-white p-6 shadow-sm"
          onSubmit={(e) => {
            e.preventDefault();
            const value = token.trim();
            if (!value) {
              setError("请输入登录 token");
              return;
            }
            setAuthToken(value);
            setError("");
            setStatus("ready");
          }}
        >
          <h1 className="text-lg font-semibold text-gray-800">登录采购助手</h1>
          <p className="mt-2 text-xs leading-5 text-gray-500">
            请输入管理员发放的登录 token。身份由服务端验证，前端不会提交用户 ID。
          </p>
          <input
            type="password"
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="Bearer token"
            autoComplete="off"
            className="mt-4 w-full rounded-lg border border-gray-200 px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-400/30"
          />
          {error && <p className="mt-2 text-xs text-red-500">{error}</p>}
          <button
            type="submit"
            className="mt-4 w-full rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white hover:bg-blue-700"
          >
            进入
          </button>
        </form>
      </div>
    );
  }

  return <>{children}</>;
}

import { Conversation, ChatRequest, ResumeRequest } from "./types";

const BASE_URL = "http://localhost:8000/api";

/**
 * P0：身份由服务端会话决定，前端不再硬编码任何用户身份。
 *
 * token 来源（开发模式）：
 *   GET /api/auth/dev-token 返回 dev token，存到 sessionStorage。
 * 生产模式：由登录流程写入 sessionStorage（key: dsh_auth_token）。
 */
const TOKEN_KEY = "dsh_auth_token";

export function getAuthToken(): string | null {
  if (typeof window === "undefined") return null;
  return window.sessionStorage.getItem(TOKEN_KEY);
}

export function setAuthToken(token: string): void {
  if (typeof window === "undefined") return;
  window.sessionStorage.setItem(TOKEN_KEY, token);
}

export function clearAuthToken(): void {
  if (typeof window === "undefined") return;
  window.sessionStorage.removeItem(TOKEN_KEY);
}

/** 开发模式：向后端换取 dev token（生产模式下该接口返回 404）。 */
export async function ensureDevToken(): Promise<boolean> {
  if (getAuthToken()) return true;
  try {
    const res = await fetch(`${BASE_URL}/auth/dev-token`);
    if (!res.ok) return false;
    const data = await res.json();
    if (data?.token) {
      setAuthToken(data.token);
      return true;
    }
  } catch {
    // 静默失败
  }
  return false;
}

function authHeaders(): Record<string, string> {
  const token = getAuthToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function fetchWithAuth(input: string, init: RequestInit = {}) {
  await ensureDevToken();
  const headers: Record<string, string> = {
    ...(init.headers as Record<string, string> | undefined),
    ...authHeaders(),
  };
  const response = await fetch(input, { ...init, headers });
  if (response.status === 401) {
    // token 失效/缺失：回到登录门卫，避免继续显示空白页面。
    clearAuthToken();
    if (typeof window !== "undefined") window.location.reload();
  }
  return response;
}

// ===== 对话 API =====
export async function streamChat(
  request: ChatRequest,
  onChunk: (chunk: string) => void,
  signal?: AbortSignal
): Promise<void> {
  // P0：不再发送 user_id / username —— 身份由服务端认证决定
  const { message, thread_id } = request;
  const response = await fetchWithAuth(`${BASE_URL}/chat/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, thread_id }),
    signal,
  });

  if (!response.ok) {
    throw new Error(`Stream failed: ${response.status}`);
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk(decoder.decode(value, { stream: true }));
  }
}

export async function resumeChat(
  request: ResumeRequest,
  onChunk: (chunk: string) => void,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetchWithAuth(
    `${BASE_URL}/chat/${request.thread_id}/resume`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resume: request.resume }),
      signal,
    }
  );

  if (!response.ok) {
    throw new Error(`Resume failed: ${response.status}`);
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk(decoder.decode(value, { stream: true }));
  }
}

export async function getChatState(threadId: string) {
  const res = await fetchWithAuth(`${BASE_URL}/chat/${threadId}/state`);
  if (!res.ok) throw new Error(`State failed: ${res.status}`);
  return res.json();
}

// ===== 历史 API =====
export async function getConversations(): Promise<Conversation[]> {
  const res = await fetchWithAuth(`${BASE_URL}/history`);
  if (!res.ok) throw new Error(`History failed: ${res.status}`);
  const data = await res.json();
  return data.conversations ?? [];
}

export async function getMessages(threadId: string) {
  const res = await fetchWithAuth(`${BASE_URL}/history/${threadId}/messages`);
  if (!res.ok) throw new Error(`Messages failed: ${res.status}`);
  const data = await res.json();
  return data.messages ?? [];
}

export async function deleteConversation(threadId: string): Promise<void> {
  const res = await fetchWithAuth(`${BASE_URL}/history/${threadId}`, {
    method: "DELETE",
  });
  if (!res.ok) throw new Error(`Delete failed: ${res.status}`);
}

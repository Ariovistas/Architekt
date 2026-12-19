// Thin fetch wrapper: same-origin only, CSRF header on every request, typed errors.

const CSRF = document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')?.content ?? "";

export class ApiError extends Error {
  constructor(message: string, public status: number, public code: string, public data: unknown) { super(message); }
}

export async function api<T = any>(method: string, path: string, body?: unknown): Promise<T> {
  const headers: Record<string, string> = { "X-CSRF-Token": CSRF };
  const init: RequestInit = { method, headers, credentials: "same-origin" };
  if (body !== undefined) { headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body); }
  const res = await fetch(path, init);
  const isJson = res.headers.get("content-type")?.includes("json");
  const data = isJson ? await res.json() : await res.text();
  if (!res.ok) {
    const err = (data as any)?.error ?? {};
    throw new ApiError(err.message || res.statusText, res.status, err.code || "http_error", data);
  }
  return data as T;
}

export async function apiRaw<T = any>(path: string, raw: string): Promise<T> {
  const res = await fetch(path, { method: "POST", credentials: "same-origin",
    headers: { "X-CSRF-Token": CSRF, "Content-Type": "application/json" }, body: raw });
  const data = await res.json();
  if (!res.ok) throw new ApiError(data?.error?.message || res.statusText, res.status, data?.error?.code || "http_error", data);
  return data as T;
}

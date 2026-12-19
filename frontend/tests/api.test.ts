// @vitest-environment jsdom
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";

let api: typeof import("../src/api");
beforeAll(async () => {
  document.head.innerHTML = '<meta name="csrf-token" content="test-csrf-token">';
  api = await import("../src/api");
});
afterEach(() => vi.unstubAllGlobals());

const reply = (status: number, body: unknown, type = "application/json") =>
  vi.fn(async () => new Response(typeof body === "string" ? body : JSON.stringify(body), { status, headers: { "content-type": type } }));

describe("api client", () => {
  it("sends the CSRF header and JSON body, same-origin", async () => {
    const f = reply(200, { ok: true });
    vi.stubGlobal("fetch", f);
    await expect(api.api("POST", "/v1/layout", { a: 1 })).resolves.toEqual({ ok: true });
    const [path, init] = f.mock.calls[0] as unknown as [string, RequestInit];
    expect(path).toBe("/v1/layout");
    expect(init.credentials).toBe("same-origin");
    expect((init.headers as Record<string, string>)["X-CSRF-Token"]).toBe("test-csrf-token");
    expect(init.body).toBe('{"a":1}');
  });
  it("sends no body on GET", async () => {
    const f = reply(200, { x: 1 });
    vi.stubGlobal("fetch", f);
    await api.api("GET", "/v1/rules");
    expect((f.mock.calls[0] as any)[1].body).toBeUndefined();
  });
  it("turns an error envelope into an ApiError", async () => {
    vi.stubGlobal("fetch", reply(409, { error: { code: "conflict", message: "head moved" } }));
    const err = await api.api("POST", "/v1/projects/p/revisions", {}).catch(e => e);
    expect(err).toBeInstanceOf(api.ApiError);
    expect(err).toMatchObject({ status: 409, code: "conflict", message: "head moved" });
  });
  it("falls back to the status text for non-JSON errors", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("boom", { status: 500, statusText: "Server Error", headers: { "content-type": "text/plain" } })));
    const err = await api.api("GET", "/v1/x").catch(e => e);
    expect(err).toMatchObject({ status: 500, code: "http_error", message: "Server Error" });
  });
  it("posts a raw design file unchanged", async () => {
    const f = reply(201, { id: "p1" });
    vi.stubGlobal("fetch", f);
    const raw = '{"format":"architekt.design/v1"}';
    await expect(api.apiRaw("/v1/import", raw)).resolves.toEqual({ id: "p1" });
    expect((f.mock.calls[0] as any)[1].body).toBe(raw);
  });
});

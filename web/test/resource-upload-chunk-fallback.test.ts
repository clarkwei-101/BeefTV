import { describe, expect, test } from "bun:test";
import axios from "axios";

import { apiClient } from "@/services/api/request";
import { ResourceUploadError, uploadResourceFile } from "@/services/api/resources";

// Regression (2026-11-12): a reference image upload aborted mid-flight surfaced as
// "参考图片上传失败：上传连接被中断" (reason=upload_truncated).
//
// Real root cause found by measurement, not by reading code: the public ingress is
//   browser -> Vercel rewrite -> ngrok -> local backend
// and ngrok was pinned to the **US** edge (`connect.us.ngrok-agent.com` in
// ~/.ngrok2/ngrok.yml). Hong Kong egress over the US edge measured 0.61 MB/s, so
// a 30 MB reference image needed 50 s+ and the hop in front of the backend cut
// the request body in half -> the backend saw a partial multipart body.
//
// The edge is now auto/AP (4.5 MB/s), but the client must not depend on it:
// when a single-shot multipart upload fails for transport reasons, it must fall
// back to the 8 MB chunked path instead of surfacing an error to the user.

type Call = { method: string; url: string };

function installAdapter(handlers: {
    multipart?: () => { status: number; body: unknown } | Error;
    chunk?: (index: number) => { status: number; body: unknown } | Error;
    complete?: () => { status: number; body: unknown } | Error;
}) {
    const previous = apiClient.defaults.adapter;
    const calls: Call[] = [];
    apiClient.defaults.adapter = async (config) => {
        const method = (config.method ?? "get").toUpperCase();
        const url = String(config.url ?? "");
        calls.push({ method, url });

        let result: { status: number; body: unknown } | Error | undefined;
        if (method === "POST" && url.endsWith("/resources")) {
            result = handlers.multipart?.();
        } else if (method === "POST" && url.endsWith("/resources/uploads")) {
            result = { status: 200, body: { code: 0, msg: "", data: { uploadId: "up-1", chunkSize: 8 << 20, chunkCount: 1 } } };
        } else if (method === "PUT" && url.includes("/chunks/")) {
            const index = Number(url.split("/chunks/")[1]);
            result = handlers.chunk?.(index);
        } else if (method === "POST" && url.endsWith("/complete")) {
            result = handlers.complete?.();
        }
        if (!result) {
            throw new Error(`unexpected request ${method} ${url}`);
        }
        if (result instanceof Error) throw result;
        if (result.status >= 400) {
            throw new axios.AxiosError(`Request failed with status code ${result.status}`, "ERR_BAD_REQUEST", config, undefined, {
                data: result.body,
                status: result.status,
                statusText: "Error",
                headers: {},
                config,
            });
        }
        return { data: result.body, status: result.status, statusText: "OK", headers: {}, config };
    };
    return { calls, restore: () => { apiClient.defaults.adapter = previous; } };
}

describe("上传失败的降级路径", () => {
    test("单发被网关掐断后自动改走分片并成功", async () => {
        const { calls, restore } = installAdapter({
            // 公网入口把大包掐断：Vercel rewrite 返回 502。
            multipart: () => ({ status: 502, body: { code: 502, data: null, msg: "ROUTER_EXTERNAL_TARGET_ERROR" } }),
            chunk: () => ({ status: 200, body: { code: 0, msg: "", data: { index: 0 } } }),
            complete: () => ({ status: 200, body: { code: 0, msg: "", data: { resource: { id: "res-chunked", kind: "image", status: "ready", publicUrl: "", size: 1 } } } }),
        });
        try {
            const resource = await uploadResourceFile(new Blob(["x"], { type: "image/png" }), "image", { fileName: "x.png" });
            expect(resource.id).toBe("res-chunked");
            expect(calls.some((call) => call.url.includes("/chunks/"))).toBe(true);
            expect(calls.some((call) => call.url.endsWith("/complete"))).toBe(true);
        } finally {
            restore();
        }
    });

    test("报文被截断（400 + upload_truncated）也降级到分片", async () => {
        const { calls, restore } = installAdapter({
            multipart: () => ({ status: 400, body: { code: 400, data: null, msg: "上传连接被中断，素材没有完整传到服务器", reason: "upload_truncated" } }),
            chunk: () => ({ status: 200, body: { code: 0, msg: "", data: { index: 0 } } }),
            complete: () => ({ status: 200, body: { code: 0, msg: "", data: { resource: { id: "res-truncated", kind: "image", status: "ready", publicUrl: "", size: 1 } } } }),
        });
        try {
            const resource = await uploadResourceFile(new Blob(["x"], { type: "image/png" }), "image", { fileName: "x.png" });
            expect(resource.id).toBe("res-truncated");
            expect(calls.some((call) => call.url.includes("/chunks/"))).toBe(true);
        } finally {
            restore();
        }
    });

    test("鉴权与配额类失败不降级（重传没有意义）", async () => {
        for (const status of [401, 403, 413, 429]) {
            const { calls, restore } = installAdapter({
                multipart: () => ({ status, body: { code: status, data: null, msg: "拒绝" } }),
            });
            try {
                await uploadResourceFile(new Blob(["x"], { type: "image/png" }), "image", { fileName: "x.png" });
                throw new Error("上传本应失败");
            } catch (error) {
                expect(error).toBeInstanceOf(ResourceUploadError);
                expect(calls.some((call) => call.url.includes("/chunks/"))).toBe(false);
            } finally {
                restore();
            }
        }
    });
});

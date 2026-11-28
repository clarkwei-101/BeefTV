import { describe, expect, test } from "bun:test";

import { getBackendUrl, normalizeBackendBaseURL, readBackendFromLocation, resetBackendBaseURLCache, resolveBackendBaseURL } from "../src/lib/api-config";

function location(href: string) {
    const url = new URL(href);
    return { href, search: url.search };
}

describe("backend endpoint resolution", () => {
    test("build-time env wins over the query parameter", () => {
        resetBackendBaseURLCache();
        const source = location("https://clarkwei.example.com/?backend=https://evil.test");
        expect(resolveBackendBaseURL("https://backend.test", source)).toBe("https://backend.test/api");
        resetBackendBaseURLCache();
    });

    test("query parameter is used when no env is set", () => {
        resetBackendBaseURLCache();
        const source = location("https://clarkwei.example.com/?backend=https%3A%2F%2Ftunnel.test%2F");
        expect(resolveBackendBaseURL("", source)).toBe("https://tunnel.test/api");
        resetBackendBaseURLCache();
    });

    test("resolution is cached so a second caller does not lose the query backend", () => {
        resetBackendBaseURLCache();
        const source = location("https://clarkwei.example.com/?backend=https://tunnel.test");
        expect(resolveBackendBaseURL("", source)).toBe("https://tunnel.test/api");
        // 第二次调用：地址栏上的参数已经被抹掉了，缓存必须撑住。
        expect(resolveBackendBaseURL("", source)).toBe("https://tunnel.test/api");
        resetBackendBaseURLCache();
    });

    test("falls back to same-origin /api", () => {
        resetBackendBaseURLCache();
        expect(resolveBackendBaseURL("", location("https://clarkwei.example.com/canvas"))).toBe("/api");
        resetBackendBaseURLCache();
    });

    test("non-http schemes in the query parameter are rejected", () => {
        resetBackendBaseURLCache();
        const source = location("https://clarkwei.example.com/?backend=file:///etc/passwd");
        expect(readBackendFromLocation(source)).toBeNull();
        expect(resolveBackendBaseURL("", source)).toBe("/api");
        resetBackendBaseURLCache();
    });

    test("relative query backends are accepted", () => {
        resetBackendBaseURLCache();
        expect(readBackendFromLocation(location("https://clarkwei.example.com/?backend=%2Fapi"))).toBe("/api");
        resetBackendBaseURLCache();
    });

    test("trailing slashes are removed from env values", () => {
        resetBackendBaseURLCache();
        expect(resolveBackendBaseURL("https://backend.test/")).toBe("https://backend.test/api");
        expect(resolveBackendBaseURL("https://backend.test/api/")).toBe("https://backend.test/api");
        resetBackendBaseURLCache();
    });

    test("a query backend with a path keeps the path", () => {
        resetBackendBaseURLCache();
        expect(readBackendFromLocation(location("https://clarkwei.example.com/?backend=https%3A%2F%2Ftunnel.test%2Fapi"))).toBe("https://tunnel.test/api");
        resetBackendBaseURLCache();
    });
});

describe("backend base URL normalization", () => {
    test("a bare origin gains the /api prefix", () => {
        // axios 的 baseURL 与业务路径是拼接关系：baseURL 不带 /api 时
        // "/resources/..." 会被打到后端根路径上，表现为 404。
        expect(normalizeBackendBaseURL("https://abc.trycloudflare.com")).toBe("https://abc.trycloudflare.com/api");
    });

    test("an origin that already carries /api is left alone", () => {
        expect(normalizeBackendBaseURL("https://abc.trycloudflare.com/api")).toBe("https://abc.trycloudflare.com/api");
        expect(normalizeBackendBaseURL("https://abc.trycloudflare.com/api/")).toBe("https://abc.trycloudflare.com/api");
    });

    test("a nested path is preserved rather than replaced", () => {
        expect(normalizeBackendBaseURL("https://gw.test/gateway")).toBe("https://gw.test/gateway");
    });

    test("relative paths keep their shape and drop trailing slashes", () => {
        expect(normalizeBackendBaseURL("/api")).toBe("/api");
        expect(normalizeBackendBaseURL("/api/")).toBe("/api");
        expect(normalizeBackendBaseURL("/")).toBe("/api");
    });

    test("blank and non-http inputs are rejected", () => {
        expect(normalizeBackendBaseURL("")).toBeNull();
        expect(normalizeBackendBaseURL("   ")).toBeNull();
        expect(normalizeBackendBaseURL(null)).toBeNull();
        expect(normalizeBackendBaseURL("file:///etc/passwd")).toBeNull();
        expect(normalizeBackendBaseURL("javascript:alert(1)")).toBeNull();
        expect(normalizeBackendBaseURL("not-a-url")).toBeNull();
    });

    test("http is accepted for local development", () => {
        expect(normalizeBackendBaseURL("http://127.0.0.1:8080")).toBe("http://127.0.0.1:8080/api");
    });
});

describe("getBackendUrl", () => {
    test("falls back to the same-origin /api path when nothing is configured", () => {
        resetBackendBaseURLCache();
        expect(getBackendUrl()).toBe("/api");
        resetBackendBaseURLCache();
    });
});

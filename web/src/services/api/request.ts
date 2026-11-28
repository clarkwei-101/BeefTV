import axios, { type AxiosRequestConfig, type AxiosResponse } from "axios";

import { assertUserScope, isUserScopeAbandonedError, type CapturedUserScope } from "@/lib/user-scope-guard";
import { readAuthToken } from "@/services/api/auth-token";
import { readAccessToken } from "@/services/api/access-token";
import { getBackendUrl } from "@/lib/api-config";

export type ApiParams = Record<string, string | string[] | number | number[] | undefined>;

/**
 * 部署级访问令牌的请求头名，必须与后端 handler.AccessTokenHeader 一致。
 * 后端按 头 -> 查询参数 -> cookie 的顺序取令牌，cookie 只在 GET/HEAD 生效。
 */
export const ACCESS_TOKEN_HEADER = "X-Clarkwei-Access-Token";

/**
 * 改名窗口期仍在流通的旧头名。后端同时接受两个名字，前端也两个都发：
 * 这样旧后端与新后端都能认出令牌，不会因为单向改名漂移而全量 401。
 */
export const ACCESS_TOKEN_HEADER_ALIAS = "X-Beeftv-Access-Token";

export type BackendEnvelope<T> = {
    code: number;
    data: T;
    msg: string;
    reason?: string;
};

/**
 * 业务错误的统一载体：HTTP 200 只代表传输完成，code/reason 才决定业务是否成功。
 * 调用方应依赖机器可读字段做分支，message 仅用于向用户展示，避免把后端文案当协议解析。
 */

export class ApiError extends Error {
    readonly status?: number;
    readonly code?: number;
    readonly reason?: string;
    readonly retryable: boolean;
    readonly retryAfterMs?: number;
    readonly cause?: unknown;

    constructor(message: string, options: { status?: number; code?: number; reason?: string; retryable?: boolean; retryAfterMs?: number; cause?: unknown } = {}) {
        super(message);
        this.name = "ApiError";
        this.status = options.status;
        this.code = options.code;
        this.reason = options.reason;
        this.retryable = options.retryable ?? isRetryableStatus(options.status ?? options.code);
        this.retryAfterMs = options.retryAfterMs;
        this.cause = options.cause;
    }
}

// 所有后端 JSON 请求共用同一实例，避免认证、Base URL 和错误语义在模块间漂移。
// 后端地址的解析规则见 lib/api-config.ts：构建期 VITE_API_BASE_URL 优先，
// 其次是地址栏上的 ?backend=（隧道地址轮换时不必重新构建），最后是同源 /api。
export let apiBaseURL = getBackendUrl();
// 本地预览和桌面模式都必须在后端暂不可用时尽快降级到本地工作区；
// 没有超时会让启动水合一直停留在 loading，Playwright 和用户都看不到页面。
export const apiClient = axios.create({ baseURL: apiBaseURL, withCredentials: true, timeout: 4_000 });

export function configureApiRuntime(baseURL: string, launchToken: string, uiBootstrapToken?: string) {
    apiBaseURL = baseURL;
    apiClient.defaults.baseURL = baseURL;
    apiClient.defaults.headers.common["X-Desktop-Token"] = launchToken;
    if (uiBootstrapToken) apiClient.defaults.headers.common["X-Clarkwei-UI-Bootstrap"] = uiBootstrapToken;
    else delete apiClient.defaults.headers.common["X-Clarkwei-UI-Bootstrap"];
}

/**
 * 解包后端业务信封的唯一边界。这里把非零业务 code 转成 ApiError，保留 reason、重试语义和 Retry-After；
 * 取消请求必须继续抛出 AbortError，不能被包装成普通失败，否则页面切换会被误报为错误。
 */

export async function request<T>(promise: Promise<{ data: BackendEnvelope<T>; status?: number; headers?: unknown }>) {
    try {
        const response = await promise;
        if (response.data.code !== 0) {
            throw new ApiError(response.data.msg || "请求失败", {
                status: response.status,
                code: response.data.code,
                reason: response.data.reason,
                retryable: isRetryableStatus(response.status) || isRetryableStatus(response.data.code),
                retryAfterMs: retryAfterMilliseconds(response.headers),
            });
        }
        return response.data.data;
    } catch (error) {
        throw unwrapTransportError(error);
    }
}

function unwrapTransportError(error: unknown): never {
    if (error instanceof ApiError || (error instanceof DOMException && error.name === "AbortError") || isUserScopeAbandonedError(error)) {
        throw error;
    }
    if (axios.isCancel(error) || (axios.isAxiosError(error) && error.code === axios.AxiosError.ERR_CANCELED)) {
        throw new DOMException("请求已取消", "AbortError");
    }
    if (axios.isAxiosError<BackendEnvelope<unknown>>(error)) {
        const status = error.response?.status;
        const code = error.response?.data?.code;
        throw new ApiError(error.response?.data?.msg || transportFailureMessage(status, error.message), {
            status,
            code,
            reason: error.response?.data?.reason,
            retryable: isRetryableStatus(status) || isRetryableStatus(code),
            retryAfterMs: retryAfterMilliseconds(error.response?.headers),
            cause: error,
        });
    }
    throw error;
}

function transportFailureMessage(status?: number, fallback?: string) {
    switch (status) {
        case 502:
            return "后端服务暂时不可用，请稍后重试";
        case 503:
            return "服务暂时不可用，请稍后重试";
        case 504:
            return "服务响应超时，请稍后重试";
        default:
            return fallback || "请求失败";
    }
}

function isRetryableStatus(status?: number) {
    return status === 408 || status === 425 || status === 429 || (status !== undefined && status >= 500 && status <= 599);
}

function retryAfterMilliseconds(headers: unknown) {
    if (!headers || typeof headers !== "object") return undefined;
    const headerBag = headers as { get?: (name: string) => unknown; [key: string]: unknown };
    const rawValue = headerBag.get?.("retry-after") ?? headerBag["retry-after"] ?? headerBag["Retry-After"];
    const value = Array.isArray(rawValue) ? rawValue[0] : rawValue;
    if (value === undefined || value === null) return undefined;
    const text = String(value).trim();
    if (!text) return undefined;
    const seconds = Number(text);
    if (Number.isFinite(seconds) && seconds >= 0) return Math.ceil(seconds * 1000);
    const retryAt = Date.parse(text);
    if (!Number.isFinite(retryAt)) return undefined;
    return Math.max(0, retryAt - Date.now());
}

export type HttpRequestConfig = Omit<AxiosRequestConfig, "method" | "url" | "data" | "baseURL"> & {
    expectedScope?: CapturedUserScope;
};

function assertExpectedHttpScope(config?: { expectedScope?: CapturedUserScope }) {
    if (config?.expectedScope) assertUserScope(config.expectedScope);
}

apiClient.interceptors.request.use((config) => {
    assertExpectedHttpScope(config as HttpRequestConfig);
    try {
        const token = readAuthToken();
        if (token && !config.headers?.Authorization) {
            config.headers = config.headers ?? {};
            (config.headers as Record<string, string>).Authorization = `Bearer ${token}`;
        }
    } catch {
        // 读取不到 token 时跳过：请求以匿名身份发出，由后端返回 401。
    }
    // 部署级访问令牌（公网形态的入口边界）。账号系统已退役，登录态不再由
    // session token 表达，但公网实例仍可能配置了 CANVAS_ACCESS_TOKEN；
    // 令牌缺失时写操作会拿到 401「缺少或无效的访问令牌」。
    try {
        const accessToken = readAccessToken();
        if (accessToken) {
            config.headers = config.headers ?? {};
            const headers = config.headers as Record<string, string>;
            if (!headers[ACCESS_TOKEN_HEADER]) headers[ACCESS_TOKEN_HEADER] = accessToken;
            if (!headers[ACCESS_TOKEN_HEADER_ALIAS]) headers[ACCESS_TOKEN_HEADER_ALIAS] = accessToken;
        }
    } catch {
        // 同上：读不到令牌不阻断请求。
    }
    return config;
});

// 401 会话失效时广播一次，供登录守卫跳转。模块不直接 import 路由，避免循环依赖。
let authExpiredNotified = false;
apiClient.interceptors.response.use(
    (response) => {
        if (response.status !== 401) authExpiredNotified = false;
        return response;
    },
    (error) => {
        if (error?.response?.status === 401 && !authExpiredNotified) {
            authExpiredNotified = true;
            try {
                window.dispatchEvent(new CustomEvent("clarkweitv:auth-expired"));
            } catch {
                // 忽略：非浏览器环境无 window。
            }
        }
        return Promise.reject(error);
    },
);

async function send<T>(method: string, url: string, data?: unknown, config?: HttpRequestConfig) {
    assertExpectedHttpScope(config);
    const result = await request<T>(apiClient.request<BackendEnvelope<T>>({ method, url, data, ...config }));
    assertExpectedHttpScope(config);
    return result;
}

/**
 * 业务 JSON 的唯一调用入口。模块不要再写 `request(apiClient.get(...))`，也不要再 `axios.create`。
 * 拦截器仍挂在 `apiClient` 上；流式 fetch、媒体 blob 和渠道中转走各自边界。
 */
export const http = {
    get: <T>(url: string, config?: HttpRequestConfig) => send<T>("get", url, undefined, config),
    post: <T>(url: string, data?: unknown, config?: HttpRequestConfig) => send<T>("post", url, data, config),
    put: <T>(url: string, data?: unknown, config?: HttpRequestConfig) => send<T>("put", url, data, config),
    patch: <T>(url: string, data?: unknown, config?: HttpRequestConfig) => send<T>("patch", url, data, config),
    delete: <T>(url: string, config?: HttpRequestConfig) => send<T>("delete", url, undefined, config),
    async raw<T>(config: AxiosRequestConfig & { expectedScope?: CapturedUserScope }): Promise<AxiosResponse<T>> {
        try {
            assertExpectedHttpScope(config);
            const result = await apiClient.request<T>(config);
            assertExpectedHttpScope(config);
            return result;
        } catch (error) {
            throw unwrapTransportError(error);
        }
    },
};

export function compactApiParams(params: ApiParams) {
    return Object.fromEntries(Object.entries(params).filter(([, value]) => value !== "" && value !== undefined && (!Array.isArray(value) || value.length > 0))) as ApiParams;
}

export function serializeApiParams(params?: ApiParams) {
    const queryParams = new URLSearchParams();
    for (const [key, value] of Object.entries(params || {})) {
        if (value === undefined) continue;
        if (Array.isArray(value)) value.forEach((item) => queryParams.append(key, String(item)));
        else queryParams.set(key, String(value));
    }
    return queryParams;
}

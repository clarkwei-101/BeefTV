// 后端地址的唯一真源。
//
// 四种来源，优先级固定：
//   1. 构建期环境变量 VITE_API_BASE_URL（历史名 VITE_CANVAS_BACKEND_URL）
//      —— 部署时钉死的远程后端。Vercel 构建产物用它指向隧道地址。
//   2. 运行时查询参数 ?backend= —— 同一份构建产物指向不同后端。
//      隧道地址会轮换（Cloudflare quick tunnel 每次重启换域名、ngrok 掉线换会话），
//      重新构建一次太慢。参数在首次解析后从地址栏抹掉，避免它留在历史记录里。
//   3. 同源相对路径 "/api" —— 开发形态由 vite dev server 的 proxy 转到
//      http://127.0.0.1:8080；公网形态由 vercel.json 的 rewrite 转到隧道。
//
// 规范化规则（这里最容易踩坑）：
//   axios 的 baseURL 与业务路径（"/resources/..."、"/tasks/..."）是**拼接**关系，
//   baseURL 不带 "/api" 就会打到后端根路径上，表现为 404 而不是明确报错。
//   所以绝对地址若不带路径，一律补上 "/api"：
//     https://abc.trycloudflare.com      -> https://abc.trycloudflare.com/api
//     https://abc.trycloudflare.com/api  -> https://abc.trycloudflare.com/api
//   相对路径 "/api" 原样保留。
//
// 同源 "/api" 是开发与生产的共同默认值：开发态走 vite proxy（附带桌面启动令牌），
// 公网态走 vercel.json 的 /api rewrite（展开 CLARKWEITV_BACKEND_ORIGIN 指向隧道）。
// 生产构建里没有后端绝对地址时回退到 "/api" 而不是写死的占位域名 ——
// 占位域名会让整站 API 静默 404，而 "/api" 至少把请求送到正确的 rewrite 路径。

export const LOCAL_BACKEND_ORIGIN = "http://127.0.0.1:8080";
export const DEFAULT_BACKEND_BASE_URL = "/api";

const BACKEND_QUERY_KEY = "backend";

/** 地址栏的可注入视图。测试用纯对象替换真实的 window.location。 */
export type BackendLocationSource = {
    search: string;
    href: string;
};

/**
 * 规范化一个后端 base URL。
 *
 * 返回 null 表示"这个输入不构成可用地址"（空串、非法协议等）。
 * 绝对地址补 "/api" 路径；相对地址保留原路径。
 */
export function normalizeBackendBaseURL(raw: string | null | undefined): string | null {
    const value = (raw ?? "").trim();
    if (!value) return null;
    if (value.startsWith("/")) {
        const withoutTrailingSlash = value.replace(/\/+$/u, "");
        return withoutTrailingSlash || DEFAULT_BACKEND_BASE_URL;
    }
    let parsed: URL;
    try {
        parsed = new URL(value);
    } catch {
        return null;
    }
    // 把任意 scheme 塞进 axios baseURL 会把请求送到意料之外的地方。
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return null;
    const path = parsed.pathname.replace(/\/+$/u, "");
    return `${parsed.origin}${path || "/api"}`;
}

/**
 * 从地址栏取后端地址。
 *
 * 允许绝对 URL（http/https）与同源相对路径（/api）。其它协议（file:、data:）
 * 一律拒绝。
 */
export function readBackendFromLocation(source?: BackendLocationSource | null): string | null {
    const location = source ?? readWindowLocation();
    if (!location) return null;
    try {
        const raw = new URLSearchParams(location.search).get(BACKEND_QUERY_KEY);
        return normalizeBackendBaseURL(raw);
    } catch {
        return null;
    }
}

function readWindowLocation(): BackendLocationSource | null {
    if (typeof window === "undefined") return null;
    try {
        return { search: window.location.search, href: window.location.href };
    } catch {
        return null;
    }
}

export function stripBackendFromLocation(source?: BackendLocationSource | null) {
    if (source) return;
    if (typeof window === "undefined") return;
    try {
        const url = new URL(window.location.href);
        if (!url.searchParams.has(BACKEND_QUERY_KEY)) return;
        url.searchParams.delete(BACKEND_QUERY_KEY);
        window.history.replaceState({}, "", url.toString());
    } catch {
        // 地址栏改写失败不影响请求本身，保留参数即可。
    }
}

/**
 * 解析本次会话生效的后端 base URL。
 *
 * env 优先于查询参数：构建期钉死的地址是部署者的决定，运行时不该被链接上的
 * 参数悄悄改写 —— 否则一条被分享出去的链接就能把访客的请求引到别处。
 *
 * 结果只解析一次并缓存：地址栏上的 ?backend= 在首次解析后就被抹掉了，
 * 第二个调用者（config-store 的 resolveBackendApiUrl 等）如果重新解析就会
 * 丢掉那个参数、拿到不同的后端地址。
 */
let resolvedBaseURL: string | null = null;

export function resolveBackendBaseURL(envBaseURL?: string | null, source?: BackendLocationSource | null): string {
    if (resolvedBaseURL) return resolvedBaseURL;
    const fromEnv = normalizeBackendBaseURL(envBaseURL);
    if (fromEnv) {
        resolvedBaseURL = fromEnv;
        return resolvedBaseURL;
    }
    const fromQuery = readBackendFromLocation(source);
    if (fromQuery) {
        stripBackendFromLocation(source);
        resolvedBaseURL = fromQuery;
        return resolvedBaseURL;
    }
    resolvedBaseURL = DEFAULT_BACKEND_BASE_URL;
    return resolvedBaseURL;
}

/**
 * 本次会话生效的后端地址（业务代码的统一入口）。
 *
 * 开发态：VITE_API_BASE_URL > ?backend= > "/api"（vite dev proxy -> 127.0.0.1:8080）
 * 生产态：VITE_API_BASE_URL > ?backend= > "/api"（vercel.json rewrite -> 隧道）
 */
export function getBackendUrl(): string {
    // import.meta.env 在 Bun.build 之类的测试 harness 里可能整体缺失，
    // 只有被 define 的单个键存在；直接读属性会在页面挂载前抛异常。
    const env = typeof import.meta.env === "object" ? import.meta.env : undefined;
    return resolveBackendBaseURL(env?.VITE_API_BASE_URL || env?.VITE_CANVAS_BACKEND_URL);
}

/** 仅供测试使用：清掉缓存，让下一次解析重新读取地址栏。 */
export function resetBackendBaseURLCache() {
    resolvedBaseURL = null;
}

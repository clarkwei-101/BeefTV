// 部署级访问令牌的唯一存放点。
//
// clarkweiTV 没有账号系统：一个安装实例只有一个工作区主人。公网形态的入口边界
// 是部署级访问令牌（后端 CANVAS_ACCESS_TOKEN），浏览器把它放在 localStorage
// 并随每个请求带上；后端另外会写一个 HttpOnly cookie 覆盖 <img src> /
// <video src> 这类无法带请求头的媒体标签。
//
// localStorage 不可用（Bun 测试、隐私模式、SSR）时退回内存，保证同一进程内
// 的请求仍然带得上令牌，而不是静默变成匿名请求然后收到 401。

const TOKEN_KEY = "clarkweitv.access.token";

// 改名前的旧键。改名把 localStorage 的键名一起换掉了，升级后老用户浏览器里
// 存的令牌会变成孤儿（读不到 → 匿名请求 → 401）。所以先读旧键，再迁移到新键。
const LEGACY_TOKEN_KEY = "beeftv.access.token";

let memoryToken: string | null = null;

function storage(): Storage | null {
    try {
        if (typeof localStorage === "undefined") return null;
        return localStorage;
    } catch {
        return null;
    }
}

export function readAccessToken(): string | null {
    const store = storage();
    if (store) {
        try {
            const value = store.getItem(TOKEN_KEY);
            if (value) return value;
        } catch {
            // 读取失败时退回内存。
        }
        try {
            const legacy = store.getItem(LEGACY_TOKEN_KEY);
            if (legacy) {
                // 迁移到新键，保留旧键直到写入成功，避免迁移途中丢令牌。
                store.setItem(TOKEN_KEY, legacy);
                store.removeItem(LEGACY_TOKEN_KEY);
                return legacy;
            }
        } catch {
            // 旧键读不到就当没有。
        }
    }
    return memoryToken;
}

export function writeAccessToken(token: string | null) {
    memoryToken = token && token.trim() ? token : null;
    const store = storage();
    if (!store) return;
    try {
        if (memoryToken) store.setItem(TOKEN_KEY, memoryToken);
        else store.removeItem(TOKEN_KEY);
    } catch {
        // 写不进去也不影响本次会话：内存里还有。
    }
    try {
        // 旧键一并清掉，避免登出后旧键还留着令牌。
        store.removeItem(LEGACY_TOKEN_KEY);
    } catch {
        // 忽略。
    }
}

/**
 * 从当前 URL 里取出访问令牌并记下来。
 *
 * 公网部署会把带令牌的链接发给使用者（形如 `?access_token=...`）。首次命中
 * 后令牌进入 localStorage，后续导航不再需要 URL 上带着它。
 */
export function captureAccessTokenFromLocation(): string | null {
    if (typeof window === "undefined") return null;
    try {
        const value = new URLSearchParams(window.location.search).get("access_token");
        if (!value || !value.trim()) return null;
        writeAccessToken(value);
        // 从地址栏抹掉令牌，避免它留在历史记录和 Referer 里。
        const url = new URL(window.location.href);
        url.searchParams.delete("access_token");
        window.history.replaceState({}, "", url.toString());
        return value;
    } catch {
        return null;
    }
}

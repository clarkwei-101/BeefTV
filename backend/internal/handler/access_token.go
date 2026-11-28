package handler

import (
	"crypto/subtle"
	"net/http"
	"os"
	"strings"
	"time"

	"infinite-canvas/backend/internal/app"

	"github.com/gin-gonic/gin"
)

// subtleEqual 用恒定时间比较两个字符串，避免按前缀泄漏令牌信息。
func subtleEqual(expected, provided string) bool {
	return subtle.ConstantTimeCompare([]byte(expected), []byte(provided)) == 1
}

// clarkweiTV 没有账号系统：一个安装实例只有一个工作区主人（workspace owner），
// 资源归属全部由工作区 scope 决定，见 handler/local_identity.go。
//
// 公网形态仍然需要一个入口边界，但这个边界不是「用户名 + 密码」，而是
// **部署级访问令牌**（可选）：
//
//	CANVAS_ACCESS_TOKEN=<secret>
//
// 语义：
//   - 未设置：实例开放，任何能访问到它的人都能使用（单机自托管工具的默认形态）。
//   - 已设置：写操作与业务读取必须出示令牌；令牌可以通过请求头、查询参数
//     或浏览器自动携带的 cookie 三种方式给出。
//
// 为什么需要 cookie 这一路：<img src> / <video src> 这类媒体标签不会带
// Authorization 头，只能靠浏览器自动携带的 cookie 认证。令牌用查询参数
// 首次命中时，后端会把它写进 HttpOnly cookie，后续媒体标签就能正常取图取视频。
//
// 安全边界：cookie 只在 GET/HEAD 上被接受，写操作仍然要求显式的令牌头或查询参数；
// cookie 是 SameSite=Lax，跨站子资源请求不会带上它，因此不引入 CSRF 面。

// AccessTokenEnv 是部署级访问令牌的环境变量名。
const AccessTokenEnv = "CANVAS_ACCESS_TOKEN"

// accessTokenCookieName 是浏览器侧的访问令牌 cookie 名。
const accessTokenCookieName = "clarkwei_access"

// legacyAccessTokenCookieName 是改名前的 cookie 名。老浏览器的 cookie 不会
// 自己改名，所以读的时候两个都读，写的时候只写新的。
const legacyAccessTokenCookieName = "beeftv_access"

// AccessTokenCookieName 暴露 cookie 名，供前端与部署脚本读取。
const AccessTokenCookieName = accessTokenCookieName

// AccessToken 返回当前部署配置的访问令牌；未设置时返回空串。
func AccessToken() string {
	return strings.TrimSpace(os.Getenv(AccessTokenEnv))
}

// AccessTokenConfigured 报告部署是否启用了访问令牌。
func AccessTokenConfigured() bool {
	return AccessToken() != ""
}

// requestIsHTTPS 判断这次请求在浏览器侧是不是 HTTPS。nginx 反代时会把
// X-Forwarded-Proto 传过来，据此决定 cookie 是否带 Secure。
func requestIsHTTPS(c *gin.Context) bool {
	if c == nil || c.Request == nil {
		return false
	}
	if c.Request.TLS != nil {
		return true
	}
	return strings.EqualFold(strings.TrimSpace(c.GetHeader("X-Forwarded-Proto")), "https")
}

// AccessTokenHeader 是浏览器与工具客户端出示访问令牌时使用的请求头。
const AccessTokenHeader = "X-Clarkwei-Access-Token"

// AccessTokenHeaderAlias 是改名窗口期仍在流通的头名。
//
// BeefTV → clarkweiTV 的批量改名把前端请求头改成了 X-Clarkwei-Access-Token，
// 但改名期间新旧构建会同时在线，旧构建仍然发送 X-Beeftv-Access-Token。
// 两边不一致时，配置了 CANVAS_ACCESS_TOKEN 的实例会让浏览器全部请求 401：
// 前端把令牌放在改名后的头上，后端根本读不到。两个头都接受，避免这类单向漂移。
const AccessTokenHeaderAlias = "X-Beeftv-Access-Token"

// requestAccessToken 从本次请求里取访问令牌。
// 顺序：显式请求头 → 查询参数 → 浏览器 cookie。
//
// 查询参数排在 cookie 前面：首次用带令牌的链接打开站点时，查询参数是唯一来源。
// cookie 排在最后：它只在 GET/HEAD 上生效，写操作不会因为浏览器自动带上
// cookie 就获得写权限。
func requestAccessToken(c *gin.Context) string {
	if c == nil || c.Request == nil {
		return ""
	}
	if value := strings.TrimSpace(c.GetHeader(AccessTokenHeader)); value != "" {
		return value
	}
	if value := strings.TrimSpace(c.GetHeader(AccessTokenHeaderAlias)); value != "" {
		return value
	}
	if value := strings.TrimSpace(c.Query("access_token")); value != "" {
		return value
	}
	if c.Request.Method != http.MethodGet && c.Request.Method != http.MethodHead {
		return ""
	}
	cookie, err := c.Request.Cookie(accessTokenCookieName)
	if err == nil {
		return strings.TrimSpace(cookie.Value)
	}
	// 老浏览器里还是改名前的 cookie 名，fallback 读一次。
	legacy, legacyErr := c.Request.Cookie(legacyAccessTokenCookieName)
	if legacyErr != nil {
		return ""
	}
	return strings.TrimSpace(legacy.Value)
}

// accessTokenMatches 用恒定时间比较令牌，避免按前缀泄漏信息。
func accessTokenMatches(expected, provided string) bool {
	if expected == "" || provided == "" {
		return false
	}
	return subtleEqual(expected, provided)
}

// setAccessTokenCookie 把访问令牌写进 HttpOnly cookie，供媒体标签等无法带
// 请求头的请求使用。
func setAccessTokenCookie(c *gin.Context, token string) {
	if strings.TrimSpace(token) == "" {
		return
	}
	http.SetCookie(c.Writer, &http.Cookie{
		Name:     accessTokenCookieName,
		Value:    token,
		Path:     "/",
		HttpOnly: true,
		Secure:   requestIsHTTPS(c),
		SameSite: http.SameSiteLaxMode,
		Expires:  time.Now().UTC().Add(30 * 24 * time.Hour),
	})
}

// accessTokenAuthorizedKey 是访问令牌中间件注入的 context 键：
// 表示本次请求已经通过部署级访问令牌校验。
const accessTokenAuthorizedKey = "clarkwei.access.authorized"

// DeploymentAuthorized 报告本次请求是否已通过部署级访问令牌校验。
//
// 操作层用它替代过去的「已登录会话」判据：隧道/反代后的 Origin 与后端 Host
// 必然不一致，位置判断挡不住公网流量，但访问令牌能。
func DeploymentAuthorized(c *gin.Context) bool {
	if c == nil {
		return false
	}
	value, exists := c.Get(accessTokenAuthorizedKey)
	if !exists {
		return false
	}
	authorized, ok := value.(bool)
	return ok && authorized
}

// AccessTokenMiddleware 是 server profile 的入口守卫。
//
// 它不判断「用户是谁」——这个实例没有用户。它只判断「请求是否被允许进入」：
//
//  1. 健康检查与只读系统信息：始终放行（探针与 watchdog 需要）。
//  2. 本机机器凭据（owner 凭据、内置助手宿主凭据）：放行。
//  3. 部署未配置 CANVAS_ACCESS_TOKEN：放行（单机自托管默认形态）。
//  4. 其余请求：必须出示正确的访问令牌。
//
// 桌面 profile 不挂载此中间件：桌面形态由启动令牌和本机同源校验负责。
func AccessTokenMiddleware(svc *app.Service) gin.HandlerFunc {
	expected := AccessToken()
	return func(c *gin.Context) {
		path := strings.TrimPrefix(c.Request.URL.Path, "/api")
		if isReadOnlyPublicPath(c.Request.Method, path) {
			c.Next()
			return
		}
		if hasMachineCredential(c, svc) {
			c.Set(accessTokenAuthorizedKey, true)
			c.Next()
			return
		}
		if expected == "" {
			// 未配置访问令牌：实例开放。
			c.Set(accessTokenAuthorizedKey, true)
			c.Next()
			return
		}
		provided := requestAccessToken(c)
		if !accessTokenMatches(expected, provided) {
			fail(c, http.StatusUnauthorized, app.Unauthorized("缺少或无效的访问令牌"))
			c.Abort()
			return
		}
		c.Set(accessTokenAuthorizedKey, true)
		// 令牌首次通过请求头或查询参数命中时下发 cookie，后续媒体标签才能读取资源。
		if strings.TrimSpace(c.GetHeader(AccessTokenHeader)) != "" ||
			strings.TrimSpace(c.GetHeader(AccessTokenHeaderAlias)) != "" ||
			strings.TrimSpace(c.Query("access_token")) != "" {
			setAccessTokenCookie(c, expected)
		}
		c.Next()
	}
}

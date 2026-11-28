package handler

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"infinite-canvas/backend/internal/app"
	"infinite-canvas/backend/internal/database"
	"infinite-canvas/backend/internal/repository"

	"github.com/gin-gonic/gin"
)

// clarkweiTV 没有账号系统。公网形态的入口边界是部署级访问令牌
// （CANVAS_ACCESS_TOKEN），不是用户名 + 密码。
//
// 这一组测试锁死三条契约：
//  1. 未配置访问令牌时实例开放（单机自托管默认形态）。
//  2. 配置访问令牌后，请求必须出示正确令牌；错误令牌与缺失令牌都要 401。
//  3. 令牌通过查询参数首次命中时下发 HttpOnly cookie，让 <img src> /
//     <video src> 这类无法带请求头的媒体标签也能读资源。

func newAccessTokenTestRouter(t *testing.T) (*gin.Engine, *app.Service) {
	t.Helper()
	dir := t.TempDir()
	db, err := database.Open(database.Config{Driver: "sqlite", DataDir: dir})
	if err != nil {
		t.Fatalf("open db: %v", err)
	}
	if err := database.MigrateLocalSchema(db); err != nil {
		t.Fatalf("migrate: %v", err)
	}
	svc := app.New(repository.New(db), dir)
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.Use(AccessTokenMiddleware(svc))
	router.GET("/api/protected", func(c *gin.Context) {
		c.JSON(http.StatusOK, gin.H{"code": 0, "data": gin.H{"ok": true}})
	})
	router.POST("/api/protected", func(c *gin.Context) {
		c.JSON(http.StatusOK, gin.H{"code": 0, "data": gin.H{"ok": true}})
	})
	return router, svc
}

func callWithToken(t *testing.T, router *gin.Engine, method, path, token string) *httptest.ResponseRecorder {
	t.Helper()
	req := httptest.NewRequest(method, path, bytes.NewReader([]byte(`{}`)))
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set(AccessTokenHeader, token)
	}
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	return rec
}

// 未配置访问令牌时：实例开放，任何请求都能进入。
func TestAccessTokenUnconfiguredInstanceIsOpen(t *testing.T) {
	t.Setenv(AccessTokenEnv, "")
	router, _ := newAccessTokenTestRouter(t)

	if rec := callWithToken(t, router, "GET", "/api/protected", ""); rec.Code != http.StatusOK {
		t.Fatalf("unconfigured instance should be open, got %d", rec.Code)
	}
	if rec := callWithToken(t, router, "POST", "/api/protected", ""); rec.Code != http.StatusOK {
		t.Fatalf("unconfigured instance should allow writes, got %d", rec.Code)
	}
}

// 配置访问令牌后：正确令牌放行，缺失/错误令牌一律 401。
func TestAccessTokenConfiguredRequiresCorrectToken(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	router, _ := newAccessTokenTestRouter(t)

	if rec := callWithToken(t, router, "GET", "/api/protected", ""); rec.Code != http.StatusUnauthorized {
		t.Fatalf("missing token should be 401, got %d", rec.Code)
	}
	if rec := callWithToken(t, router, "GET", "/api/protected", "wrong-token"); rec.Code != http.StatusUnauthorized {
		t.Fatalf("wrong token should be 401, got %d", rec.Code)
	}
	if rec := callWithToken(t, router, "GET", "/api/protected", "correct-horse-battery-staple"); rec.Code != http.StatusOK {
		t.Fatalf("correct token should pass, got %d", rec.Code)
	}
	// 写路径同样要求令牌。
	if rec := callWithToken(t, router, "POST", "/api/protected", ""); rec.Code != http.StatusUnauthorized {
		t.Fatalf("missing token on write should be 401, got %d", rec.Code)
	}
	if rec := callWithToken(t, router, "POST", "/api/protected", "correct-horse-battery-staple"); rec.Code != http.StatusOK {
		t.Fatalf("correct token on write should pass, got %d", rec.Code)
	}
}

// 健康检查始终放行：探针与 watchdog 需要它判断后端是否存活，
// 否则健康的后端会被误判成 DOWN 并被反复重启。
func TestAccessTokenHealthChecksStayPublic(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	dir := t.TempDir()
	db, err := database.Open(database.Config{Driver: "sqlite", DataDir: dir})
	if err != nil {
		t.Fatalf("open db: %v", err)
	}
	if err := database.MigrateLocalSchema(db); err != nil {
		t.Fatalf("migrate: %v", err)
	}
	svc := app.New(repository.New(db), dir)
	gin.SetMode(gin.TestMode)
	router := gin.New()
	router.Use(AccessTokenMiddleware(svc))
	router.GET("/api/health/live", func(c *gin.Context) { c.JSON(http.StatusOK, gin.H{"code": 0}) })
	router.GET("/api/health/ready", func(c *gin.Context) { c.JSON(http.StatusOK, gin.H{"code": 0}) })
	router.GET("/api/health/startup", func(c *gin.Context) { c.JSON(http.StatusOK, gin.H{"code": 0}) })

	for _, path := range []string{"/api/health/live", "/api/health/ready", "/api/health/startup"} {
		req := httptest.NewRequest(http.MethodGet, path, nil)
		rec := httptest.NewRecorder()
		router.ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("health probe %s should be public, got %d", path, rec.Code)
		}
	}
}

// 令牌首次通过查询参数命中时下发 cookie：媒体标签（<img src> / <video src>）
// 不会带 Authorization 头，只能靠浏览器自动携带的 cookie 读资源。
func TestAccessTokenQueryParameterSetsMediaCookie(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	router, _ := newAccessTokenTestRouter(t)

	req := httptest.NewRequest(http.MethodGet, "/api/protected?access_token=correct-horse-battery-staple", nil)
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("token in query string should pass, got %d", rec.Code)
	}
	var cookie *http.Cookie
	for _, item := range rec.Result().Cookies() {
		if item.Name == accessTokenCookieName {
			cookie = item
		}
	}
	if cookie == nil {
		t.Fatal("access token cookie was not set for media reads")
	}
	if !cookie.HttpOnly {
		t.Fatal("access token cookie must be HttpOnly")
	}
	if cookie.SameSite != http.SameSiteLaxMode {
		t.Fatalf("access token cookie must be SameSite=Lax, got %v", cookie.SameSite)
	}
	if cookie.Value != "correct-horse-battery-staple" {
		t.Fatalf("cookie value should carry the access token, got %q", cookie.Value)
	}

	// 带上 cookie 的媒体读请求无需再出示请求头。
	req = httptest.NewRequest(http.MethodGet, "/api/protected", nil)
	req.AddCookie(cookie)
	rec = httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("cookie-authenticated media read should pass, got %d", rec.Code)
	}
}

// 写操作只认显式令牌（请求头 / 查询参数），不认 cookie：
// SameSite=Lax 不会在跨站子资源请求里带上 cookie，因此不引入 CSRF 面。
func TestAccessTokenCookieDoesNotGrantWriteAccess(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	router, _ := newAccessTokenTestRouter(t)

	req := httptest.NewRequest(http.MethodPost, "/api/protected", bytes.NewReader([]byte(`{}`)))
	req.Header.Set("Content-Type", "application/json")
	req.AddCookie(&http.Cookie{Name: accessTokenCookieName, Value: "correct-horse-battery-staple"})
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("cookie-only write should be rejected, got %d", rec.Code)
	}
}

// 改名前写进浏览器的 cookie 不会自己改名，所以旧 cookie 名也必须能通过只读鉴权。
func TestAccessTokenAcceptsLegacyCookieName(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	router, _ := newAccessTokenTestRouter(t)

	req := httptest.NewRequest(http.MethodGet, "/api/protected", nil)
	req.AddCookie(&http.Cookie{Name: legacyAccessTokenCookieName, Value: "correct-horse-battery-staple"})
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	if rec.Code != http.StatusOK {
		t.Fatalf("legacy cookie read should pass, got %d", rec.Code)
	}
}

// 账号系统必须彻底退场：/auth/* 路由不存在，数据表也不存在。
func TestAccountSystemIsFullyRetired(t *testing.T) {
	dir := t.TempDir()
	db, err := database.Open(database.Config{Driver: "sqlite", DataDir: dir})
	if err != nil {
		t.Fatalf("open db: %v", err)
	}
	if err := database.MigrateLocalSchema(db); err != nil {
		t.Fatalf("migrate: %v", err)
	}
	for _, table := range []string{"accounts", "auth_sessions"} {
		if db.Migrator().HasTable(table) {
			t.Fatalf("account system table %q still exists", table)
		}
	}
}

// 失败响应用统一信封，reason 保持机器可读。
func TestAccessTokenFailureEnvelope(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	router, _ := newAccessTokenTestRouter(t)

	rec := callWithToken(t, router, "GET", "/api/protected", "")
	var payload map[string]any
	if err := json.Unmarshal(rec.Body.Bytes(), &payload); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	if payload["code"] == float64(0) {
		t.Fatalf("failure must not report code 0: %v", payload)
	}
	if payload["reason"] != "unauthorized" {
		t.Fatalf("reason = %v, want unauthorized", payload["reason"])
	}
}

// 改名期间新旧两个头名都必须被接受。
//
// 2026-11-27 审计发现的真实漂移：前端把令牌发在 X-Beeftv-Access-Token 上，
// 后端只读 X-Beeftv-Access-Token，配置了 CANVAS_ACCESS_TOKEN 的实例全量 401。
// 这个测试锁死「两个头名等价」，避免再出现单向改名。
func TestAccessTokenAcceptsBothHeaderNames(t *testing.T) {
	t.Setenv(AccessTokenEnv, "correct-horse-battery-staple")
	router, _ := newAccessTokenTestRouter(t)

	// 两个头名必须是不同的字面量。批量改名脚本如果把它们折叠成同一个名字，
	// 「旧构建还在流通」这个前提就消失了，别名分支会变成死代码，
	// 而旧构建发的头名将不再被接受。
	if AccessTokenHeader == AccessTokenHeaderAlias {
		t.Fatalf("access token header names must differ, both are %q", AccessTokenHeader)
	}
	if !strings.HasPrefix(AccessTokenHeader, "X-") || !strings.HasPrefix(AccessTokenHeaderAlias, "X-") {
		t.Fatalf("access token header names must be X- prefixed, got %q / %q", AccessTokenHeader, AccessTokenHeaderAlias)
	}

	for _, header := range []string{AccessTokenHeader, AccessTokenHeaderAlias} {
		req := httptest.NewRequest(http.MethodGet, "/api/protected", nil)
		req.Header.Set(header, "correct-horse-battery-staple")
		rec := httptest.NewRecorder()
		router.ServeHTTP(rec, req)
		if rec.Code != http.StatusOK {
			t.Fatalf("token via %s should pass, got %d", header, rec.Code)
		}
	}

	// 别名头命中时同样要下发媒体 cookie，否则 <img src> 取不到图。
	req := httptest.NewRequest(http.MethodGet, "/api/protected", nil)
	req.Header.Set(AccessTokenHeaderAlias, "correct-horse-battery-staple")
	rec := httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	found := false
	for _, item := range rec.Result().Cookies() {
		if item.Name == accessTokenCookieName {
			found = true
		}
	}
	if !found {
		t.Fatal("alias header should also set the media access cookie")
	}

	// 错误令牌仍然 401：接受两个头名不等于放宽校验。
	req = httptest.NewRequest(http.MethodGet, "/api/protected", nil)
	req.Header.Set(AccessTokenHeaderAlias, "wrong-token")
	rec = httptest.NewRecorder()
	router.ServeHTTP(rec, req)
	if rec.Code != http.StatusUnauthorized {
		t.Fatalf("wrong token via alias header should be 401, got %d", rec.Code)
	}
}

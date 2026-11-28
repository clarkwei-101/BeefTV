package handler

import (
	"net/http"
	"strings"

	"infinite-canvas/backend/internal/agentops"
	"infinite-canvas/backend/internal/app"

	"github.com/gin-gonic/gin"
)

// clarkweiTV 没有账号系统：安装实例只有一个工作区主人，资源归属由工作区 scope
// 决定（见 handler/local_identity.go），不需要「谁能登录」这一层。
//
// 但公网形态仍然需要一个入口边界，否则任何人都能读写这台实例。
// 这里保留的不是用户身份，而是**本机信任**：
//   - 已登记的外部 Agent 客户端凭据（X-Clarkwei-Client + Bearer）
//   - 本机 owner 凭据（X-Clarkwei-Owner）
//   - 内置助手宿主凭据（X-Clarkwei-Agent-Token）
//   - 桌面启动令牌（X-Desktop-Token，桌面形态）
//
// 浏览器侧走不到这些凭据，因此浏览器请求由 nginx 反代后同样需要凭据；
// 浏览器凭据由 RegisterBrowserTrustRoutes 签发的短期工作区令牌提供。

// hasMachineCredential 判定请求是否出示了本机机器凭据：owner 凭据或内置助手宿主凭据。
// 两者都是数据目录里 0600 的秘密，只注入本机进程（CLI/MCP/助手宿主），
// 等价于"已经登录"的机器身份。
// 这里不能用来源地址代替凭据：公网形态的 Web 层也是从本机回环反代到后端的，
// 任何公网请求在后端看来都是 loopback，位置判断挡不住公网流量；
// 真正的边界是"拿不到本机秘密"。
func hasMachineCredential(c *gin.Context, svc *app.Service) bool {
	if agentops.OwnerTokenMatches(svc.DataDir(), strings.TrimSpace(c.GetHeader("X-Clarkwei-Owner"))) {
		return true
	}
	return agentops.HostTokenMatches(svc.DataDir(), strings.TrimSpace(c.GetHeader(assistantHostTokenHeader)))
}

// isReadOnlyPublicPath 判定无需凭据的只读路径：健康检查与版本信息。
// 写操作（POST/PUT/PATCH/DELETE）一律要求凭据。
func isReadOnlyPublicPath(method, path string) bool {
	if method != http.MethodGet && method != http.MethodHead && method != http.MethodOptions {
		return false
	}
	// 健康检查由 deploy/scripts 下的探针和 watchdog 轮询，路径带子段
	// （/health/live、/health/ready、/health/startup），必须整段前缀放行，
	// 否则探针拿到 401 会把健康的后端误判成 DOWN。
	if path == "/health" || strings.HasPrefix(path, "/health/") {
		return true
	}
	if path == "/version" || path == "/status" {
		return true
	}
	if strings.HasPrefix(path, "/system/") {
		return true
	}
	return false
}

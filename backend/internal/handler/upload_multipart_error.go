package handler

import (
	"errors"
	"net/http"
	"strings"

	"infinite-canvas/backend/internal/app"

	"github.com/gin-gonic/gin"
)

// 素材上传的 multipart 解析失败一律换成可读中文，并且区分两类语义：
//
//   - 报文为空 / 缺 file 字段 / Content-Type 不是 multipart：请求本身不合法，
//     重试没有意义，归到 invalid_argument。
//   - 报文在中途断掉（unexpected EOF / multipart: NextPart: EOF）：这是传输层把
//     上传掐断了——最常见的原因是客户端在上传途中超时并主动断开。换一份素材
//     重传可能成功，必须标记成可重试。
//
// 原始 Go 错误串（`multipart: NextPart: EOF`、`http: no such file`）不能直接回给
// 前端：它对用户没有信息量，还会��错误分类器当成「素材本身有问题」，
// 于是把一次网络抖动显示成「参考素材无法读取」。

// uploadTruncatedMessage 是上行报文被截断时的文案。
const uploadTruncatedMessage = "上传连接被中断，素材没有完整传到服务器，请重试或换一张更小的图片"

// uploadMalformedMessage 是请求体本身不合法时的文案。
const uploadMalformedMessage = "上传请求格式无效，请重新选择素材后重试"

// classifyMultipartUploadError 把 c.FormFile 的错误归一化成可展示的结果。
//
// 覆盖的 Go 原生错误：
//   - `multipart: NextPart: EOF`             空报文，或在第一个 part 之前就结束
//   - `multipart: NextPart: unexpected EOF`  报文中途被截断
//   - `unexpected EOF`                       读取 part 内容时断流
//   - `http: no such file`                   报文能解析，但没有名为 file 的字段
//   - `http: multipart handled by ParseMultipartForm`  Content-Type 不是 multipart
func classifyMultipartUploadError(err error) (message string, reason app.ErrorReason) {
	if err == nil {
		return uploadMalformedMessage, app.ReasonInvalidArgument
	}
	// 超限由调用方单独处理（MaxBytesError 有专属文案）。
	var maxErr *http.MaxBytesError
	if errors.As(err, &maxErr) {
		return uploadMalformedMessage, app.ReasonInvalidArgument
	}
	text := strings.ToLower(err.Error())
	switch {
	case strings.Contains(text, "unexpected eof"):
		// 报文在半路断掉：典型的上传被客户端超时或网络中断掐断。
		return uploadTruncatedMessage, app.ReasonUploadTruncated
	case strings.Contains(text, "multipart: nextpart: eof"):
		// 空报文：连第一个 part 都没有。整体请求体缺失。
		return uploadTruncatedMessage, app.ReasonUploadTruncated
	case strings.Contains(text, "no such file"), strings.Contains(text, "form"):
		// 报文能解析但没有 file 字段（或 Content-Type 根本不是 multipart）。
		return uploadMalformedMessage, app.ReasonInvalidArgument
	}
	// 兜底：不把未识别的 Go 错误原文回给前端。
	return uploadMalformedMessage, app.ReasonInvalidArgument
}

// failMultipartUpload 把归一化结果写进统一响应信封。
//
// 截断仍然返回 400（请求没完整送达），但用 reason=upload_truncated 标明
// 这是传输问题而不是素材问题；前端按 reason 分支，提示用户重试。
func failMultipartUpload(c *gin.Context, err error) {
	message, reason := classifyMultipartUploadError(err)
	writeFailure(c, http.StatusBadRequest, http.StatusBadRequest, reason, message)
}

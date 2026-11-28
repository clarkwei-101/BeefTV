package handler

import (
	"net/http"
	"strings"
	"testing"
)

// 素材上传的 multipart 解析失败必须被归一化，不能把 Go 原始错误串回给前端。
//
// 这组测试锁死三条契约：
//  1. 空报文（客户端在上传途中超时并断开，后端只收到半个 multipart）→
//
// //     reason=upload_truncated，文案说明是传输问题而不是素材问题。
//  2. 报文能解析但缺 file 字段 → reason=invalid_argument，属于请求本身不合法。
//  3. 响应里不得出现 Go 原始错误串（multipart: NextPart: EOF 等），
//     否则前端错误分类器会把它当成「素材本身有问题」。
func TestClassifyMultipartUploadError(t *testing.T) {
	cases := []struct {
		name        string
		err         error
		wantReason  string
		wantMessage string
	}{
		{
			name:        "empty body",
			err:         errString("multipart: NextPart: EOF"),
			wantReason:  "upload_truncated",
			wantMessage: uploadTruncatedMessage,
		},
		{
			name:        "truncated part",
			err:         errString("multipart: NextPart: unexpected EOF"),
			wantReason:  "upload_truncated",
			wantMessage: uploadTruncatedMessage,
		},
		{
			name:        "unexpected eof while reading",
			err:         errString("unexpected EOF"),
			wantReason:  "upload_truncated",
			wantMessage: uploadTruncatedMessage,
		},
		{
			name:        "missing file field",
			err:         errString("http: no such file"),
			wantReason:  "invalid_argument",
			wantMessage: uploadMalformedMessage,
		},
		{
			name:        "not multipart",
			err:         errString("http: multipart handled by ParseMultipartForm"),
			wantReason:  "invalid_argument",
			wantMessage: uploadMalformedMessage,
		},
		{
			name:        "unknown error is not leaked",
			err:         errString("some internal detail nobody should read"),
			wantReason:  "invalid_argument",
			wantMessage: uploadMalformedMessage,
		},
	}
	for _, testCase := range cases {
		t.Run(testCase.name, func(t *testing.T) {
			message, reason := classifyMultipartUploadError(testCase.err)
			if string(reason) != testCase.wantReason {
				t.Fatalf("reason = %q, want %q", reason, testCase.wantReason)
			}
			if message != testCase.wantMessage {
				t.Fatalf("message = %q, want %q", message, testCase.wantMessage)
			}
			if strings.Contains(message, "multipart:") || strings.Contains(message, "http:") {
				t.Fatalf("message leaks Go error text: %q", message)
			}
		})
	}
}

// errString 让测试可以构造任意错误串而不必引入额外依赖。
type errString string

func (e errString) Error() string { return string(e) }

// 上传超限必须继续走 MaxBytesError 分支，不能被截断分类吞掉。
func TestClassifyMultipartUploadErrorKeepsMaxBytesDistinct(t *testing.T) {
	maxErr := &http.MaxBytesError{Limit: 50 << 20}
	message, reason := classifyMultipartUploadError(maxErr)
	if string(reason) != "invalid_argument" {
		t.Fatalf("max bytes reason = %q, want invalid_argument", reason)
	}
	if message != uploadMalformedMessage {
		t.Fatalf("max bytes message = %q, want %q", message, uploadMalformedMessage)
	}
}

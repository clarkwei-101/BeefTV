import { describe, expect, test } from "bun:test";
import { explainGenerationError } from "../src/lib/generation-error";
import { ApiError } from "../src/services/api/request";

// Regression: a reference image upload aborted mid-flight surfaced as
// "参考图片上传失败：multipart: NextPart: EOF" and was classified as
// `input_inaccessible` ("参考素材无法读取 / 请检查素材后重试").
//
// Root cause: the shared axios client had a global 4s timeout. A multi-MB
// multipart upload over the public tunnel got aborted client-side before the
// body finished uploading, so the backend received half a multipart body and
// `c.FormFile` could only report `multipart: NextPart: EOF`.
//
// A truncated upload is a *transport* failure, not a bad asset. It must be
// retryable and must not send the user off to inspect their own file.

const truncatedMessages = [
    "参考图片上传失败：multipart: NextPart: EOF",
    "参考图片上传失败：multipart: NextPart: unexpected EOF",
    "参考图片上传失败：unexpected EOF",
    "参考图片上传失败：上传连接被中断，素材没有完整传到服务器，请重试或换一张更小的图片",
];

describe("truncated reference image uploads", () => {
    test("are classified as a retryable transport failure, not an unreadable asset", () => {
        for (const message of truncatedMessages) {
            const failure = explainGenerationError(message);
            expect(failure.category).toBe("network");
            expect(failure.retryable).toBe(true);
            expect(failure.reason).not.toContain("参考素材无法读取");
            expect(failure.action).not.toContain("检查素材");
        }
    });

    test("keep the backend upload_truncated reason as a network failure", () => {
        const failure = explainGenerationError(
            new ApiError("上传连接被中断，素材没有完整传到服务器，请重试或换一张更小的图片", {
                status: 400,
                code: 400,
                reason: "upload_truncated",
            }),
        );
        expect(failure.category).toBe("network");
        expect(failure.retryable).toBe(true);
    });

    test("are not misreported as an object-storage failure", () => {
        // `resourceStorageFailureMessage` used to claim "参考素材上传到对象存储失败"
        // for any message containing 参考图片上传失败 — pointing the user at
        // object-storage config when the real cause was a dropped upload.
        const failure = explainGenerationError("参考图片上传失败：multipart: NextPart: EOF");
        expect(failure.reason).not.toContain("对象存储");
        expect(failure.action).not.toContain("对象存储");
    });

    test("do not blame the reference material", () => {
        const failure = explainGenerationError("参考图片上传失败：multipart: NextPart: EOF");
        expect(failure.message).not.toContain("请检查素材后重试");
        expect(failure.message).toContain("重试");
    });
});

describe("genuinely malformed upload requests", () => {
    test("stay a non-retryable invalid parameter failure", () => {
        const failure = explainGenerationError(
            new ApiError("上传请求格式无效，请重新选择素材后重试", {
                status: 400,
                code: 400,
                reason: "invalid_argument",
            }),
        );
        expect(failure.category).not.toBe("network");
        expect(failure.retryable).toBe(false);
    });
});

import { useCallback } from "react";
import { App as AntApp } from "antd";
import { ApiError, getErrorMessage } from "./api";

/**
 * 统一封装 React 19 兼容的 Ant Design message 实例与 API 错误提示：
 * - 通过 AntApp.useApp() 避免 React 19 下静态 message.* 静默失效
 * - 401 会话失效已由全局 unauthorizedHandler 统一提示并跳转登录，此处跳过二次弹窗
 */
export function useApiMessage() {
  const { message } = AntApp.useApp();

  const showApiError = useCallback(
    (err: unknown, fallback = "请求失败，请稍后重试") => {
      if (err instanceof ApiError && err.status === 401) return;
      message.error(getErrorMessage(err, fallback));
    },
    [message]
  );

  return { message, showApiError };
}

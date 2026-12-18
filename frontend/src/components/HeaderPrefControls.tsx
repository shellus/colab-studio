import { useState } from "react";
import { BellOutlined, EyeInvisibleOutlined, EyeOutlined } from "@ant-design/icons";
import { Alert, Popover, Space, Switch, Tooltip, Typography } from "antd";
import type { DesktopNotifyPreferences, UserPreferences } from "../api";

export interface HeaderPrefControlsProps {
  preferences: UserPreferences;
  onUpdatePreferences: (next: UserPreferences) => void | Promise<void>;
}

/**
 * 公共页头用户偏好控件（桌面通知开关 + 模糊缩略图开关），
 * 由工作台与 /admin 管理视图共同复用，按账号持久化到 /api/me/preferences。
 */
export function HeaderPrefControls({
  preferences,
  onUpdatePreferences,
}: HeaderPrefControlsProps) {
  const [browserNotifPermission, setBrowserNotifPermission] = useState<string>(() =>
    typeof Notification !== "undefined" ? Notification.permission : "unsupported"
  );

  const notifyPrefs = preferences.desktop_notify;
  const blurThumbs = preferences.blur_thumbs;

  const updateNotify = async (patch: Partial<DesktopNotifyPreferences>) => {
    const nextNotify: DesktopNotifyPreferences = { ...notifyPrefs, ...patch };
    if (nextNotify.enabled && typeof Notification !== "undefined") {
      if (Notification.permission === "default") {
        try {
          const perm = await Notification.requestPermission();
          setBrowserNotifPermission(perm);
        } catch {
          // ignore
        }
      } else {
        setBrowserNotifPermission(Notification.permission);
      }
    }
    await onUpdatePreferences({
      ...preferences,
      desktop_notify: nextNotify,
    });
  };

  const toggleBlur = async (checked: boolean) => {
    await onUpdatePreferences({
      ...preferences,
      blur_thumbs: checked,
    });
  };

  return (
    <>
      <Popover
        trigger="click"
        placement="bottomRight"
        title="浏览器桌面通知设置"
        content={
          <div style={{ width: 290 }}>
            <Space direction="vertical" size="small" style={{ width: "100%" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  桌面通知总开关
                </Typography.Text>
                <Switch
                  size="small"
                  checked={notifyPrefs.enabled}
                  onChange={(checked) => void updateNotify({ enabled: checked })}
                />
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  任务（完成/失败及标题进度）
                </Typography.Text>
                <Switch
                  size="small"
                  disabled={!notifyPrefs.enabled}
                  checked={notifyPrefs.jobs}
                  onChange={(checked) => void updateNotify({ jobs: checked })}
                />
              </div>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  实例与抢卡（大卡/人机验证）
                </Typography.Text>
                <Switch
                  size="small"
                  disabled={!notifyPrefs.enabled}
                  checked={notifyPrefs.instance}
                  onChange={(checked) => void updateNotify({ instance: checked })}
                />
              </div>
              {notifyPrefs.enabled && browserNotifPermission === "denied" && (
                <Alert
                  type="warning"
                  showIcon
                  style={{ padding: "6px 10px", fontSize: 12 }}
                  message="浏览器已阻止通知"
                  description="请点击地址栏左侧的站点设置图标，将「通知」改为「允许」后刷新页面。"
                />
              )}
              <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                按当前账号保存；关闭后仍保留页内提示。企业微信告警为全局推送，不受此开关影响。
              </Typography.Text>
            </Space>
          </div>
        }
      >
        <Space size={6} style={{ cursor: "pointer" }}>
          <BellOutlined
            style={{
              color: notifyPrefs.enabled ? "var(--text-primary)" : "var(--text-secondary)",
            }}
          />
          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
            桌面通知
          </Typography.Text>
          <span onClick={(e) => e.stopPropagation()}>
            <Switch
              size="small"
              checked={notifyPrefs.enabled}
              onChange={(checked) => void updateNotify({ enabled: checked })}
            />
          </span>
        </Space>
      </Popover>

      <Tooltip title="按当前账号记住，工作台与管理视图同步生效">
        <Space size={6}>
          {blurThumbs ? <EyeInvisibleOutlined /> : <EyeOutlined />}
          <Typography.Text type="secondary" style={{ fontSize: 13 }}>
            模糊缩略图
          </Typography.Text>
          <Switch size="small" checked={blurThumbs} onChange={(c) => void toggleBlur(c)} />
        </Space>
      </Tooltip>
    </>
  );
}

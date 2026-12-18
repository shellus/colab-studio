import { useState } from "react";
import { LockOutlined, UserOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Card, Form, Input, Typography } from "antd";
import { api, getErrorMessage, type CurrentUser } from "../api";

interface Props {
  onSuccess: (user: CurrentUser) => void;
}

export function LoginPage({ onSuccess }: Props) {
  const { message } = AntApp.useApp();
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const handleSubmit = async (values: { username: string; password: string }) => {
    setErrorMsg(null);
    setLoading(true);
    try {
      const res = await api.login(values.username.trim(), values.password);
      message.success(`欢迎回来，${res.username}`);
      onSuccess({ username: res.username, role: res.role });
    } catch (err) {
      const msg = getErrorMessage(err, "登录失败，请稍后重试");
      setErrorMsg(msg);
      message.error(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      style={{
        minHeight: "100vh",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        padding: 16,
      }}
    >
      <Card style={{ width: "100%", maxWidth: 380 }}>
        <Typography.Title level={3} style={{ marginTop: 0, textAlign: "center" }}>
          Colab Studio
        </Typography.Title>
        <Typography.Paragraph type="secondary" style={{ textAlign: "center", marginBottom: 24 }}>
          输入账号与密码以访问 Colab 出图工作台
        </Typography.Paragraph>
        {errorMsg && (
          <Alert
            type="error"
            showIcon
            message={errorMsg}
            style={{ marginBottom: 16 }}
            role="alert"
          />
        )}
        <Form
          layout="vertical"
          onFinish={handleSubmit}
          onValuesChange={() => {
            if (errorMsg) setErrorMsg(null);
          }}
        >
          <Form.Item
            name="username"
            rules={[{ required: true, message: "请输入用户名" }]}
          >
            <Input
              size="large"
              prefix={<UserOutlined />}
              placeholder="用户名"
              autoComplete="username"
              autoFocus
            />
          </Form.Item>
          <Form.Item
            name="password"
            rules={[{ required: true, message: "请输入密码" }]}
          >
            <Input.Password
              size="large"
              prefix={<LockOutlined />}
              placeholder="密码"
              autoComplete="current-password"
            />
          </Form.Item>
          <Form.Item style={{ marginBottom: 0 }}>
            <Button type="primary" htmlType="submit" size="large" block loading={loading}>
              登录
            </Button>
          </Form.Item>
        </Form>
      </Card>
    </div>
  );
}

import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { App as AntApp, ConfigProvider, Spin, theme } from "antd";
import zhCN from "antd/locale/zh_CN";
import {
  ApiError,
  api,
  getErrorMessage,
  setUnauthorizedHandler,
  type CurrentUser,
  type UserPreferences,
} from "./api";
import { AdminPage } from "./pages/AdminPage";
import { LoginPage } from "./pages/LoginPage";
import { WorkbenchPage } from "./pages/WorkbenchPage";

const THEME_KEY = "imgen_theme";
const LEGACY_BLUR_KEY = "imgen_blur_thumbs";
const BLUR_MIGRATED_PREFIX = "imgen_blur_migrated_v1_";

const DEFAULT_PREFERENCES: UserPreferences = {
  blur_thumbs: false,
  desktop_notify: { enabled: true, jobs: true, instance: true },
};

function AppContent({
  darkMode,
  onToggleTheme,
}: {
  darkMode: boolean;
  onToggleTheme: () => void;
}) {
  const { message } = AntApp.useApp();
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [currentUser, setCurrentUser] = useState<CurrentUser | null>(null);
  const [preferences, setPreferences] = useState<UserPreferences>(DEFAULT_PREFERENCES);
  const navigate = useNavigate();
  const location = useLocation();
  const authedRef = useRef<boolean | null>(null);
  const locationRef = useRef(location);

  useEffect(() => {
    authedRef.current = authed;
  }, [authed]);

  useEffect(() => {
    locationRef.current = location;
  }, [location]);

  // 全局 401 会话失效处理：统一提示并跳回登录页
  useEffect(() => {
    setUnauthorizedHandler((detail) => {
      if (!authedRef.current) return;
      authedRef.current = false;
      setAuthed(false);
      setCurrentUser(null);
      setPreferences(DEFAULT_PREFERENCES);
      message.warning({
        key: "auth-expired",
        content: detail || "登录已过期，请重新登录",
      });
      const loc = locationRef.current;
      const from = loc.pathname !== "/login" ? loc.pathname + loc.search : "/";
      navigate("/login", { state: { from }, replace: true });
    });
    return () => setUnauthorizedHandler(null);
  }, [message, navigate]);

  const loadUserPreferences = useCallback(async (username: string) => {
    try {
      const serverPrefs = await api.getPreferences();
      let resolved: UserPreferences = {
        blur_thumbs: Boolean(serverPrefs?.blur_thumbs),
        desktop_notify: {
          enabled: serverPrefs?.desktop_notify?.enabled ?? true,
          jobs: serverPrefs?.desktop_notify?.jobs ?? true,
          instance: serverPrefs?.desktop_notify?.instance ?? true,
        },
      };
      // 首次加载时把旧 localStorage 里的模糊缩略图偏好迁移到服务端
      try {
        const migKey = `${BLUR_MIGRATED_PREFIX}${username}`;
        const legacyBlur = localStorage.getItem(LEGACY_BLUR_KEY);
        if (!localStorage.getItem(migKey)) {
          localStorage.setItem(migKey, "1");
          if (legacyBlur === "1" && !resolved.blur_thumbs) {
            resolved = await api.updatePreferences({ ...resolved, blur_thumbs: true });
          }
        }
      } catch {
        // ignore
      }
      setPreferences(resolved);
    } catch (err) {
      setPreferences(DEFAULT_PREFERENCES);
      if (!(err instanceof ApiError && err.status === 401)) {
        message.warning(`加载偏好设置失败，已使用默认配置：${getErrorMessage(err, "请稍后重试")}`);
      }
    }
  }, [message]);

  const handleUpdatePreferences = useCallback(
    async (next: UserPreferences) => {
      const prev = preferences;
      setPreferences(next);
      try {
        const saved = await api.updatePreferences(next);
        setPreferences(saved);
      } catch (err) {
        setPreferences(prev);
        if (!(err instanceof ApiError && err.status === 401)) {
          message.error(getErrorMessage(err, "保存偏好设置失败"));
        }
      }
    },
    [message, preferences]
  );

  const checkAuth = useCallback(async () => {
    try {
      const res = await api.me();
      if (res.authenticated && res.username && res.role) {
        setAuthed(true);
        setCurrentUser({ username: res.username, role: res.role });
        void loadUserPreferences(res.username);
      } else {
        setAuthed(false);
        setCurrentUser(null);
      }
    } catch (err) {
      setAuthed(false);
      setCurrentUser(null);
      message.error(getErrorMessage(err, "检查登录状态失败，请检查服务是否可用"));
    }
  }, [loadUserPreferences, message]);

  useEffect(() => {
    void checkAuth();
  }, [checkAuth]);

  const handleLogoutState = useCallback(() => {
    setAuthed(false);
    setCurrentUser(null);
    setPreferences(DEFAULT_PREFERENCES);
    navigate("/login", { replace: true });
  }, [navigate]);

  if (authed === null) {
    return (
      <div
        style={{
          minHeight: "100vh",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
        }}
      >
        <Spin size="large" />
      </div>
    );
  }

  return (
    <Routes>
      <Route
        path="/login"
        element={
          authed ? (
            <Navigate to="/" replace />
          ) : (
            <LoginPage
              onSuccess={(user) => {
                setCurrentUser(user);
                setAuthed(true);
                void loadUserPreferences(user.username);
                const from = (location.state as { from?: string } | null)?.from || "/";
                navigate(from, { replace: true });
              }}
            />
          )
        }
      />
      <Route
        path="/admin"
        element={
          authed && currentUser ? (
            currentUser.role === "admin" ? (
              <AdminPage
                currentUser={currentUser}
                preferences={preferences}
                onUpdatePreferences={handleUpdatePreferences}
                darkMode={darkMode}
                onToggleTheme={onToggleTheme}
                onLogout={handleLogoutState}
              />
            ) : (
              <Navigate to="/" replace />
            )
          ) : (
            <Navigate to="/login" state={{ from: location.pathname + location.search }} replace />
          )
        }
      />
      <Route
        path="/*"
        element={
          authed && currentUser ? (
            <WorkbenchPage
              currentUser={currentUser}
              preferences={preferences}
              onUpdatePreferences={handleUpdatePreferences}
              darkMode={darkMode}
              onToggleTheme={onToggleTheme}
              onLogout={handleLogoutState}
            />
          ) : (
            <Navigate to="/login" state={{ from: location.pathname + location.search }} replace />
          )
        }
      />
    </Routes>
  );
}

export function App() {
  const [darkMode, setDarkMode] = useState<boolean>(() => {
    try {
      const saved = localStorage.getItem(THEME_KEY);
      return saved ? saved === "dark" : true;
    } catch {
      return true;
    }
  });

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", darkMode ? "dark" : "light");
    try {
      localStorage.setItem(THEME_KEY, darkMode ? "dark" : "light");
    } catch {
      // ignore
    }
  }, [darkMode]);

  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        algorithm: darkMode ? theme.darkAlgorithm : theme.defaultAlgorithm,
        token: {
          colorPrimary: darkMode ? "#e06c75" : "#cf3f4d",
          borderRadius: 8,
        },
      }}
    >
      <AntApp>
        <AppContent
          darkMode={darkMode}
          onToggleTheme={() => setDarkMode((d) => !d)}
        />
      </AntApp>
    </ConfigProvider>
  );
}

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  ArrowLeftOutlined,
  BulbOutlined,
  CameraOutlined,
  DeleteOutlined,
  HistoryOutlined,
  LogoutOutlined,
  PictureOutlined,
  RedoOutlined,
  ReloadOutlined,
  StopOutlined,
  TeamOutlined,
  ThunderboltOutlined,
  UnorderedListOutlined,
  UserOutlined,
  VerticalAlignTopOutlined,
} from "@ant-design/icons";
import {
  Button,
  Card,
  Descriptions,
  Empty,
  Modal,
  Pagination,
  Popconfirm,
  Select,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { ColumnsType } from "antd/es/table";
import {
  AdminUserStat,
  CurrentUser,
  ImageDetailResponse,
  ImageItem,
  JobItem,
  ModelInfo,
  SessionEventItem,
  UserPreferences,
  api,
} from "../api";
import { HeaderPrefControls } from "../components/HeaderPrefControls";
import { ImageDetailModal } from "../components/ImageDetailModal";
import { stageLabel } from "../components/JobStageProgress";
import { useApiMessage } from "../feedback";

const ADMIN_QUERY_KEY = "imgen_admin_query_v1";
const JOB_PAGE_SIZE = 20;
const IMAGE_PAGE_SIZE = 24;
const TIMELINE_PAGE_SIZE = 30;

type AdminTab = "jobs" | "images" | "users" | "timeline";
type TimeRangeKey = "all" | "24h" | "7d" | "30d";

const EVENT_TYPE_META: Record<string, { label: string; color: string }> = {
  ext_connected: { label: "扩展上线", color: "green" },
  ext_disconnected: { label: "扩展离线", color: "orange" },
  tab_loaded: { label: "页面加载", color: "cyan" },
  tab_visibility: { label: "前后台切换", color: "default" },
  conn_state_changed: { label: "连接态变化", color: "blue" },
  inactivity_prompt: { label: "无活动提示", color: "volcano" },
  inactivity_disconnect: { label: "无活动断开", color: "red" },
  auto_reconnect_attempt: { label: "自动重连尝试", color: "processing" },
  auto_reconnect_result: { label: "自动重连结果", color: "cyan" },
  captcha_prompt: { label: "人机验证", color: "red" },
  dialog_shown: { label: "对话框出现", color: "gold" },
  dialog_dismissed: { label: "对话框消失", color: "default" },
  session_adopted: { label: "会话接管", color: "purple" },
  session_started: { label: "会话启动", color: "green" },
  session_stopped: { label: "会话停机", color: "default" },
  session_lost: { label: "会话意外丢失", color: "red" },
  kernel_disconnected: { label: "内核长连断开", color: "orange" },
  keepalive_failed: { label: "保活失败", color: "volcano" },
};

const SEVERITY_TAG: Record<string, { label: string; color: string }> = {
  info: { label: "信息", color: "default" },
  warning: { label: "警告", color: "warning" },
  error: { label: "错误", color: "error" },
};

interface Props {
  currentUser: CurrentUser;
  preferences: UserPreferences;
  onUpdatePreferences: (next: UserPreferences) => void | Promise<void>;
  darkMode: boolean;
  onToggleTheme: () => void;
  onLogout: () => void;
}

const JOB_STATUS_TAG: Record<JobItem["status"], { label: string; color: string }> = {
  queued: { label: "排队中", color: "blue" },
  running: { label: "执行中", color: "gold" },
  done: { label: "完成", color: "green" },
  failed: { label: "失败", color: "red" },
  cancelled: { label: "已取消", color: "default" },
};

function shortId(id: string): string {
  return id.slice(0, 8);
}

function formatSec(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return "-";
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}分${String(s).padStart(2, "0")}秒`;
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function rangeToSinceIso(range: TimeRangeKey): string | undefined {
  const now = Date.now();
  if (range === "24h") return new Date(now - 24 * 3600 * 1000).toISOString();
  if (range === "7d") return new Date(now - 7 * 24 * 3600 * 1000).toISOString();
  if (range === "30d") return new Date(now - 30 * 24 * 3600 * 1000).toISOString();
  return undefined;
}

export function AdminPage({
  currentUser,
  preferences,
  onUpdatePreferences,
  darkMode,
  onToggleTheme,
  onLogout,
}: Props) {
  const { message, showApiError } = useApiMessage();
  const blurThumbs = preferences.blur_thumbs;
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const restoredRef = useRef(false);

  // URL 无 query 时从 localStorage 恢复上次管理视图筛选条件
  useEffect(() => {
    if (restoredRef.current) return;
    restoredRef.current = true;
    if (Array.from(searchParams.keys()).length === 0) {
      try {
        const saved = localStorage.getItem(ADMIN_QUERY_KEY);
        if (saved && saved.length > 0) {
          setSearchParams(new URLSearchParams(saved), { replace: true });
        }
      } catch {
        // ignore
      }
    }
  }, [searchParams, setSearchParams]);

  const tabRaw = searchParams.get("tab") || "jobs";
  const activeTab: AdminTab =
    tabRaw === "images" || tabRaw === "users" || tabRaw === "timeline" ? tabRaw : "jobs";
  const filterOwner = searchParams.get("owner") || "";
  const filterStatus = searchParams.get("status") || "";
  const filterModel = searchParams.get("model") || "";
  const rangeRaw = searchParams.get("range") || "all";
  const filterRange: TimeRangeKey =
    rangeRaw === "24h" || rangeRaw === "7d" || rangeRaw === "30d" ? rangeRaw : "all";
  const jobPage = Math.max(1, Number(searchParams.get("page") || "1") || 1);
  const imgPage = Math.max(1, Number(searchParams.get("imgPage") || "1") || 1);
  const filterEvSource = searchParams.get("evSource") || "";
  const filterEvType = searchParams.get("evType") || "";
  const filterEvSeverity = searchParams.get("evSeverity") || "";
  const tlPage = Math.max(1, Number(searchParams.get("tlPage") || "1") || 1);

  const updateParams = useCallback(
    (patch: Record<string, string | null>, resetSaved = false) => {
      const next = new URLSearchParams(searchParams);
      for (const [k, v] of Object.entries(patch)) {
        if (v === null || v === "") next.delete(k);
        else next.set(k, v);
      }
      setSearchParams(next, { replace: false });
      try {
        const str = next.toString();
        if (resetSaved || !str) localStorage.removeItem(ADMIN_QUERY_KEY);
        else localStorage.setItem(ADMIN_QUERY_KEY, str);
      } catch {
        // ignore
      }
    },
    [searchParams, setSearchParams]
  );

  // URL 变化时把有效参数持久化到 localStorage
  useEffect(() => {
    const str = searchParams.toString();
    if (!str) return;
    try {
      localStorage.setItem(ADMIN_QUERY_KEY, str);
    } catch {
      // ignore
    }
  }, [searchParams]);

  const [models, setModels] = useState<ModelInfo[]>([]);
  const [users, setUsers] = useState<AdminUserStat[]>([]);
  const [usersLoading, setUsersLoading] = useState(false);

  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [jobsTotal, setJobsTotal] = useState(0);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [actionJobId, setActionJobId] = useState<string | null>(null);

  const [images, setImages] = useState<ImageItem[]>([]);
  const [imagesTotal, setImagesTotal] = useState(0);
  const [imagesLoading, setImagesLoading] = useState(false);

  const [selectedImageId, setSelectedImageId] = useState<string | null>(null);
  const [detailData, setDetailData] = useState<ImageDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  const [events, setEvents] = useState<SessionEventItem[]>([]);
  const [eventsTotal, setEventsTotal] = useState(0);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [viewingEvent, setViewingEvent] = useState<SessionEventItem | null>(null);

  const [sseConnected, setSseConnected] = useState(false);

  const loadModelsAndUsers = useCallback(async () => {
    setUsersLoading(true);
    try {
      const [mRes, uRes] = await Promise.all([api.models(), api.adminUsers()]);
      setModels(mRes);
      setUsers(uRes.items);
    } catch (err) {
      showApiError(err, "加载用户概览失败");
    } finally {
      setUsersLoading(false);
    }
  }, [showApiError]);

  const loadJobs = useCallback(async () => {
    setJobsLoading(true);
    try {
      const res = await api.adminJobs({
        owner: filterOwner || undefined,
        status: filterStatus || undefined,
        model_key: filterModel || undefined,
        since: rangeToSinceIso(filterRange),
        limit: JOB_PAGE_SIZE,
        offset: (jobPage - 1) * JOB_PAGE_SIZE,
      });
      setJobs(res.items);
      setJobsTotal(res.total);
    } catch (err) {
      showApiError(err, "加载全员任务失败");
    } finally {
      setJobsLoading(false);
    }
  }, [filterOwner, filterStatus, filterModel, filterRange, jobPage, showApiError]);

  const loadImages = useCallback(async () => {
    setImagesLoading(true);
    try {
      const res = await api.adminImages({
        owner: filterOwner || undefined,
        model_key: filterModel || undefined,
        limit: IMAGE_PAGE_SIZE,
        offset: (imgPage - 1) * IMAGE_PAGE_SIZE,
      });
      setImages(res.items);
      setImagesTotal(res.total);
    } catch (err) {
      showApiError(err, "加载全员画廊失败");
    } finally {
      setImagesLoading(false);
    }
  }, [filterOwner, filterModel, imgPage, showApiError]);

  const loadEvents = useCallback(async () => {
    setEventsLoading(true);
    try {
      const res = await api.adminSessionEvents({
        source: filterEvSource || undefined,
        event_type: filterEvType || undefined,
        severity: filterEvSeverity || undefined,
        since: rangeToSinceIso(filterRange),
        limit: TIMELINE_PAGE_SIZE,
        offset: (tlPage - 1) * TIMELINE_PAGE_SIZE,
      });
      setEvents(res.items);
      setEventsTotal(res.total);
    } catch (err) {
      showApiError(err, "加载会话时间线失败");
    } finally {
      setEventsLoading(false);
    }
  }, [filterEvSource, filterEvType, filterEvSeverity, filterRange, tlPage, showApiError]);

  useEffect(() => {
    void loadModelsAndUsers();
  }, [loadModelsAndUsers]);

  useEffect(() => {
    if (activeTab === "jobs") void loadJobs();
    else if (activeTab === "images") void loadImages();
    else if (activeTab === "timeline") void loadEvents();
    else void loadModelsAndUsers();
  }, [activeTab, loadJobs, loadImages, loadEvents, loadModelsAndUsers]);

  // 复用现有 SSE（scope=all），实时同步全员任务状态
  const loadJobsRef = useRef(loadJobs);
  const loadUsersRef = useRef(loadModelsAndUsers);
  useEffect(() => {
    loadJobsRef.current = loadJobs;
    loadUsersRef.current = loadModelsAndUsers;
  }, [loadJobs, loadModelsAndUsers]);

  useEffect(() => {
    const es = new EventSource("/api/events?scope=all", { withCredentials: true });
    let refreshTimer: number | null = null;
    const scheduleRefresh = () => {
      if (refreshTimer !== null) return;
      refreshTimer = window.setTimeout(() => {
        refreshTimer = null;
        void loadJobsRef.current();
      }, 400);
    };
    es.onopen = () => setSseConnected(true);
    es.onerror = () => setSseConnected(false);
    es.addEventListener("job", (ev) => {
      try {
        const parsed = JSON.parse((ev as MessageEvent).data) as { job?: JobItem };
        const incoming = parsed.job;
        if (!incoming) return;
        setJobs((prev) => {
          const idx = prev.findIndex((j) => j.id === incoming.id);
          if (idx >= 0) {
            const copy = [...prev];
            copy[idx] = incoming;
            return copy;
          }
          scheduleRefresh();
          return prev;
        });
        if (incoming.status === "done" || incoming.status === "failed") {
          void loadUsersRef.current();
        }
      } catch {
        // ignore
      }
    });
    es.addEventListener("queue_updated", () => {
      scheduleRefresh();
    });
    return () => {
      if (refreshTimer !== null) window.clearTimeout(refreshTimer);
      es.close();
    };
  }, []);

  // 打开公共图片详情弹窗
  const openImageDetail = useCallback(async (imgId: string) => {
    setSelectedImageId(imgId);
    setDetailLoading(true);
    setDetailData(null);
    try {
      const res = await api.adminImageDetail(imgId);
      setDetailData(res);
    } catch (err) {
      showApiError(err, "加载图片详情失败");
    } finally {
      setDetailLoading(false);
    }
  }, [showApiError]);

  const handleGlobalMoveTop = async (jobId: string) => {
    setActionJobId(jobId);
    try {
      await api.adminMoveJobToTop(jobId);
      message.success("已全局置顶，该任务将优先于所有用户执行");
      void loadJobs();
    } catch (err) {
      showApiError(err, "全局置顶失败");
    } finally {
      setActionJobId(null);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    setActionJobId(jobId);
    try {
      await api.adminCancelJob(jobId);
      message.success("已取消该任务");
      void loadJobs();
    } catch (err) {
      showApiError(err, "取消任务失败");
    } finally {
      setActionJobId(null);
    }
  };

  const handleRetryJob = async (jobId: string) => {
    setActionJobId(jobId);
    try {
      await api.adminRetryJob(jobId);
      message.success("已为目标用户重新提交该任务");
      void loadJobs();
    } catch (err) {
      showApiError(err, "重试任务失败");
    } finally {
      setActionJobId(null);
    }
  };

  const handleDeleteJob = async (jobId: string) => {
    setActionJobId(jobId);
    try {
      await api.adminDeleteJob(jobId);
      message.success("已删除任务及其生成图片");
      void loadJobs();
      void loadModelsAndUsers();
    } catch (err) {
      showApiError(err, "删除任务失败");
    } finally {
      setActionJobId(null);
    }
  };

  const handleDeleteImage = async (imgId: string) => {
    try {
      await api.adminDeleteImage(imgId);
      message.success("已删除图片");
      setSelectedImageId(null);
      setDetailData(null);
      void loadImages();
      void loadModelsAndUsers();
    } catch (err) {
      showApiError(err, "删除图片失败");
    }
  };

  const userOptions = useMemo(
    () =>
      users.map((u) => ({
        value: u.username,
        label: `${u.username}${u.role === "admin" ? "（管理员）" : ""}`,
      })),
    [users]
  );

  const modelOptions = useMemo(
    () => models.map((m) => ({ value: m.key, label: m.name })),
    [models]
  );

  const jobColumns: ColumnsType<JobItem> = [
    {
      title: "用户",
      dataIndex: "owner",
      key: "owner",
      width: 110,
      render: (owner: string | undefined) => (
        <Tag color={owner === "admin" ? "volcano" : "geekblue"} style={{ margin: 0 }}>
          {owner || "admin"}
        </Tag>
      ),
    },
    {
      title: "类型",
      dataIndex: "job_type",
      key: "job_type",
      width: 78,
      render: (t: string) => (
        <Tag color={t === "edit" ? "purple" : "blue"} style={{ margin: 0 }}>
          {t === "edit" ? "改图" : "文生图"}
        </Tag>
      ),
    },
    {
      title: "模型",
      dataIndex: "model_name",
      key: "model_name",
      width: 150,
      ellipsis: true,
    },
    {
      title: "提示词 / 改图指令",
      dataIndex: "prompt",
      key: "prompt",
      ellipsis: true,
      render: (text: string, record) => (
        <Tooltip title={text}>
          <Space direction="vertical" size={0} style={{ maxWidth: 320 }}>
            <Typography.Text ellipsis style={{ maxWidth: 320 }}>
              {text}
            </Typography.Text>
            {record.last_operator && (
              <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                最近管理操作：{record.last_operator}
              </Typography.Text>
            )}
          </Space>
        </Tooltip>
      ),
    },
    {
      title: "状态与阶段",
      key: "status",
      width: 150,
      render: (_, record) => {
        const meta = JOB_STATUS_TAG[record.status] || { label: record.status, color: "default" };
        const stg = record.progress?.stage ? stageLabel(record.progress.stage) : "";
        return (
          <Space size={4} wrap>
            <Tag color={meta.color} style={{ margin: 0 }}>
              {meta.label}
            </Tag>
            {record.status === "running" && stg && (
              <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                {stg}
              </Typography.Text>
            )}
            {record.status === "failed" && record.error && (
              <Tooltip title={record.error}>
                <Typography.Text type="danger" style={{ fontSize: 11 }}>
                  详情
                </Typography.Text>
              </Tooltip>
            )}
          </Space>
        );
      },
    },
    {
      title: "排位",
      key: "queue_position",
      width: 110,
      render: (_, record) =>
        record.status === "queued" ? (
          <Space size={4}>
            <span>第 {record.queue_position ?? "-"} 位</span>
            {(record.global_priority ?? 0) > 0 && (
              <Tag color="magenta" style={{ margin: 0, fontSize: 11 }}>
                全局置顶
              </Tag>
            )}
          </Space>
        ) : (
          "-"
        ),
    },
    {
      title: "耗时",
      key: "elapsed",
      width: 85,
      render: (_, record) => formatSec(record.progress?.elapsed_sec ?? null),
    },
    {
      title: "创建时间",
      dataIndex: "created_at",
      key: "created_at",
      width: 150,
      render: (ts: string) => <span style={{ fontSize: 12 }}>{formatTime(ts)}</span>,
    },
    {
      title: "操作",
      key: "actions",
      width: 190,
      render: (_, record) => (
        <Space size={4}>
          {record.status === "queued" && (
            <>
              <Popconfirm
                title="确认全局置顶该任务？"
                description="全局置顶会插到所有用户之前（越过轮转队列）。"
                onConfirm={() => void handleGlobalMoveTop(record.id)}
                disabled={record.queue_position === 1 && (record.global_priority ?? 0) > 0}
              >
                <Button
                  size="small"
                  type="link"
                  icon={<VerticalAlignTopOutlined />}
                  loading={actionJobId === record.id}
                  disabled={record.queue_position === 1 && (record.global_priority ?? 0) > 0}
                  style={{ padding: "0 4px" }}
                >
                  置顶
                </Button>
              </Popconfirm>
              <Popconfirm
                title={`确认取消 ${record.owner || "admin"} 的任务？`}
                onConfirm={() => void handleCancelJob(record.id)}
              >
                <Button
                  size="small"
                  type="link"
                  danger
                  icon={<StopOutlined />}
                  loading={actionJobId === record.id}
                  style={{ padding: "0 4px" }}
                >
                  取消
                </Button>
              </Popconfirm>
            </>
          )}
          {record.status === "running" && record.progress?.can_cancel && (
            <Popconfirm
              title={`确认取消 ${record.owner || "admin"} 正在等卡的任务？`}
              onConfirm={() => void handleCancelJob(record.id)}
            >
              <Button
                size="small"
                type="link"
                danger
                icon={<StopOutlined />}
                loading={actionJobId === record.id}
                style={{ padding: "0 4px" }}
              >
                取消
              </Button>
            </Popconfirm>
          )}
          {(record.status === "failed" || record.status === "cancelled") && (
            <Button
              size="small"
              type="link"
              icon={<RedoOutlined />}
              loading={actionJobId === record.id}
              onClick={() => void handleRetryJob(record.id)}
              style={{ padding: "0 4px" }}
            >
              重试
            </Button>
          )}
          {record.status !== "running" && (
            <Popconfirm
              title={`确认删除 ${record.owner || "admin"} 的该条任务？`}
              description="关联的生成图片也会一并删除，不可恢复。"
              onConfirm={() => void handleDeleteJob(record.id)}
            >
              <Button
                size="small"
                type="link"
                danger
                icon={<DeleteOutlined />}
                loading={actionJobId === record.id}
                style={{ padding: "0 4px" }}
              >
                删除
              </Button>
            </Popconfirm>
          )}
        </Space>
      ),
    },
  ];

  const userColumns: ColumnsType<AdminUserStat> = [
    {
      title: "用户名",
      dataIndex: "username",
      key: "username",
      render: (u: string) => (
        <Typography.Link
          onClick={() =>
            updateParams({ tab: "jobs", owner: u, page: "1" })
          }
        >
          {u}
        </Typography.Link>
      ),
    },
    {
      title: "角色",
      dataIndex: "role",
      key: "role",
      render: (r: string) => (
        <Tag color={r === "admin" ? "volcano" : r === "removed" ? "default" : "geekblue"}>
          {r === "admin" ? "管理员" : r === "removed" ? "已移除" : "用户"}
        </Tag>
      ),
    },
    { title: "任务数", dataIndex: "job_count", key: "job_count" },
    { title: "图片数", dataIndex: "image_count", key: "image_count" },
    {
      title: "失败数",
      dataIndex: "failed_count",
      key: "failed_count",
      render: (n: number) => (n > 0 ? <Typography.Text type="danger">{n}</Typography.Text> : n),
    },
    {
      title: "累计 GPU 净服务时长",
      dataIndex: "total_gpu_service_sec",
      key: "total_gpu_service_sec",
      render: (s: number) => formatSec(s),
    },
    {
      title: "最近活动时间",
      dataIndex: "last_active_at",
      key: "last_active_at",
      render: (ts: string | null) => formatTime(ts),
    },
  ];

  const eventColumns: ColumnsType<SessionEventItem> = [
    {
      title: "发生时间",
      dataIndex: "occurred_at",
      key: "occurred_at",
      width: 145,
      render: (ts: string) => <span style={{ fontSize: 12 }}>{formatTime(ts)}</span>,
    },
    {
      title: "来源",
      dataIndex: "source",
      key: "source",
      width: 78,
      render: (src: string) => (
        <Tag color={src === "extension" ? "geekblue" : "purple"} style={{ margin: 0 }}>
          {src === "extension" ? "扩展" : "服务端"}
        </Tag>
      ),
    },
    {
      title: "类型",
      dataIndex: "event_type",
      key: "event_type",
      width: 122,
      render: (et: string) => {
        const meta = EVENT_TYPE_META[et] || { label: et, color: "default" };
        return (
          <Tag color={meta.color} style={{ margin: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: "级别",
      dataIndex: "severity",
      key: "severity",
      width: 68,
      render: (sev: string) => {
        const meta = SEVERITY_TAG[sev] || { label: sev, color: "default" };
        return (
          <Tag color={meta.color} style={{ margin: 0 }}>
            {meta.label}
          </Tag>
        );
      },
    },
    {
      title: "GPU / 状态",
      key: "gpu_state",
      width: 165,
      render: (_, record) => (
        <Space size={4} wrap>
          {record.gpu && (
            <Tag color="cyan" style={{ margin: 0 }}>
              {record.gpu}
            </Tag>
          )}
          {record.conn_state && (
            <Typography.Text type="secondary" style={{ fontSize: 12 }}>
              {record.conn_state}
            </Typography.Text>
          )}
          {record.tab_visible !== null && (
            <Tag style={{ margin: 0, fontSize: 11 }}>
              {record.tab_visible ? "前台" : "后台"}
            </Tag>
          )}
        </Space>
      ),
    },
    {
      title: "摘要与文本片段",
      key: "summary",
      render: (_, record) => (
        <Space direction="vertical" size={2} style={{ maxWidth: 440 }}>
          <Typography.Text style={{ fontSize: 13 }}>{record.summary || "-"}</Typography.Text>
          {record.detail_text && (
            <Typography.Text
              type="secondary"
              ellipsis={{ tooltip: record.detail_text }}
              style={{ fontSize: 12, maxWidth: 440 }}
            >
              {record.detail_text}
            </Typography.Text>
          )}
          {!record.has_screenshot && record.screenshot_note && (
            <Typography.Text type="secondary" style={{ fontSize: 11 }}>
              无截图：{record.screenshot_note}
            </Typography.Text>
          )}
        </Space>
      ),
    },
    {
      title: "证据",
      key: "evidence",
      width: 110,
      render: (_, record) => (
        <Space size={6}>
          {record.has_screenshot && (
            <img
              src={`/api/admin/session-events/${encodeURIComponent(record.id)}/screenshot`}
              alt="事件截图"
              onClick={() => setViewingEvent(record)}
              style={{
                width: 44,
                height: 28,
                objectFit: "cover",
                borderRadius: 4,
                cursor: "pointer",
                border: "1px solid var(--border-color, #333)",
              }}
            />
          )}
          <Button
            size="small"
            type="link"
            icon={record.has_screenshot ? <CameraOutlined /> : undefined}
            style={{ padding: "0 4px" }}
            onClick={() => setViewingEvent(record)}
          >
            详情
          </Button>
        </Space>
      ),
    },
  ];

  const hasFilters = Boolean(filterOwner || filterStatus || filterModel || filterRange !== "all");
  const hasTimelineFilters = Boolean(
    filterEvSource || filterEvType || filterEvSeverity || filterRange !== "all"
  );

  const selectedImage =
    detailData?.image || images.find((i) => i.id === selectedImageId) || null;

  return (
    <div style={{ minHeight: "100vh" }}>
      <header className="app-header">
        <div className="app-brand">
          <Button
            type="text"
            icon={<ArrowLeftOutlined />}
            onClick={() => navigate("/")}
          >
            工作台
          </Button>
          <ThunderboltOutlined style={{ color: "var(--accent)" }} />
          <span>全员管理视图</span>
          <Tag color={sseConnected ? "success" : "default"} style={{ margin: 0 }}>
            {sseConnected ? "实时推送" : "连接中"}
          </Tag>
        </div>

        <Space size="middle" wrap>
          <HeaderPrefControls
            preferences={preferences}
            onUpdatePreferences={onUpdatePreferences}
          />
          <Tooltip title={darkMode ? "切换浅色模式" : "切换深色模式"}>
            <Button type="text" icon={<BulbOutlined />} onClick={onToggleTheme} />
          </Tooltip>
          <Space size={6}>
            <UserOutlined style={{ color: "var(--text-secondary)" }} />
            <Typography.Text style={{ fontSize: 13 }}>{currentUser.username}</Typography.Text>
            <Tag color="volcano" style={{ margin: 0, fontSize: 11 }}>
              管理员
            </Tag>
          </Space>
          <Button
            type="text"
            icon={<LogoutOutlined />}
            onClick={async () => {
              try {
                await api.logout();
              } catch (err) {
                showApiError(err, "退出请求失败，已清除本地登录状态");
              } finally {
                onLogout();
              }
            }}
          >
            退出
          </Button>
        </Space>
      </header>

      <main style={{ maxWidth: 1440, margin: "0 auto", padding: "20px 24px 40px" }}>
        <Card>
          <Tabs
            activeKey={activeTab}
            onChange={(key) => updateParams({ tab: key })}
            items={[
              {
                key: "jobs",
                label: (
                  <span>
                    <UnorderedListOutlined /> 任务{jobsTotal > 0 ? `（${jobsTotal}）` : ""}
                  </span>
                ),
                children: (
                  <Space direction="vertical" size="middle" style={{ width: "100%" }}>
                    <Space wrap>
                      <Select
                        allowClear
                        placeholder="按用户筛选"
                        style={{ width: 150 }}
                        value={filterOwner || undefined}
                        options={userOptions}
                        onChange={(v) => updateParams({ owner: v || null, page: "1" })}
                      />
                      <Select
                        allowClear
                        placeholder="按状态筛选"
                        style={{ width: 130 }}
                        value={filterStatus || undefined}
                        options={[
                          { value: "queued", label: "排队中" },
                          { value: "running", label: "执行中" },
                          { value: "done", label: "完成" },
                          { value: "failed", label: "失败" },
                          { value: "cancelled", label: "已取消" },
                        ]}
                        onChange={(v) => updateParams({ status: v || null, page: "1" })}
                      />
                      <Select
                        allowClear
                        placeholder="按模型筛选"
                        style={{ width: 180 }}
                        value={filterModel || undefined}
                        options={modelOptions}
                        onChange={(v) => updateParams({ model: v || null, page: "1" })}
                      />
                      <Select
                        style={{ width: 130 }}
                        value={filterRange}
                        options={[
                          { value: "all", label: "全部时间" },
                          { value: "24h", label: "近 24 小时" },
                          { value: "7d", label: "近 7 天" },
                          { value: "30d", label: "近 30 天" },
                        ]}
                        onChange={(v) => updateParams({ range: v === "all" ? null : v, page: "1" })}
                      />
                      <Button icon={<ReloadOutlined />} onClick={() => void loadJobs()}>
                        刷新
                      </Button>
                      {hasFilters && (
                        <Button
                          onClick={() =>
                            updateParams(
                              { owner: null, status: null, model: null, range: null, page: null },
                              true
                            )
                          }
                        >
                          清除筛选
                        </Button>
                      )}
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        提示：管理视图「置顶」为全局置顶，会插到所有用户之前
                      </Typography.Text>
                    </Space>

                    <Table
                      rowKey="id"
                      size="small"
                      loading={jobsLoading}
                      columns={jobColumns}
                      dataSource={jobs}
                      scroll={{ x: 1120 }}
                      pagination={{
                        current: jobPage,
                        pageSize: JOB_PAGE_SIZE,
                        total: jobsTotal,
                        showSizeChanger: false,
                        showTotal: (t) => `共 ${t} 条任务`,
                        onChange: (p) => updateParams({ page: String(p) }),
                      }}
                    />
                  </Space>
                ),
              },
              {
                key: "images",
                label: (
                  <span>
                    <PictureOutlined /> 图片{imagesTotal > 0 ? `（${imagesTotal}）` : ""}
                  </span>
                ),
                children: (
                  <Space direction="vertical" size="middle" style={{ width: "100%" }}>
                    <Space wrap>
                      <Select
                        allowClear
                        placeholder="按用户筛选"
                        style={{ width: 150 }}
                        value={filterOwner || undefined}
                        options={userOptions}
                        onChange={(v) => updateParams({ owner: v || null, imgPage: "1" })}
                      />
                      <Select
                        allowClear
                        placeholder="按模型筛选"
                        style={{ width: 180 }}
                        value={filterModel || undefined}
                        options={modelOptions}
                        onChange={(v) => updateParams({ model: v || null, imgPage: "1" })}
                      />
                      <Button icon={<ReloadOutlined />} onClick={() => void loadImages()}>
                        刷新
                      </Button>
                      {(filterOwner || filterModel) && (
                        <Button
                          onClick={() =>
                            updateParams({ owner: null, model: null, imgPage: null }, true)
                          }
                        >
                          清除筛选
                        </Button>
                      )}
                    </Space>

                    <Spin spinning={imagesLoading}>
                      {images.length === 0 ? (
                        <Empty description="暂无图片" />
                      ) : (
                        <div className="gallery-grid">
                          {images.map((img) => (
                            <div
                              key={img.id}
                              className="gallery-card"
                              style={{ cursor: "pointer" }}
                              onClick={() => void openImageDetail(img.id)}
                            >
                              <div
                                className={`thumb-wrap ${blurThumbs ? "thumb-blurred" : ""}`}
                                style={{ position: "relative" }}
                              >
                                <img
                                  className="gallery-thumb"
                                  src={`/api/admin/images/${img.id}/thumb`}
                                  alt={img.edit_instruction || img.prompt || img.id}
                                  loading="lazy"
                                />
                                <Tag
                                  color={img.owner === "admin" ? "volcano" : "geekblue"}
                                  style={{
                                    position: "absolute",
                                    top: 8,
                                    left: 8,
                                    margin: 0,
                                    fontSize: 11,
                                    opacity: 0.92,
                                  }}
                                >
                                  {img.owner || "admin"}
                                </Tag>
                              </div>
                              <div className="gallery-meta">
                                <Typography.Text
                                  type="secondary"
                                  style={{ fontSize: 11 }}
                                  ellipsis
                                >
                                  {img.model_name} · #{shortId(img.id)}
                                </Typography.Text>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </Spin>

                    {imagesTotal > IMAGE_PAGE_SIZE && (
                      <div style={{ display: "flex", justifyContent: "flex-end" }}>
                        <Pagination
                          current={imgPage}
                          pageSize={IMAGE_PAGE_SIZE}
                          total={imagesTotal}
                          showSizeChanger={false}
                          showTotal={(t) => `共 ${t} 张图片`}
                          onChange={(p) => updateParams({ imgPage: String(p) })}
                        />
                      </div>
                    )}
                  </Space>
                ),
              },
              {
                key: "users",
                label: (
                  <span>
                    <TeamOutlined /> 用户（{users.length}）
                  </span>
                ),
                children: (
                  <Table
                    rowKey="username"
                    size="middle"
                    loading={usersLoading}
                    columns={userColumns}
                    dataSource={users}
                    pagination={false}
                  />
                ),
              },
              {
                key: "timeline",
                label: (
                  <span>
                    <HistoryOutlined /> 会话时间线{eventsTotal > 0 ? `（${eventsTotal}）` : ""}
                  </span>
                ),
                children: (
                  <Space direction="vertical" size="middle" style={{ width: "100%" }}>
                    <Space wrap>
                      <Select
                        allowClear
                        placeholder="按来源筛选"
                        style={{ width: 130 }}
                        value={filterEvSource || undefined}
                        options={[
                          { value: "extension", label: "扩展观测" },
                          { value: "server", label: "服务端事件" },
                        ]}
                        onChange={(v) => updateParams({ evSource: v || null, tlPage: "1" })}
                      />
                      <Select
                        allowClear
                        placeholder="按事件类型筛选"
                        style={{ width: 170 }}
                        value={filterEvType || undefined}
                        options={Object.entries(EVENT_TYPE_META).map(([k, v]) => ({
                          value: k,
                          label: v.label,
                        }))}
                        onChange={(v) => updateParams({ evType: v || null, tlPage: "1" })}
                      />
                      <Select
                        allowClear
                        placeholder="按级别筛选"
                        style={{ width: 120 }}
                        value={filterEvSeverity || undefined}
                        options={[
                          { value: "info", label: "信息" },
                          { value: "warning", label: "警告" },
                          { value: "error", label: "错误" },
                        ]}
                        onChange={(v) => updateParams({ evSeverity: v || null, tlPage: "1" })}
                      />
                      <Select
                        style={{ width: 130 }}
                        value={filterRange}
                        options={[
                          { value: "all", label: "全部时间" },
                          { value: "24h", label: "近 24 小时" },
                          { value: "7d", label: "近 7 天" },
                          { value: "30d", label: "近 30 天" },
                        ]}
                        onChange={(v) =>
                          updateParams({ range: v === "all" ? null : v, tlPage: "1" })
                        }
                      />
                      <Button icon={<ReloadOutlined />} onClick={() => void loadEvents()}>
                        刷新
                      </Button>
                      {hasTimelineFilters && (
                        <Button
                          onClick={() =>
                            updateParams(
                              {
                                evSource: null,
                                evType: null,
                                evSeverity: null,
                                range: null,
                                tlPage: null,
                              },
                              true
                            )
                          }
                        >
                          清除筛选
                        </Button>
                      )}
                      <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                        合并展示扩展常态观测与服务端会话事件（只观测、不干预，自动保留 30 天）
                      </Typography.Text>
                    </Space>

                    <Table
                      rowKey="id"
                      size="small"
                      loading={eventsLoading}
                      columns={eventColumns}
                      dataSource={events}
                      scroll={{ x: 1080 }}
                      locale={{ emptyText: "暂无会话观测事件" }}
                      pagination={{
                        current: tlPage,
                        pageSize: TIMELINE_PAGE_SIZE,
                        total: eventsTotal,
                        showSizeChanger: false,
                        showTotal: (t) => `共 ${t} 条事件`,
                        onChange: (p) => updateParams({ tlPage: String(p) }),
                      }}
                    />
                  </Space>
                ),
              },
            ]}
          />
        </Card>
      </main>

      <ImageDetailModal
        open={Boolean(selectedImageId)}
        loading={detailLoading}
        image={selectedImage}
        detailData={detailData}
        apiBase="/api/admin/images"
        showOwner
        blurThumbs={blurThumbs}
        onClose={() => {
          setSelectedImageId(null);
          setDetailData(null);
        }}
        onSelectImage={(id) => void openImageDetail(id)}
        onDelete={handleDeleteImage}
      />

      <Modal
        open={Boolean(viewingEvent)}
        onCancel={() => setViewingEvent(null)}
        footer={null}
        width={920}
        destroyOnClose
        title={
          viewingEvent
            ? `${EVENT_TYPE_META[viewingEvent.event_type]?.label || viewingEvent.event_type} · ${formatTime(viewingEvent.occurred_at)}`
            : "事件详情"
        }
      >
        {viewingEvent && (
          <Space direction="vertical" size="middle" style={{ width: "100%" }}>
            {viewingEvent.has_screenshot ? (
              <img
                src={`/api/admin/session-events/${encodeURIComponent(viewingEvent.id)}/screenshot`}
                alt="事件现场截图"
                style={{
                  width: "100%",
                  maxHeight: "55vh",
                  objectFit: "contain",
                  borderRadius: 8,
                  border: "1px solid var(--border-color, #333)",
                }}
              />
            ) : (
              viewingEvent.screenshot_note && (
                <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                  未采集截图（原因：{viewingEvent.screenshot_note}）
                </Typography.Text>
              )
            )}
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="来源">
                {viewingEvent.source === "extension" ? "扩展观测" : "服务端"}
              </Descriptions.Item>
              <Descriptions.Item label="级别">
                {SEVERITY_TAG[viewingEvent.severity]?.label || viewingEvent.severity}
              </Descriptions.Item>
              <Descriptions.Item label="发生时间">{viewingEvent.occurred_at}</Descriptions.Item>
              <Descriptions.Item label="入库时间">{viewingEvent.received_at}</Descriptions.Item>
              <Descriptions.Item label="GPU">{viewingEvent.gpu || "-"}</Descriptions.Item>
              <Descriptions.Item label="Endpoint">{viewingEvent.endpoint || "-"}</Descriptions.Item>
              <Descriptions.Item label="连接状态">{viewingEvent.conn_state || "-"}</Descriptions.Item>
              <Descriptions.Item label="标签页可见/激活">
                {viewingEvent.tab_visible === null ? "-" : viewingEvent.tab_visible ? "可见" : "隐藏"}
                {" / "}
                {viewingEvent.tab_active === null ? "-" : viewingEvent.tab_active ? "激活" : "非激活"}
              </Descriptions.Item>
              <Descriptions.Item label="摘要" span={2}>
                {viewingEvent.summary || "-"}
              </Descriptions.Item>
              {viewingEvent.detail_text && (
                <Descriptions.Item label="页面文本 / 详情" span={2}>
                  <Typography.Paragraph
                    copyable
                    style={{ marginBottom: 0, whiteSpace: "pre-wrap", maxHeight: 200, overflowY: "auto" }}
                  >
                    {viewingEvent.detail_text}
                  </Typography.Paragraph>
                </Descriptions.Item>
              )}
              {viewingEvent.meta && Object.keys(viewingEvent.meta).length > 0 && (
                <Descriptions.Item label="附加元数据" span={2}>
                  <pre style={{ margin: 0, fontSize: 12, whiteSpace: "pre-wrap" }}>
                    {JSON.stringify(viewingEvent.meta, null, 2)}
                  </pre>
                </Descriptions.Item>
              )}
            </Descriptions>
          </Space>
        )}
      </Modal>
    </div>
  );
}

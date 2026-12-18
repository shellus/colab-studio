import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import {
  BulbOutlined,
  ClockCircleOutlined,
  CloseOutlined,
  CopyOutlined,
  DashboardOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  InfoCircleOutlined,
  LogoutOutlined,
  PictureOutlined,
  PlayCircleOutlined,
  PlusCircleOutlined,
  PlusOutlined,
  PoweroffOutlined,
  RedoOutlined,
  ReloadOutlined,
  SendOutlined,
  StopOutlined,
  ThunderboltOutlined,
  UserOutlined,
  VerticalAlignTopOutlined,
  ZoomInOutlined,
} from "@ant-design/icons";
import {
  Alert,
  Badge,
  Button,
  Card,
  Descriptions,
  Empty,
  Form,
  Input,
  InputNumber,
  List,
  Modal,
  Pagination,
  Popconfirm,
  Popover,
  Progress,
  Segmented,
  Select,
  Space,
  Spin,
  Tag,
  Tooltip,
  Typography,
} from "antd";
import type { TextAreaRef } from "antd/es/input/TextArea";
import {
  AspectOption,
  CurrentUser,
  DesktopNotifyPreferences,
  ImageDetailResponse,
  ImageItem,
  ImageNode,
  InstanceStatus,
  JobItem,
  ModelInfo,
  UserPreferences,
  api,
  dimsToAspect,
  getErrorMessage,
} from "../api";
import { HeaderPrefControls } from "../components/HeaderPrefControls";
import { JobStageProgress, formatMmSs, stageLabel } from "../components/JobStageProgress";
import { ImageDetailModal } from "../components/ImageDetailModal";
import { RefImagesModal } from "../components/RefImagesModal";
import { useApiMessage } from "../feedback";

const GALLERY_QUERY_KEY = "imgen_gallery_query_v1";
const PAGE_SIZE = 24;

function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : "-";
}

function isDeletedNode(node: ImageNode): node is { id: string; deleted: true } {
  return "deleted" in node && node.deleted === true;
}

function requestBrowserNotificationPermission() {
  try {
    if (typeof Notification !== "undefined" && Notification.permission === "default") {
      void Notification.requestPermission().catch(() => {});
    }
  } catch {
    // ignore
  }
}

function sendBrowserNotification(title: string, body: string) {
  try {
    if (typeof Notification !== "undefined" && Notification.permission === "granted") {
      new Notification(title, { body });
    }
  } catch {
    // ignore
  }
}

interface Props {
  currentUser: CurrentUser;
  preferences: UserPreferences;
  onUpdatePreferences: (next: UserPreferences) => void | Promise<void>;
  darkMode: boolean;
  onToggleTheme: () => void;
  onLogout: () => void;
}

const STATE_META: Record<
  InstanceStatus["state"],
  { label: string; color: string; badge: "default" | "processing" | "success" | "error" | "warning" }
> = {
  stopped: { label: "已停止", color: "default", badge: "default" },
  starting: { label: "启动中", color: "processing", badge: "processing" },
  idle: { label: "空闲待命", color: "success", badge: "success" },
  busy: { label: "出图中", color: "warning", badge: "processing" },
  stopping: { label: "停止中", color: "default", badge: "warning" },
  error: { label: "异常", color: "error", badge: "error" },
};

const JOB_STATUS_TAG: Record<JobItem["status"], { label: string; color: string }> = {
  queued: { label: "排队中", color: "blue" },
  running: { label: "执行中", color: "gold" },
  done: { label: "完成", color: "green" },
  failed: { label: "失败", color: "red" },
  cancelled: { label: "已取消", color: "default" },
};

function formatDuration(sec: number | null): string {
  if (sec === null || sec < 0) return "-";
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  return `${m}分${String(s).padStart(2, "0")}秒`;
}

function buildInstancePillText(inst: InstanceStatus | null): string {
  if (inst?.grabber?.state === "captcha") return "⚠️ 扩展抢卡：需处理验证码";
  if (inst?.grabber?.state === "blocked") return "⚠️ 扩展抢卡受阻";
  if (!inst || inst.state === "stopped") return "未开机";
  if (inst.state === "starting") {
    if (inst.grabber?.online && inst.grabber?.state) {
      const round = inst.grabber.attempt ? ` 第${inst.grabber.attempt}轮` : "";
      return `扩展抢卡 · ${inst.grabber.state}${round}`;
    }
    return inst.attempting_gpu ? `获取 GPU · ${inst.attempting_gpu}` : "获取 GPU 中";
  }
  if (inst.state === "stopping") return "停机中";
  if (inst.state === "error") return "实例异常";
  const parts: string[] = [];
  if (inst.gpu) parts.push(inst.gpu);
  if (inst.state === "idle" && inst.idle_remaining_seconds != null) {
    const mins = Math.max(0, Math.ceil(inst.idle_remaining_seconds / 60));
    parts.push(`空闲 ${mins} 分后停`);
  } else if (inst.state === "busy") {
    parts.push("运行中");
  }
  if (inst.usage_rate != null && inst.usage_rate > 0) {
    parts.push(`${inst.usage_rate.toFixed(1)} 点/时`);
  }
  return parts.join(" · ") || "运行中";
}

export function WorkbenchPage({
  currentUser,
  preferences,
  onUpdatePreferences,
  darkMode,
  onToggleTheme,
  onLogout,
}: Props) {
  const { message, showApiError } = useApiMessage();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [form] = Form.useForm();
  const formCardRef = useRef<HTMLDivElement>(null);
  const promptInputRef = useRef<TextAreaRef>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [models, setModels] = useState<ModelInfo[]>([]);
  const [instance, setInstance] = useState<InstanceStatus | null>(null);
  const [jobs, setJobs] = useState<JobItem[]>([]);
  const [images, setImages] = useState<ImageItem[]>([]);
  const [totalImages, setTotalImages] = useState(0);
  const [submitting, setSubmitting] = useState(false);
  const [instanceBusy, setInstanceBusy] = useState(false);
  const [jobActionId, setJobActionId] = useState<string | null>(null);
  const [nowTick, setNowTick] = useState<number>(() => Date.now());
  const [sseStatus, setSseStatus] = useState<"connecting" | "open" | "reconnecting" | "fallback">("connecting");

  // 左侧统一创作表单的参考图槽位（有序：图1主图 / 图2 / 图3）
  const [formRefs, setFormRefs] = useState<ImageItem[]>([]);
  const [refUploading, setRefUploading] = useState(false);
  const [isDraggingOverForm, setIsDraggingOverForm] = useState(false);
  const [dragIndex, setDragIndex] = useState<number | null>(null);
  const [sdxlAutoSwitched, setSdxlAutoSwitched] = useState(false);
  const prevTxt2ImgModelRef = useRef<string | null>(null);
  const lastNotifiedEventIdRef = useRef<string | null>(null);
  const notifyInitializedRef = useRef(false);

  // 详情弹窗（含历史链条与参考图）
  const [detailData, setDetailData] = useState<ImageDetailResponse | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);

  // 纯净放大预览弹窗
  const [zoomImage, setZoomImage] = useState<ImageItem | null>(null);

  // 卡片「参考图 N」角标弹窗
  const [refModalOpen, setRefModalOpen] = useState(false);
  const [refModalLoading, setRefModalLoading] = useState(false);
  const [refModalItems, setRefModalItems] = useState<ImageNode[]>([]);
  const [viewingJobId, setViewingJobId] = useState<string | null>(null);
  const [clearingQueue, setClearingQueue] = useState(false);

  const blurThumbs = preferences.blur_thumbs;
  const notifyPrefs = preferences.desktop_notify;
  const notifyPrefsRef = useRef<DesktopNotifyPreferences>(notifyPrefs);
  useEffect(() => {
    notifyPrefsRef.current = notifyPrefs;
  }, [notifyPrefs]);

  const filterModel = searchParams.get("model") || "";
  const page = Math.max(1, Number(searchParams.get("page") || "1") || 1);
  const selectedImageId = searchParams.get("image") || "";

  const selectedModelKey = Form.useWatch("model_key", form) as string | undefined;
  const activePreset = useMemo(
    () => models.find((m) => m.key === selectedModelKey) || models[0],
    [models, selectedModelKey]
  );

  const editModelPreset = useMemo(
    () =>
      models.find((m) => m.key === instance?.edit_model_key) ||
      models.find((m) => m.supports_edit || m.family === "qwen21") ||
      null,
    [models, instance?.edit_model_key]
  );

  const maxRefImages = instance?.edit_max_reference_images ?? 3;
  const uploadMaxMb = instance?.upload_max_mb ?? 20;
  const isEditMode = formRefs.length > 0;

  const selectedImage = useMemo(() => {
    if (!selectedImageId) return null;
    if (detailData?.image.id === selectedImageId) return detailData.image;
    return images.find((img) => img.id === selectedImageId) || null;
  }, [detailData, images, selectedImageId]);

  const updateParams = useCallback(
    (patch: Record<string, string | null>) => {
      const next = new URLSearchParams(searchParams);
      for (const [k, v] of Object.entries(patch)) {
        if (!v) next.delete(k);
        else next.set(k, v);
      }
      setSearchParams(next, { replace: false });
      try {
        const persisted = new URLSearchParams();
        const m = next.get("model");
        const p = next.get("page");
        if (m) persisted.set("model", m);
        if (p) persisted.set("page", p);
        const s = persisted.toString();
        if (s) localStorage.setItem(GALLERY_QUERY_KEY, s);
        else localStorage.removeItem(GALLERY_QUERY_KEY);
      } catch {
        // ignore
      }
    },
    [searchParams, setSearchParams]
  );

  const restoredQueryRef = useRef(false);
  useEffect(() => {
    if (restoredQueryRef.current) return;
    restoredQueryRef.current = true;
    if (Array.from(searchParams.keys()).length > 0) return;
    try {
      const saved = localStorage.getItem(GALLERY_QUERY_KEY);
      if (saved) {
        const sp = new URLSearchParams(saved);
        if (sp.get("model") || sp.get("page")) {
          setSearchParams(sp, { replace: true });
        }
      }
    } catch {
      // ignore
    }
  }, [searchParams, setSearchParams]);

  const loadModels = useCallback(async () => {
    try {
      const list = await api.models();
      setModels(list);
      if (list.length > 0 && !form.getFieldValue("model_key")) {
        form.setFieldsValue({ model_key: list[0].key });
      }
    } catch (err) {
      showApiError(err, "加载模型列表失败");
    }
  }, [form, showApiError]);

  const applyInstanceUpdate = useCallback((inst: InstanceStatus) => {
    setInstance(inst);
    // 与后端 Notifier 共用同一套事件源，避免前后端重复判断
    const ev = inst.latest_notification;
    if (ev && ev.id) {
      if (!notifyInitializedRef.current) {
        notifyInitializedRef.current = true;
        lastNotifiedEventIdRef.current = ev.id;
      } else if (lastNotifiedEventIdRef.current !== ev.id) {
        lastNotifiedEventIdRef.current = ev.id;
        const np = notifyPrefsRef.current;
        if (np.enabled && np.instance) {
          sendBrowserNotification(ev.title, ev.body);
        }
      }
    } else if (!notifyInitializedRef.current) {
      notifyInitializedRef.current = true;
    }
  }, []);

  const loadStatusAndJobs = useCallback(
    async (refreshUsage = false, silent = false) => {
      try {
        const [inst, jobRes] = await Promise.all([api.instance(refreshUsage), api.jobs()]);
        applyInstanceUpdate(inst);
        setJobs(jobRes.items);
      } catch (err) {
        if (!silent) {
          showApiError(err, "加载实例与任务状态失败");
        }
      }
    },
    [applyInstanceUpdate, showApiError]
  );

  const loadImages = useCallback(
    async (silent = false) => {
      try {
        const res = await api.images({
          limit: PAGE_SIZE,
          offset: (page - 1) * PAGE_SIZE,
          model_key: filterModel || undefined,
        });
        setImages(res.items);
        setTotalImages(res.total);
      } catch (err) {
        if (!silent) {
          showApiError(err, "加载画廊失败");
        }
      }
    },
    [filterModel, page, showApiError]
  );

  useEffect(() => {
    void loadModels();
    void loadStatusAndJobs(true);
  }, [loadModels, loadStatusAndJobs]);

  useEffect(() => {
    void loadImages();
  }, [loadImages]);

  useEffect(() => {
    if (!selectedImageId) {
      setDetailData(null);
      return;
    }
    let cancelled = false;
    setDetailLoading(true);
    api
      .imageDetail(selectedImageId)
      .then((res) => {
        if (!cancelled) setDetailData(res);
      })
      .catch((err) => {
        if (!cancelled) {
          setDetailData(null);
          showApiError(err, "加载图片详情失败");
        }
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedImageId, showApiError]);

  // 参考图增减时自动联动模型：放入参考图且当前是 SDXL/Pony 时自动切到 Qwen 并提示；清空全部参考图后恢复原模型
  const ensureEditModelForRefs = useCallback(
    (nextCount: number) => {
      if (nextCount > 0) {
        const curKey = form.getFieldValue("model_key") as string | undefined;
        const curModel = models.find((m) => m.key === curKey);
        if (curModel && !curModel.supports_edit && curModel.family !== "qwen21") {
          if (!prevTxt2ImgModelRef.current) {
            prevTxt2ImgModelRef.current = curKey || null;
          }
          if (editModelPreset) {
            form.setFieldsValue({ model_key: editModelPreset.key });
            setSdxlAutoSwitched(true);
          }
        }
      } else {
        setSdxlAutoSwitched(false);
        if (prevTxt2ImgModelRef.current) {
          form.setFieldsValue({ model_key: prevTxt2ImgModelRef.current });
          prevTxt2ImgModelRef.current = null;
        }
      }
    },
    [editModelPreset, form, models]
  );

  const appendRefImage = useCallback(
    (img: ImageItem) => {
      setFormRefs((prev) => {
        if (prev.some((r) => r.id === img.id)) {
          message.info("该图已在参考图列表中");
          return prev;
        }
        if (prev.length >= maxRefImages) {
          message.warning(`最多支持 ${maxRefImages} 张参考图`);
          return prev;
        }
        const next = [...prev, img];
        ensureEditModelForRefs(next.length);
        return next;
      });
    },
    [ensureEditModelForRefs, maxRefImages]
  );

  const removeRefImage = useCallback(
    (id: string) => {
      setFormRefs((prev) => {
        const next = prev.filter((r) => r.id !== id);
        ensureEditModelForRefs(next.length);
        return next;
      });
    },
    [ensureEditModelForRefs]
  );

  const handleUploadFilesToRefs = useCallback(
    async (files: FileList | File[]) => {
      const arr = Array.from(files).filter((f) => f.type.startsWith("image/") || /\.(jpe?g|png|webp)$/i.test(f.name));
      if (arr.length === 0) {
        message.warning("请上传 JPG / PNG / WebP 格式图片");
        return;
      }
      const availableSlots = maxRefImages - formRefs.length;
      if (availableSlots <= 0) {
        message.warning(`最多支持 ${maxRefImages} 张参考图，请先移除已有槽位`);
        return;
      }
      const toUpload = arr.slice(0, availableSlots);
      if (arr.length > availableSlots) {
        message.info(`仅剩 ${availableSlots} 个参考图空位，将上传前 ${availableSlots} 张`);
      }
      setRefUploading(true);
      try {
        const uploaded: ImageItem[] = [];
        for (const file of toUpload) {
          if (file.size > uploadMaxMb * 1024 * 1024) {
            message.error(`${file.name || "图片"} 超过上限 ${uploadMaxMb} MB`);
            continue;
          }
          try {
            const created = await api.uploadImage(file);
            uploaded.push(created);
          } catch (err) {
            showApiError(err, `${file.name || "图片"} 上传失败`);
          }
        }
        if (uploaded.length > 0) {
          setFormRefs((prev) => {
            const next = [...prev];
            for (const item of uploaded) {
              if (next.length < maxRefImages && !next.some((r) => r.id === item.id)) {
                next.push(item);
              }
            }
            ensureEditModelForRefs(next.length);
            return next;
          });
          message.success(`已添加 ${uploaded.length} 张参考图`);
        }
      } finally {
        setRefUploading(false);
      }
    },
    [ensureEditModelForRefs, formRefs.length, maxRefImages, message, showApiError, uploadMaxMb]
  );

  // 支持 Ctrl+V 粘贴剪贴板图片直接进入参考图槽位
  useEffect(() => {
    const onPaste = (e: ClipboardEvent) => {
      const items = e.clipboardData?.items;
      if (!items) return;
      const imageFiles: File[] = [];
      for (const item of Array.from(items)) {
        if (item.kind === "file" && item.type.startsWith("image/")) {
          const f = item.getAsFile();
          if (f) imageFiles.push(f);
        }
      }
      if (imageFiles.length > 0) {
        e.preventDefault();
        void handleUploadFilesToRefs(imageFiles);
      }
    };
    window.addEventListener("paste", onPaste);
    return () => window.removeEventListener("paste", onPaste);
  }, [handleUploadFilesToRefs]);

  const activeJobs = useMemo(
    () => jobs.filter((j) => j.status === "queued" || j.status === "running"),
    [jobs]
  );

  const prevJobStatusRef = useRef<Map<string, JobItem["status"]>>(new Map());
  useEffect(() => {
    const prev = prevJobStatusRef.current;
    let shouldReloadImages = false;
    if (prev.size > 0) {
      for (const j of jobs) {
        const oldStatus = prev.get(j.id);
        if ((oldStatus === "queued" || oldStatus === "running") && j.status === "done") {
          shouldReloadImages = true;
          const np = notifyPrefsRef.current;
          if (np.enabled && np.jobs) {
            sendBrowserNotification(
              "Colab Studio 出图完成",
              `${j.model_name}${j.job_type === "edit" ? " 改图" : ""} ×${j.count} 已完成`
            );
          }
        } else if ((oldStatus === "queued" || oldStatus === "running") && j.status === "failed") {
          const np = notifyPrefsRef.current;
          if (np.enabled && np.jobs) {
            sendBrowserNotification("Colab Studio 任务失败", j.error || "请返回页面查看原因");
          }
        }
      }
    }
    const nextMap = new Map<string, JobItem["status"]>();
    for (const j of jobs) nextMap.set(j.id, j.status);
    prevJobStatusRef.current = nextMap;
    if (shouldReloadImages) {
      void loadImages();
    }
  }, [jobs, loadImages]);

  // 使用 EventSource 订阅 /api/events 实时推送（替代原 1.5s 轮询）
  useEffect(() => {
    let failCount = 0;
    const es = new EventSource("/api/events", { withCredentials: true });

    const mergeJob = (incoming: JobItem) => {
      setJobs((prev) => {
        const idx = prev.findIndex((j) => j.id === incoming.id);
        if (idx >= 0) {
          const next = [...prev];
          next[idx] = incoming;
          return next;
        }
        return [incoming, ...prev].slice(0, 30);
      });
    };

    es.onopen = () => {
      failCount = 0;
      setSseStatus("open");
    };

    es.addEventListener("snapshot", (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent).data) as {
          instance?: InstanceStatus;
          jobs?: JobItem[];
        };
        failCount = 0;
        setSseStatus("open");
        if (data.instance) applyInstanceUpdate(data.instance);
        if (Array.isArray(data.jobs)) setJobs(data.jobs);
      } catch {
        // ignore malformed frame
      }
    });

    es.addEventListener("job", (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent).data) as { job?: JobItem };
        if (data.job) mergeJob(data.job);
      } catch {
        // ignore
      }
    });

    es.addEventListener("queue_updated", (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent).data) as { jobs?: JobItem[] };
        if (!Array.isArray(data.jobs)) return;
        const byId = new Map(data.jobs.map((j) => [j.id, j]));
        setJobs((prev) => {
          const updated = prev.map((j) => byId.get(j.id) ?? j);
          const existingIds = new Set(updated.map((j) => j.id));
          const extras = data.jobs!.filter((j) => !existingIds.has(j.id));
          return [...extras, ...updated].slice(0, 30);
        });
      } catch {
        // ignore
      }
    });

    es.addEventListener("instance", (ev) => {
      try {
        const data = JSON.parse((ev as MessageEvent).data) as { instance?: InstanceStatus };
        if (data.instance) applyInstanceUpdate(data.instance);
      } catch {
        // ignore
      }
    });

    es.onerror = () => {
      failCount += 1;
      setSseStatus(failCount >= 3 ? "fallback" : "reconnecting");
    };

    return () => {
      es.close();
    };
  }, [applyInstanceUpdate]);

  // 仅当 SSE 连续失败进入 fallback 时，启用 10 秒低频轮询兜底
  useEffect(() => {
    if (sseStatus !== "fallback") return;
    const timer = window.setInterval(() => {
      void loadStatusAndJobs(false, true);
    }, 10000);
    return () => window.clearInterval(timer);
  }, [sseStatus, loadStatusAndJobs]);

  useEffect(() => {
    if (activeJobs.length === 0) {
      document.title = "Colab Studio";
      return;
    }
    const allowTitleHint = notifyPrefs.enabled && notifyPrefs.jobs;
    if (allowTitleHint) {
      const primary = activeJobs.find((j) => j.status === "running") || activeJobs[0];
      const p = primary.progress;
      let prefix = stageLabel(p?.stage);
      if (p?.stage === "generate") {
        if (p.n > 1 && p.i) {
          prefix = `出图中 ${p.i}/${p.n}`;
        } else if (p.step != null && p.steps) {
          prefix = `出图中 ${p.step}/${p.steps}步`;
        } else {
          prefix = "出图中";
        }
      } else if (p?.stage === "load" && p.pct != null) {
        prefix = `加载模型 ${p.pct}%`;
      } else if (p?.stage === "gpu" && p.attempt_gpu) {
        prefix = `获取GPU ${p.attempt_gpu}`;
      }
      document.title = `(${prefix}) Colab Studio`;
    } else {
      document.title = "Colab Studio";
    }
    const timer = window.setInterval(() => setNowTick(Date.now()), 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [activeJobs, notifyPrefs.enabled, notifyPrefs.jobs]);

  useEffect(() => {
    return () => {
      document.title = "Colab Studio";
    };
  }, []);

  const handleSubmitForm = async (values: {
    model_key: string;
    prompt: string;
    count: number;
    aspect: AspectOption;
    seed?: number | null;
  }) => {
    if (notifyPrefsRef.current.enabled) {
      requestBrowserNotificationPermission();
    }
    setSubmitting(true);
    try {
      if (formRefs.length > 0) {
        const primary = formRefs[0];
        await api.createJob({
          job_type: "edit",
          model_key: editModelPreset?.key || values.model_key,
          prompt: values.prompt,
          count: 1,
          aspect: dimsToAspect(primary.width, primary.height),
          seed: null,
          source_image_id: primary.id,
          reference_image_ids: formRefs.map((r) => r.id),
        });
        message.success("改图任务已加入队列");
      } else {
        await api.createJob({
          job_type: "txt2img",
          model_key: values.model_key,
          prompt: values.prompt,
          count: values.count,
          aspect: values.aspect,
          seed: values.seed ?? null,
        });
        message.success("文生图任务已加入队列");
      }
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "提交失败");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    setJobActionId(jobId);
    try {
      await api.cancelJob(jobId);
      message.success("已取消任务");
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "取消失败");
    } finally {
      setJobActionId(null);
    }
  };

  const handleRetryJob = async (jobId: string) => {
    if (notifyPrefsRef.current.enabled) {
      requestBrowserNotificationPermission();
    }
    setJobActionId(jobId);
    try {
      await api.retryJob(jobId);
      message.success("已按原参数重新入队");
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "重试失败");
    } finally {
      setJobActionId(null);
    }
  };

  const handleMoveJobToTop = async (jobId: string) => {
    setJobActionId(jobId);
    try {
      await api.moveJobToTop(jobId);
      message.success("已置顶，将优先执行");
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "置顶失败");
    } finally {
      setJobActionId(null);
    }
  };

  const handleDiscardJob = async (jobId: string) => {
    setJobActionId(jobId);
    try {
      await api.discardJob(jobId);
      message.info("已标记不要了，完成后将自动丢弃结果");
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "操作失败");
    } finally {
      setJobActionId(null);
    }
  };

  const handleDismissJob = async (jobId: string) => {
    setJobActionId(jobId);
    try {
      await api.dismissJob(jobId);
      if (viewingJobId === jobId) setViewingJobId(null);
      message.success("已从画廊移除失败卡片");
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "移除失败");
    } finally {
      setJobActionId(null);
    }
  };

  const handleClearQueue = async () => {
    setClearingQueue(true);
    try {
      const res = await api.clearQueue();
      message.success(`已清空 ${res.cancelled} 个排队任务`);
      await loadStatusAndJobs(false, true);
    } catch (err) {
      showApiError(err, "清空排队失败");
    } finally {
      setClearingQueue(false);
    }
  };

  const handleCopyJobToWorkbench = async (job: JobItem) => {
    const refIds =
      job.reference_image_ids && job.reference_image_ids.length > 0
        ? job.reference_image_ids
        : job.source_image_id
          ? [job.source_image_id]
          : [];
    let restoredRefs: ImageItem[] = [];
    let failedRefCount = 0;
    if (refIds.length > 0) {
      const details = await Promise.all(
        refIds.slice(0, maxRefImages).map((rid) =>
          api
            .imageDetail(rid)
            .then((d) => d.image)
            .catch(() => {
              failedRefCount += 1;
              return null;
            })
        )
      );
      restoredRefs = details.filter((im): im is ImageItem => Boolean(im));
    }
    setFormRefs(restoredRefs);
    if (restoredRefs.length > 0) {
      ensureEditModelForRefs(restoredRefs.length);
    } else {
      setSdxlAutoSwitched(false);
      prevTxt2ImgModelRef.current = null;
    }
    form.setFieldsValue({
      model_key: restoredRefs.length > 0 ? editModelPreset?.key || job.model_key : job.model_key,
      prompt: job.prompt,
      aspect: dimsToAspect(job.width, job.height),
      seed: job.job_type === "txt2img" ? job.seed : null,
      count: Math.max(1, Math.min(8, job.count || 1)),
    });
    setViewingJobId(null);
    if (failedRefCount > 0) {
      message.warning(`已复制到左侧工作台，但有 ${failedRefCount} 张参考图已删除或加载失败`);
    } else {
      message.info("已复制到左侧创作工作台");
    }
    focusStudioForm();
  };

  const handleStartInstance = async () => {
    setInstanceBusy(true);
    try {
      const inst = await api.startInstance();
      setInstance(inst);
      message.info("正在启动 Colab GPU 实例");
    } catch (err) {
      showApiError(err, "启动失败");
    } finally {
      setInstanceBusy(false);
    }
  };

  const handleStopInstance = async () => {
    setInstanceBusy(true);
    try {
      const inst = await api.stopInstance();
      setInstance(inst);
      message.success("已停止 Colab 实例");
    } catch (err) {
      showApiError(err, "停止失败");
    } finally {
      setInstanceBusy(false);
    }
  };

  const handleDeleteImage = async (id: string) => {
    try {
      await api.deleteImage(id);
      message.success("已删除");
      if (selectedImageId === id) {
        updateParams({ image: null });
      }
      setFormRefs((prev) => {
        const next = prev.filter((r) => r.id !== id);
        if (next.length !== prev.length) ensureEditModelForRefs(next.length);
        return next;
      });
      await loadImages(true);
    } catch (err) {
      showApiError(err, "删除失败");
    }
  };

  const focusStudioForm = () => {
    formCardRef.current?.scrollIntoView({ behavior: "smooth", block: "start" });
    window.setTimeout(() => {
      promptInputRef.current?.focus();
    }, 180);
  };

  // 画廊「继续改」：将该图放进图1、其余参考图清空、聚焦提示词并滚动到表单
  const handleContinueEdit = (img: ImageItem) => {
    setFormRefs([img]);
    ensureEditModelForRefs(1);
    form.setFieldsValue({ prompt: "" });
    updateParams({ image: null });
    message.info(`已将 #${shortId(img.id)} 设为图1（主图），请输入改图指令`);
    focusStudioForm();
  };

  // 画廊「加为参考图」：放入下一个空槽
  const handleAddAsRef = (img: ImageItem) => {
    if (formRefs.length >= maxRefImages) {
      message.warning(`参考图已满（最多 ${maxRefImages} 张）`);
      return;
    }
    if (formRefs.some((r) => r.id === img.id)) {
      message.info("该图已在参考图列表中");
      return;
    }
    const nextIdx = formRefs.length + 1;
    appendRefImage(img);
    message.success(`已加入图${nextIdx}`);
  };

  // 画廊「复制到工作台」：回填原提示词、模型、画幅、张数、种子与原参考图
  const handleCopyToWorkbench = async (img: ImageItem) => {
    let restoredRefs: ImageItem[] = [];
    let refLoadErr: unknown = null;
    if (img.reference_image_ids && img.reference_image_ids.length > 0) {
      try {
        const detail = await api.imageDetail(img.id);
        restoredRefs = detail.references.filter((n): n is ImageItem => !isDeletedNode(n));
      } catch (err) {
        restoredRefs = [];
        refLoadErr = err;
      }
    }
    setFormRefs(restoredRefs.slice(0, maxRefImages));
    if (restoredRefs.length > 0) {
      ensureEditModelForRefs(restoredRefs.length);
    } else {
      setSdxlAutoSwitched(false);
      prevTxt2ImgModelRef.current = null;
    }
    form.setFieldsValue({
      model_key: restoredRefs.length > 0 ? (editModelPreset?.key || img.model_key) : img.model_key,
      prompt: img.edit_instruction || img.prompt,
      aspect: dimsToAspect(img.width, img.height),
      seed: img.source === "txt2img" ? img.seed : null,
      count: 1,
    });
    updateParams({ image: null });
    if (refLoadErr) {
      message.warning(`已复制到左侧工作台，但参考图加载失败：${getErrorMessage(refLoadErr, "请稍后重试")}`);
    } else {
      message.info("已复制到左侧创作工作台");
    }
    focusStudioForm();
  };

  // 点击卡片右下角「参考图 N」角标打开参考图预览弹窗
  const handleOpenRefModal = async (img: ImageItem) => {
    setRefModalOpen(true);
    setRefModalLoading(true);
    setRefModalItems([]);
    try {
      const detail = await api.imageDetail(img.id);
      setRefModalItems(detail.references);
    } catch (err) {
      showApiError(err, "加载参考图失败");
    } finally {
      setRefModalLoading(false);
    }
  };

  const stateMeta = instance ? STATE_META[instance.state] : STATE_META.stopped;

  const queuedJobs = useMemo(
    () =>
      jobs
        .filter((j) => j.status === "queued")
        .sort((a, b) => (a.queue_position ?? 9999) - (b.queue_position ?? 9999)),
    [jobs]
  );

  const viewingJob = useMemo(
    () => (viewingJobId ? jobs.find((j) => j.id === viewingJobId) ?? null : null),
    [jobs, viewingJobId]
  );

  const galleryPlaceholders = useMemo(() => {
    if (page !== 1) return [];
    const list: Array<{ key: string; job: JobItem; slotIndex: number }> = [];
    const running = jobs.filter((j) => j.status === "running");
    const queued = queuedJobs;
    const failed = jobs.filter((j) => j.status === "failed" && !j.dismissed);

    for (const job of running) {
      if (filterModel && job.model_key !== filterModel) continue;
      const doneCount = images.filter((im) => im.job_id === job.id).length;
      const remaining = Math.max(0, job.count - doneCount);
      for (let idx = 0; idx < remaining; idx++) {
        list.push({ key: `${job.id}-run-${idx}`, job, slotIndex: doneCount + idx + 1 });
      }
    }
    for (const job of queued) {
      if (filterModel && job.model_key !== filterModel) continue;
      list.push({ key: `${job.id}-q`, job, slotIndex: 1 });
    }
    for (const job of failed) {
      if (filterModel && job.model_key !== filterModel) continue;
      list.push({ key: `${job.id}-fail`, job, slotIndex: 1 });
    }
    return list;
  }, [jobs, queuedJobs, filterModel, images, page]);

  const computeElapsedSec = (job: JobItem): number | undefined => {
    if (job.status !== "queued" && job.status !== "running") return job.progress?.elapsed_sec ?? undefined;
    const createdMs = Date.parse(job.created_at);
    if (!Number.isNaN(createdMs)) {
      return Math.max(0, (nowTick - createdMs) / 1000);
    }
    return job.progress?.elapsed_sec ?? undefined;
  };

  // 基于服务端 ETA 与计算时刻在前端按秒本地递减，不为倒计时发网络请求
  const computeRemainingSec = (job: JobItem): number | null => {
    const prog = job.progress;
    if (!prog || prog.estimated_remaining_sec == null) return null;
    if (job.status !== "queued" && job.status !== "running") return prog.estimated_remaining_sec;
    if (prog.eta_computed_at != null) {
      const delta = Math.max(0, nowTick / 1000 - prog.eta_computed_at);
      return Math.max(0, prog.estimated_remaining_sec - delta);
    }
    return prog.estimated_remaining_sec;
  };

  const grabberInfo = instance?.grabber;
  const grabberAlerting = grabberInfo?.state === "captcha" || grabberInfo?.state === "blocked";

  const instancePopoverContent = (
    <div style={{ width: 320 }}>
      {grabberAlerting && (
        <Alert
          type="error"
          showIcon
          message={grabberInfo?.state === "captcha" ? "扩展抢卡遇到验证码，已暂停" : "扩展抢卡受阻"}
          description={grabberInfo?.detail || "请前往 Colab 浏览器窗口处理。"}
          style={{ marginBottom: 10, fontSize: 12 }}
        />
      )}
      <Descriptions size="small" column={2} style={{ marginBottom: 10 }}>
        <Descriptions.Item label="状态">
          <Tag color={stateMeta.color}>{stateMeta.label}</Tag>
        </Descriptions.Item>
        <Descriptions.Item label="GPU">{instance?.gpu || "-"}</Descriptions.Item>
        <Descriptions.Item label="算力余额">
          {instance?.balance != null ? `${instance.balance.toFixed(2)} CU` : "-"}
        </Descriptions.Item>
        <Descriptions.Item label="当前费率">
          {instance?.usage_rate != null ? `${instance.usage_rate.toFixed(2)} /hr` : "-"}
        </Descriptions.Item>
        <Descriptions.Item label="排队任务">{instance?.queued_jobs ?? 0}</Descriptions.Item>
        <Descriptions.Item label="空闲倒计时">
          {instance?.state === "idle"
            ? formatDuration(instance.idle_remaining_seconds)
            : `${instance?.idle_timeout_minutes ?? 30} 分钟自动关`}
        </Descriptions.Item>
        {grabberInfo?.enabled && (
          <Descriptions.Item label="抢卡扩展" span={2}>
            <Space size={4} wrap>
              <Tag color={grabberInfo.online ? "success" : "default"} style={{ margin: 0 }}>
                {grabberInfo.online ? "在线" : "离线"}
              </Tag>
              {grabberInfo.account && (
                <Typography.Text type="secondary" style={{ fontSize: 11 }}>
                  {grabberInfo.account}
                </Typography.Text>
              )}
              {grabberInfo.state && (
                <Tag color={grabberAlerting ? "error" : "processing"} style={{ margin: 0 }}>
                  {grabberInfo.state}
                  {grabberInfo.attempt ? ` #${grabberInfo.attempt}` : ""}
                </Tag>
              )}
            </Space>
            {grabberInfo.detail && (
              <div style={{ fontSize: 11, color: "var(--text-secondary)", marginTop: 2 }}>
                {grabberInfo.detail}
              </div>
            )}
          </Descriptions.Item>
        )}
      </Descriptions>

      {instance?.last_error && (
        <Alert
          type="error"
          showIcon
          message={instance.last_error}
          style={{ marginBottom: 10, fontSize: 12 }}
        />
      )}

      <Space wrap>
        <Button
          size="small"
          type="primary"
          icon={<PlayCircleOutlined />}
          loading={instanceBusy || instance?.state === "starting"}
          disabled={instance?.state === "idle" || instance?.state === "busy"}
          onClick={handleStartInstance}
        >
          启动实例
        </Button>
        {currentUser.role === "admin" && (
          <Popconfirm
            title="确认停止 Colab 实例？"
            description="停止后不再消耗算力单位，下次提交任务时会自动重开。"
            onConfirm={handleStopInstance}
            disabled={instance?.state === "stopped" || instance?.state === "busy"}
          >
            <Button
              size="small"
              danger
              icon={<PoweroffOutlined />}
              loading={instanceBusy || instance?.state === "stopping"}
              disabled={instance?.state === "stopped" || instance?.state === "busy"}
            >
              停止实例
            </Button>
          </Popconfirm>
        )}
        <Button size="small" icon={<ReloadOutlined />} onClick={() => void loadStatusAndJobs(true)}>
          刷新
        </Button>
      </Space>
    </div>
  );

  const isSdxlTxt2Img = !isEditMode && activePreset?.family !== "qwen21";
  const promptLabel = isEditMode
    ? "改图指令"
    : isSdxlTxt2Img
      ? "提示词（英文）"
      : "提示词（中/英文均可）";
  const promptPlaceholder = isEditMode
    ? formRefs.length >= 2
      ? "例如：把图2的衣服换到图1的人身上，保持图1的人物五官和背景不变"
      : "例如：把背景换成海边日落 / 把裙子换成红色 / 让她微笑"
    : isSdxlTxt2Img
      ? "photo of a 30 year old woman on a beach at sunset, 35mm, film grain"
      : "例如：一只戴着墨镜的橘猫坐在海边咖啡馆，桌面放着写有 HELLO 的拿铁";

  return (
    <div style={{ minHeight: "100vh" }}>
      <header className="app-header">
        <div className="app-brand">
          <ThunderboltOutlined style={{ color: "var(--accent)" }} />
          <span>Colab Studio</span>
          <Popover
            trigger="click"
            placement="bottomLeft"
            title="Colab GPU 实例"
            content={instancePopoverContent}
          >
            <button
              type="button"
              className="instance-pill"
              title="点击管理 Colab 实例"
              style={grabberAlerting ? { borderColor: "#ff4d4f", color: "#ff4d4f" } : undefined}
            >
              <Badge status={grabberAlerting ? "error" : stateMeta.badge} />
              <span>{buildInstancePillText(instance)}</span>
            </button>
          </Popover>
          {(sseStatus === "reconnecting" || sseStatus === "fallback") && (
            <Tag color="warning" style={{ margin: 0 }}>
              连接中断，正在重连
            </Tag>
          )}
        </div>

        <Space size="middle" wrap>
          <HeaderPrefControls
            preferences={preferences}
            onUpdatePreferences={onUpdatePreferences}
          />
          <Tooltip title={darkMode ? "切换浅色模式" : "切换深色模式"}>
            <Button type="text" icon={<BulbOutlined />} onClick={onToggleTheme} />
          </Tooltip>
          {currentUser.role === "admin" && (
            <Button
              type="text"
              icon={<DashboardOutlined />}
              onClick={() => navigate("/admin")}
            >
              管理
            </Button>
          )}
          <Space size={6}>
            <UserOutlined style={{ color: "var(--text-secondary)" }} />
            <Typography.Text style={{ fontSize: 13 }}>{currentUser.username}</Typography.Text>
            <Tag
              color={currentUser.role === "admin" ? "volcano" : "default"}
              style={{ margin: 0, fontSize: 11 }}
            >
              {currentUser.role === "admin" ? "管理员" : "用户"}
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

      <main className="workbench-grid">
        {/* 左侧：统一「创作」表单（文生图 + 参考图改图）+ 近期任务 */}
        <Space direction="vertical" size="middle" style={{ width: "100%" }}>
          <div
            ref={formCardRef}
            onDragOver={(e) => {
              e.preventDefault();
              if (dragIndex === null) setIsDraggingOverForm(true);
            }}
            onDragLeave={(e) => {
              if (e.currentTarget === e.target) setIsDraggingOverForm(false);
            }}
            onDrop={(e) => {
              e.preventDefault();
              setIsDraggingOverForm(false);
              if (dragIndex !== null) return;
              if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
                void handleUploadFilesToRefs(e.dataTransfer.files);
              }
            }}
          >
            <Card
              size="small"
              title={
                <Space size={8}>
                  <span>创作</span>
                  <Tag color={isEditMode ? "purple" : "blue"} style={{ margin: 0 }}>
                    {isEditMode ? "改图模式" : "文生图"}
                  </Tag>
                </Space>
              }
              className={`studio-form-card ${isDraggingOverForm ? "studio-form-dragging" : ""}`}
            >
              <Form
                form={form}
                layout="vertical"
                initialValues={{
                  count: 1,
                  aspect: "portrait",
                  seed: null,
                }}
                onFinish={handleSubmitForm}
              >
                {/* 1. 模型 */}
                <Form.Item
                  label="模型"
                  name="model_key"
                  rules={[{ required: true, message: "请选择模型" }]}
                  style={{ marginBottom: 10 }}
                >
                  <Select
                    options={models.map((m) => {
                      const canEdit = m.supports_edit || m.family === "qwen21";
                      const disabled = isEditMode && !canEdit;
                      return {
                        value: m.key,
                        disabled,
                        label: disabled
                          ? `${m.name} (不支持参考图)`
                          : `${m.name} (${m.family.toUpperCase()})`,
                      };
                    })}
                    onChange={() => setSdxlAutoSwitched(false)}
                  />
                </Form.Item>

                {sdxlAutoSwitched && (
                  <Alert
                    type="info"
                    showIcon
                    message="SDXL 不支持参考图，已切换到 Qwen"
                    style={{ marginBottom: 10, padding: "4px 10px", fontSize: 12 }}
                  />
                )}

                {activePreset && (
                  <div
                    style={{
                      marginBottom: 12,
                      padding: "6px 10px",
                      borderRadius: 6,
                      background: "var(--bg-elevated)",
                      fontSize: 12,
                      color: "var(--text-secondary)",
                    }}
                  >
                    <div>
                      {isEditMode
                        ? `改图模式 · 输出比例跟随图1 · 固定 ${activePreset.steps} 步 Turbo`
                        : activePreset.family === "qwen21"
                          ? `固定预设：${activePreset.steps}步 · Turbo LoRA · 分辨率档位`
                          : `固定预设：${activePreset.sampler} · ${activePreset.steps}步 · CFG ${activePreset.cfg}${
                              activePreset.clip_skip > 1 ? ` · Clip skip ${activePreset.clip_skip}` : ""
                            }`}
                    </div>
                    {!isEditMode && activePreset.prompt_prefix && (
                      <div style={{ marginTop: 2 }}>自动前置：{activePreset.prompt_prefix}</div>
                    )}
                  </div>
                )}

                {/* 2. 参考图（可选，最多 3 张） */}
                <div style={{ marginBottom: 12 }}>
                  <div
                    style={{
                      display: "flex",
                      justifyContent: "space-between",
                      alignItems: "center",
                      marginBottom: 6,
                    }}
                  >
                    <Typography.Text style={{ fontSize: 13 }}>
                      参考图（可选，{formRefs.length}/{maxRefImages}）
                    </Typography.Text>
                    <Space size={6}>
                      {formRefs.length > 0 && (
                        <Button
                          size="small"
                          type="link"
                          style={{ padding: 0, height: "auto", fontSize: 12 }}
                          onClick={() => {
                            setFormRefs([]);
                            ensureEditModelForRefs(0);
                          }}
                        >
                          清空
                        </Button>
                      )}
                    </Space>
                  </div>

                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
                    multiple
                    style={{ display: "none" }}
                    onChange={(e) => {
                      if (e.target.files && e.target.files.length > 0) {
                        void handleUploadFilesToRefs(e.target.files);
                      }
                      e.target.value = "";
                    }}
                  />

                  {formRefs.length === 0 ? (
                    <button
                      type="button"
                      className="ref-add-bar"
                      disabled={refUploading}
                      onClick={() => fileInputRef.current?.click()}
                    >
                      {refUploading ? <Spin size="small" /> : <PlusOutlined />}
                      <span>添加参考图（点击/拖入/Ctrl+V，加入后切换为改图）</span>
                    </button>
                  ) : (
                    <>
                      <div className="ref-slot-grid">
                        {formRefs.map((item, idx) => (
                          <Tooltip
                            key={item.id}
                            placement="right"
                            title={
                              <img
                                src={`/api/images/${item.id}/thumb`}
                                alt={`图${idx + 1}预览`}
                                style={{ maxWidth: 220, maxHeight: 280, borderRadius: 6, display: "block" }}
                              />
                            }
                          >
                            <div
                              className="ref-slot-card"
                              draggable
                              onDragStart={() => setDragIndex(idx)}
                              onDragOver={(e) => e.preventDefault()}
                              onDrop={(e) => {
                                e.preventDefault();
                                e.stopPropagation();
                                if (dragIndex === null || dragIndex === idx) return;
                                setFormRefs((prev) => {
                                  const next = [...prev];
                                  const [moved] = next.splice(dragIndex, 1);
                                  next.splice(idx, 0, moved);
                                  return next;
                                });
                                setDragIndex(null);
                              }}
                              onDragEnd={() => setDragIndex(null)}
                              onClick={() => setZoomImage(item)}
                            >
                              <img src={`/api/images/${item.id}/thumb`} alt={`图${idx + 1}`} />
                              <span className="ref-slot-tag">
                                {idx === 0 ? "图1（主图）" : `图${idx + 1}`}
                              </span>
                              <Button
                                size="small"
                                shape="circle"
                                danger
                                className="ref-slot-remove"
                                icon={<CloseOutlined />}
                                onClick={(e) => {
                                  e.stopPropagation();
                                  removeRefImage(item.id);
                                }}
                              />
                            </div>
                          </Tooltip>
                        ))}

                        {formRefs.length < maxRefImages && (
                          <button
                            type="button"
                            className="ref-slot-empty"
                            disabled={refUploading}
                            onClick={() => fileInputRef.current?.click()}
                          >
                            {refUploading ? <Spin size="small" /> : <PlusOutlined style={{ fontSize: 18 }} />}
                            <span>图{formRefs.length + 1}</span>
                          </button>
                        )}
                      </div>
                      <Typography.Text
                        type="secondary"
                        style={{ fontSize: 11, display: "block", marginTop: 6 }}
                      >
                        可继续点击/拖入/Ctrl+V 添加或拖动调序；上传原图仅作附件不混入画廊（单张 ≤{uploadMaxMb}MB）
                      </Typography.Text>
                    </>
                  )}
                </div>

                {/* 3. 提示词 / 改图指令 */}
                <Form.Item
                  label={promptLabel}
                  name="prompt"
                  rules={[{ required: true, message: isEditMode ? "请输入改图指令" : "请输入提示词" }]}
                >
                  <Input.TextArea ref={promptInputRef} rows={4} placeholder={promptPlaceholder} />
                </Form.Item>

                {/* 4. 画幅/张数/种子（仅文生图模式显示） */}
                {!isEditMode && (
                  <>
                    <Form.Item label="画幅" name="aspect">
                      <Segmented
                        block
                        options={[
                          { label: "竖 832×1216", value: "portrait" },
                          { label: "方 1024×1024", value: "square" },
                          { label: "横 1216×832", value: "landscape" },
                        ]}
                      />
                    </Form.Item>

                    <Space style={{ width: "100%" }} size="middle">
                      <Form.Item label="张数" name="count" style={{ flex: 1 }}>
                        <InputNumber min={1} max={8} style={{ width: "100%" }} />
                      </Form.Item>
                      <Form.Item label="种子（留空随机）" name="seed" style={{ flex: 1.5 }}>
                        <InputNumber
                          min={0}
                          max={2147483647}
                          placeholder="随机"
                          style={{ width: "100%" }}
                        />
                      </Form.Item>
                    </Space>
                  </>
                )}

                {/* 5. 生成 */}
                <Button
                  type="primary"
                  htmlType="submit"
                  icon={<SendOutlined />}
                  block
                  size="large"
                  loading={submitting}
                >
                  {isEditMode ? "生成改图" : "生成图片"}
                </Button>
              </Form>
            </Card>
          </div>

          <Card size="small" title="近期任务">
            <List
              size="small"
              dataSource={jobs.slice(0, 8)}
              locale={{ emptyText: "暂无任务" }}
              renderItem={(job) => {
                const tag = JOB_STATUS_TAG[job.status];
                return (
                  <List.Item>
                    <div style={{ width: "100%" }}>
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                        }}
                      >
                        <Typography.Text strong ellipsis style={{ maxWidth: 210 }}>
                          {job.job_type === "edit" && (
                            <Tag color="purple" style={{ marginInlineEnd: 4 }}>
                              改图
                            </Tag>
                          )}
                          {job.model_name} ×{job.count}
                        </Typography.Text>
                        <Tag color={tag.color} style={{ marginInlineEnd: 0 }}>
                          {tag.label}
                        </Tag>
                      </div>
                      <Typography.Paragraph
                        type="secondary"
                        ellipsis={{ rows: 1 }}
                        style={{ margin: "2px 0 0", fontSize: 12 }}
                      >
                        {job.job_type === "edit" && job.source_image_id
                          ? `由 #${shortId(job.source_image_id)} 改图：${job.prompt}`
                          : job.prompt}
                      </Typography.Paragraph>
                      <JobStageProgress
                        job={job}
                        elapsedTickSec={computeElapsedSec(job)}
                        remainingTickSec={computeRemainingSec(job)}
                        onCancel={handleCancelJob}
                        onRetry={handleRetryJob}
                        actionLoading={jobActionId === job.id}
                      />
                    </div>
                  </List.Item>
                );
              }}
            />
          </Card>
        </Space>

        {/* 右侧：画廊（默认隐藏 upload 附件，悬停图标工具栏） */}
        <Card
          size="small"
          title={`画廊（${totalImages} 张）`}
          extra={
            <Space wrap>
              {queuedJobs.length > 0 && (
                <Popconfirm
                  title={`确认清空全部 ${queuedJobs.length} 个排队任务？`}
                  description="仅取消尚未开始执行的排队任务，不影响正在出图的任务。"
                  onConfirm={() => void handleClearQueue()}
                >
                  <Button size="small" danger loading={clearingQueue}>
                    清空排队（{queuedJobs.length}）
                  </Button>
                </Popconfirm>
              )}
              <Select
                size="small"
                allowClear
                placeholder="全部模型"
                style={{ width: 170 }}
                value={filterModel || undefined}
                onChange={(val) => updateParams({ model: val || null, page: null })}
                options={models.map((m) => ({ value: m.key, label: m.name }))}
              />
              <Button size="small" icon={<ReloadOutlined />} onClick={() => void loadImages()} />
            </Space>
          }
        >
          {images.length === 0 && galleryPlaceholders.length === 0 ? (
            <Empty description="暂无生成图片，请在左侧创作表单提交任务" style={{ padding: 48 }} />
          ) : (
            <>
              <div className="gallery-grid">
                {galleryPlaceholders.map(({ key, job, slotIndex }) => {
                  const refIds =
                    job.reference_image_ids && job.reference_image_ids.length > 0
                      ? job.reference_image_ids
                      : job.source_image_id
                        ? [job.source_image_id]
                        : [];
                  const isEdit = job.job_type === "edit" && refIds.length > 0;
                  const prog = job.progress;
                  const isQueued = job.status === "queued";
                  const isFailed = job.status === "failed";
                  const isWaitingGpu = job.status === "running" && prog?.stage === "gpu";
                  const isRunningWork = job.status === "running" && prog?.stage !== "gpu";
                  const etaSec = computeRemainingSec(job);
                  const etaText =
                    etaSec != null && etaSec > 0
                      ? etaSec >= 60
                        ? `约 ${Math.max(1, Math.round(etaSec / 60))} 分钟`
                        : `约 ${Math.max(1, Math.round(etaSec))} 秒`
                      : null;
                  const etaDisplay = etaText ? `预计 ${etaText}` : prog?.eta_note || "时间不确定";

                  return (
                    <div
                      key={key}
                      className={`placeholder-card ${isEdit ? "placeholder-card-edit" : ""} ${
                        isQueued ? "placeholder-card-queued" : ""
                      } ${isFailed ? "placeholder-card-failed" : ""}`}
                    >
                      {isEdit && refIds[0] && (
                        <img
                          className="placeholder-card-bg"
                          src={`/api/images/${refIds[0]}/thumb`}
                          alt="参考主图"
                        />
                      )}

                      {/* 悬停圆形图标操作栏（沿用已完成卡片样式） */}
                      <div className="card-hover-toolbar" onClick={(e) => e.stopPropagation()}>
                        {isQueued && (
                          <>
                            <Tooltip title="置顶优先执行">
                              <button
                                type="button"
                                className="card-icon-btn"
                                disabled={jobActionId === job.id || job.queue_position === 1}
                                onClick={() => void handleMoveJobToTop(job.id)}
                              >
                                <VerticalAlignTopOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="复制到工作台">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => void handleCopyJobToWorkbench(job)}
                              >
                                <CopyOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="查看参数">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => setViewingJobId(job.id)}
                              >
                                <InfoCircleOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="取消排队">
                              <button
                                type="button"
                                className="card-icon-btn card-icon-btn-danger"
                                disabled={jobActionId === job.id}
                                onClick={() => void handleCancelJob(job.id)}
                              >
                                <CloseOutlined />
                              </button>
                            </Tooltip>
                          </>
                        )}

                        {isWaitingGpu && (
                          <>
                            <Tooltip title="查看实时进度与参数">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => setViewingJobId(job.id)}
                              >
                                <InfoCircleOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="取消任务">
                              <button
                                type="button"
                                className="card-icon-btn card-icon-btn-danger"
                                disabled={jobActionId === job.id}
                                onClick={() => void handleCancelJob(job.id)}
                              >
                                <CloseOutlined />
                              </button>
                            </Tooltip>
                          </>
                        )}

                        {isRunningWork && (
                          <>
                            <Tooltip title="复制到工作台">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => void handleCopyJobToWorkbench(job)}
                              >
                                <CopyOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="查看实时进度与参数">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => setViewingJobId(job.id)}
                              >
                                <InfoCircleOutlined />
                              </button>
                            </Tooltip>
                            <Popconfirm
                              title="不要这张结果？"
                              description="任务完成后将直接丢弃图片，不进入画廊。"
                              disabled={Boolean(job.discarded)}
                              onConfirm={() => void handleDiscardJob(job.id)}
                            >
                              <Tooltip title={job.discarded ? "已标记不要了" : "不要了（丢弃结果）"}>
                                <button
                                  type="button"
                                  className="card-icon-btn card-icon-btn-danger"
                                  disabled={Boolean(job.discarded) || jobActionId === job.id}
                                >
                                  <StopOutlined />
                                </button>
                              </Tooltip>
                            </Popconfirm>
                          </>
                        )}

                        {isFailed && (
                          <>
                            <Tooltip title="按原参数重试">
                              <button
                                type="button"
                                className="card-icon-btn"
                                disabled={jobActionId === job.id}
                                onClick={() => void handleRetryJob(job.id)}
                              >
                                <RedoOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="复制到工作台">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => void handleCopyJobToWorkbench(job)}
                              >
                                <CopyOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="查看参数与错误日志">
                              <button
                                type="button"
                                className="card-icon-btn"
                                onClick={() => setViewingJobId(job.id)}
                              >
                                <InfoCircleOutlined />
                              </button>
                            </Tooltip>
                            <Tooltip title="从画廊移除（保留任务记录）">
                              <button
                                type="button"
                                className="card-icon-btn card-icon-btn-danger"
                                disabled={jobActionId === job.id}
                                onClick={() => void handleDismissJob(job.id)}
                              >
                                <CloseOutlined />
                              </button>
                            </Tooltip>
                          </>
                        )}
                      </div>

                      <div className="placeholder-card-body">
                        {/* 多图改图显示全部参考图小缩略图 */}
                        {refIds.length > 1 && (
                          <div className="placeholder-ref-strip">
                            {refIds.map((rid, idx) => (
                              <div key={`${rid}-${idx}`} className="placeholder-ref-thumb">
                                <img src={`/api/images/${rid}/thumb`} alt={`图${idx + 1}`} />
                                <span className="placeholder-ref-badge">图{idx + 1}</span>
                              </div>
                            ))}
                          </div>
                        )}

                        {isQueued ? (
                          <>
                            <ClockCircleOutlined
                              style={{
                                fontSize: 18,
                                color: isEdit ? "#f4f6fa" : "var(--text-secondary)",
                              }}
                            />
                            <Tag color="default" style={{ margin: 0 }}>
                              排队第 {job.queue_position ?? "-"} 位 · {etaDisplay}
                            </Tag>
                            {typeof job.ahead_total === "number" && job.ahead_total > 0 && (
                              <Typography.Text
                                style={{
                                  fontSize: 11,
                                  color: isEdit ? "rgba(244,246,250,0.85)" : "var(--text-secondary)",
                                  textAlign: "center",
                                }}
                              >
                                前面还有 {job.ahead_total} 个任务
                                {typeof job.ahead_other_users === "number" && job.ahead_other_users > 0
                                  ? `（其中 ${job.ahead_other_users} 个来自其他用户）`
                                  : ""}
                              </Typography.Text>
                            )}
                            <Typography.Text
                              style={{
                                fontSize: 12,
                                color: isEdit ? "#f4f6fa" : "var(--text-primary)",
                                maxWidth: "100%",
                              }}
                              ellipsis
                            >
                              {job.prompt}
                            </Typography.Text>
                            <Typography.Text
                              style={{
                                fontSize: 11,
                                color: isEdit ? "rgba(244,246,250,0.8)" : "var(--text-secondary)",
                              }}
                            >
                              {job.model_name}
                              {job.count > 1 ? ` ×${job.count}` : ""}
                            </Typography.Text>
                          </>
                        ) : isFailed ? (
                          <>
                            <Tag color="error" style={{ margin: 0 }}>
                              失败 · {stageLabel(job.failed_stage ?? undefined)}
                            </Tag>
                            <div className="placeholder-fail-reason">
                              {job.error || "执行失败，请点击查看日志"}
                            </div>
                            <Typography.Text
                              style={{
                                fontSize: 11,
                                color: isEdit ? "rgba(244,246,250,0.78)" : "var(--text-secondary)",
                                maxWidth: "100%",
                              }}
                              ellipsis
                            >
                              {job.prompt}
                            </Typography.Text>
                          </>
                        ) : (
                          <>
                            <Spin size="small" />
                            <Tag
                              color={
                                job.discarded
                                  ? "warning"
                                  : isWaitingGpu
                                    ? "gold"
                                    : isEdit
                                      ? "purple"
                                      : "processing"
                              }
                              style={{ margin: 0 }}
                            >
                              {job.discarded
                                ? "已丢弃 · 等待结束"
                                : isWaitingGpu
                                  ? "等待 GPU"
                                  : isEdit
                                    ? `改图中 · ${stageLabel(prog?.stage)}`
                                    : stageLabel(prog?.stage)}
                              {job.count > 1 ? ` ${slotIndex}/${job.count}` : ""}
                            </Tag>
                            <Typography.Text
                              style={{
                                fontSize: 12,
                                color: isEdit ? "#f4f6fa" : "var(--text-primary)",
                                maxWidth: "100%",
                              }}
                              ellipsis
                            >
                              {prog?.detail || job.model_name}
                            </Typography.Text>
                            {prog?.pct != null && (
                              <Progress
                                percent={prog.pct}
                                size="small"
                                showInfo={false}
                                style={{ width: "85%", margin: 0 }}
                              />
                            )}
                            <Typography.Text
                              style={{
                                fontSize: 11,
                                color: isEdit ? "rgba(244,246,250,0.82)" : "var(--text-secondary)",
                              }}
                            >
                              已用 {formatMmSs(computeElapsedSec(job))} · {etaDisplay}
                            </Typography.Text>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}

                {images.map((img) => {
                  const refCount = img.reference_image_ids?.length || (img.source_image_id ? 1 : 0);
                  const editNote =
                    img.source === "edit" && img.source_image_id
                      ? `由 #${shortId(img.source_image_id)} 改图：${img.edit_instruction || img.prompt}`
                      : "";
                  return (
                    <div key={img.id} className="gallery-card">
                      <div
                        className={`thumb-wrap ${blurThumbs ? "thumb-blurred" : ""}`}
                        onClick={() => updateParams({ image: img.id })}
                      >
                        <img
                          src={`/api/images/${img.id}/thumb`}
                          alt={img.edit_instruction || img.prompt || "生成图片"}
                          loading="lazy"
                        />

                        {/* 悬停图标工具栏 */}
                        <div
                          className="card-hover-toolbar"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <Tooltip title="下载原图">
                            <a
                              className="card-icon-btn"
                              href={`/api/images/${img.id}/file`}
                              download={`${img.model_key}_${shortId(img.id)}.png`}
                            >
                              <DownloadOutlined />
                            </a>
                          </Tooltip>
                          <Tooltip title="放大查看">
                            <button
                              type="button"
                              className="card-icon-btn"
                              onClick={() => setZoomImage(img)}
                            >
                              <ZoomInOutlined />
                            </button>
                          </Tooltip>
                          <Tooltip title="详情与历史链">
                            <button
                              type="button"
                              className="card-icon-btn"
                              onClick={() => updateParams({ image: img.id })}
                            >
                              <InfoCircleOutlined />
                            </button>
                          </Tooltip>
                          <Tooltip title="继续改（设为图1）">
                            <button
                              type="button"
                              className="card-icon-btn"
                              onClick={() => handleContinueEdit(img)}
                            >
                              <EditOutlined />
                            </button>
                          </Tooltip>
                          <Tooltip title="加为参考图">
                            <button
                              type="button"
                              className="card-icon-btn"
                              onClick={() => handleAddAsRef(img)}
                            >
                              <PlusCircleOutlined />
                            </button>
                          </Tooltip>
                          <Tooltip title="复制到工作台">
                            <button
                              type="button"
                              className="card-icon-btn"
                              onClick={() => void handleCopyToWorkbench(img)}
                            >
                              <CopyOutlined />
                            </button>
                          </Tooltip>
                          <Popconfirm
                            title="确认删除这张图片？"
                            onConfirm={() => void handleDeleteImage(img.id)}
                          >
                            <Tooltip title="删除">
                              <button
                                type="button"
                                className="card-icon-btn card-icon-btn-danger"
                              >
                                <DeleteOutlined />
                              </button>
                            </Tooltip>
                          </Popconfirm>
                        </div>

                        {/* 左下模型名 + 右下参考图角标 */}
                        <div className="card-bottom-bar">
                          <span className="card-model-pill">{img.model_name}</span>
                          {refCount > 0 && (
                            <button
                              type="button"
                              className="card-ref-pill"
                              title="查看用到的参考图"
                              onClick={(e) => {
                                e.stopPropagation();
                                void handleOpenRefModal(img);
                              }}
                            >
                              <PictureOutlined />
                              <span>参考图 {refCount}</span>
                            </button>
                          )}
                        </div>
                      </div>

                      {editNote && (
                        <Tooltip title={editNote}>
                          <div className="card-source-note">{editNote}</div>
                        </Tooltip>
                      )}
                    </div>
                  );
                })}
              </div>

              {totalImages > PAGE_SIZE && (
                <div style={{ marginTop: 20, display: "flex", justifyContent: "center" }}>
                  <Pagination
                    current={page}
                    pageSize={PAGE_SIZE}
                    total={totalImages}
                    showSizeChanger={false}
                    onChange={(p) => updateParams({ page: p > 1 ? String(p) : null })}
                  />
                </div>
              )}
            </>
          )}
        </Card>
      </main>

      {/* 未完成/失败任务参数与进度查看弹窗 */}
      <Modal
        open={Boolean(viewingJob)}
        onCancel={() => setViewingJobId(null)}
        footer={null}
        width={620}
        destroyOnClose
        title={
          viewingJob
            ? `任务参数 · #${shortId(viewingJob.id)}（${JOB_STATUS_TAG[viewingJob.status].label}）`
            : ""
        }
      >
        {viewingJob && (
          <Space direction="vertical" size="middle" style={{ width: "100%" }}>
            <Descriptions size="small" column={2} bordered>
              <Descriptions.Item label="类型">
                {viewingJob.job_type === "edit" ? "改图" : "文生图"}
              </Descriptions.Item>
              <Descriptions.Item label="模型">{viewingJob.model_name}</Descriptions.Item>
              <Descriptions.Item label="尺寸">
                {viewingJob.width} × {viewingJob.height}
              </Descriptions.Item>
              <Descriptions.Item label="张数 / 种子">
                {viewingJob.count} 张 · {viewingJob.seed ?? "随机"}
              </Descriptions.Item>
              <Descriptions.Item label="提示词 / 指令" span={2}>
                <Typography.Paragraph copyable style={{ marginBottom: 0 }}>
                  {viewingJob.prompt}
                </Typography.Paragraph>
              </Descriptions.Item>
            </Descriptions>

            {((viewingJob.reference_image_ids && viewingJob.reference_image_ids.length > 0) ||
              viewingJob.source_image_id) && (
              <div>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  参考图
                </Typography.Text>
                <div className="chain-strip" style={{ marginTop: 6 }}>
                  {(viewingJob.reference_image_ids?.length
                    ? viewingJob.reference_image_ids
                    : viewingJob.source_image_id
                      ? [viewingJob.source_image_id]
                      : []
                  ).map((rid, idx) => (
                    <div key={`${rid}-${idx}`} className="chain-item" style={{ cursor: "default" }}>
                      <img src={`/api/images/${rid}/thumb`} alt={`图${idx + 1}`} />
                      <div className="chain-item-caption">
                        图 {idx + 1} · #{shortId(rid)}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <JobStageProgress
              job={viewingJob}
              elapsedTickSec={computeElapsedSec(viewingJob)}
              onCancel={handleCancelJob}
              onRetry={handleRetryJob}
              actionLoading={jobActionId === viewingJob.id}
            />

            <Space wrap>
              <Button
                icon={<CopyOutlined />}
                onClick={() => void handleCopyJobToWorkbench(viewingJob)}
              >
                复制到工作台
              </Button>
              {viewingJob.status === "queued" && viewingJob.queue_position !== 1 && (
                <Button
                  icon={<VerticalAlignTopOutlined />}
                  loading={jobActionId === viewingJob.id}
                  onClick={() => void handleMoveJobToTop(viewingJob.id)}
                >
                  置顶
                </Button>
              )}
              {viewingJob.status === "running" &&
                viewingJob.progress?.stage !== "gpu" &&
                !viewingJob.discarded && (
                  <Popconfirm
                    title="不要这张结果？"
                    description="生成完成后将直接丢弃图片，不进入画廊。"
                    onConfirm={() => void handleDiscardJob(viewingJob.id)}
                  >
                    <Button danger icon={<StopOutlined />} loading={jobActionId === viewingJob.id}>
                      不要了
                    </Button>
                  </Popconfirm>
                )}
              {viewingJob.status === "failed" && !viewingJob.dismissed && (
                <Button
                  danger
                  icon={<CloseOutlined />}
                  loading={jobActionId === viewingJob.id}
                  onClick={() => void handleDismissJob(viewingJob.id)}
                >
                  从画廊移除
                </Button>
              )}
            </Space>
          </Space>
        )}
      </Modal>

      {/* 纯净放大预览弹窗 */}
      <Modal
        open={Boolean(zoomImage)}
        onCancel={() => setZoomImage(null)}
        footer={null}
        width={920}
        destroyOnClose
        title={zoomImage ? `${zoomImage.model_name} · #${shortId(zoomImage.id)}` : ""}
      >
        {zoomImage && (
          <img
            src={`/api/images/${zoomImage.id}/file`}
            alt={zoomImage.edit_instruction || zoomImage.prompt || "大图预览"}
            style={{ width: "100%", maxHeight: "78vh", objectFit: "contain", display: "block", borderRadius: 8 }}
          />
        )}
      </Modal>

      {/* 卡片「参考图 N」角标预览弹窗 */}
      <RefImagesModal
        open={refModalOpen}
        loading={refModalLoading}
        references={refModalItems}
        onClose={() => setRefModalOpen(false)}
        onPutBackToForm={(img) => {
          appendRefImage(img);
          setRefModalOpen(false);
          focusStudioForm();
        }}
      />

      {/* 详情弹窗（公共复用组件，含全部参考图与改图历史链） */}
      <ImageDetailModal
        open={Boolean(selectedImageId)}
        loading={detailLoading}
        image={selectedImage}
        detailData={detailData}
        blurThumbs={blurThumbs}
        onClose={() => updateParams({ image: null })}
        onSelectImage={(id) => updateParams({ image: id })}
        onContinueEdit={(img) => handleContinueEdit(img)}
        onAddAsRef={(img) => {
          handleAddAsRef(img);
          updateParams({ image: null });
        }}
        onCopyToWorkbench={(img) => void handleCopyToWorkbench(img)}
        onDelete={(id) => handleDeleteImage(id)}
      />
    </div>
  );
}

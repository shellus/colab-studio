import { useState } from "react";
import {
  ExportOutlined,
  RedoOutlined,
  StopOutlined,
} from "@ant-design/icons";
import { Alert, Button, Progress, Space, Tooltip, Typography } from "antd";
import { JobItem, JobStage } from "../api";

const STAGES: { key: JobStage; label: string }[] = [
  { key: "queued", label: "排队" },
  { key: "gpu", label: "获取GPU" },
  { key: "env", label: "准备环境" },
  { key: "load", label: "加载模型" },
  { key: "generate", label: "出图" },
  { key: "transfer", label: "回传" },
];

export function stageLabel(stage: JobStage | string | undefined): string {
  const found = STAGES.find((s) => s.key === stage);
  return found ? found.label : "处理中";
}

export function formatMmSs(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0) return "00:00";
  const total = Math.floor(sec);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

function formatSecShort(sec: number | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec < 0.5) return "";
  if (sec < 60) return `${Math.round(sec)}s`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return `${m}m${s}s`;
}

function formatEta(sec: number | null | undefined): string {
  if (sec == null || !Number.isFinite(sec) || sec < 1) return "";
  if (sec < 60) return `约 ${Math.round(sec)} 秒`;
  const m = Math.floor(sec / 60);
  const s = Math.round(sec % 60);
  return s > 0 ? `约 ${m} 分 ${s} 秒` : `约 ${m} 分钟`;
}

interface Props {
  job: JobItem;
  elapsedTickSec?: number;
  remainingTickSec?: number | null;
  onCancel?: (jobId: string) => void;
  onRetry?: (jobId: string) => void;
  actionLoading?: boolean;
}

export function JobStageProgress({
  job,
  elapsedTickSec,
  remainingTickSec,
  onCancel,
  onRetry,
  actionLoading,
}: Props) {
  const [logOpen, setLogOpen] = useState(false);
  const prog = job.progress;
  const isActive = job.status === "queued" || job.status === "running";
  const isDone = job.status === "done";
  const isFailed = job.status === "failed";
  const isCancelled = job.status === "cancelled";

  const curStage: JobStage =
    (isFailed && (job.failed_stage || prog?.failed_stage)) ||
    prog?.stage ||
    (isDone ? "transfer" : "queued");
  const curIdx = Math.max(
    0,
    STAGES.findIndex((s) => s.key === curStage)
  );
  const timings = prog?.stage_timings || job.stage_timings || {};
  const elapsed =
    elapsedTickSec != null
      ? elapsedTickSec
      : prog?.elapsed_sec != null
        ? prog.elapsed_sec
        : null;
  const effectiveEta =
    remainingTickSec !== undefined ? remainingTickSec : prog?.estimated_remaining_sec;
  const etaText = isActive ? formatEta(effectiveEta) : "";

  return (
    <div style={{ width: "100%", marginTop: 6 }}>
      {/* 6 段进度条 */}
      <div className="stage-stepper">
        {STAGES.map((st, idx) => {
          const isStepDone = isDone || idx < curIdx;
          const isStepError = isFailed && idx === curIdx;
          const isStepActive = isActive && idx === curIdx;
          const barCls = isStepError
            ? "stage-bar stage-bar-error"
            : isStepDone
              ? "stage-bar stage-bar-done"
              : isStepActive
                ? "stage-bar stage-bar-active"
                : "stage-bar";
          const labelCls = isStepError
            ? "stage-label stage-label-error"
            : isStepActive
              ? "stage-label stage-label-active"
              : "stage-label";
          const durText = isStepDone ? formatSecShort(timings[st.key]) : "";
          return (
            <div key={st.key} className="stage-step">
              <div className={barCls} />
              <span className={labelCls}>{st.label}</span>
              {durText && <span className="stage-time">{durText}</span>}
            </div>
          );
        })}
      </div>

      {/* 活动任务详情与进度百分比 */}
      {isActive && (
        <div style={{ marginTop: 6 }}>
          {prog?.detail && (
            <Typography.Text style={{ fontSize: 12, display: "block" }}>
              {prog.detail}
            </Typography.Text>
          )}
          {prog?.pct != null && (
            <Progress
              percent={prog.pct}
              size="small"
              status="active"
              style={{ marginTop: 2, marginBottom: 2 }}
            />
          )}

          {/* 等卡指引 */}
          {curStage === "gpu" && prog?.web_gpu_detected && (
            <Alert
              type="success"
              showIcon
              message={`检测到网页 ${prog.web_gpu_detected}，正在接管`}
              style={{ marginTop: 6, padding: "4px 10px", fontSize: 12 }}
            />
          )}
          {curStage === "gpu" && !prog?.web_gpu_detected && prog?.cli_gpu_unavailable && (
            <Alert
              type="warning"
              showIcon
              style={{ marginTop: 6, padding: "6px 10px", fontSize: 12 }}
              message="CLI 暂时申请不到大卡，可在 Colab 网页申请 H100，开好后自动接管"
              action={
                <Button
                  size="small"
                  type="link"
                  icon={<ExportOutlined />}
                  href="https://colab.research.google.com/"
                  target="_blank"
                  rel="noopener noreferrer"
                >
                  打开 Colab
                </Button>
              }
            />
          )}

          {/* 已用时间 + 预计剩余 + 取消按钮 */}
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginTop: 6,
              gap: 8,
            }}
          >
            <Typography.Text type="secondary" style={{ fontSize: 11 }}>
              已用 {formatMmSs(elapsed)}
              {etaText ? ` · 预计还要${etaText}` : ` · ${prog?.eta_note || "预计时间不确定"}`}
            </Typography.Text>

            {onCancel &&
              (prog?.can_cancel ? (
                <Button
                  size="small"
                  type="text"
                  danger
                  icon={<StopOutlined />}
                  loading={actionLoading}
                  onClick={() => onCancel(job.id)}
                >
                  取消
                </Button>
              ) : (
                <Tooltip title="已开始执行，无法安全取消；仅排队与等卡阶段支持取消">
                  <Button size="small" type="text" disabled icon={<StopOutlined />}>
                    取消
                  </Button>
                </Tooltip>
              ))}
          </div>
        </div>
      )}

      {/* 失败或已取消展示：人话原因 + 重试 + 折叠日志 */}
      {(isFailed || isCancelled) && (
        <div style={{ marginTop: 6 }}>
          {job.error && (
            <Typography.Text type={isFailed ? "danger" : "secondary"} style={{ fontSize: 12, display: "block" }}>
              {job.error}
            </Typography.Text>
          )}
          <Space size="small" style={{ marginTop: 6 }}>
            {onRetry && (
              <Button
                size="small"
                type="primary"
                ghost
                icon={<RedoOutlined />}
                loading={actionLoading}
                onClick={() => onRetry(job.id)}
              >
                重试
              </Button>
            )}
            {job.log && (
              <Button size="small" type="link" onClick={() => setLogOpen((v) => !v)}>
                {logOpen ? "收起日志" : "查看原始日志"}
              </Button>
            )}
          </Space>
          {logOpen && job.log && <pre className="job-log-pre">{job.log}</pre>}
        </div>
      )}
    </div>
  );
}

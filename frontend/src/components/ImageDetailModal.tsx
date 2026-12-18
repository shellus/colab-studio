import { useEffect, useState } from "react";
import {
  CopyOutlined,
  DeleteOutlined,
  DownloadOutlined,
  EditOutlined,
  PlusCircleOutlined,
} from "@ant-design/icons";
import { Button, Descriptions, Empty, Modal, Popconfirm, Space, Spin, Tag, Tooltip, Typography } from "antd";
import type { ImageDetailResponse, ImageItem, ImageNode } from "../api";

function shortId(id: string): string {
  return id.slice(0, 8);
}

function isDeletedNode(node: ImageNode): node is { id: string; deleted: true } {
  return "deleted" in node && node.deleted === true;
}

export interface ImageDetailModalProps {
  open: boolean;
  loading: boolean;
  image: ImageItem | null;
  detailData: ImageDetailResponse | null;
  /** 图片文件与缩略图 API 前缀：工作台为 "/api/images"，管理视图为 "/api/admin/images" */
  apiBase?: string;
  showOwner?: boolean;
  blurThumbs?: boolean;
  onClose: () => void;
  onSelectImage?: (id: string) => void;
  onContinueEdit?: (img: ImageItem) => void;
  onAddAsRef?: (img: ImageItem) => void;
  onCopyToWorkbench?: (img: ImageItem) => void;
  onDelete?: (id: string) => void | Promise<void>;
}

export function ImageDetailModal({
  open,
  loading,
  image,
  detailData,
  apiBase = "/api/images",
  showOwner = false,
  blurThumbs = false,
  onClose,
  onSelectImage,
  onContinueEdit,
  onAddAsRef,
  onCopyToWorkbench,
  onDelete,
}: ImageDetailModalProps) {
  const [previewNode, setPreviewNode] = useState<ImageItem | null>(null);

  useEffect(() => {
    setPreviewNode(null);
  }, [image?.id, open]);

  const activeImg = previewNode ?? image;

  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={1020}
      destroyOnClose
      title={
        image
          ? `${showOwner && image.owner ? `[${image.owner}] ` : ""}${image.model_name} · #${shortId(image.id)}${
              image.source !== "upload" ? ` · Seed ${image.seed}` : ""
            }`
          : "加载中..."
      }
    >
      {loading && !image ? (
        <div style={{ padding: 48, textAlign: "center" }}>
          <Spin />
        </div>
      ) : image && activeImg ? (
        <div className="lightbox-layout">
          <div>
            <img
              className="lightbox-img"
              src={`${apiBase}/${activeImg.id}/file`}
              alt={activeImg.edit_instruction || activeImg.prompt || "图片"}
            />
            {previewNode && (
              <div className="lightbox-preview-bar">
                <Typography.Text style={{ fontSize: 12 }}>
                  正在预览 #{shortId(previewNode.id)}
                  {previewNode.source === "upload" ? "（上传原图）" : ""}
                </Typography.Text>
                <Space size={8}>
                  <Typography.Link onClick={() => setPreviewNode(null)}>返回本图</Typography.Link>
                  {onSelectImage && (
                    <Typography.Link onClick={() => onSelectImage(previewNode.id)}>
                      查看该图详情
                    </Typography.Link>
                  )}
                </Space>
              </div>
            )}
          </div>
          <Space direction="vertical" size="middle" style={{ width: "100%" }}>
            <Descriptions size="small" column={1} bordered>
              {showOwner && (
                <Descriptions.Item label="用户">
                  <Tag color="geekblue" style={{ margin: 0 }}>
                    {image.owner || "admin"}
                  </Tag>
                </Descriptions.Item>
              )}
              <Descriptions.Item label="来源">
                {image.source === "edit" && image.source_image_id ? (
                  <Space size={4} wrap>
                    <Tag color="purple">改图</Tag>
                    <Typography.Link
                      onClick={() => {
                        const src = detailData?.references.find(
                          (n) => n.id === image.source_image_id
                        );
                        if (src && !isDeletedNode(src)) setPreviewNode(src);
                      }}
                    >
                      由 #{shortId(image.source_image_id)} 改图
                    </Typography.Link>
                  </Space>
                ) : image.source === "upload" ? (
                  <Tag color="cyan">上传原图</Tag>
                ) : (
                  <Tag color="blue">文生图</Tag>
                )}
              </Descriptions.Item>
              <Descriptions.Item label="模型">{image.model_name}</Descriptions.Item>
              <Descriptions.Item label="尺寸">
                {image.width} × {image.height}
              </Descriptions.Item>
              {image.source !== "upload" && (
                <>
                  <Descriptions.Item label="种子">{image.seed}</Descriptions.Item>
                  <Descriptions.Item label="预设">
                    {image.sampler} · {image.steps}步 · CFG {image.cfg}
                    {image.clip_skip > 1 ? ` · Clip skip ${image.clip_skip}` : ""}
                  </Descriptions.Item>
                </>
              )}
              {image.elapsed_sec != null && (
                <Descriptions.Item label="耗时">{image.elapsed_sec.toFixed(1)} 秒</Descriptions.Item>
              )}
              {(image.edit_instruction || image.prompt) && (
                <Descriptions.Item label={image.source === "edit" ? "改图指令" : "提示词"}>
                  <Typography.Paragraph copyable style={{ marginBottom: 0 }}>
                    {image.edit_instruction || image.prompt}
                  </Typography.Paragraph>
                </Descriptions.Item>
              )}
              {image.source === "txt2img" && image.negative_prompt && (
                <Descriptions.Item label="负向提示词">
                  <Typography.Text type="secondary" style={{ fontSize: 12 }}>
                    {image.negative_prompt}
                  </Typography.Text>
                </Descriptions.Item>
              )}
            </Descriptions>

            {detailData && detailData.references.length > 0 && (
              <div>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  参考图（共 {detailData.references.length} 张）
                </Typography.Text>
                <div className="chain-strip" style={{ marginTop: 6 }}>
                  {detailData.references.map((node, idx) =>
                    isDeletedNode(node) ? (
                      <div key={`${node.id}-${idx}`} className="chain-item" style={{ cursor: "default" }}>
                        <div
                          style={{
                            height: 96,
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            fontSize: 11,
                            color: "var(--text-secondary)",
                          }}
                        >
                          已删除
                        </div>
                        <div className="chain-item-caption">
                          图 {idx + 1} · #{shortId(node.id)}
                        </div>
                      </div>
                    ) : (
                      <div
                        key={`${node.id}-${idx}`}
                        className={`chain-item ${previewNode?.id === node.id ? "chain-item-active" : ""} ${blurThumbs ? "thumb-blurred" : ""}`}
                        onClick={() => setPreviewNode(node.id === image.id ? null : node)}
                      >
                        <img src={`${apiBase}/${node.id}/thumb`} alt={`图${idx + 1}`} />
                        <div className="chain-item-caption">
                          图 {idx + 1}
                          {idx === 0 ? " (主图)" : ""} · #{shortId(node.id)}
                        </div>
                      </div>
                    )
                  )}
                </div>
              </div>
            )}

            {detailData && detailData.chain.length > 1 && (
              <div>
                <Typography.Text strong style={{ fontSize: 13 }}>
                  改图历史链（{detailData.chain.length} 步，点击在左侧预览）
                </Typography.Text>
                <div className="chain-strip" style={{ marginTop: 6 }}>
                  {detailData.chain.map((node, idx) =>
                    isDeletedNode(node) ? (
                      <div key={`${node.id}-${idx}`} className="chain-item" style={{ cursor: "default" }}>
                        <div
                          style={{
                            height: 96,
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            fontSize: 11,
                            color: "var(--text-secondary)",
                          }}
                        >
                          源图已删
                        </div>
                        <div className="chain-item-caption">#{shortId(node.id)}</div>
                      </div>
                    ) : (
                      <Tooltip
                        key={`${node.id}-${idx}`}
                        title={
                          idx === 0
                            ? `起点 #${shortId(node.id)} (${node.model_name})`
                            : `第 ${idx} 次改图：${node.edit_instruction || node.prompt}`
                        }
                      >
                        <div
                          className={`chain-item ${node.id === activeImg.id ? "chain-item-active" : ""} ${blurThumbs ? "thumb-blurred" : ""}`}
                          onClick={() => setPreviewNode(node.id === image.id ? null : node)}
                        >
                          <img src={`${apiBase}/${node.id}/thumb`} alt={`步骤 ${idx + 1}`} />
                          <div className="chain-item-caption">
                            {idx === 0 ? `起点 #${shortId(node.id)}` : node.edit_instruction || `改图 ${idx}`}
                          </div>
                        </div>
                      </Tooltip>
                    )
                  )}
                </div>
              </div>
            )}

            <Space wrap>
              {onContinueEdit && (
                <Button
                  type="primary"
                  icon={<EditOutlined />}
                  onClick={() => onContinueEdit(image)}
                >
                  继续改
                </Button>
              )}
              {onAddAsRef && (
                <Button
                  icon={<PlusCircleOutlined />}
                  onClick={() => onAddAsRef(image)}
                >
                  加为参考图
                </Button>
              )}
              {onCopyToWorkbench && (
                <Button
                  icon={<CopyOutlined />}
                  onClick={() => onCopyToWorkbench(image)}
                >
                  复制到工作台
                </Button>
              )}
              <Button
                icon={<DownloadOutlined />}
                href={`${apiBase}/${image.id}/file`}
                download={`${image.model_key}_${shortId(image.id)}.png`}
              >
                下载原图
              </Button>
              {onDelete && (
                <Popconfirm title="确认删除这张图片？" onConfirm={() => void onDelete(image.id)}>
                  <Button danger icon={<DeleteOutlined />}>
                    删除
                  </Button>
                </Popconfirm>
              )}
            </Space>
          </Space>
        </div>
      ) : (
        <Empty description="图片不存在或已被删除" />
      )}
    </Modal>
  );
}

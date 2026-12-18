import { PlusCircleOutlined } from "@ant-design/icons";
import { Button, Empty, Modal, Space, Spin, Tag, Typography } from "antd";
import { ImageItem, ImageNode } from "../api";

function isDeletedNode(node: ImageNode): node is { id: string; deleted: true } {
  return "deleted" in node && node.deleted === true;
}

interface Props {
  open: boolean;
  loading: boolean;
  references: ImageNode[];
  onClose: () => void;
  onPutBackToForm: (img: ImageItem) => void;
}

export function RefImagesModal({
  open,
  loading,
  references,
  onClose,
  onPutBackToForm,
}: Props) {
  return (
    <Modal
      open={open}
      onCancel={onClose}
      footer={null}
      width={references.length === 1 ? 520 : 820}
      title={`参考图（共 ${references.length} 张）`}
      destroyOnClose
    >
      {loading ? (
        <div style={{ padding: 48, textAlign: "center" }}>
          <Spin />
        </div>
      ) : references.length === 0 ? (
        <Empty description="暂无参考图记录" />
      ) : (
        <div
          className="ref-modal-grid"
          style={{
            gridTemplateColumns:
              references.length === 1
                ? "1fr"
                : references.length === 2
                  ? "repeat(2, minmax(0, 1fr))"
                  : "repeat(3, minmax(0, 1fr))",
          }}
        >
          {references.map((node, idx) => (
            <div key={`${node.id}-${idx}`} className="ref-modal-item">
              {isDeletedNode(node) ? (
                <div className="ref-modal-deleted">
                  <Typography.Text type="secondary">原图已删除</Typography.Text>
                </div>
              ) : (
                <img
                  src={`/api/images/${node.id}/file`}
                  alt={`参考图 ${idx + 1}`}
                  className="ref-modal-img"
                />
              )}
              <div className="ref-modal-footer">
                <Space size={6}>
                  <Tag color={idx === 0 ? "purple" : "default"} style={{ margin: 0 }}>
                    {idx === 0 ? "图1（主图）" : `图${idx + 1}`}
                  </Tag>
                  {!isDeletedNode(node) && node.source === "upload" && (
                    <Tag color="cyan" style={{ margin: 0 }}>
                      上传原图
                    </Tag>
                  )}
                </Space>
                {!isDeletedNode(node) && (
                  <Button
                    size="small"
                    type="primary"
                    ghost
                    icon={<PlusCircleOutlined />}
                    onClick={() => onPutBackToForm(node)}
                  >
                    放回表单
                  </Button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </Modal>
  );
}

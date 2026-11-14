import { useEffect, useState } from 'react';
import { Input, Modal, Radio, Space, Typography, message } from 'antd';
import type { TtsJob, TtsScope } from '@/features/tts/api/ttsApi.ts';
import {
    useTtsPreviewQuery,
    useUpdateTtsJobRangeMutation,
} from '@/features/tts/hooks/useTtsQueries.ts';
import { getErrorMessage } from '@/shared/api/errorMessage.ts';

type TtsRangeModalProps = {
    open: boolean;
    job: TtsJob;
    onClose: () => void;
};

export function TtsRangeModal({ open, job, onClose }: TtsRangeModalProps) {
    const updateMutation = useUpdateTtsJobRangeMutation();
    const [scope, setScope] = useState<TtsScope>(job.scope);
    const [chapterRange, setChapterRange] = useState(job.chapterRange ?? '');
    const [debouncedRange, setDebouncedRange] = useState('');

    useEffect(() => {
        if (!open) {
            return;
        }
        setScope(job.scope);
        setChapterRange(job.chapterRange ?? '');
        setDebouncedRange((job.chapterRange ?? '').trim());
    }, [open, job.id, job.scope, job.chapterRange]);

    useEffect(() => {
        const timer = window.setTimeout(() => setDebouncedRange(chapterRange.trim()), 350);
        return () => window.clearTimeout(timer);
    }, [chapterRange]);

    const countsQuery = useTtsPreviewQuery(open ? job.novelId : undefined);
    const rangeQuery = useTtsPreviewQuery(
        open && scope === 'chapters' ? job.novelId : undefined,
        scope === 'chapters' ? debouncedRange : undefined,
    );

    const missing = countsQuery.data?.missing ?? 0;
    const failed = countsQuery.data?.failed ?? 0;
    const chapterPreview = scope === 'chapters' ? rangeQuery.data?.chapters : null;
    const willRun = scope === 'missing' ? missing : scope === 'failed' ? failed : (chapterPreview?.willRun ?? 0);
    const rangeError =
        scope === 'chapters'
            ? !chapterRange.trim()
                ? 'Nhập phạm vi chương'
                : chapterPreview?.error
                  ? chapterPreview.error
                  : rangeQuery.isError
                    ? 'Không xem được phạm vi chương'
                    : null
            : null;
    const canApply = !rangeError && !updateMutation.isPending;

    const submit = async () => {
        try {
            await updateMutation.mutateAsync({
                scope,
                ...(scope === 'chapters' ? { chapterRange: chapterRange.trim() } : {}),
            });
            message.success(
                willRun > 0
                    ? `Đã cập nhật phạm vi — còn ${willRun} chương sẽ tạo`
                    : 'Đã cập nhật phạm vi — không còn chương cần tạo, job sẽ kết thúc',
            );
            onClose();
        } catch (error) {
            message.error(getErrorMessage(error, 'Không cập nhật được phạm vi'));
        }
    };

    return (
        <Modal
            open={open}
            title="Sửa phạm vi chương"
            okText="Áp dụng"
            cancelText="Hủy"
            onCancel={onClose}
            onOk={() => void submit()}
            confirmLoading={updateMutation.isPending}
            okButtonProps={{ disabled: !canApply }}
            destroyOnHidden
            width={520}
        >
            <Space orientation="vertical" size={14} style={{ width: '100%' }}>
                <Typography.Text type="secondary">
                    Job đang chạy sẽ nhận phạm vi mới trong vài giây, không cần dừng lại. Chương đang
                    tạo dở vẫn được hoàn thành.
                </Typography.Text>

                <Radio.Group
                    style={{ display: 'flex', flexDirection: 'column', gap: 8 }}
                    value={scope}
                    onChange={(event) => setScope(event.target.value as TtsScope)}
                >
                    <Radio value="missing">Chương chưa có audio ({missing})</Radio>
                    {failed > 0 ? <Radio value="failed">Chương TTS lỗi ({failed})</Radio> : null}
                    <Radio value="chapters">Chọn chương</Radio>
                </Radio.Group>

                {scope === 'chapters' ? (
                    <div>
                        <Input
                            value={chapterRange}
                            placeholder="1-10, 15 hoặc 1,2,5"
                            onChange={(event) => setChapterRange(event.target.value)}
                            status={rangeError ? 'error' : undefined}
                        />
                        <Typography.Paragraph type="secondary" style={{ margin: '6px 0 0', fontSize: 12 }}>
                            Một số đơn như 10 nghĩa là chương 1–10. Muốn đúng một chương, ghi 10-10.
                        </Typography.Paragraph>
                        {rangeError ? (
                            <Typography.Text type="danger">{rangeError}</Typography.Text>
                        ) : chapterPreview?.preview ? (
                            <Typography.Text type="secondary">{chapterPreview.preview}</Typography.Text>
                        ) : null}
                    </div>
                ) : null}

                <Typography.Text>
                    {willRun > 0
                        ? `Sẽ tạo thêm tối đa ${willRun} chương (bỏ qua chương đã có MP3).`
                        : 'Không còn chương cần tạo với phạm vi này — job sẽ kết thúc.'}
                </Typography.Text>
            </Space>
        </Modal>
    );
}

import { open } from 'fs/promises';
import type { Response } from 'express';

const POLL_MS = 300;

function delay(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * Stream một file MP3 đang được worker ghi nối (partial) cho tới khi chương xong.
 * Không gửi Content-Length để trình duyệt phát dần khi file lớn lên.
 */
export async function streamGrowingAudioFile(
    absolutePath: string,
    res: Response,
    shouldEnd: () => Promise<boolean>,
): Promise<void> {
    const handle = await open(absolutePath, 'r');
    let aborted = false;
    const onClose = () => {
        aborted = true;
    };
    res.on('close', onClose);
    try {
        res.status(200);
        res.setHeader('Content-Type', 'audio/mpeg');
        res.setHeader('Accept-Ranges', 'none');
        res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate');
        res.setHeader('X-Accel-Buffering', 'no');
        res.flushHeaders();

        const buffer = Buffer.alloc(64 * 1024);
        let offset = 0;
        while (!aborted && !res.writableEnded && !res.destroyed) {
            const { bytesRead } = await handle.read(buffer, 0, buffer.length, offset);
            if (bytesRead > 0) {
                offset += bytesRead;
                const canContinue = res.write(buffer.subarray(0, bytesRead));
                if (!canContinue) {
                    await new Promise<void>((resolve) => {
                        const done = () => {
                            res.off('drain', done);
                            res.off('close', done);
                            resolve();
                        };
                        res.on('drain', done);
                        res.on('close', done);
                    });
                }
                continue;
            }
            let finished = false;
            try {
                finished = await shouldEnd();
            } catch {
                finished = false;
            }
            if (finished) {
                break;
            }
            await delay(POLL_MS);
        }
        if (!res.writableEnded) {
            res.end();
        }
    } finally {
        res.off('close', onClose);
        await handle.close().catch(() => undefined);
    }
}

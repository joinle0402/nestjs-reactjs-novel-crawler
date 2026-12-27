import { spawn } from 'child_process';
import { existsSync, lstatSync, mkdirSync, rmSync, statSync } from 'fs';
import path from 'path';
import { resolveWorkerDir } from '../tts/tts-settings.service';

/** Bản TypeScript của `_safe_filename` trong worker/tts.py — tên thư mục MP3 của truyện. */
export function safeFolderName(text: string, maxLen = 80): string {
    const cleaned = text
        .replace(/[<>:"/\\|?*]/g, '')
        .trim()
        .replace(/\s+/g, ' ');
    return cleaned.slice(0, maxLen) || 'chapter';
}

/** Thư mục gốc chứa MP3 từng truyện, khớp `MP3_OUTPUT_DIR` của worker. */
export function mp3RootDir(): string {
    return path.join(resolveWorkerDir(), 'output', 'mp3');
}

function isDirectory(candidate: string): boolean {
    try {
        return existsSync(candidate) && statSync(candidate).isDirectory();
    } catch {
        return false;
    }
}

function isInside(root: string, candidate: string): boolean {
    const relative = path.relative(root, candidate);
    return relative === '' || (!relative.startsWith('..') && !path.isAbsolute(relative));
}

export type NovelFolder = {
    /** Đường dẫn tuyệt đối sẽ mở. */
    path: string;
    /** `true` khi tìm thấy đúng thư mục MP3 của truyện. */
    found: boolean;
};

/**
 * Tìm thư mục MP3 của truyện trên máy chạy backend.
 * Ưu tiên `mp3_path` đã lưu (đúng cả khi truyện được đổi tên), sau đó mới đoán theo tên truyện.
 * Không tìm thấy thì trả về thư mục gốc `output/mp3`.
 */
export function resolveNovelMp3Folder(novelTitle: string, mp3Paths: Array<string | null | undefined>, root = mp3RootDir()): NovelFolder {
    for (const mp3Path of mp3Paths) {
        const trimmed = mp3Path?.trim();
        if (!trimmed) {
            continue;
        }
        const absolute = path.isAbsolute(trimmed) ? trimmed : path.resolve(resolveWorkerDir(), trimmed);
        const folder = path.dirname(absolute);
        if (isInside(root, folder) && isDirectory(folder)) {
            return { path: folder, found: true };
        }
    }

    const byTitle = path.join(root, safeFolderName(novelTitle));
    if (isInside(root, byTitle) && isDirectory(byTitle)) {
        return { path: byTitle, found: true };
    }

    return { path: root, found: false };
}

/** Chuẩn hóa đường dẫn `mp3_path` (tuyệt đối hoặc tương đối theo worker dir) thành tuyệt đối. */
function resolveMp3Path(mp3Path: string): string {
    const trimmed = mp3Path.trim();
    return path.resolve(path.isAbsolute(trimmed) ? trimmed : path.resolve(resolveWorkerDir(), trimmed));
}

function isRealDirectory(candidate: string): boolean {
    try {
        const stat = lstatSync(candidate);
        return stat.isDirectory() && !stat.isSymbolicLink();
    } catch {
        return false;
    }
}

function isRealFile(candidate: string): boolean {
    try {
        const stat = lstatSync(candidate);
        return stat.isFile() && !stat.isSymbolicLink();
    } catch {
        return false;
    }
}

/**
 * Xoá file MP3 của một chương khi xoá chương.
 * Chỉ xoá file nằm trong thư mục gốc MP3 của worker, bỏ qua đường dẫn lạ hoặc file không tồn tại.
 * Trả về `true` nếu đã xoá file.
 */
export function removeChapterMp3File(mp3Path: string | null | undefined, root = mp3RootDir()): boolean {
    const trimmed = mp3Path?.trim();
    if (!trimmed) {
        return false;
    }
    const rootAbs = path.resolve(root);
    const absolute = resolveMp3Path(trimmed);
    if (absolute === rootAbs || !isInside(rootAbs, absolute) || !isRealFile(absolute)) {
        return false;
    }
    rmSync(absolute, { force: true });
    return true;
}

/**
 * Xoá toàn bộ thư mục MP3 của một truyện khi xoá truyện.
 * Gom các thư mục từ `mp3_path` của các chương (chịu được việc truyện từng đổi tên)
 * và thư mục đoán theo tên truyện; chỉ xoá thư mục con thật nằm trong thư mục gốc MP3.
 * Trả về danh sách thư mục đã xoá.
 */
export function removeNovelMp3Folder(novelTitle: string, mp3Paths: Array<string | null | undefined>, root = mp3RootDir()): string[] {
    const rootAbs = path.resolve(root);
    if (!existsSync(rootAbs)) {
        return [];
    }

    const folders = new Set<string>();
    for (const mp3Path of mp3Paths) {
        const trimmed = mp3Path?.trim();
        if (!trimmed) {
            continue;
        }
        const folder = path.dirname(resolveMp3Path(trimmed));
        if (folder !== rootAbs && isInside(rootAbs, folder) && isRealDirectory(folder)) {
            folders.add(folder);
        }
    }

    const byTitle = path.resolve(rootAbs, safeFolderName(novelTitle));
    if (byTitle !== rootAbs && isInside(rootAbs, byTitle) && isRealDirectory(byTitle)) {
        folders.add(byTitle);
    }

    const removed: string[] = [];
    for (const folder of folders) {
        rmSync(folder, { recursive: true, force: true });
        removed.push(folder);
    }
    return removed;
}

/**
 * Mở thư mục bằng File Explorer của máy chủ.
 * Trên Windows gọi thẳng `explorer.exe` — PowerShell `Invoke-Item`/`Start-Process` chạy
 * non-interactive thì không mở cửa sổ nào. `spawn` truyền nguyên đường dẫn trong một tham số
 * nên tên truyện có dấu phẩy (rất phổ biến) vẫn mở đúng thư mục.
 *
 * KHÔNG truyền `windowsHide`: Node map cờ đó thành `STARTUPINFO.wShowWindow = SW_HIDE`, explorer.exe
 * kế thừa và tạo cửa sổ ở trạng thái ẩn (title còn có hậu tố `[ main ↓0 ↑0 ]`) — API trả đường dẫn
 * nhưng người dùng không thấy cửa sổ nào. explorer.exe là app GUI nên không cần ẩn console.
 */
export function openFolderInExplorer(folderPath: string): void {
    mkdirSync(folderPath, { recursive: true });

    const command = process.platform === 'win32' ? 'explorer.exe' : process.platform === 'darwin' ? 'open' : 'xdg-open';
    const child = spawn(command, [folderPath], { detached: true, stdio: 'ignore' });
    child.on('error', () => {
        // Không có trình quản lý tệp (vd. chạy trong container) — bỏ qua, API vẫn trả đường dẫn.
    });
    child.unref();
}

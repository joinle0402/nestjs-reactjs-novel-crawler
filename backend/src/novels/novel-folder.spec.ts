jest.mock('child_process', () => ({
    ...jest.requireActual<Record<string, unknown>>('child_process'),
    spawn: jest.fn(),
}));

import { spawn } from 'child_process';
import { existsSync, mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'fs';
import os from 'os';
import path from 'path';
import {
    openFolderInExplorer,
    removeChapterMp3File,
    removeNovelMp3Folder,
    resolveNovelMp3Folder,
    safeFolderName,
} from './novel-folder';

describe('safeFolderName', () => {
    it('bỏ ký tự cấm và gộp khoảng trắng giống _safe_filename của worker', () => {
        expect(safeFolderName('  Màn trời: "Video" / ngắn?  ')).toBe('Màn trời Video ngắn');
    });

    it('cắt tối đa 80 ký tự và có fallback', () => {
        expect(safeFolderName('a'.repeat(120))).toHaveLength(80);
        expect(safeFolderName('   ')).toBe('chapter');
    });
});

describe('resolveNovelMp3Folder', () => {
    let root: string;

    beforeEach(() => {
        root = mkdtempSync(path.join(os.tmpdir(), 'novel-folder-'));
    });

    afterEach(() => {
        rmSync(root, { recursive: true, force: true });
    });

    it('ưu tiên thư mục lấy từ mp3_path đã lưu', () => {
        const folder = path.join(root, 'Tên cũ');
        mkdirSync(folder, { recursive: true });
        const result = resolveNovelMp3Folder('Tên mới', [path.join(folder, '0001_a.mp3')], root);
        expect(result).toEqual({ path: folder, found: true });
    });

    it('đoán theo tên truyện khi chưa có mp3_path', () => {
        const folder = path.join(root, safeFolderName('Truyện A'));
        mkdirSync(folder, { recursive: true });
        expect(resolveNovelMp3Folder('Truyện A', [null, ''], root)).toEqual({ path: folder, found: true });
    });

    it('bỏ qua đường dẫn nằm ngoài thư mục gốc', () => {
        const outside = mkdtempSync(path.join(os.tmpdir(), 'novel-folder-outside-'));
        try {
            expect(resolveNovelMp3Folder('Truyện B', [path.join(outside, '0001_a.mp3')], root)).toEqual({
                path: root,
                found: false,
            });
        } finally {
            rmSync(outside, { recursive: true, force: true });
        }
    });

    it('trả về thư mục gốc khi chưa có thư mục của truyện', () => {
        expect(resolveNovelMp3Folder('Truyện C', [], root)).toEqual({ path: root, found: false });
    });
});

describe('removeChapterMp3File', () => {
    let root: string;

    beforeEach(() => {
        root = mkdtempSync(path.join(os.tmpdir(), 'novel-remove-chapter-'));
    });

    afterEach(() => {
        rmSync(root, { recursive: true, force: true });
    });

    it('xoá file MP3 nằm trong thư mục gốc', () => {
        const folder = path.join(root, 'Truyện A');
        mkdirSync(folder, { recursive: true });
        const mp3 = path.join(folder, '0001_a.mp3');
        writeFileSync(mp3, 'audio');

        expect(removeChapterMp3File(mp3, root)).toBe(true);
        expect(existsSync(mp3)).toBe(false);
    });

    it('bỏ qua file nằm ngoài thư mục gốc', () => {
        const outside = mkdtempSync(path.join(os.tmpdir(), 'novel-remove-chapter-outside-'));
        try {
            const mp3 = path.join(outside, '0001_a.mp3');
            writeFileSync(mp3, 'audio');
            expect(removeChapterMp3File(mp3, root)).toBe(false);
            expect(existsSync(mp3)).toBe(true);
        } finally {
            rmSync(outside, { recursive: true, force: true });
        }
    });

    it('bỏ qua đường dẫn rỗng hoặc file không tồn tại', () => {
        expect(removeChapterMp3File(null, root)).toBe(false);
        expect(removeChapterMp3File(path.join(root, 'missing.mp3'), root)).toBe(false);
    });
});

describe('removeNovelMp3Folder', () => {
    let root: string;

    beforeEach(() => {
        root = mkdtempSync(path.join(os.tmpdir(), 'novel-remove-folder-'));
    });

    afterEach(() => {
        rmSync(root, { recursive: true, force: true });
    });

    it('xoá cả thư mục theo mp3_path cũ lẫn thư mục theo tên truyện hiện tại', () => {
        const oldFolder = path.join(root, 'Tên cũ');
        const currentFolder = path.join(root, safeFolderName('Tên mới'));
        mkdirSync(oldFolder, { recursive: true });
        mkdirSync(currentFolder, { recursive: true });
        writeFileSync(path.join(oldFolder, '0001_a.mp3'), 'audio');
        writeFileSync(path.join(currentFolder, '0002_b.mp3'), 'audio');

        const removed = removeNovelMp3Folder('Tên mới', [path.join(oldFolder, '0001_a.mp3')], root);

        expect(removed.sort()).toEqual([currentFolder, oldFolder].sort());
        expect(existsSync(oldFolder)).toBe(false);
        expect(existsSync(currentFolder)).toBe(false);
    });

    it('không xoá thư mục gốc khi mp3_path nằm ngoài hoặc không có thư mục truyện', () => {
        const outside = mkdtempSync(path.join(os.tmpdir(), 'novel-remove-folder-outside-'));
        try {
            rmSync(root, { recursive: true, force: true });
            mkdirSync(root, { recursive: true });
            expect(removeNovelMp3Folder('Truyện B', [path.join(outside, '0001_a.mp3')], root)).toEqual([]);
            expect(existsSync(root)).toBe(true);
            expect(existsSync(outside)).toBe(true);
        } finally {
            rmSync(outside, { recursive: true, force: true });
        }
    });
});

describe('openFolderInExplorer', () => {
    it('không truyền windowsHide — cờ này làm explorer tạo cửa sổ ẩn, người dùng không thấy gì', () => {
        const folder = mkdtempSync(path.join(os.tmpdir(), 'novel-open-'));
        const spawnMock = spawn as unknown as jest.Mock;
        spawnMock.mockReturnValue({ on: jest.fn(), unref: jest.fn() });

        try {
            openFolderInExplorer(folder);

            expect(spawnMock).toHaveBeenCalledTimes(1);
            const [command, args, options] = spawnMock.mock.calls[0] as [string, string[], Record<string, unknown>];
            expect(args).toEqual([folder]);
            expect(command).not.toBe('');
            expect(options.detached).toBe(true);
            expect(options.windowsHide).toBeUndefined();
        } finally {
            spawnMock.mockReset();
            rmSync(folder, { recursive: true, force: true });
        }
    });
});

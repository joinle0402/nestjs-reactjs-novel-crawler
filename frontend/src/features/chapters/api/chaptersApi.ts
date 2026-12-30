import { axiosClient } from '@/shared/api/axiosClient.ts';
import type { JobStatus } from '@/shared/types/jobStatus.ts';

export type ChapterSource = 'sangtacviet' | 'wikicv' | 'xtruyen';

export const CHAPTER_SOURCE_LABEL: Record<ChapterSource, string> = {
    sangtacviet: 'SangTacViet',
    wikicv: 'WikiCV',
    xtruyen: 'XTruyen',
};

export const CHAPTER_SOURCE_COLOR: Record<ChapterSource, string> = {
    sangtacviet: 'geekblue',
    wikicv: 'green',
    xtruyen: 'orange',
};

export function chapterSourceLabel(source: string): string {
    return CHAPTER_SOURCE_LABEL[source as ChapterSource] ?? source;
}

export function chapterSourceColor(source: string): string {
    return CHAPTER_SOURCE_COLOR[source as ChapterSource] ?? 'default';
}

export type ChapterListItem = {
    id: number;
    novelId: number;
    chapterSiteId: string;
    chapterNumber: number;
    title: string;
    source: ChapterSource;
    crawlStatus: JobStatus;
    ttsStatus: JobStatus;
    mp3Path: string | null;
    hasMp3: boolean;
    hasPartialMp3: boolean;
    hasBgm: boolean;
    ttsCharsTotal: number;
    ttsCharsDone: number;
};

export type ChapterNeighbor = {
    id: number;
    chapterNumber: number;
    title: string;
    hasMp3: boolean;
    hasPartialMp3: boolean;
    hasBgm: boolean;
};

export type ChapterDetail = {
    id: number;
    novelId: number;
    chapterSiteId: string;
    chapterNumber: number;
    title: string;
    content: string | null;
    source: ChapterSource;
    mp3Path: string | null;
    hasMp3: boolean;
    hasPartialMp3: boolean;
    hasBgm: boolean;
    crawledAt: string;
    crawlStatus: JobStatus;
    ttsStatus: JobStatus;
    ttsCharsTotal: number;
    ttsCharsDone: number;
    createdAt: string;
    updatedAt: string;
    prev: ChapterNeighbor | null;
    next: ChapterNeighbor | null;
};

export type PaginationMeta = {
    total: number;
    page: number;
    limit: number;
    totalPages: number;
};

export type PaginatedChapters = {
    data: ChapterListItem[];
    meta: PaginationMeta;
};

export type ListChaptersParams = {
    page?: number;
    limit?: number;
    q?: string;
    crawlStatus?: JobStatus;
    ttsStatus?: JobStatus;
    hasMp3?: boolean;
    onDrive?: boolean;
    focusChapterId?: number;
};

export type CreateChapterBody = {
    novelId: number;
    chapterSiteId?: string;
    chapterNumber: number;
    title: string;
    content?: string;
};

export type UpdateChapterBody = {
    chapterSiteId?: string;
    chapterNumber?: number;
    title?: string;
    content?: string | null;
    hasBgm?: boolean;
};

export const getChaptersByNovel = (novelId: number, params: ListChaptersParams = {}) =>
    axiosClient.get<PaginatedChapters>(`/chapters/novel/${novelId}`, { params });

export const getChapter = (id: number) => axiosClient.get<ChapterDetail>(`/chapters/${id}`);

export const getChapterByNumber = (novelId: number, chapterNumber: number) =>
    axiosClient.get<ChapterDetail>(`/chapters/novel/${novelId}/number/${chapterNumber}`);

export const createChapter = (body: CreateChapterBody) =>
    axiosClient.post<ChapterDetail>('/chapters', body);

export const updateChapter = (id: number, body: UpdateChapterBody) =>
    axiosClient.put<ChapterDetail>(`/chapters/${id}`, body);

export const deleteChapter = (id: number) => axiosClient.delete<void>(`/chapters/${id}`);

/** URL stream MP3 — dùng trực tiếp cho thẻ audio (qua Vite proxy hoặc API tuyệt đối). */
export function getChapterAudioUrl(chapterId: number): string {
    const base = (import.meta.env.VITE_API_URL as string | undefined) ?? '/api/v1';
    return `${base.replace(/\/$/, '')}/audios/chapters/${chapterId}`;
}

/** URL stream MP3 đang TTS (file partial lớn dần); fallback file final nếu đã xong. */
export function getChapterLiveAudioUrl(chapterId: number): string {
    const base = (import.meta.env.VITE_API_URL as string | undefined) ?? '/api/v1';
    return `${base.replace(/\/$/, '')}/audios/chapters/${chapterId}/live`;
}
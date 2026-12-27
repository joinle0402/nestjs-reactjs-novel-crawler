import { BadGatewayException } from '@nestjs/common';
import { createHash } from 'crypto';
import { detectSourceKind, parseNovelSource } from '../crawl/novel-url';

export type ChapterListEntry = {
    siteId: string;
    title: string;
};

export type FreeChapterList = {
    chapters: ChapterListEntry[];
    vipCount: number;
};

const HOMEPAGE_URL = 'https://sangtacviet.com/';
const CHAPTER_LIST_API = 'https://sangtacviet.com/index.php?ngmar=chapterlist&h={h}&bookid={bookid}&sajax=getchapterlist';
const CHAPTER_FREE_STATUS = '1';
const REQUEST_TIMEOUT_MS = 30_000;
/** Trang nguồn hay trả 502/503/429 nhất thời; thử lại vài lần trước khi báo lỗi. */
const RETRY_DELAYS_MS = [1_500, 4_000, 8_000];
const REQUEST_ATTEMPTS = RETRY_DELAYS_MS.length + 1;
const RETRY_429_DELAYS_MS = [3_000, 8_000, 15_000];
const RETRY_AFTER_MAX_MS = 45_000;
const RETRYABLE_HTTP_STATUSES = new Set([408, 425, 429, 500, 502, 503, 504]);
const USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36';
const WIKICV_PAGE_SIZE = 501;
const WIKICV_DEFAULT_ROTATE = 81;
const XTRUYEN_PAGE_LIMIT = 200;
/** Lấy vài trang API xtruyen song song theo đợt nhỏ để nhanh mà không dồn quá mạnh. */
const XTRUYEN_CONCURRENCY = 3;
const XTRUYEN_WAVE_DELAY_MS = 150;

type ChapterListPayload = {
    code?: unknown;
    data?: unknown;
};

/**
 * Gọi API chapterlist của sangtacviet bằng HTTP thường (không dùng Playwright).
 * Mở trang chủ trước để lấy cookie phiên, rồi trả về danh sách chương miễn phí.
 */
export async function fetchFreeChapterList(novelUrl: string): Promise<FreeChapterList> {
    const kind = detectSourceKind(novelUrl);
    if (kind === 'wikicv') {
        return fetchWikicvChapterList(novelUrl);
    }
    if (kind === 'xtruyen') {
        return fetchXtruyenChapterList(novelUrl);
    }
    const { source, bookId } = parseNovelSource(novelUrl);
    const cookie = await openSession();
    const apiUrl = CHAPTER_LIST_API.replace('{h}', encodeURIComponent(source)).replace('{bookid}', encodeURIComponent(bookId));

    const response = await request(apiUrl, { cookie, referer: novelUrl });
    if (!response.ok) {
        throw new BadGatewayException(`Trang nguồn trả HTTP ${response.status} sau ${REQUEST_ATTEMPTS} lần thử. Thử lại sau.`);
    }

    const body = (await response.text()).trim();
    if (!body) {
        throw new BadGatewayException('Trang nguồn trả danh sách chương rỗng. Có thể đang chặn tạm thời, thử lại sau.');
    }

    let payload: ChapterListPayload;
    try {
        payload = JSON.parse(body) as ChapterListPayload;
    } catch {
        throw new BadGatewayException('Không đọc được danh sách chương từ trang nguồn.');
    }

    if (Number(payload.code) !== 1 || typeof payload.data !== 'string') {
        throw new BadGatewayException('Trang nguồn báo lỗi khi lấy danh sách chương.');
    }

    return parseChapterListData(payload.data);
}

async function openSession(): Promise<string> {
    const response = await request(HOMEPAGE_URL, { referer: HOMEPAGE_URL });
    if (!response.ok) {
        throw new BadGatewayException(`Không mở được trang nguồn (HTTP ${response.status} sau ${REQUEST_ATTEMPTS} lần thử).`);
    }
    await response.text();
    return collectCookies(response);
}

async function request(url: string, init: { cookie?: string; referer: string }): Promise<Response> {
    const headers: Record<string, string> = {
        'user-agent': USER_AGENT,
        'x-requested-with': 'XMLHttpRequest',
        accept: 'application/json, text/javascript, */*; q=0.01',
        referer: init.referer,
    };
    if (init.cookie) {
        headers.cookie = init.cookie;
    }
    return fetchWithRetry(url, { headers });
}

/** fetch kèm thử lại cho lỗi mạng và 5xx/429 — trang nguồn thường 502 trong vài giây. */
async function fetchWithRetry(url: string, init: RequestInit): Promise<Response> {
    let lastFailure = '';
    for (let attempt = 0; attempt < REQUEST_ATTEMPTS; attempt += 1) {
        let response: Response;
        try {
            response = await fetch(url, { ...init, signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) });
        } catch (error) {
            lastFailure = `Không kết nối được trang nguồn: ${error instanceof Error ? error.message : String(error)}`;
            if (attempt < REQUEST_ATTEMPTS - 1) {
                await delay(RETRY_DELAYS_MS[attempt]);
            }
            continue;
        }
        if (!RETRYABLE_HTTP_STATUSES.has(response.status) || attempt === REQUEST_ATTEMPTS - 1) {
            return response;
        }
        lastFailure = `Trang nguồn trả HTTP ${response.status}.`;
        let waitMs = RETRY_DELAYS_MS[attempt];
        if (response.status === 429) {
            const retryAfterMs = parseRetryAfterMs(response.headers.get('retry-after'));
            const rateLimitDelay = RETRY_429_DELAYS_MS[attempt] ?? RETRY_429_DELAYS_MS[RETRY_429_DELAYS_MS.length - 1];
            waitMs = Math.max(rateLimitDelay, retryAfterMs ?? 0);
        }
        await delay(waitMs);
    }
    throw new BadGatewayException(`${lastFailure} Đã thử ${REQUEST_ATTEMPTS} lần, thử lại sau.`);
}

function parseRetryAfterMs(value: string | null): number | null {
    const trimmed = (value ?? '').trim();
    if (!trimmed) {
        return null;
    }
    const seconds = Number(trimmed);
    if (Number.isFinite(seconds)) {
        return Math.min(Math.max(0, seconds * 1000), RETRY_AFTER_MAX_MS);
    }
    const date = Date.parse(trimmed);
    if (Number.isFinite(date)) {
        return Math.min(Math.max(0, date - Date.now()), RETRY_AFTER_MAX_MS);
    }
    return null;
}

function delay(ms: number): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

function collectCookies(response: Response): string {
    const headers = response.headers as Headers & { getSetCookie?: () => string[] };
    const fromGetSetCookie = typeof headers.getSetCookie === 'function' ? headers.getSetCookie() : [];
    const fallback = response.headers.get('set-cookie');
    const values = fromGetSetCookie.length > 0 ? fromGetSetCookie : fallback ? [fallback] : [];
    return values
        .map((value) => value.split(';')[0]?.trim())
        .filter((value): value is string => Boolean(value))
        .join('; ');
}

function parseChapterListData(raw: string): FreeChapterList {
    const chapters: ChapterListEntry[] = [];
    let vipCount = 0;

    for (const entry of raw.split('-//-')) {
        const trimmed = entry.trim();
        if (!trimmed) {
            continue;
        }
        const parts = trimmed.split('-/-', 3);
        if (parts.length < 3) {
            continue;
        }
        const status = parts[0].trim();
        const siteId = parts[1].trim();
        const title = parts[2].replace(/\s+/g, ' ').trim();
        if (!siteId) {
            continue;
        }
        if (status !== CHAPTER_FREE_STATUS) {
            vipCount += 1;
            continue;
        }
        chapters.push({ siteId, title });
    }

    return { chapters, vipCount };
}

/**
 * Danh sách chương của wikicv lấy qua `/book/index` (AJAX) với chữ ký `sign`
 * tính từ `bookId`/`signKey` nhúng trong trang truyện.
 */
async function fetchWikicvChapterList(novelUrl: string): Promise<FreeChapterList> {
    const base = new URL(novelUrl).origin;
    const novelHtml = await fetchHtmlPage(novelUrl, novelUrl);
    const bookId = matchOrThrow(novelHtml, /var bookId\s*=\s*"([^"]+)"/, 'bookId');
    const signKey = matchOrThrow(novelHtml, /var signKey\s*=\s*"([^"]+)"/, 'signKey');
    // Trang đổi độ xoay của fuzzySign mỗi phiên; đọc đúng giá trị thay vì hardcode.
    const rotateSize = wikicvRotateSize(novelHtml);

    const chapters: ChapterListEntry[] = [];
    const seen = new Set<string>();
    const visited = new Set<number>();
    const pending: number[] = [0];

    while (pending.length > 0) {
        const start = pending.shift() as number;
        if (visited.has(start)) {
            continue;
        }
        visited.add(start);

        const sign = wikicvChapterSign(signKey, start, WIKICV_PAGE_SIZE, rotateSize);
        const apiUrl = `${base}/book/index?bookId=${encodeURIComponent(bookId)}` + `&start=${start}&size=${WIKICV_PAGE_SIZE}` + `&signKey=${encodeURIComponent(signKey)}&sign=${sign}`;
        const html = await fetchHtmlPage(apiUrl, novelUrl);

        for (const match of html.matchAll(/<a[^>]+href="([^"]*\/chuong-[^"]*)"[^>]*>([\s\S]*?)<\/a>/gi)) {
            const siteId = decodeHtmlEntities(match[1]).trim();
            if (!siteId || seen.has(siteId)) {
                continue;
            }
            const title = decodeHtmlEntities(match[2].replace(/<[^>]+>/g, ' '))
                .replace(/\s+/g, ' ')
                .trim();
            if (!title) {
                continue;
            }
            seen.add(siteId);
            chapters.push({ siteId, title });
        }

        for (const match of html.matchAll(/data-start="(\d+)"/g)) {
            const next = Number(match[1]);
            if (Number.isInteger(next) && !visited.has(next) && !pending.includes(next)) {
                pending.push(next);
            }
        }
    }

    if (chapters.length === 0) {
        throw new BadGatewayException('Trang nguồn trả danh sách chương rỗng.');
    }

    return { chapters, vipCount: 0 };
}

async function fetchHtmlPage(url: string, referer: string): Promise<string> {
    const response = await fetchWithRetry(url, {
        headers: {
            'user-agent': USER_AGENT,
            accept: 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'accept-language': 'vi,en;q=0.9',
            referer,
        },
    });
    if (!response.ok) {
        throw new BadGatewayException(`Trang nguồn trả HTTP ${response.status} sau ${REQUEST_ATTEMPTS} lần thử. Thử lại sau.`);
    }
    return response.text();
}

type XtruyenChapterPayload = {
    ok?: unknown;
    items?: unknown;
};

/**
 * Danh sách chương của xtruyen lấy qua `/api/web/chapters`: đọc `post_id`/`slug`
 * và các nhóm chương lazy-load từ trang truyện, rồi gọi API JSON theo offset/volume.
 */
async function fetchXtruyenChapterList(novelUrl: string): Promise<FreeChapterList> {
    const base = new URL(novelUrl).origin;
    const novelHtml = await fetchHtmlPage(novelUrl, novelUrl);
    const sectionTag = /<[^>]*\bid=["']chapterListSection["'][^>]*>/i.exec(novelHtml)?.[0] ?? '';
    const postId = readHtmlAttribute(sectionTag, 'data-post-id');
    if (!postId) {
        throw new BadGatewayException('Không đọc được postId từ trang truyện.');
    }
    const slug =
        readHtmlAttribute(sectionTag, 'data-slug') || novelUrl.replace(/\/+$/, '').split('/').pop() || '';
    if (!slug) {
        throw new BadGatewayException('Không đọc được slug truyện từ trang truyện.');
    }

    const chapters: ChapterListEntry[] = [];
    const seen = new Set<string>();
    type XtruyenPage = { count: number; entries: ChapterListEntry[] };

    const fetchPage = async (params: Record<string, string>): Promise<XtruyenPage> => {
        const query = new URLSearchParams({ post_id: postId, order: 'asc', slug, ...params });
        const url = `${base}/api/web/chapters?${query.toString()}`;
        const response = await fetchWithRetry(url, {
            headers: {
                'user-agent': USER_AGENT,
                accept: 'application/json, text/plain, */*',
                referer: novelUrl,
            },
        });
        if (!response.ok) {
            throw new BadGatewayException(`Trang nguồn trả HTTP ${response.status} sau ${REQUEST_ATTEMPTS} lần thử. Thử lại sau.`);
        }

        let payload: XtruyenChapterPayload;
        try {
            payload = JSON.parse(await response.text()) as XtruyenChapterPayload;
        } catch {
            throw new BadGatewayException('Không đọc được danh sách chương từ trang nguồn.');
        }
        if (payload.ok !== true || !Array.isArray(payload.items)) {
            throw new BadGatewayException('Trang nguồn báo lỗi khi lấy danh sách chương.');
        }

        const entries: ChapterListEntry[] = [];
        for (const raw of payload.items as Array<Record<string, unknown>>) {
            const rawUrl = typeof raw.url === 'string' ? raw.url.trim() : '';
            let siteId = rawUrl;
            if (/^https?:\/\//i.test(siteId)) {
                try {
                    siteId = new URL(siteId).pathname;
                } catch {
                    siteId = '';
                }
            }
            const itemSlug = typeof raw.slug === 'string' ? raw.slug.trim() : '';
            if (!siteId && itemSlug) {
                siteId = `/truyen/${slug}/${itemSlug}/`;
            }
            siteId = siteId.split(/[?#]/)[0].trim();
            const title =
                typeof raw.title === 'string' ? decodeHtmlEntities(raw.title).replace(/\s+/g, ' ').trim() : '';
            if (!siteId || !title) {
                continue;
            }
            entries.push({ siteId, title });
        }
        return { count: payload.items.length, entries };
    };

    const mergePage = (page: XtruyenPage): void => {
        for (const entry of page.entries) {
            if (seen.has(entry.siteId)) {
                continue;
            }
            seen.add(entry.siteId);
            chapters.push(entry);
        }
    };

    /** Lấy các trang offset theo đợt song song nhỏ, giữ đúng thứ tự chương. */
    const fetchOffsetPages = async (endExclusive: number | null): Promise<void> => {
        let nextOffset = 0;
        let done = false;
        while (!done && (endExclusive === null || nextOffset < endExclusive)) {
            const waveOffsets: number[] = [];
            for (let i = 0; i < XTRUYEN_CONCURRENCY; i += 1) {
                if (endExclusive !== null && nextOffset >= endExclusive) {
                    break;
                }
                waveOffsets.push(nextOffset);
                nextOffset += XTRUYEN_PAGE_LIMIT;
            }
            if (waveOffsets.length === 0) {
                break;
            }
            const pages = await Promise.all(
                waveOffsets.map((offset) =>
                    fetchPage({ offset: String(offset), limit: String(XTRUYEN_PAGE_LIMIT) }),
                ),
            );
            pages.forEach(mergePage);
            if (pages[pages.length - 1].count < XTRUYEN_PAGE_LIMIT) {
                done = true;
                break;
            }
            await delay(XTRUYEN_WAVE_DELAY_MS);
        }
        // Bound from group metadata có thể chưa đủ nếu trang cuối đầy: lấy tiếp tới khi gặp trang ngắn.
        while (!done && endExclusive !== null) {
            const page = await fetchPage({ offset: String(nextOffset), limit: String(XTRUYEN_PAGE_LIMIT) });
            mergePage(page);
            if (page.count < XTRUYEN_PAGE_LIMIT) {
                break;
            }
            nextOffset += XTRUYEN_PAGE_LIMIT;
            await delay(XTRUYEN_WAVE_DELAY_MS);
        }
    };

    const groups = (novelHtml.match(/<details\b[^>]*>/gi) ?? [])
        .filter((tag) => /\bchap-group\b/i.test(tag))
        .map((tag) => ({
            volumeId: readHtmlAttribute(tag, 'data-volume-id'),
            offset: readHtmlAttribute(tag, 'data-offset'),
            limit: readHtmlAttribute(tag, 'data-limit'),
        }));
    const isVolumeGroup = (group: { volumeId: string }): boolean => {
        if (!group.volumeId) {
            return false;
        }
        const volumeId = Number(group.volumeId);
        return Number.isInteger(volumeId) && volumeId >= 0;
    };
    const hasVolumeGroups = groups.some(isVolumeGroup);

    if (hasVolumeGroups) {
        for (const group of groups) {
            if (isVolumeGroup(group)) {
                let offset = 0;
                while (true) {
                    const page = await fetchPage({
                        volume_id: group.volumeId,
                        offset: String(offset),
                        limit: String(XTRUYEN_PAGE_LIMIT),
                    });
                    mergePage(page);
                    if (page.count < XTRUYEN_PAGE_LIMIT) {
                        break;
                    }
                    offset += XTRUYEN_PAGE_LIMIT;
                    await delay(XTRUYEN_WAVE_DELAY_MS);
                }
            } else {
                mergePage(
                    await fetchPage({
                        offset: group.offset || '0',
                        limit: group.limit || '100',
                    }),
                );
            }
        }
    } else {
        const groupEnds = groups
            .map((group) => {
                const offset = Number(group.offset);
                const limit = Number(group.limit);
                return Number.isFinite(offset) && offset >= 0
                    ? offset + (Number.isFinite(limit) && limit > 0 ? limit : 100)
                    : 0;
            })
            .filter((value) => value > 0);
        const maxEnd = groupEnds.length > 0 ? Math.max(...groupEnds) : null;
        await fetchOffsetPages(maxEnd);
    }

    if (chapters.length === 0) {
        throw new BadGatewayException('Trang nguồn trả danh sách chương rỗng.');
    }

    return { chapters, vipCount: 0 };
}

function readHtmlAttribute(tag: string, name: string): string {
    const match = new RegExp(`\\b${name}\\s*=\\s*(?:"([^"]*)"|'([^']*)')`, 'i').exec(tag);
    return decodeHtmlEntities(match?.[1] ?? match?.[2] ?? '').trim();
}

function wikicvRotateSize(html: string): number {
    const match = /function\s+fuzzySign\s*\(\s*text\s*\)\s*\{\s*return\s+text\.substring\((\d+)\)/i.exec(html);
    const size = match ? Number(match[1]) : Number.NaN;
    return Number.isInteger(size) && size >= 0 ? size : WIKICV_DEFAULT_ROTATE;
}

function wikicvChapterSign(signKey: string, start: number, size: number, rotateSize: number): string {
    const raw = `${signKey}${start}${size}`;
    const rotated = raw.length > rotateSize ? raw.slice(rotateSize) + raw.slice(0, rotateSize) : raw;
    return createHash('sha256').update(rotated, 'utf8').digest('hex');
}

function matchOrThrow(html: string, pattern: RegExp, label: string): string {
    const match = pattern.exec(html);
    if (!match) {
        throw new BadGatewayException(`Không đọc được ${label} từ trang truyện.`);
    }
    return match[1];
}

function decodeHtmlEntities(value: string): string {
    return value
        .replace(/&amp;/g, '&')
        .replace(/&lt;/g, '<')
        .replace(/&gt;/g, '>')
        .replace(/&quot;/g, '"')
        .replace(/&#0*39;/g, "'")
        .replace(/&#x27;/gi, "'")
        .replace(/&nbsp;/g, ' ');
}

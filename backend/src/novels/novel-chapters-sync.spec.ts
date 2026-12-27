import { createHash } from 'crypto';
import { fetchFreeChapterList } from './novel-chapters-sync';

function rotate(value: string, size: number): string {
    return value.length > size ? value.slice(size) + value.slice(0, size) : value;
}

describe('fetchFreeChapterList (wikicv)', () => {
    const originalFetch = global.fetch;

    afterEach(() => {
        global.fetch = originalFetch;
    });

    it('signs the chapter list with the fuzzySign rotation from the page', async () => {
        const pageHtml = `
            <script>
                var bookId = "6a7b8c9d";
                function fuzzySign(text) {
                    return text.substring(58) + text.substring(0, 58);
                }
                var signKey = "0123456789abcdef";
            </script>`;
        const indexHtml = '<a href="/truyen/truyen-a/chuong-1-abc">Chương 1</a>';
        const requested: string[] = [];

        global.fetch = jest.fn(async (input: string | URL | Request) => {
            const url = String(input);
            requested.push(url);
            const body = url.includes('/book/index?') ? indexHtml : pageHtml;
            return { ok: true, status: 200, text: async () => body } as Response;
        }) as typeof fetch;

        const result = await fetchFreeChapterList('https://wikicv.org/truyen/truyen-a');

        expect(result.chapters).toEqual([{ siteId: '/truyen/truyen-a/chuong-1-abc', title: 'Chương 1' }]);
        const expectedSign = createHash('sha256').update(rotate('0123456789abcdef0501', 58), 'utf8').digest('hex');
        expect(requested[1]).toContain(`sign=${expectedSign}`);
    });
});

describe('fetchFreeChapterList (xtruyen)', () => {
    const originalFetch = global.fetch;

    afterEach(() => {
        global.fetch = originalFetch;
    });

    it('reads post id and chapters from the chapter list api', async () => {
        const pageHtml = `
            <section id="chapterListSection" data-post-id="8899427" data-slug="truyen-a">
                <details class="chap-group xt-chap-group" open data-volume-id="-1" data-offset="0" data-limit="100"></details>
            </section>`;
        const apiPayload = {
            ok: true,
            items: [
                {
                    id: 1,
                    slug: 'chuong-1',
                    title: 'Chương 1: Mở đầu',
                    url: '/truyen/truyen-a/chuong-1/',
                },
                {
                    id: 2,
                    slug: 'chuong-2',
                    title: 'Chương 2: Tiếp theo',
                    url: '/truyen/truyen-a/chuong-2/',
                },
            ],
        };
        const requested: string[] = [];

        global.fetch = jest.fn(async (input: string | URL | Request) => {
            const url = String(input);
            requested.push(url);
            const body = url.includes('/api/web/chapters?') ? JSON.stringify(apiPayload) : pageHtml;
            return { ok: true, status: 200, text: async () => body } as Response;
        }) as typeof fetch;

        const result = await fetchFreeChapterList('https://xtruyen.vn/truyen/truyen-a/');

        expect(result).toEqual({
            chapters: [
                { siteId: '/truyen/truyen-a/chuong-1/', title: 'Chương 1: Mở đầu' },
                { siteId: '/truyen/truyen-a/chuong-2/', title: 'Chương 2: Tiếp theo' },
            ],
            vipCount: 0,
        });
        expect(requested).toHaveLength(2);
        expect(requested[1]).toContain('/api/web/chapters?');
        expect(requested[1]).toContain('post_id=8899427');
        expect(requested[1]).toContain('order=asc');
        expect(requested[1]).toContain('slug=truyen-a');
        expect(requested[1]).toContain('limit=200');
    });
});

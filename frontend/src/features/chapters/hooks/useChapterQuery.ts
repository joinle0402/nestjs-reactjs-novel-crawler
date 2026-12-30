import { useQuery } from '@tanstack/react-query';
import { getChapter } from '@/features/chapters/api/chaptersApi.ts';
import { chapterKeys } from '@/features/chapters/hooks/useChaptersQuery.ts';
import { JobStatus } from '@/shared/types/jobStatus.ts';

export function useChapterQuery(
    id: number | undefined,
    extras?: { refetchInterval?: number | false },
) {
    return useQuery({
        queryKey: chapterKeys.detail(id ?? 0),
        queryFn: () => getChapter(id!),
        enabled: Number.isFinite(id) && (id ?? 0) > 0,
        refetchInterval: (query) => {
            if (extras?.refetchInterval !== undefined) {
                return extras.refetchInterval;
            }
            const data = query.state.data;
            return data?.ttsStatus === JobStatus.PROCESSING ? 2000 : false;
        },
    });
}

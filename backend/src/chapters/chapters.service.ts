import { HttpStatus, Injectable, Logger } from '@nestjs/common';
import { Chapter } from './chapters.entity';
import { LessThan, MoreThan, Not, Repository } from 'typeorm';
import { InjectRepository } from '@nestjs/typeorm';
import { NovelsService } from 'src/novels/novels.service';
import { DriveService } from 'src/drive/drive.service';
import { removeChapterMp3File } from 'src/novels/novel-folder';
import { throwIf, throwUnless } from 'src/common/utils/throw-if';
import { JobStatus } from 'src/common/enums/job-status.enum';
import { ListChaptersQuery } from './dtos/requests/list-chapters.query';
import { CreateChapterRequest } from './dtos/requests/create-chapter.request';
import { UpdateChapterRequest } from './dtos/requests/update-chapter.request';
import { paginated, PaginatedResponse } from 'src/common/dtos/paginated.response';
import { ChapterDetailResponse, ChapterNeighbor } from './dtos/responses/chapter-detail.response';

export type ChapterListItem = {
    id: number;
    novelId: number;
    chapterSiteId: string;
    source: Chapter['source'];
    chapterNumber: number;
    title: string;
    crawlStatus: Chapter['crawlStatus'];
    ttsStatus: Chapter['ttsStatus'];
    mp3Path: string | null;
    hasMp3: boolean;
    hasPartialMp3: boolean;
    hasBgm: boolean;
    ttsCharsTotal: number;
    ttsCharsDone: number;
};

@Injectable()
export class ChaptersService {
    private readonly logger = new Logger(ChaptersService.name);

    constructor(
        @InjectRepository(Chapter)
        private readonly chaptersRepository: Repository<Chapter>,
        private readonly novelsService: NovelsService,
        private readonly driveService: DriveService,
    ) { }

    async findByNovel(novelId: number, query: ListChaptersQuery): Promise<PaginatedResponse<ChapterListItem>> {
        await this.novelsService.findOne(novelId);

        let page = query.page ?? 1;
        const limit = query.limit ?? 15;

        const qb = this.chaptersRepository
            .createQueryBuilder('chapter')
            .select([
                'chapter.id',
                'chapter.novelId',
                'chapter.chapterSiteId',
                'chapter.source',
                'chapter.chapterNumber',
                'chapter.title',
                'chapter.crawlStatus',
                'chapter.ttsStatus',
                'chapter.mp3Path',
                'chapter.partialMp3Path',
                'chapter.hasBgm',
                'chapter.ttsCharsTotal',
                'chapter.ttsCharsDone',
            ])
            .where('chapter.novelId = :novelId', { novelId })
            .orderBy('chapter.chapterNumber', 'ASC');

        const titleQuery = query.q?.trim();
        if (titleQuery) {
            const escaped = titleQuery.replace(/[\\%_]/g, (char) => `\\${char}`);
            qb.andWhere('chapter.title LIKE :titleQuery', { titleQuery: `%${escaped}%` });
        }
        if (query.crawlStatus) {
            qb.andWhere('chapter.crawlStatus = :crawlStatus', { crawlStatus: query.crawlStatus });
        }
        if (query.ttsStatus) {
            qb.andWhere('chapter.ttsStatus = :ttsStatus', { ttsStatus: query.ttsStatus });
        }
        if (query.hasMp3 === true) {
            qb.andWhere("chapter.mp3Path IS NOT NULL AND chapter.mp3Path <> ''");
        } else if (query.hasMp3 === false) {
            qb.andWhere("(chapter.mp3Path IS NULL OR chapter.mp3Path = '')");
        }
        if (query.onDrive !== undefined) {
            const onDriveNumbers = await this.driveService.getOnDriveChapterNumbers(novelId);
            if (onDriveNumbers === null) {
                // Không kiểm tra được Drive: coi như không có chương nào "đã trên Drive"
                if (query.onDrive === true) {
                    return paginated([], 0, page, limit);
                }
            } else if (query.onDrive === true) {
                if (onDriveNumbers.length === 0) {
                    return paginated([], 0, page, limit);
                }
                qb.andWhere('chapter.chapterNumber IN (:...onDriveNumbers)', { onDriveNumbers });
            } else {
                qb.andWhere("chapter.mp3Path IS NOT NULL AND chapter.mp3Path <> ''");
                if (onDriveNumbers.length > 0) {
                    qb.andWhere('chapter.chapterNumber NOT IN (:...onDriveNumbers)', { onDriveNumbers });
                }
            }
        }

        if (query.focusChapterId) {
            const focus = await this.chaptersRepository.findOne({
                where: { id: query.focusChapterId, novelId },
                select: ['id', 'chapterNumber'],
            });
            if (focus) {
                const before = await qb
                    .clone()
                    .andWhere('chapter.chapterNumber <= :focusChapterNumber', {
                        focusChapterNumber: focus.chapterNumber,
                    })
                    .getCount();
                if (before > 0) {
                    page = Math.ceil(before / limit);
                }
            }
        }

        const [rows, total] = await qb.skip((page - 1) * limit).take(limit).getManyAndCount();

        return paginated(
            rows.map((chapter) => this.toListItem(chapter)),
            total,
            page,
            limit,
        );
    }

    async findById(id: number): Promise<ChapterDetailResponse> {
        const model = await this.chaptersRepository.findOne({ where: { id } });
        throwUnless(model, `Không tìm thấy chương với id ${id}`, HttpStatus.NOT_FOUND);

        const [prev, next] = await Promise.all([this.findNeighbor(model, 'prev'), this.findNeighbor(model, 'next')]);

        return {
            id: model.id,
            novelId: model.novelId,
            chapterSiteId: model.chapterSiteId,
            source: model.source,
            chapterNumber: model.chapterNumber,
            title: model.title,
            content: model.content,
            mp3Path: model.mp3Path,
            hasMp3: Boolean(model.mp3Path),
            hasPartialMp3: Boolean(model.partialMp3Path),
            hasBgm: Boolean(model.hasBgm),
            crawledAt: model.crawledAt,
            crawlStatus: model.crawlStatus,
            ttsStatus: model.ttsStatus,
            ttsCharsTotal: model.ttsCharsTotal,
            ttsCharsDone: model.ttsCharsDone,
            createdAt: model.createdAt,
            updatedAt: model.updatedAt,
            prev,
            next,
        };
    }

    async findByNovelAndNumber(novelId: number, chapterNumber: number): Promise<ChapterDetailResponse> {
        const model = await this.chaptersRepository.findOne({
            where: { novelId, chapterNumber },
        });
        throwUnless(model, `Không tìm thấy chương ${chapterNumber} của truyện ${novelId}`, HttpStatus.NOT_FOUND);
        return this.findById(model.id);
    }

    async create(request: CreateChapterRequest): Promise<ChapterDetailResponse> {
        await this.novelsService.findOne(request.novelId);

        const chapterSiteId = (request.chapterSiteId?.trim() || String(request.chapterNumber)).slice(0, 191);
        await this.assertSiteIdAvailable(request.novelId, chapterSiteId);

        const content = this.normalizeContent(request.content);
        const model = this.chaptersRepository.create({
            novelId: request.novelId,
            chapterSiteId,
            chapterNumber: request.chapterNumber,
            title: request.title.trim(),
            content,
            ...this.crawlFieldsForContent(content),
        });
        const saved = await this.chaptersRepository.save(model);
        return this.findById(saved.id);
    }

    async update(id: number, request: UpdateChapterRequest): Promise<ChapterDetailResponse> {
        const model = await this.chaptersRepository.findOne({ where: { id } });
        throwUnless(model, `Không tìm thấy chương với id ${id}`, HttpStatus.NOT_FOUND);

        if (request.chapterSiteId !== undefined) {
            const chapterSiteId = request.chapterSiteId.trim().slice(0, 191);
            throwUnless(chapterSiteId, 'chapterSiteId không được để trống', HttpStatus.BAD_REQUEST);
            await this.assertSiteIdAvailable(model.novelId, chapterSiteId, id);
            model.chapterSiteId = chapterSiteId;
        }
        if (request.chapterNumber !== undefined) {
            model.chapterNumber = request.chapterNumber;
        }
        if (request.title !== undefined) {
            model.title = request.title.trim();
        }
        if (request.content !== undefined) {
            const content = this.normalizeContent(request.content);
            model.content = content;
            Object.assign(model, this.crawlFieldsForContent(content));
        }
        if (request.hasBgm !== undefined) {
            model.hasBgm = request.hasBgm;
        }

        await this.chaptersRepository.save(model);
        return this.findById(id);
    }

    private normalizeContent(content: string | null | undefined): string | null {
        if (content === undefined || content === null) {
            return null;
        }
        const trimmed = content.trim();
        return trimmed ? trimmed : null;
    }

    private crawlFieldsForContent(content: string | null): Partial<Pick<Chapter, 'crawlStatus' | 'crawledAt'>> {
        if (!content) {
            return {};
        }
        return {
            crawlStatus: JobStatus.COMPLETED,
            crawledAt: new Date(),
        };
    }

    async delete(id: number): Promise<void> {
        const model = await this.chaptersRepository.findOne({ where: { id } });
        throwUnless(model, `Không tìm thấy chương với id ${id}`, HttpStatus.NOT_FOUND);
        await this.chaptersRepository.remove(model);
        try {
            removeChapterMp3File(model.mp3Path);
            removeChapterMp3File(model.partialMp3Path);
        } catch (error) {
            // Xoá file lỗi (file đang mở, quyền...) không được làm hỏng thao tác xoá chương trong DB.
            this.logger.warn(`Không xoá được file MP3 của chương ${id}: ${error instanceof Error ? error.message : String(error)}`);
        }
    }

    private async assertSiteIdAvailable(novelId: number, chapterSiteId: string, excludeId?: number): Promise<void> {
        const existing = await this.chaptersRepository.findOne({
            where: {
                novelId,
                chapterSiteId,
                ...(excludeId ? { id: Not(excludeId) } : {}),
            },
            select: { id: true },
        });
        throwIf(existing, `Chương với chapterSiteId "${chapterSiteId}" đã tồn tại trong truyện này`, HttpStatus.CONFLICT);
    }

    async getMp3Path(id: number): Promise<{ id: number; mp3Path: string }> {
        const model = await this.chaptersRepository.findOne({
            where: { id },
            select: { id: true, mp3Path: true },
        });
        throwUnless(model, `Không tìm thấy chương với id ${id}`, HttpStatus.NOT_FOUND);
        throwUnless(model.mp3Path, 'Chương chưa có file MP3', HttpStatus.NOT_FOUND);
        return { id: model.id, mp3Path: model.mp3Path };
    }

    async getAudioSource(id: number): Promise<{
        id: number;
        mp3Path: string | null;
        partialMp3Path: string | null;
        ttsStatus: JobStatus;
    }> {
        const model = await this.chaptersRepository.findOne({
            where: { id },
            select: { id: true, mp3Path: true, partialMp3Path: true, ttsStatus: true },
        });
        throwUnless(model, `Không tìm thấy chương với id ${id}`, HttpStatus.NOT_FOUND);
        return {
            id: model.id,
            mp3Path: model.mp3Path,
            partialMp3Path: model.partialMp3Path,
            ttsStatus: model.ttsStatus,
        };
    }

    private async findNeighbor(chapter: Chapter, direction: 'prev' | 'next'): Promise<ChapterNeighbor | null> {
        const neighbor = await this.chaptersRepository.findOne({
            where: {
                novelId: chapter.novelId,
                chapterNumber: direction === 'prev' ? LessThan(chapter.chapterNumber) : MoreThan(chapter.chapterNumber),
            },
            order: { chapterNumber: direction === 'prev' ? 'DESC' : 'ASC' },
            select: {
                id: true,
                chapterNumber: true,
                title: true,
                mp3Path: true,
                partialMp3Path: true,
                hasBgm: true,
            },
        });
        if (!neighbor) {
            return null;
        }
        return {
            id: neighbor.id,
            chapterNumber: neighbor.chapterNumber,
            title: neighbor.title,
            hasMp3: Boolean(neighbor.mp3Path),
            hasPartialMp3: Boolean(neighbor.partialMp3Path),
            hasBgm: Boolean(neighbor.hasBgm),
        };
    }

    private toListItem(chapter: Chapter): ChapterListItem {
        return {
            id: chapter.id,
            novelId: chapter.novelId,
            chapterSiteId: chapter.chapterSiteId,
            source: chapter.source,
            chapterNumber: chapter.chapterNumber,
            title: chapter.title,
            crawlStatus: chapter.crawlStatus,
            ttsStatus: chapter.ttsStatus,
            mp3Path: chapter.mp3Path,
            hasMp3: Boolean(chapter.mp3Path),
            hasPartialMp3: Boolean(chapter.partialMp3Path),
            hasBgm: Boolean(chapter.hasBgm),
            ttsCharsTotal: chapter.ttsCharsTotal,
            ttsCharsDone: chapter.ttsCharsDone,
        };
    }
}

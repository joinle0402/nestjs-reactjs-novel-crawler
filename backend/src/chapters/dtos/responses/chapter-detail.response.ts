import { ApiProperty, ApiPropertyOptional } from '@nestjs/swagger';
import { JobStatus } from 'src/common/enums/job-status.enum';
import { CHAPTER_SOURCES } from '../../chapters.entity';
import type { ChapterSource } from '../../chapters.entity';

export class ChapterNeighbor {
    @ApiProperty()
    id!: number;

    @ApiProperty()
    chapterNumber!: number;

    @ApiProperty()
    title!: string;

    @ApiProperty({ description: 'Chapter kế bên đã có mp3_path' })
    hasMp3!: boolean;

    @ApiProperty({ description: 'Chapter kế bên đang có MP3 tạm nghe sớm' })
    hasPartialMp3!: boolean;

    @ApiProperty({ description: 'MP3 của chapter kế bên đã trộn sẵn nhạc nền' })
    hasBgm!: boolean;
}

export class ChapterDetailResponse {
    @ApiProperty()
    id!: number;

    @ApiProperty()
    novelId!: number;

    @ApiProperty()
    chapterSiteId!: string;

    @ApiProperty({ enum: CHAPTER_SOURCES, description: 'Nguồn đã cào chương này' })
    source!: ChapterSource;

    @ApiProperty()
    chapterNumber!: number;

    @ApiProperty()
    title!: string;

    @ApiPropertyOptional({ nullable: true })
    content!: string | null;

    @ApiPropertyOptional({ nullable: true })
    mp3Path!: string | null;

    @ApiProperty()
    hasMp3!: boolean;

    @ApiProperty({ description: 'Đang TTS nhưng đã đủ phần đầu để nghe sớm' })
    hasPartialMp3!: boolean;

    @ApiProperty({ description: 'MP3 của chapter đã trộn sẵn nhạc nền' })
    hasBgm!: boolean;

    @ApiProperty()
    crawledAt!: Date;

    @ApiProperty({ enum: JobStatus })
    crawlStatus!: JobStatus;

    @ApiProperty({ enum: JobStatus })
    ttsStatus!: JobStatus;

    @ApiProperty()
    ttsCharsTotal!: number;

    @ApiProperty()
    ttsCharsDone!: number;

    @ApiProperty()
    createdAt!: Date;

    @ApiProperty()
    updatedAt!: Date;

    @ApiPropertyOptional({ type: ChapterNeighbor, nullable: true })
    prev!: ChapterNeighbor | null;

    @ApiPropertyOptional({ type: ChapterNeighbor, nullable: true })
    next!: ChapterNeighbor | null;
}

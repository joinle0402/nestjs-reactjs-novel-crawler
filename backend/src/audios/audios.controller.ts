import { Controller, Get, NotFoundException, Param, ParseIntPipe, Req, Res } from '@nestjs/common';
import { ApiOperation, ApiProduces, ApiResponse, ApiTags } from '@nestjs/swagger';
import type { Request, Response } from 'express';
import { AudiosService } from './audios.service';
import { ChaptersService } from 'src/chapters/chapters.service';
import { JobStatus } from 'src/common/enums/job-status.enum';

@ApiTags('Audios')
@Controller('audios')
export class AudiosController {
    constructor(
        private readonly audioService: AudiosService,
        private readonly chaptersService: ChaptersService,
    ) { }

    @Get('chapters/:chapterId')
    @ApiOperation({ summary: 'Stream MP3 chương (hỗ trợ HTTP Range / 206)' })
    @ApiProduces('audio/mpeg')
    @ApiResponse({ status: 200, description: 'Toàn bộ file' })
    @ApiResponse({ status: 206, description: 'Partial Content' })
    async streamChapterAudio(@Param('chapterId', ParseIntPipe) chapterId: number, @Req() request: Request, @Res() response: Response): Promise<void> {
        const chapter = await this.chaptersService.getMp3Path(chapterId);
        const absolutePath = this.audioService.resolveSafePath(chapter.mp3Path);
        await this.audioService.streamFile(absolutePath, request, response);
    }

    @Get('chapters/:chapterId/live')
    @ApiOperation({ summary: 'Stream MP3 chương đang TTS (file partial lớn dần), fallback file final nếu đã xong' })
    @ApiProduces('audio/mpeg')
    @ApiResponse({ status: 200, description: 'Stream liên tục tới khi chương hoàn tất' })
    async streamChapterLiveAudio(
        @Param('chapterId', ParseIntPipe) chapterId: number,
        @Req() request: Request,
        @Res() response: Response,
    ): Promise<void> {
        const source = await this.chaptersService.getAudioSource(chapterId);
        if (source.mp3Path) {
            const absolutePath = this.audioService.resolveSafePath(source.mp3Path);
            await this.audioService.streamFile(absolutePath, request, response);
            return;
        }
        if (!source.partialMp3Path) {
            throw new NotFoundException('Chương chưa có audio để phát');
        }
        let absolutePath: string;
        try {
            absolutePath = this.audioService.resolveSafePath(source.partialMp3Path);
        } catch (error) {
            // Worker vừa đổi partial -> final trong lúc request bắt đầu.
            const latest = await this.chaptersService.getAudioSource(chapterId);
            if (!latest.mp3Path) {
                throw error;
            }
            const finalPath = this.audioService.resolveSafePath(latest.mp3Path);
            await this.audioService.streamFile(finalPath, request, response);
            return;
        }
        try {
            await this.audioService.streamGrowingFile(absolutePath, response, async () => {
                const latest = await this.chaptersService.getAudioSource(chapterId);
                return (
                    latest.ttsStatus !== JobStatus.PROCESSING ||
                    !latest.partialMp3Path ||
                    Boolean(latest.mp3Path)
                );
            });
        } catch (error) {
            if (response.headersSent) {
                if (!response.writableEnded) {
                    response.end();
                }
                return;
            }
            // Worker vừa đổi partial -> final (hoặc xoá partial khi dừng/lỗi).
            const latest = await this.chaptersService.getAudioSource(chapterId);
            if (!latest.mp3Path) {
                throw new NotFoundException('Chương chưa có audio để phát');
            }
            const finalPath = this.audioService.resolveSafePath(latest.mp3Path);
            await this.audioService.streamFile(finalPath, request, response);
        }
    }
}

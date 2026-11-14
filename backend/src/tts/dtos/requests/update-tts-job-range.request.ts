import { ApiPropertyOptional } from '@nestjs/swagger';
import { IsIn, IsOptional, IsString, MaxLength } from 'class-validator';
import { TTS_SCOPES, type TtsScope } from '../../entities/tts-job.entity';

export class UpdateTtsJobRangeRequest {
    @IsOptional()
    @IsIn(TTS_SCOPES)
    @ApiPropertyOptional({ enum: TTS_SCOPES, description: 'Thiếu thì giữ scope hiện tại của job' })
    scope?: TtsScope;

    @IsOptional()
    @IsString()
    @MaxLength(2000)
    @ApiPropertyOptional({
        description: 'Bắt buộc khi scope=chapters. Cùng format console: 10 | 5-10 | 1,2,5 | all',
    })
    chapterRange?: string;
}

import { ApiProperty } from '@nestjs/swagger';

export class TtsVoiceOption {
    @ApiProperty()
    id!: string;

    @ApiProperty()
    label!: string;
}

export class TtsEngineOption {
    @ApiProperty({ example: 'vieneu' })
    id!: string;

    @ApiProperty()
    label!: string;

    @ApiProperty({ description: 'false với engine offline: tốc độ % không đổi nhịp đọc' })
    rateApplies!: boolean;

    @ApiProperty({ type: [TtsVoiceOption] })
    voices!: TtsVoiceOption[];
}

export class TtsSettingsResponse {
    @ApiProperty({ example: 'vieneu' })
    engine!: string;

    @ApiProperty()
    voice!: string;

    @ApiProperty({ example: '+50%' })
    rate!: string;

    @ApiProperty()
    bgmEnabled!: boolean;

    @ApiProperty({ example: 10, description: 'Số phút giữ engine offline ấm; 0 = không tự tắt' })
    engineIdleMinutes!: number;

    @ApiProperty({ example: false, description: 'true = giữ engine offline ấm cho lần sau; false = tắt ngay khi xong việc' })
    keepEngineWarm!: boolean;

    @ApiProperty({ type: [TtsVoiceOption] })
    voices!: TtsVoiceOption[];

    @ApiProperty({ type: [TtsEngineOption] })
    engines!: TtsEngineOption[];
}

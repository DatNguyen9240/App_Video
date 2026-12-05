import {
  Body,
  Controller,
  Delete,
  Get,
  Headers,
  Param,
  ParseEnumPipe,
  Patch,
  Post,
  Put,
} from '@nestjs/common';
import { ApiOperation, ApiTags } from '@nestjs/swagger';
import { Platform } from '../common/enums';
import { IsBoolean, IsOptional, IsString } from 'class-validator';
import { SettingsService } from './settings.service';
import { DEFAULT_USER_ID } from '../common/constants';

export class SavePlatformConfigBodyDto {
  @IsOptional()
  @IsString()
  id?: string;

  @IsOptional()
  @IsString()
  label?: string;

  @IsString()
  appId: string;

  @IsOptional()
  @IsString()
  appSecret?: string;

  @IsOptional()
  @IsString()
  redirectUri?: string;

  @IsOptional()
  @IsBoolean()
  isActive?: boolean;
}

@ApiTags('Settings')
@Controller('settings')
export class SettingsController {
  constructor(private readonly settingsService: SettingsService) {}

  @Get('platform-configs')
  @ApiOperation({ summary: 'List OAuth App configurations (multi-profile DB + .env fallback)' })
  getPlatformConfigs(@Headers('x-user-id') userIdHeader?: string) {
    return this.settingsService.getPlatformConfigs(userIdHeader || DEFAULT_USER_ID);
  }

  @Put('platform-configs/:platform')
  @ApiOperation({ summary: 'Save or add OAuth App profile in DB (encrypted)' })
  upsertPlatformConfig(
    @Param('platform', new ParseEnumPipe(Platform)) platform: Platform,
    @Body() dto: SavePlatformConfigBodyDto,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.upsertPlatformConfig(
      userIdHeader || DEFAULT_USER_ID,
      platform,
      dto,
    );
  }

  @Post('platform-configs/:platform')
  @ApiOperation({ summary: 'Add or update OAuth App profile in DB (encrypted)' })
  createPlatformConfig(
    @Param('platform', new ParseEnumPipe(Platform)) platform: Platform,
    @Body() dto: SavePlatformConfigBodyDto,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.upsertPlatformConfig(
      userIdHeader || DEFAULT_USER_ID,
      platform,
      dto,
    );
  }

  @Patch('platform-configs/:platform/:id/activate')
  @ApiOperation({ summary: 'Set a saved DB OAuth App profile as active for a platform' })
  activatePlatformConfig(
    @Param('platform', new ParseEnumPipe(Platform)) platform: Platform,
    @Param('id') id: string,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.activatePlatformConfig(
      userIdHeader || DEFAULT_USER_ID,
      platform,
      id,
    );
  }

  @Post('platform-configs/:platform/use-env')
  @ApiOperation({ summary: 'Switch active OAuth App back to .env fallback without deleting saved DB profiles' })
  useEnvPlatformConfig(
    @Param('platform', new ParseEnumPipe(Platform)) platform: Platform,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.useEnvPlatformConfig(
      userIdHeader || DEFAULT_USER_ID,
      platform,
    );
  }

  @Delete('platform-configs/:platform/:id')
  @ApiOperation({ summary: 'Delete a single saved DB OAuth App profile' })
  deletePlatformProfile(
    @Param('platform', new ParseEnumPipe(Platform)) platform: Platform,
    @Param('id') id: string,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.deletePlatformConfig(
      userIdHeader || DEFAULT_USER_ID,
      platform,
      id,
    );
  }

  @Delete('platform-configs/:platform')
  @ApiOperation({ summary: 'Delete DB OAuth App overrides and revert to .env' })
  deletePlatformConfig(
    @Param('platform', new ParseEnumPipe(Platform)) platform: Platform,
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.deletePlatformConfig(
      userIdHeader || DEFAULT_USER_ID,
      platform,
    );
  }

  @Get('drive-sync')
  @ApiOperation({ summary: 'Get workspace-synced Google Drive folder configuration' })
  getDriveSyncConfig(@Headers('x-user-id') userIdHeader?: string) {
    return this.settingsService.getDriveSyncConfig(userIdHeader || DEFAULT_USER_ID);
  }

  @Put('drive-sync')
  @ApiOperation({ summary: 'Save workspace-synced Google Drive folder configuration' })
  saveDriveSyncConfig(
    @Body() body: { memeFolderId?: string; bgFolderId?: string; autoUploadAfterRender?: boolean },
    @Headers('x-user-id') userIdHeader?: string,
  ) {
    return this.settingsService.saveDriveSyncConfig(userIdHeader || DEFAULT_USER_ID, body || {});
  }
}

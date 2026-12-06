import {
  Body,
  Controller,
  Delete,
  ForbiddenException,
  Get,
  Headers,
  Param,
  ParseEnumPipe,
  Patch,
  Post,
  Put,
  ServiceUnavailableException,
  UnauthorizedException,
} from '@nestjs/common';
import * as crypto from 'crypto';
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

export class SupabaseBootstrapBodyDto {
  @IsOptional()
  @IsString()
  password?: string;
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

  private readSupabaseEnv() {
    const url = (process.env.SUPABASE_URL || '').trim().replace(/\/+$/, '');
    const serviceKey = (
      process.env.SUPABASE_SERVICE_ROLE_KEY ||
      process.env.SUPABASE_KEY ||
      ''
    ).trim();
    const workspace = (process.env.SUPABASE_WORKSPACE || 'default').trim() || 'default';

    if (!url || !serviceKey) {
      throw new ServiceUnavailableException(
        'SUPABASE_URL hoặc SUPABASE_SERVICE_ROLE_KEY chưa được cấu hình trên Railway.',
      );
    }
    return { url, serviceKey, workspace };
  }

  @Get('supabase-session')
  @ApiOperation({ summary: 'Get per-account Supabase credentials and workspace for authenticated JWT user' })
  getSupabaseSession(@Headers('x-user-id') userIdHeader?: string) {
    const uid = (userIdHeader || '').trim();
    if (!uid || uid === DEFAULT_USER_ID) {
      throw new UnauthorizedException(
        'Vui lòng đăng nhập tài khoản thật (JWT) để lấy cấu hình Supabase theo tài khoản.',
      );
    }
    const { url, serviceKey } = this.readSupabaseEnv();
    return {
      success: true,
      url,
      service_key: serviceKey,
      workspace: `user_${uid}`,
      user_id: uid,
    };
  }

  @Post('supabase-bootstrap')
  @ApiOperation({ summary: 'Unlock Supabase credentials from Railway env using STUDIO_BOOTSTRAP_PASSWORD' })
  unlockSupabaseBootstrap(
    @Body() body: SupabaseBootstrapBodyDto,
    @Headers('x-studio-password') headerPassword?: string,
  ) {
    const expected = (process.env.STUDIO_BOOTSTRAP_PASSWORD || '').trim();
    if (!expected) {
      throw new ForbiddenException(
        'STUDIO_BOOTSTRAP_PASSWORD is not configured on Railway.',
      );
    }

    const provided = (body?.password ?? headerPassword ?? '').trim();
    const expectedBuf = Buffer.from(expected, 'utf8');
    const providedBuf = Buffer.from(provided, 'utf8');
    const matches =
      providedBuf.length === expectedBuf.length &&
      crypto.timingSafeEqual(providedBuf, expectedBuf);

    if (!matches) {
      throw new UnauthorizedException('Sai mật khẩu Studio Bootstrap.');
    }

    const { url, serviceKey, workspace } = this.readSupabaseEnv();
    return {
      success: true,
      url,
      service_key: serviceKey,
      workspace,
    };
  }
}

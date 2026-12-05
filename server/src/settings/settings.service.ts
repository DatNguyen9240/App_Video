import { Injectable, BadRequestException } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Platform } from '../common/enums';
import { PrismaService } from '../prisma/prisma.service';
import { EncryptionService } from '../common/services/encryption.service';

export interface ResolvedPlatformCredentials {
  appId: string;
  appSecret: string;
  redirectUri: string;
  source: 'DATABASE' | 'ENV';
}

export interface UpsertPlatformConfigDto {
  id?: string;
  label?: string;
  appId: string;
  appSecret?: string;
  redirectUri?: string;
  isActive?: boolean;
}

const SUPPORTED_PLATFORMS: Platform[] = [
  Platform.FACEBOOK,
  Platform.YOUTUBE,
  Platform.THREADS,
  Platform.TIKTOK,
];

@Injectable()
export class SettingsService {
  constructor(
    private readonly prisma: PrismaService,
    private readonly configService: ConfigService,
    private readonly encryptionService: EncryptionService,
  ) { }

  private getEnvDefaults(platform: Platform): {
    appId?: string;
    appSecret?: string;
    redirectUri?: string;
  } {
    switch (platform) {
      case Platform.FACEBOOK:
        return {
          appId: this.configService.get<string>('META_APP_ID'),
          appSecret: this.configService.get<string>('META_APP_SECRET'),
          redirectUri: this.configService.get<string>('META_OAUTH_REDIRECT_URI'),
        };
      case Platform.YOUTUBE:
        return {
          appId: this.configService.get<string>('GOOGLE_CLIENT_ID'),
          appSecret: this.configService.get<string>('GOOGLE_CLIENT_SECRET'),
          redirectUri: this.configService.get<string>('GOOGLE_OAUTH_REDIRECT_URI'),
        };
      case Platform.THREADS:
        return {
          appId:
            this.configService.get<string>('THREADS_APP_ID') ||
            this.configService.get<string>('META_APP_ID'),
          appSecret:
            this.configService.get<string>('THREADS_APP_SECRET') ||
            this.configService.get<string>('META_APP_SECRET'),
          redirectUri: this.configService.get<string>(
            'THREADS_OAUTH_REDIRECT_URI',
            'http://localhost:3000/api/social-accounts/threads/callback',
          ),
        };
      case Platform.TIKTOK:
        return {
          appId: this.configService.get<string>('TIKTOK_CLIENT_KEY'),
          appSecret: this.configService.get<string>('TIKTOK_CLIENT_SECRET'),
          redirectUri: this.configService.get<string>(
            'TIKTOK_OAUTH_REDIRECT_URI',
            'http://localhost:3000/api/social-accounts/tiktok/callback',
          ),
        };
      default:
        return {};
    }
  }

  async getPlatformConfigs(userId: string) {
    const dbConfigs = await this.prisma.platformAppConfig.findMany({
      where: { userId },
      orderBy: [{ isActive: 'desc' }, { updatedAt: 'desc' }],
    });
    const grouped = new Map<string, typeof dbConfigs>();
    for (const cfg of dbConfigs) {
      const arr = grouped.get(cfg.platform) || [];
      arr.push(cfg);
      grouped.set(cfg.platform, arr);
    }

    return SUPPORTED_PLATFORMS.map((platform) => {
      const list = grouped.get(platform) || [];
      const envCfg = this.getEnvDefaults(platform);
      const hasEnv = Boolean(envCfg.appId && envCfg.appSecret);
      const envFallback = {
        appId: envCfg.appId || '',
        redirectUri: envCfg.redirectUri || '',
        hasSecret: Boolean(envCfg.appSecret),
        source: hasEnv ? ('ENV' as const) : ('UNCONFIGURED' as const),
      };

      const profiles = list.map((dbCfg, idx) => ({
        id: dbCfg.id,
        label: (dbCfg.label || '').trim() || `Hồ sơ #${idx + 1}`,
        platform,
        appId: dbCfg.appId,
        redirectUri: dbCfg.redirectUri || envCfg.redirectUri || '',
        hasSecret: Boolean(dbCfg.appSecretEncrypted),
        isActive: dbCfg.isActive,
        source: 'DATABASE' as const,
        updatedAt: dbCfg.updatedAt,
      }));

      const activeDb = profiles.find((p) => p.isActive) || null;

      if (activeDb) {
        return {
          ...activeDb,
          profiles,
          envFallback,
        };
      }

      return {
        id: null,
        label: hasEnv ? 'Mặc định (.env)' : '',
        platform,
        appId: envFallback.appId,
        redirectUri: envFallback.redirectUri,
        hasSecret: envFallback.hasSecret,
        isActive: hasEnv,
        source: envFallback.source,
        updatedAt: null,
        profiles,
        envFallback,
      };
    });
  }

  async upsertPlatformConfig(
    userId: string,
    platform: Platform,
    dto: UpsertPlatformConfigDto,
  ) {
    if (!SUPPORTED_PLATFORMS.includes(platform)) {
      throw new BadRequestException(`Unsupported platform: ${platform}`);
    }
    const cleanAppId = dto.appId?.trim();
    if (!cleanAppId) {
      throw new BadRequestException('appId / Client Key is required.');
    }

    let existing = null as Awaited<ReturnType<typeof this.prisma.platformAppConfig.findUnique>> | null;
    if (dto.id?.trim()) {
      existing = await this.prisma.platformAppConfig.findFirst({
        where: { id: dto.id.trim(), userId, platform },
      });
    }
    if (!existing) {
      existing = await this.prisma.platformAppConfig.findUnique({
        where: { userId_platform_appId: { userId, platform, appId: cleanAppId } },
      });
    }

    let appSecretEncrypted = existing?.appSecretEncrypted || '';
    if (dto.appSecret && dto.appSecret.trim()) {
      appSecretEncrypted = this.encryptionService.encrypt(dto.appSecret.trim());
    }

    if (!appSecretEncrypted) {
      throw new BadRequestException('appSecret / Client Secret is required when creating config.');
    }

    const shouldActivate = dto.isActive ?? true;
    if (shouldActivate) {
      await this.prisma.platformAppConfig.updateMany({
        where: { userId, platform, ...(existing ? { id: { not: existing.id } } : {}) },
        data: { isActive: false },
      });
    }

    const cleanLabel = dto.label?.trim() || existing?.label || null;
    if (!existing) {
      await this.prisma.ensureUserExists?.(userId);
    }
    const saved = existing
      ? await this.prisma.platformAppConfig.update({
        where: { id: existing.id },
        data: {
          label: cleanLabel,
          appId: cleanAppId,
          appSecretEncrypted,
          redirectUri: dto.redirectUri?.trim() || null,
          isActive: shouldActivate,
        },
      })
      : await this.prisma.platformAppConfig.create({
        data: {
          userId,
          platform,
          label: cleanLabel,
          appId: cleanAppId,
          appSecretEncrypted,
          redirectUri: dto.redirectUri?.trim() || null,
          isActive: shouldActivate,
        },
      });

    return {
      id: saved.id,
      label: saved.label || '',
      platform: saved.platform,
      appId: saved.appId,
      redirectUri: saved.redirectUri || '',
      hasSecret: true,
      isActive: saved.isActive,
      source: 'DATABASE' as const,
      updatedAt: saved.updatedAt,
    };
  }

  async activatePlatformConfig(userId: string, platform: Platform, id: string) {
    if (!SUPPORTED_PLATFORMS.includes(platform)) {
      throw new BadRequestException(`Unsupported platform: ${platform}`);
    }
    const target = await this.prisma.platformAppConfig.findFirst({
      where: { id, userId, platform },
    });
    if (!target) {
      throw new BadRequestException('OAuth profile not found for this platform.');
    }
    await this.prisma.platformAppConfig.updateMany({
      where: { userId, platform, id: { not: id } },
      data: { isActive: false },
    });
    const updated = await this.prisma.platformAppConfig.update({
      where: { id },
      data: { isActive: true },
    });
    return {
      id: updated.id,
      label: updated.label || '',
      platform: updated.platform,
      appId: updated.appId,
      isActive: updated.isActive,
      source: 'DATABASE' as const,
    };
  }

  async useEnvPlatformConfig(userId: string, platform: Platform) {
    if (!SUPPORTED_PLATFORMS.includes(platform)) {
      throw new BadRequestException(`Unsupported platform: ${platform}`);
    }
    await this.prisma.platformAppConfig.updateMany({
      where: { userId, platform },
      data: { isActive: false },
    });
    return { success: true, message: `${platform} switched to .env fallback (saved DB profiles preserved).` };
  }

  async deletePlatformConfig(userId: string, platform: Platform, id?: string) {
    if (id) {
      const target = await this.prisma.platformAppConfig.findFirst({
        where: { id, userId, platform },
      });
      if (!target) {
        return { success: true, message: 'Profile already removed.' };
      }
      await this.prisma.platformAppConfig.delete({ where: { id } });
      if (target.isActive) {
        const nextProfile = await this.prisma.platformAppConfig.findFirst({
          where: { userId, platform },
          orderBy: { updatedAt: 'desc' },
        });
        if (nextProfile) {
          await this.prisma.platformAppConfig.update({
            where: { id: nextProfile.id },
            data: { isActive: true },
          });
        }
      }
      return { success: true, message: `${platform} profile deleted.` };
    }

    await this.prisma.platformAppConfig.deleteMany({
      where: { userId, platform },
    });
    return { success: true, message: `${platform} DB config removed (reverted to .env if set).` };
  }

  /**
   * Resolves OAuth App credentials for a user & platform:
   * 1. Checks DB (`platform_app_configs`) for active user config.
   * 2. Falls back to `.env` via ConfigService.
   */
  async resolveCredentials(
    userId: string,
    platform: Platform,
  ): Promise<ResolvedPlatformCredentials | null> {
    const dbCfg = await this.prisma.platformAppConfig.findFirst({
      where: { userId, platform, isActive: true },
      orderBy: { updatedAt: 'desc' },
    });

    const envCfg = this.getEnvDefaults(platform);

    if (dbCfg && dbCfg.isActive && dbCfg.appId && dbCfg.appSecretEncrypted) {
      return {
        appId: dbCfg.appId,
        appSecret: this.encryptionService.decrypt(dbCfg.appSecretEncrypted),
        redirectUri: dbCfg.redirectUri || envCfg.redirectUri || '',
        source: 'DATABASE',
      };
    }

    if (envCfg.appId && envCfg.appSecret) {
      return {
        appId: envCfg.appId,
        appSecret: envCfg.appSecret,
        redirectUri: envCfg.redirectUri || '',
        source: 'ENV',
      };
    }

    return null;
  }

  async getDriveSyncConfig(userId: string) {
    const row = await this.prisma.platformAppConfig.findUnique({
      where: {
        userId_platform_appId: {
          userId,
          platform: 'DRIVE_SYNC_CONFIG',
          appId: 'default',
        },
      },
    });
    const defaults = {
      memeFolderId: '1-IVf-pMDR2vUjNGDPGTZvi2qzg-GN4tC',
      bgFolderId: '1EQRLENRmDnEZvpBH-wUnvXG-WKgJ2Bk4',
      autoUploadAfterRender: true,
    };
    if (!row?.extraConfig) {
      return defaults;
    }
    try {
      const parsed = JSON.parse(row.extraConfig);
      return {
        memeFolderId: String(parsed?.memeFolderId || defaults.memeFolderId).trim() || defaults.memeFolderId,
        bgFolderId: String(parsed?.bgFolderId || defaults.bgFolderId).trim() || defaults.bgFolderId,
        autoUploadAfterRender:
          parsed?.autoUploadAfterRender !== undefined ? Boolean(parsed.autoUploadAfterRender) : defaults.autoUploadAfterRender,
      };
    } catch {
      return defaults;
    }
  }

  async saveDriveSyncConfig(
    userId: string,
    dto: { memeFolderId?: string; bgFolderId?: string; autoUploadAfterRender?: boolean },
  ) {
    const current = await this.getDriveSyncConfig(userId);
    const next = {
      memeFolderId: String(dto.memeFolderId ?? current.memeFolderId).trim() || current.memeFolderId,
      bgFolderId: String(dto.bgFolderId ?? current.bgFolderId).trim() || current.bgFolderId,
      autoUploadAfterRender:
        dto.autoUploadAfterRender !== undefined ? Boolean(dto.autoUploadAfterRender) : current.autoUploadAfterRender,
    };
    const encryptedDummy = this.encryptionService.encrypt('drive_sync_config');
    await this.prisma.platformAppConfig.upsert({
      where: {
        userId_platform_appId: {
          userId,
          platform: 'DRIVE_SYNC_CONFIG',
          appId: 'default',
        },
      },
      create: {
        userId,
        platform: 'DRIVE_SYNC_CONFIG',
        label: 'Google Drive Sync Folders',
        appId: 'default',
        appSecretEncrypted: encryptedDummy,
        extraConfig: JSON.stringify(next),
        isActive: true,
      },
      update: {
        extraConfig: JSON.stringify(next),
      },
    });
    return { success: true, ...next };
  }
}

import { Test, TestingModule } from '@nestjs/testing';
import { ConfigService } from '@nestjs/config';
import { BadRequestException } from '@nestjs/common';
import { Platform } from '../common/enums';
import { SettingsService } from './settings.service';
import { PrismaService } from '../prisma/prisma.service';
import { EncryptionService } from '../common/services/encryption.service';

describe('SettingsService (DB PlatformAppConfig)', () => {
  let service: SettingsService;
  let prisma: {
    platformAppConfig: {
      findMany: jest.Mock;
      findUnique: jest.Mock;
      findFirst: jest.Mock;
      create: jest.Mock;
      update: jest.Mock;
      updateMany: jest.Mock;
      delete: jest.Mock;
      deleteMany: jest.Mock;
    };
  };
  let encryption: { encrypt: jest.Mock; decrypt: jest.Mock };

  beforeEach(async () => {
    prisma = {
      platformAppConfig: {
        findMany: jest.fn().mockResolvedValue([]),
        findUnique: jest.fn().mockResolvedValue(null),
        findFirst: jest.fn().mockResolvedValue(null),
        create: jest.fn(),
        update: jest.fn(),
        updateMany: jest.fn().mockResolvedValue({ count: 0 }),
        delete: jest.fn(),
        deleteMany: jest.fn().mockResolvedValue({ count: 1 }),
      },
    };
    encryption = {
      encrypt: jest.fn((v: string) => `enc:${v}`),
      decrypt: jest.fn((v: string) => v.replace(/^enc:/, '')),
    };

    const module: TestingModule = await Test.createTestingModule({
      providers: [
        SettingsService,
        { provide: PrismaService, useValue: prisma },
        { provide: EncryptionService, useValue: encryption },
        {
          provide: ConfigService,
          useValue: {
            get: (key: string, def?: string) => {
              const env: Record<string, string> = {
                META_APP_ID: 'env_meta_id',
                META_APP_SECRET: 'env_meta_secret',
                META_OAUTH_REDIRECT_URI: 'http://localhost:3000/fb/cb',
              };
              return env[key] ?? def;
            },
          },
        },
      ],
    }).compile();

    service = module.get<SettingsService>(SettingsService);
  });

  it('should return DB configs (multiple profiles) merged with .env fallback', async () => {
    prisma.platformAppConfig.findMany.mockResolvedValue([
      {
        id: 'cfg-tt-1',
        label: 'TikTok App 1',
        platform: Platform.TIKTOK,
        appId: 'db_tt_key',
        appSecretEncrypted: 'enc:db_tt_sec',
        redirectUri: 'http://localhost:3000/tt/cb',
        isActive: true,
        updatedAt: new Date(),
      },
      {
        id: 'cfg-tt-2',
        label: 'TikTok App 2',
        platform: Platform.TIKTOK,
        appId: 'db_tt_key_2',
        appSecretEncrypted: 'enc:db_tt_sec_2',
        redirectUri: 'http://localhost:3000/tt/cb',
        isActive: false,
        updatedAt: new Date(),
      },
    ]);

    const res = await service.getPlatformConfigs('user-1');
    const fb = res.find((r) => r.platform === Platform.FACEBOOK);
    const tt = res.find((r) => r.platform === Platform.TIKTOK);

    expect(fb?.source).toBe('ENV');
    expect(fb?.appId).toBe('env_meta_id');
    expect(fb?.profiles).toHaveLength(0);
    expect(tt?.source).toBe('DATABASE');
    expect(tt?.appId).toBe('db_tt_key');
    expect(tt?.profiles).toHaveLength(2);
    expect(tt?.profiles[1].appId).toBe('db_tt_key_2');
  });

  it('should encrypt appSecret and create new profile without overwriting different appId', async () => {
    prisma.platformAppConfig.create.mockResolvedValue({
      id: 'cfg-fb-2',
      label: 'FB App 2',
      platform: Platform.FACEBOOK,
      appId: 'new_fb_id',
      redirectUri: null,
      isActive: true,
      updatedAt: new Date(),
    });

    const saved = await service.upsertPlatformConfig('user-1', Platform.FACEBOOK, {
      label: 'FB App 2',
      appId: 'new_fb_id',
      appSecret: 'plain_secret',
    });

    expect(encryption.encrypt).toHaveBeenCalledWith('plain_secret');
    expect(prisma.platformAppConfig.updateMany).toHaveBeenCalled();
    expect(saved.source).toBe('DATABASE');
    expect(saved.id).toBe('cfg-fb-2');
  });

  it('should throw BadRequestException if creating config without appSecret', async () => {
    await expect(
      service.upsertPlatformConfig('user-1', Platform.FACEBOOK, { appId: 'only_id' }),
    ).rejects.toThrow(BadRequestException);
  });

  it('should resolve active DB credentials first and fall back to .env', async () => {
    prisma.platformAppConfig.findFirst.mockResolvedValueOnce({
      id: 'cfg-fb-1',
      platform: Platform.FACEBOOK,
      appId: 'db_fb_id',
      appSecretEncrypted: 'enc:db_fb_secret',
      redirectUri: null,
      isActive: true,
    });

    const fromDb = await service.resolveCredentials('user-1', Platform.FACEBOOK);
    expect(fromDb?.source).toBe('DATABASE');
    expect(fromDb?.appSecret).toBe('db_fb_secret');

    prisma.platformAppConfig.findFirst.mockResolvedValueOnce(null);
    const fromEnv = await service.resolveCredentials('user-1', Platform.FACEBOOK);
    expect(fromEnv?.source).toBe('ENV');
    expect(fromEnv?.appId).toBe('env_meta_id');
  });

  it('should activate a specific profile and switch back to .env cleanly', async () => {
    prisma.platformAppConfig.findFirst.mockResolvedValueOnce({
      id: 'cfg-yt-2',
      userId: 'user-1',
      platform: Platform.YOUTUBE,
      appId: 'yt_2',
      isActive: false,
    });
    prisma.platformAppConfig.update.mockResolvedValueOnce({
      id: 'cfg-yt-2',
      label: 'YT 2',
      platform: Platform.YOUTUBE,
      appId: 'yt_2',
      isActive: true,
    });

    const act = await service.activatePlatformConfig('user-1', Platform.YOUTUBE, 'cfg-yt-2');
    expect(act.isActive).toBe(true);
    expect(prisma.platformAppConfig.updateMany).toHaveBeenCalledWith({
      where: { userId: 'user-1', platform: Platform.YOUTUBE, id: { not: 'cfg-yt-2' } },
      data: { isActive: false },
    });

    await service.useEnvPlatformConfig('user-1', Platform.YOUTUBE);
    expect(prisma.platformAppConfig.updateMany).toHaveBeenLastCalledWith({
      where: { userId: 'user-1', platform: Platform.YOUTUBE },
      data: { isActive: false },
    });
  });
});

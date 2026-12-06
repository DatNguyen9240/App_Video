import { Test, TestingModule } from '@nestjs/testing';
import {
  ForbiddenException,
  ServiceUnavailableException,
  UnauthorizedException,
} from '@nestjs/common';
import { SettingsController } from './settings.controller';
import { SettingsService } from './settings.service';

describe('SettingsController (Supabase Bootstrap)', () => {
  let controller: SettingsController;
  const origEnv = { ...process.env };

  beforeEach(async () => {
    process.env = { ...origEnv };
    delete process.env.STUDIO_BOOTSTRAP_PASSWORD;
    delete process.env.SUPABASE_URL;
    delete process.env.SUPABASE_SERVICE_ROLE_KEY;
    delete process.env.SUPABASE_KEY;
    delete process.env.SUPABASE_WORKSPACE;

    const module: TestingModule = await Test.createTestingModule({
      controllers: [SettingsController],
      providers: [
        {
          provide: SettingsService,
          useValue: {},
        },
      ],
    }).compile();

    controller = module.get<SettingsController>(SettingsController);
  });

  afterAll(() => {
    process.env = origEnv;
  });

  it('throws ForbiddenException when STUDIO_BOOTSTRAP_PASSWORD is not set', () => {
    expect(() =>
      controller.unlockSupabaseBootstrap({ password: 'any' }),
    ).toThrow(ForbiddenException);
  });

  it('throws UnauthorizedException when password is wrong', () => {
    process.env.STUDIO_BOOTSTRAP_PASSWORD = 'correct-password-123';
    process.env.SUPABASE_URL = 'https://demo.supabase.co';
    process.env.SUPABASE_SERVICE_ROLE_KEY = 'sb_secret_demo';

    expect(() =>
      controller.unlockSupabaseBootstrap({ password: 'wrong-password' }),
    ).toThrow(UnauthorizedException);
  });

  it('throws ServiceUnavailableException when Supabase env vars are missing on Railway', () => {
    process.env.STUDIO_BOOTSTRAP_PASSWORD = 'correct-password-123';

    expect(() =>
      controller.unlockSupabaseBootstrap({ password: 'correct-password-123' }),
    ).toThrow(ServiceUnavailableException);
  });

  it('returns Supabase credentials when password matches via body or header', () => {
    process.env.STUDIO_BOOTSTRAP_PASSWORD = 'correct-password-123';
    process.env.SUPABASE_URL = 'https://demo.supabase.co/';
    process.env.SUPABASE_SERVICE_ROLE_KEY = 'sb_secret_demo_999';
    process.env.SUPABASE_WORKSPACE = 'team_pro';

    const resBody = controller.unlockSupabaseBootstrap({
      password: 'correct-password-123',
    });
    expect(resBody).toEqual({
      success: true,
      url: 'https://demo.supabase.co',
      service_key: 'sb_secret_demo_999',
      workspace: 'team_pro',
    });

    const resHeader = controller.unlockSupabaseBootstrap(
      {},
      'correct-password-123',
    );
    expect(resHeader.success).toBe(true);
    expect(resHeader.service_key).toBe('sb_secret_demo_999');
  });

  it('rejects missing or default user in getSupabaseSession and returns user_<id> workspace for authenticated JWT user', () => {
    process.env.SUPABASE_URL = 'https://demo.supabase.co/';
    process.env.SUPABASE_SERVICE_ROLE_KEY = 'sb_secret_demo_999';

    expect(() => controller.getSupabaseSession('')).toThrow(UnauthorizedException);
    expect(() => controller.getSupabaseSession('demo-user-id-00000000-0000-0000')).toThrow(
      UnauthorizedException,
    );

    const res = controller.getSupabaseSession('user-abc-123');
    expect(res).toEqual({
      success: true,
      url: 'https://demo.supabase.co',
      service_key: 'sb_secret_demo_999',
      workspace: 'user_user-abc-123',
      user_id: 'user-abc-123',
    });
  });
});

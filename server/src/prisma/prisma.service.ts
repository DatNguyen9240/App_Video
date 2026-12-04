import { Injectable, OnModuleInit, OnModuleDestroy, Logger } from '@nestjs/common';
import { PrismaClient } from '@prisma/client';
import * as fs from 'fs';
import * as path from 'path';
import { DEFAULT_USER_ID } from '../common/constants';

@Injectable()
export class PrismaService extends PrismaClient implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(PrismaService.name);

  private ensureSqliteDirectory() {
    const dbUrl = process.env.DATABASE_URL || '';
    if (!dbUrl.startsWith('file:')) {
      return;
    }
    const rawPath = dbUrl.slice('file:'.length).split('?')[0];
    if (!rawPath || rawPath === ':memory:') {
      return;
    }
    const resolved = path.isAbsolute(rawPath)
      ? rawPath
      : path.resolve(process.cwd(), 'prisma', rawPath);
    const dir = path.dirname(resolved);
    if (!fs.existsSync(dir)) {
      fs.mkdirSync(dir, { recursive: true });
    }
  }

  async onModuleInit() {
    try {
      this.ensureSqliteDirectory();
      await this.$connect();
      await this.$queryRawUnsafe('PRAGMA journal_mode = WAL;');
      await this.$queryRawUnsafe('PRAGMA busy_timeout = 5000;');
      this.logger.log('Prisma connected successfully to SQLite database.');
      await this.ensureDemoUser();
    } catch (error: any) {
      this.logger.warn(`Prisma connection warning (database may still be starting): ${error.message}`);
    }
  }

  private async ensureDemoUser() {
    try {
      await this.user.upsert({
        where: { id: DEFAULT_USER_ID },
        update: {},
        create: {
          id: DEFAULT_USER_ID,
          email: 'demo@autopub.local',
          passwordHash: 'demo-workspace-no-login',
          name: 'Demo Workspace',
        },
      });
    } catch (error: any) {
      this.logger.warn(`Demo user seed skipped: ${error.message}`);
    }
  }

  async onModuleDestroy() {
    await this.$disconnect();
    this.logger.log('Prisma disconnected from SQLite database.');
  }
}

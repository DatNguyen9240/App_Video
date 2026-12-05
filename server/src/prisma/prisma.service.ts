import { Injectable, OnModuleInit, OnModuleDestroy, Logger } from '@nestjs/common';
import { PrismaClient } from '@prisma/client';
import * as fs from 'fs';
import * as path from 'path';
import { DEFAULT_USER_ID } from '../common/constants';

@Injectable()
export class PrismaService extends PrismaClient implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(PrismaService.name);
  private readonly verifiedUsers = new Set<string>();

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
      const dbUrl = process.env.DATABASE_URL || '';
      const isSqlite = dbUrl.startsWith('file:');
      if (isSqlite) {
        this.ensureSqliteDirectory();
      }
      await this.$connect();
      if (isSqlite) {
        await this.$queryRawUnsafe('PRAGMA journal_mode = WAL;');
        await this.$queryRawUnsafe('PRAGMA busy_timeout = 5000;');
      }
      this.logger.log(`Prisma connected successfully to ${isSqlite ? 'SQLite' : 'PostgreSQL'} database.`);
      await this.ensureDemoUser();
    } catch (error: any) {
      this.logger.warn(`Prisma connection warning (database may still be starting): ${error.message}`);
    }
  }

  async ensureUserExists(
    userId: string,
    hints?: { email?: string; name?: string | null },
  ): Promise<string> {
    const cleanId = (userId || '').trim() || DEFAULT_USER_ID;
    if (this.verifiedUsers.has(cleanId)) {
      return cleanId;
    }

    const existing = await this.user.findUnique({
      where: { id: cleanId },
      select: { id: true },
    });
    if (existing) {
      this.verifiedUsers.add(cleanId);
      return cleanId;
    }

    const preferredEmail =
      hints?.email?.trim().toLowerCase() ||
      (cleanId === DEFAULT_USER_ID ? 'demo@autopub.local' : `${cleanId}@autopub.local`);
    const emailOwner = await this.user.findUnique({
      where: { email: preferredEmail },
      select: { id: true },
    });
    const safeEmail = emailOwner ? `user-${cleanId}@autopub.local` : preferredEmail;

    try {
      await this.user.upsert({
        where: { id: cleanId },
        update: {},
        create: {
          id: cleanId,
          email: safeEmail,
          passwordHash: 'demo-workspace-no-login',
          name: hints?.name ?? (cleanId === DEFAULT_USER_ID ? 'Demo Workspace' : 'Workspace User'),
        },
      });
    } catch (err: any) {
      // Handle rare concurrent email collision by falling back to a guaranteed-unique email
      const checkAgain = await this.user.findUnique({
        where: { id: cleanId },
        select: { id: true },
      });
      if (!checkAgain) {
        await this.user.upsert({
          where: { id: cleanId },
          update: {},
          create: {
            id: cleanId,
            email: `${cleanId}.${Date.now()}@autopub.local`,
            passwordHash: 'demo-workspace-no-login',
            name: hints?.name ?? 'Workspace User',
          },
        });
      }
    }

    this.verifiedUsers.add(cleanId);
    return cleanId;
  }

  private async ensureDemoUser() {
    try {
      await this.ensureUserExists(DEFAULT_USER_ID, {
        email: 'demo@autopub.local',
        name: 'Demo Workspace',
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

import { Injectable, OnModuleInit, OnModuleDestroy, Logger } from '@nestjs/common';
import { PrismaClient } from '@prisma/client';
import { DEFAULT_USER_ID } from '../common/constants';

@Injectable()
export class PrismaService extends PrismaClient implements OnModuleInit, OnModuleDestroy {
  private readonly logger = new Logger(PrismaService.name);

  async onModuleInit() {
    try {
      await this.$connect();
      this.logger.log('Prisma connected successfully to PostgreSQL database.');
      await this.ensureDemoUser();
    } catch (error) {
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
    } catch (error) {
      this.logger.warn(`Demo user seed skipped: ${error.message}`);
    }
  }

  async onModuleDestroy() {
    await this.$disconnect();
    this.logger.log('Prisma disconnected from PostgreSQL database.');
  }
}

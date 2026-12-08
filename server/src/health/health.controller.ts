import { Controller, Get, Optional } from '@nestjs/common';
import { ApiOperation, ApiTags } from '@nestjs/swagger';
import { PrismaService } from '../prisma/prisma.service';
import { StorageService } from '../storage/storage.service';

@ApiTags('Health')
@Controller('health')
export class HealthController {
  constructor(
    private readonly prisma: PrismaService,
    @Optional() private readonly storageService?: StorageService,
  ) {}

  @Get()
  @ApiOperation({ summary: 'Public health check endpoint for Railway and uptime probes' })
  async check() {
    let dbReady = false;
    let dbError: string | undefined;
    try {
      await this.prisma.$queryRaw`SELECT 1`;
      dbReady = true;
    } catch (err: any) {
      dbError = err?.message || 'Database connection failed';
    }

    return {
      ok: true,
      status: 'ok',
      db_ready: dbReady,
      public_origin: this.storageService?.getPublicOrigin() || null,
      ...(dbError ? { db_error: dbError } : {}),
      timestamp: new Date().toISOString(),
    };
  }
}

import { Controller, Get } from '@nestjs/common';
import { ApiOperation, ApiTags } from '@nestjs/swagger';
import { PrismaService } from '../prisma/prisma.service';

@ApiTags('Health')
@Controller('health')
export class HealthController {
  constructor(private readonly prisma: PrismaService) {}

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
      ...(dbError ? { db_error: dbError } : {}),
      timestamp: new Date().toISOString(),
    };
  }
}

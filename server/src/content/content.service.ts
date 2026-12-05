import { Injectable, NotFoundException, Logger } from '@nestjs/common';
import { PrismaService } from '../prisma/prisma.service';
import { PublishingService } from '../publishing/publishing.service';
import { CreateContentDto, UpdateContentDto } from './dto/content.dto';
import { ContentStatus, parseJson, stringifyJson } from '../common/enums';

@Injectable()
export class ContentService {
  private readonly logger = new Logger(ContentService.name);

  constructor(
    private readonly prisma: PrismaService,
    private readonly publishingService: PublishingService,
  ) {}

  private formatContent<T extends { targetPlatforms?: any; targetAccountIds?: any }>(item: T): T {
    if (!item) return item;
    return {
      ...item,
      targetPlatforms: parseJson(item.targetPlatforms, []),
      targetAccountIds: parseJson(item.targetAccountIds, null),
    };
  }

  async createContent(dto: CreateContentDto, userId: string) {
    const { mediaIds, publishImmediately, scheduledAt, targetPlatforms, targetAccountIds, ...rest } = dto;
    await this.prisma.ensureUserExists?.(userId);

    const content = await this.prisma.content.create({
      data: {
        ...rest,
        userId,
        status: ContentStatus.DRAFT,
        targetPlatforms: stringifyJson(targetPlatforms || []) || '[]',
        targetAccountIds: stringifyJson(targetAccountIds),
        scheduledAt: scheduledAt ? new Date(scheduledAt) : null,
      },
    });

    // Associate media items if specified
    if (mediaIds && mediaIds.length > 0) {
      await this.prisma.media.updateMany({
        where: { id: { in: mediaIds } },
        data: { contentId: content.id },
      });
    }

    // Auto-trigger publishing or scheduling if requested
    if (publishImmediately) {
      await this.publishingService.publishNow(content.id, userId);
    } else if (scheduledAt && new Date(scheduledAt) > new Date()) {
      await this.publishingService.schedulePublishing(
        content.id,
        new Date(scheduledAt),
        userId,
      );
    }

    return this.getContentById(content.id, userId);
  }

  async getContentList(userId: string, filter?: { status?: ContentStatus; page?: number; limit?: number }) {
    const pageVal = Number(filter?.page);
    const limitVal = Number(filter?.limit);
    const pageNum = (!isNaN(pageVal) && pageVal > 0) ? pageVal : 1;
    const limitNum = (!isNaN(limitVal) && limitVal > 0) ? limitVal : 20;
    const skip = (pageNum - 1) * limitNum;

    const where: any = { userId };
    if (filter?.status && (filter.status as any) !== 'ALL' && (filter.status as any) !== 'undefined') {
      where.status = filter.status;
    }

    const [items, total] = await Promise.all([
      this.prisma.content.findMany({
        where,
        include: {
          mediaItems: true,
          publishingTasks: {
            select: {
              id: true,
              platform: true,
              status: true,
              externalPostUrl: true,
              publishedAt: true,
              errorMessage: true,
            },
          },
        },
        orderBy: { updatedAt: 'desc' },
        skip,
        take: limitNum,
      }),
      this.prisma.content.count({ where }),
    ]);

    return {
      data: items.map((item) => this.formatContent(item)),
      total,
      page: pageNum,
      limit: limitNum,
      totalPages: Math.ceil(total / limitNum),
    };
  }

  async getContentById(id: string, userId: string) {
    const content = await this.prisma.content.findFirst({
      where: { id, userId },
      include: {
        mediaItems: true,
        publishingTasks: {
          include: {
            socialAccount: {
              select: {
                id: true,
                accountName: true,
                platform: true,
                avatarUrl: true,
              },
            },
          },
        },
      },
    });
    if (!content) {
      throw new NotFoundException(`Content with id '${id}' not found.`);
    }
    return this.formatContent(content);
  }

  async updateContent(id: string, dto: UpdateContentDto, userId: string) {
    await this.getContentById(id, userId);

    const { mediaIds, scheduledAt, targetPlatforms, targetAccountIds, ...rest } = dto;

    await this.prisma.content.update({
      where: { id },
      data: {
        ...rest,
        ...(targetPlatforms !== undefined
          ? { targetPlatforms: stringifyJson(targetPlatforms) || '[]' }
          : {}),
        ...(targetAccountIds !== undefined
          ? { targetAccountIds: stringifyJson(targetAccountIds) }
          : {}),
        ...(scheduledAt !== undefined
          ? { scheduledAt: scheduledAt ? new Date(scheduledAt) : null }
          : {}),
      },
    });

    if (mediaIds !== undefined) {
      // Detach existing media
      await this.prisma.media.updateMany({
        where: { contentId: id },
        data: { contentId: null },
      });
      // Attach new media
      if (mediaIds.length > 0) {
        await this.prisma.media.updateMany({
          where: { id: { in: mediaIds } },
          data: { contentId: id },
        });
      }
    }

    return this.getContentById(id, userId);
  }

  async deleteContent(id: string, userId: string) {
    await this.getContentById(id, userId);
    await this.prisma.content.delete({ where: { id } });
    return { success: true, message: `Content ${id} deleted successfully.` };
  }
}

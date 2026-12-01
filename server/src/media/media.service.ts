import {
  Injectable,
  BadRequestException,
  NotFoundException,
  Logger,
} from '@nestjs/common';
import { PrismaService } from '../prisma/prisma.service';
import { StorageService } from '../storage/storage.service';
import { v4 as uuidv4 } from 'uuid';
import * as path from 'path';
import * as fs from 'fs';

@Injectable()
export class MediaService {
  private readonly logger = new Logger(MediaService.name);

  private readonly allowedMimeTypes = [
    'image/jpeg',
    'image/png',
    'image/webp',
    'image/gif',
    'video/mp4',
    'video/quicktime',
    'video/webm',
    'video/x-msvideo',
  ];

  constructor(
    private readonly prisma: PrismaService,
    private readonly storageService: StorageService,
  ) {}

  async uploadMedia(
    file: Express.Multer.File,
    userId: string,
    contentId?: string,
  ) {
    if (!file) {
      throw new BadRequestException('No file provided for upload.');
    }

    if (!this.allowedMimeTypes.includes(file.mimetype)) {
      throw new BadRequestException(
        `Unsupported media MIME type: ${file.mimetype}. Allowed types: Images (JPEG, PNG, WebP, GIF) and Videos (MP4, QuickTime, WebM).`,
      );
    }

    // Size limits: 50MB for images, 1GB for videos
    const maxSizeBytes = file.mimetype.startsWith('video/')
      ? 1024 * 1024 * 1024 // 1 GB
      : 50 * 1024 * 1024;  // 50 MB

    if (file.size > maxSizeBytes) {
      const maxMb = maxSizeBytes / 1024 / 1024;
      throw new BadRequestException(
        `File size exceeds maximum allowed limit of ${maxMb} MB for ${file.mimetype}.`,
      );
    }

    const ext = path.extname(file.originalname) || (file.mimetype.startsWith('video/') ? '.mp4' : '.jpg');
    const sanitizedBase = path
      .basename(file.originalname, ext)
      .replace(/[^a-zA-Z0-9_-]/g, '_');
    const storageKey = `media/${userId}/${uuidv4()}-${sanitizedBase}${ext}`;

    // Upload to S3 / MinIO
    const uploadResult = await this.storageService.uploadFile(
      file.buffer,
      storageKey,
      file.mimetype,
    );

    // Basic dimension/duration estimation for vertical Reels/Shorts
    let width: number | null = null;
    let height: number | null = null;
    let duration: number | null = null;

    if (file.mimetype.startsWith('video/')) {
      // Default vertical video profile standard
      width = 1080;
      height = 1920;
      duration = Math.max(5, Math.round(file.size / (1024 * 500))); // Rough estimate if ffprobe unavailable
    } else {
      width = 1200;
      height = 630;
    }

    const media = await this.prisma.media.create({
      data: {
        contentId: contentId || null,
        storageKey: uploadResult.storageKey,
        originalName: file.originalname,
        mimeType: file.mimetype,
        fileSize: file.size,
        duration,
        width,
        height,
      },
    });

    return {
      ...media,
      url: uploadResult.publicUrl,
    };
  }

  async getMediaList(userId: string, page: number = 1, limit: number = 20) {
    const pageVal = Number(page);
    const limitVal = Number(limit);
    const pageNum = (!isNaN(pageVal) && pageVal > 0) ? pageVal : 1;
    const limitNum = (!isNaN(limitVal) && limitVal > 0) ? limitVal : 20;
    const skip = (pageNum - 1) * limitNum;

    // List media belonging to content created by user or unassigned uploaded by user
    const [items, total] = await Promise.all([
      this.prisma.media.findMany({
        where: {
          OR: [
            { storageKey: { startsWith: `media/${userId}/` } },
            { content: { userId } },
          ],
        },
        orderBy: { createdAt: 'desc' },
        skip,
        take: limitNum,
      }),
      this.prisma.media.count({
        where: {
          OR: [
            { storageKey: { startsWith: `media/${userId}/` } },
            { content: { userId } },
          ],
        },
      }),
    ]);

    const formatted = items.map((m) => ({
      ...m,
      url: this.storageService.getPublicUrl(m.storageKey),
    }));

    return {
      data: formatted,
      total,
      page: pageNum,
      limit: limitNum,
      totalPages: Math.ceil(total / limitNum),
    };
  }

  async deleteMedia(id: string, userId: string) {
    const media = await this.prisma.media.findFirst({
      where: {
        id,
        OR: [
          { storageKey: { startsWith: `media/${userId}/` } },
          { content: { userId } },
        ],
      },
    });

    if (!media) {
      throw new NotFoundException(`Media with id '${id}' not found.`);
    }

    // Delete from storage
    await this.storageService.deleteFile(media.storageKey);

    // Delete from DB
    await this.prisma.media.delete({ where: { id } });

    return { success: true, message: `Media '${media.originalName}' deleted successfully.` };
  }

  /**
   * Scans output/final directory and returns list of rendered Studio videos with captions, thumbnails,
   * and publication status (cross-referenced with DB publishing tasks & output/published_registry.json).
   */
  async getStudioVideos() {
    const outputDir = path.resolve(process.cwd(), '../output/final');
    const registryPath = path.resolve(process.cwd(), '../output/published_registry.json');

    let localRegistry: Record<string, any> = {};
    if (fs.existsSync(registryPath)) {
      try {
        localRegistry = JSON.parse(fs.readFileSync(registryPath, 'utf8'));
      } catch (err) {
        localRegistry = {};
      }
    }

    if (!fs.existsSync(outputDir)) {
      return [];
    }

    const files = fs.readdirSync(outputDir);
    const videoFiles = files.filter((f) => f.endsWith('.mp4'));

    // Check publication in DB
    const mediaRecords = await this.prisma.media.findMany({
      where: {
        originalName: { in: videoFiles },
      },
      include: {
        content: {
          include: {
            publishingTasks: {
              include: {
                socialAccount: {
                  select: {
                    accountName: true,
                    platform: true,
                  },
                },
              },
            },
          },
        },
      },
    });

    const dbMediaMap = new Map<string, any>();
    for (const m of mediaRecords) {
      dbMediaMap.set(m.originalName, m);
    }

    const result = videoFiles.map((f) => {
      const fullPath = path.join(outputDir, f);
      const stat = fs.statSync(fullPath);
      const baseName = f.slice(0, -4);
      const captionFile = path.join(outputDir, `${baseName}_caption.txt`);
      const thumbFile = path.join(outputDir, `${baseName}_thumbnail.jpg`);

      let caption = '';
      if (fs.existsSync(captionFile)) {
        try {
          caption = fs.readFileSync(captionFile, 'utf8').trim();
        } catch {
          // ignore
        }
      }

      const hasThumbnail = fs.existsSync(thumbFile);

      // Determine publish status
      const dbRecord = dbMediaMap.get(f);
      const localRecord = localRegistry[f];

      let isPublished = false;
      let isScheduled = false;
      let publishedAt: string | null = null;
      let publishedPlatforms: string[] = [];
      let publishedAccounts: string[] = [];
      let postUrls: string[] = [];

      if (dbRecord?.content) {
        const tasks = dbRecord.content.publishingTasks || [];
        const publishedTasks = tasks.filter((t: any) => t.status === 'PUBLISHED');
        const scheduledTasks = tasks.filter((t: any) => t.status === 'PENDING' || t.status === 'PROCESSING');

        if (publishedTasks.length > 0) {
          isPublished = true;
          publishedAt = publishedTasks[0].publishedAt;
          publishedPlatforms = Array.from(new Set(publishedTasks.map((t: any) => t.platform)));
          publishedAccounts = publishedTasks.map((t: any) => t.socialAccount?.accountName).filter(Boolean);
          postUrls = publishedTasks.map((t: any) => t.externalPostUrl).filter(Boolean);
        } else if (scheduledTasks.length > 0 || dbRecord.content.status === 'SCHEDULED') {
          isScheduled = true;
        }
      }

      // Merge with localRegistry if explicitly marked or modified
      if (localRecord) {
        if (localRecord.isPublished !== undefined) {
          isPublished = localRecord.isPublished;
        }
        if (localRecord.publishedAt) {
          publishedAt = localRecord.publishedAt;
        }
        if (localRecord.platforms && localRecord.platforms.length > 0) {
          publishedPlatforms = Array.from(new Set([...publishedPlatforms, ...localRecord.platforms]));
        }
      }

      return {
        fileName: f,
        fileSize: stat.size,
        createdAt: stat.mtime,
        videoUrl: `/output-final/${f}`,
        thumbnailUrl: hasThumbnail ? `/output-final/${baseName}_thumbnail.jpg` : null,
        caption,
        isPublished,
        isScheduled,
        publishedAt,
        publishedPlatforms,
        publishedAccounts,
        postUrls,
      };
    });

    result.sort((a, b) => new Date(b.createdAt).getTime() - new Date(a.createdAt).getTime());
    return result;
  }

  private resolveSafeStudioFile(fileName: string): {
    outputDir: string;
    safeName: string;
    filePath: string;
  } {
    if (typeof fileName !== 'string') {
      throw new BadRequestException('Invalid studio video fileName.');
    }
    const safeName = fileName.trim();
    const baseWithoutExt = safeName.toLowerCase().endsWith('.mp4')
      ? safeName.slice(0, -4).toLowerCase()
      : safeName.toLowerCase();
    if (
      !safeName ||
      safeName !== fileName ||
      safeName.length > 240 ||
      safeName.includes('\0') ||
      safeName.includes('/') ||
      safeName.includes('\\') ||
      safeName.includes('..') ||
      baseWithoutExt === '__proto__' ||
      baseWithoutExt === 'constructor' ||
      baseWithoutExt === 'prototype' ||
      path.basename(safeName) !== safeName ||
      !safeName.toLowerCase().endsWith('.mp4')
    ) {
      throw new BadRequestException('Invalid studio video fileName.');
    }
    const outputDir = path.resolve(process.cwd(), '../output/final');
    const filePath = path.resolve(outputDir, safeName);
    if (!filePath.startsWith(outputDir + path.sep)) {
      throw new BadRequestException('Invalid studio video path.');
    }
    return { outputDir, safeName, filePath };
  }

  /**
   * Toggles published flag for a studio video in the registry.
   */
  async toggleStudioVideoPublished(fileName: string, isPublished: boolean) {
    const { safeName, filePath } = this.resolveSafeStudioFile(fileName);
    if (!fs.existsSync(filePath)) {
      throw new NotFoundException(`File '${safeName}' not found in output/final.`);
    }

    const registryPath = path.resolve(process.cwd(), '../output/published_registry.json');
    let localRegistry: Record<string, any> = Object.create(null);
    if (fs.existsSync(registryPath)) {
      try {
        const parsed = JSON.parse(fs.readFileSync(registryPath, 'utf8'));
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          Object.assign(localRegistry, parsed);
        }
      } catch (err) {
        localRegistry = Object.create(null);
      }
    }

    const prev = Object.prototype.hasOwnProperty.call(localRegistry, safeName)
      ? localRegistry[safeName]
      : {};
    localRegistry[safeName] = {
      ...prev,
      isPublished: Boolean(isPublished),
      publishedAt: isPublished ? (prev?.publishedAt || new Date().toISOString()) : null,
    };

    fs.writeFileSync(registryPath, JSON.stringify(localRegistry, null, 2), 'utf8');
    return { success: true, fileName: safeName, isPublished: Boolean(isPublished) };
  }

  /**
   * Imports a video from output/final into MinIO/S3 and registers it in the Media library.
   */
  async importStudioVideo(userId: string, fileName: string) {
    const { outputDir, safeName, filePath } = this.resolveSafeStudioFile(fileName);
    if (!fs.existsSync(filePath)) {
      throw new NotFoundException(`File '${safeName}' not found in output/final.`);
    }

    const baseName = safeName.slice(0, -4);
    const captionFile = path.resolve(outputDir, `${baseName}_caption.txt`);
    let caption = '';
    if (captionFile.startsWith(outputDir + path.sep) && fs.existsSync(captionFile)) {
      try {
        caption = fs.readFileSync(captionFile, 'utf8').trim();
      } catch {
        // ignore
      }
    }

    // Check if file was already uploaded to MinIO/S3 by this user to avoid re-uploading 100MB+
    const existingMedia = await this.prisma.media.findFirst({
      where: {
        originalName: safeName,
        storageKey: { startsWith: `media/${userId}/` },
      },
      orderBy: { createdAt: 'desc' },
    });

    if (existingMedia) {
      const media = await this.prisma.media.create({
        data: {
          storageKey: existingMedia.storageKey,
          originalName: safeName,
          mimeType: 'video/mp4',
          fileSize: existingMedia.fileSize,
          width: existingMedia.width || 1080,
          height: existingMedia.height || 1920,
          duration: existingMedia.duration || 59,
        },
      });

      return {
        ...media,
        url: this.storageService.getPublicUrl(media.storageKey),
        caption,
      };
    }

    const fileBuffer = fs.readFileSync(filePath);
    const stat = fs.statSync(filePath);
    const ext = path.extname(safeName) || '.mp4';
    const sanitizedBase = path.basename(safeName, ext).replace(/[^a-zA-Z0-9_-]/g, '_');
    const storageKey = `media/${userId}/${uuidv4()}-${sanitizedBase}${ext}`;

    const uploadResult = await this.storageService.uploadFile(
      fileBuffer,
      storageKey,
      'video/mp4',
    );

    const media = await this.prisma.media.create({
      data: {
        storageKey: uploadResult.storageKey,
        originalName: safeName,
        mimeType: 'video/mp4',
        fileSize: stat.size,
        width: 1080,
        height: 1920,
        duration: 59,
      },
    });

    return {
      ...media,
      url: uploadResult.publicUrl,
      caption,
    };
  }
}
